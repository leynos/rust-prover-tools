"""Parse the attribute values and nested attributes discovery depends on.

Rust attribute syntax is a small token language: string literals may be raw or
escaped, and `cfg_attr` expands another attribute only when its predicate
holds. Keeping these rules together lets the item scanner read `path` values
and proof attributes without treating a comment, an ordinary string, or an
unexpanded predicate as code.
"""

from __future__ import annotations

import re

from rust_prover_tools.kani_inventory.models import InventoryDiscoveryError
from rust_prover_tools.kani_inventory.rust_literals import decode_string_literal

__all__ = (
    "DEPTH_DELTAS",
    "PROOF_ATTRIBUTES",
    "attribute_name",
    "attribute_spelling",
    "cfg_attr_facts",
    "inner_gates",
    "normalise",
    "path_value",
)

DEPTH_DELTAS = {
    "{": (1, 0, 0),
    "}": (-1, 0, 0),
    "(": (0, 1, 0),
    ")": (0, -1, 0),
    "[": (0, 0, 1),
    "]": (0, 0, -1),
}

PROOF_ATTRIBUTES = frozenset({
    "kani::proof",
    "kani::proof_for_contract",
    "::kani::proof",
    "::kani::proof_for_contract",
})
_RAW_STRING = re.compile(r'r(?P<hashes>#*)"(?P<body>.*?)"(?P=hashes)', re.DOTALL)
_CFG_RAW_PREDICATE = re.compile(r"\(r#(?P<identifier>[^\W\d]\w*)\)")
_MIN_CFG_ATTR_PARTS = 2


def normalise(content: str) -> str:
    """Remove whitespace so equivalent attribute spellings compare equal."""
    return re.sub(r"\s+", "", content)


def _attribute_path(content: str) -> str:
    """Return an attribute path without whitespace or raw-identifier prefixes.

    Rust's ``r#`` prefix is a quoting device, not part of an identifier, so
    ``r#kani::proof`` names the same attribute as ``kani::proof``.
    """
    return "::".join(
        segment.removeprefix("r#") for segment in normalise(content).split("::")
    )


def attribute_name(content: str) -> tuple[str, str]:
    """Return an attribute's path and its argument text.

    Rust attributes are token sequences, not fixed spellings: whitespace may
    surround ``::`` and a path may carry arguments. The path is everything
    before the first top-level ``(`` or ``=``, with all whitespace removed and
    any ``r#`` raw-identifier prefix stripped from every segment.
    """
    depth = 0
    for index, char in enumerate(content):
        if char == "(" and depth == 0:
            return _attribute_path(content[:index]), content[index:]
        if char == "=" and depth == 0:
            return _attribute_path(content[:index]), content[index:]
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
    return _attribute_path(content), ""


def attribute_spelling(content: str) -> str:
    """Return one attribute's whole spelling, normalized and raw-insensitive.

    Comparing this against ``cfg(kani)`` recognizes the activation in any
    equivalent spelling, including ``r#cfg(kani)``, ``cfg(r#kani)`` and one
    that carries a masked comment. A raw prefix is stripped only from a simple
    ``cfg`` predicate, so a feature predicate or string value keeps its exact
    spelling.
    """
    name, arguments = attribute_name(content)
    spelling = normalise(arguments)
    if name == "cfg":
        predicate = _CFG_RAW_PREDICATE.fullmatch(spelling)
        if predicate is not None:
            spelling = f"({predicate['identifier']})"
    return name + spelling


def _strip_comments(text: str) -> str:
    """Remove Rust comments while leaving string literals intact."""
    out: list[str] = []
    index = 0
    while index < len(text):
        if text.startswith("//", index):
            index = _line_comment_end(text, index)
            continue
        if text.startswith("/*", index):
            index = _block_comment_end(text, index)
            continue
        copied = _copy_literal(out, text, index)
        if copied != index:
            index = copied
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


def _line_comment_end(text: str, index: int) -> int:
    """Return the position after one line comment."""
    end = text.find("\n", index)
    return len(text) if end < 0 else end


def _block_comment_end(text: str, index: int) -> int:
    """Return the position after one nested block comment."""
    depth = 1
    position = index + 2
    while position < len(text) and depth:
        if text.startswith("/*", position):
            depth += 1
            position += 2
        elif text.startswith("*/", position):
            depth -= 1
            position += 2
        else:
            position += 1
    return position


def _copy_literal(out: list[str], text: str, index: int) -> int:
    """Copy one string literal to `out`, returning its new position."""
    raw = _RAW_STRING.match(text, index)
    if raw is not None:
        boundary = index == 0 or not (
            text[index - 1].isalnum() or text[index - 1] == "_"
        )
        if boundary:
            out.append(raw.group(0))
            return raw.end()
    if text[index] != '"':
        return index
    start = index
    index += 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            index += 1
            break
        index += 1
    out.append(text[start:index])
    return index


def path_value(content: str) -> str | None:
    """Extract a Rust string value from a ``path = ...`` attribute."""
    _, separator, value = _strip_comments(content).partition("=")
    if not separator:
        return None
    return decode_string_literal(value.strip())


def inner_gates(masked: str) -> bool:
    """Whether an inner attribute can gate its enclosing module.

    An inner attribute applies to the module. ``cfg`` gates it directly;
    ``cfg_attr`` gates it only when one of its nested attributes can remove or
    gate the module, so a lint-only wrapper stays harmless.
    """
    name, _ = attribute_name(masked)
    if name == "cfg":
        return attribute_spelling(masked) != "cfg(kani)"
    if name == "cfg_attr":
        nested = cfg_attr_facts(masked, masked)
        return nested is not None and nested[1]
    return False


def cfg_attr_facts(
    masked: str,
    original: str,
    *,
    outer: bool = False,
) -> tuple[list[str], bool, str | None] | None:
    """Return nested proof facts, conditionality, and an active path.

    Parameters
    ----------
    masked : str
        Attribute text with comments and literals blanked.
    original : str
        The same attribute text as written, used for literal values.
    outer : bool
        Whether this attribute applies to a real item. An outer attribute
        refuses a nested ``path`` whose value is not a literal, matching the
        direct ``#[path]`` form; an inner attribute keeps its lenient result.

    Returns
    -------
    tuple[list[str], bool, str | None] | None
        Nested proof attributes, conditionality, and an active path, or `None`
        when the text is not one ``cfg_attr``.

    Raises
    ------
    InventoryDiscoveryError
        Raised for an outer ``cfg_attr`` whose nested ``path`` is not a
        supported literal, or whose conditional ``path`` cannot be resolved.
    """
    parsed = _parse_cfg_attr(masked, original)
    if parsed is None:
        return None
    predicate, pairs = parsed
    return _fold_cfg_facts(predicate, pairs, outer=outer)


def _parse_cfg_attr(
    masked: str,
    original: str,
) -> tuple[str, list[tuple[str, str]]] | None:
    """Split one ``cfg_attr`` into its predicate and attribute parts."""
    name, arguments = attribute_name(masked)
    arguments = arguments.strip()
    if name != "cfg_attr" or not arguments.startswith("("):
        return None
    if not arguments.endswith(")"):
        return None
    start = masked.index("(") + 1
    close = masked.rfind(")")
    if close <= start:
        return None
    spans = _split_spans(masked[start:close])
    if len(spans) < _MIN_CFG_ATTR_PARTS:
        return None
    pairs = [
        (
            masked[start + left : start + right],
            original[start + left : start + right],
        )
        for left, right in spans
    ]
    return _attribute_path(pairs[0][0]), pairs[1:]


def _fold_cfg_facts(
    predicate: str,
    pairs: list[tuple[str, str]],
    *,
    outer: bool = False,
) -> tuple[list[str], bool, str | None] | None:
    """Combine nested attribute facts under one predicate.

    The predicate gates the nested attributes, not the item, unless one of
    those attributes can itself remove or gate the item. A ``cfg_attr`` that
    wraps only a lint attribute such as ``allow(dead_code)`` therefore leaves
    the proof unconditional; one that wraps ``cfg(...)`` or a proof attribute
    makes it conditional.

    ``outer`` is set for an attribute on a real item, whose nested ``path``
    must be a literal like the direct form. Inner attributes stay lenient
    because ``inner_gates`` passes masked text, where a literal is blanked.
    """
    proofs: list[str] = []
    gating = False
    path: str | None = None
    for masked_part, original_part in pairs:
        nested = _nested_cfg_attr_facts(masked_part, original_part, outer=outer)
        if nested is None:
            return None
        if nested[2] is not None:
            if predicate != "kani":
                msg = (
                    "a conditional module #[path] cannot be discovered "
                    "without evaluating its cfg predicate"
                )
                raise InventoryDiscoveryError(msg)
            path = nested[2]
        proofs.extend(nested[0])
        gating = gating or nested[1]
    # A nested cfg gates the item whenever the outer predicate holds, which
    # `kani` does during a verification. A proof attribute is gated by the
    # outer predicate instead, so only a non-kani predicate makes it
    # conditional.
    conditional = gating or (bool(proofs) and predicate != "kani")
    return proofs, conditional, path


def _nested_cfg_attr_facts(
    masked: str,
    original: str,
    *,
    outer: bool = False,
) -> tuple[list[str], bool, str | None] | None:
    """Return the facts one attribute inside a ``cfg_attr`` contributes."""
    nested_name, _ = attribute_name(masked)
    if nested_name == "cfg_attr":
        return cfg_attr_facts(masked, original, outer=outer)
    if nested_name in PROOF_ATTRIBUTES:
        return [nested_name], False, None
    if nested_name == "path":
        value = path_value(original)
        if value is None and outer:
            # The direct `#[path]` form refuses a non-literal here, and an
            # outer `cfg_attr` must not silently fall back to the default
            # module file instead. Inner attributes keep the lenient result:
            # their text arrives masked, so every literal reads as absent.
            msg = (
                "the #[path] attribute "
                f"{original.strip()!r} is not a supported string literal"
            )
            raise InventoryDiscoveryError(msg)
        return [], False, value
    if nested_name == "cfg" and attribute_spelling(masked) != "cfg(kani)":
        return [], True, None
    return [], False, None


def _split_spans(content: str) -> list[tuple[int, int]]:
    """Return top-level comma-separated spans in `content`."""
    spans: list[tuple[int, int]] = []
    start = 0
    depth = [0, 0, 0]
    for index, char in enumerate(content):
        delta = DEPTH_DELTAS.get(char)
        if delta is not None:
            depth = [
                max(0, value + change)
                for value, change in zip(depth, delta, strict=True)
            ]
        if char == "," and depth == [0, 0, 0]:
            spans.append((start, index))
            start = index + 1
    spans.append((start, len(content)))
    return spans
