"""Follow Rust module declarations and collect every reachable Kani proof.

The scanner starts at a crate root and follows ``mod`` declarations the way
Rust 2018 resolves them: a module declared in ``lib.rs``, ``main.rs``, or a
``mod.rs`` file looks beside that file; a module declared in ``foo.rs`` looks
under ``foo/``. ``#[path = "..."]`` overrides the location and is the reason
the source-plan use case works when a proof module is registered rather than
placed in the conventional directory.

Discovery refuses a missing module file, an ambiguous pair of candidates
(``foo.rs`` and ``foo/mod.rs``), and a module file that forms a cycle. A file
reached through two sibling declarations is allowed and keeps both module
paths. Those refusals are not partial-discovery conditions: each makes the
resolved inventory describe a tree Rust itself would reject, so continuing
would produce selectors that cannot exist.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.kani_inventory.items import (
    InlineModItem,
    Item,
    ModItem,
    ProofItem,
    Source,
    parse_level,
)
from rust_prover_tools.kani_inventory.masking import mask_source
from rust_prover_tools.kani_inventory.models import InventoryDiscoveryError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ("SourceProof", "collect_proofs")

#: Deepest module nesting one crate walk follows. This is far below the
#: interpreter's recursion limit, so a pathological acyclic chain reports a
#: discovery error instead of leaking `RecursionError` from `collect_proofs`.
_MAX_MODULE_DEPTH = 128


@dc.dataclass(frozen=True, slots=True)
class SourceProof:
    """One proof found in a source tree.

    Attributes
    ----------
    module_path : tuple[str, ...]
        Module segments relative to the crate root.
    function : str
        Rust function name.
    line : int
        One-based line of the function.
    attributes : tuple[str, ...]
        Proof attributes that selected the item.
    conditional : bool
        Whether an enclosing ``cfg`` other than ``cfg(kani)`` gates the proof.
    source : str
        Repository-relative source file declaring the proof.
    """

    module_path: tuple[str, ...]
    function: str
    line: int
    attributes: tuple[str, ...]
    conditional: bool
    source: str

    @property
    def pretty_name(self) -> str:
        """The fully qualified Kani selector for this proof."""
        return "::".join((*self.module_path, self.function))


@dc.dataclass(frozen=True, slots=True)
class _Module:
    """One file or inline module being walked.

    ``directory`` resolves an unannotated child module, while ``path_root``
    resolves an explicit ``#[path]``. They differ for a non-mod-rs file: a
    child of ``foo.rs`` lives under ``foo/``, but ``#[path]`` is relative to
    the directory holding ``foo.rs``.
    """

    path: Path
    module_path: tuple[str, ...]
    conditional: bool
    source_relative: str
    directory: Path
    path_root: Path


@dc.dataclass(slots=True)
class _Walk:
    """The accumulating state of one crate-root walk."""

    repository_root: Path
    active: set[Path] = dc.field(default_factory=set)
    proofs: list[SourceProof] = dc.field(default_factory=list)


def collect_proofs(
    root_file: Path,
    repository_root: Path,
) -> tuple[SourceProof, ...]:
    """Collect every proof reachable from one crate root.

    Parameters
    ----------
    root_file : Path
        Crate root source file, such as ``src/lib.rs``.
    repository_root : Path
        Repository root used to make sources relative in the inventory.

    Returns
    -------
    tuple[SourceProof, ...]
        Proofs in source order, with their module paths.

    Raises
    ------
    InventoryDiscoveryError
        Raised for an unreadable file, a missing or ambiguous module file, or
        a module file that forms a cycle.
    """
    repository_root = repository_root.resolve()
    walk = _Walk(repository_root)
    # Keep the crate root's lexical path for module lookup: resolving a
    # symlinked root would move `mod child;` beside the link target instead of
    # beside the link, as `_walk_file` resolves only for reading and cycles.
    # `absolute()` keeps `..` rather than normalizing it: with a directory
    # symlink, `/repo/alias/../lib.rs` designates `/repo/nested/lib.rs`, and
    # collapsing it to `/repo/lib.rs` would inventory the wrong crate.
    lexical_root = root_file if root_file.is_absolute() else root_file.absolute()
    _walk_file(
        walk,
        _Module(
            path=lexical_root,
            module_path=(),
            conditional=False,
            source_relative=_relative(lexical_root, repository_root),
            directory=lexical_root.parent,
            path_root=lexical_root.parent,
        ),
        depth=0,
    )
    return tuple(walk.proofs)


def _relative(path: Path, repository_root: Path) -> str:
    """Return `path` relative to the repository root, or its absolute text."""
    try:
        return path.relative_to(repository_root).as_posix()
    except ValueError:
        return path.as_posix()


def _walk_file(walk: _Walk, module: _Module, *, depth: int) -> None:
    """Walk one module file, following its declarations.

    `depth` counts the modules already entered, so a pathological acyclic
    chain reports `InventoryDiscoveryError` rather than exhausting the
    interpreter's stack.
    """
    _require_depth(module, depth)
    resolved = module.path.resolve()
    if resolved in walk.active:
        msg = f"module file forms a cycle: {resolved}"
        raise InventoryDiscoveryError(msg)
    walk.active.add(resolved)
    try:
        try:
            original = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            msg = f"module file cannot be read: {resolved}: {error}"
            raise InventoryDiscoveryError(msg) from error
        source = Source(original=original, masked=mask_source(original))
        try:
            items = parse_level(
                source,
                0,
                len(original),
                conditional=module.conditional,
            )
        except RecursionError as error:
            # Inline modules are parsed eagerly, so an inline chain can also
            # exhaust the stack. It is still a discovery refusal, never a
            # leaked interpreter failure.
            msg = f"module nesting is too deep to parse: {resolved}"
            raise InventoryDiscoveryError(msg) from error
        _walk_items(walk, module, items, depth=depth)
    finally:
        walk.active.discard(resolved)


def _require_depth(module: _Module, depth: int) -> None:
    """Refuse a module nested deeper than `_MAX_MODULE_DEPTH`."""
    if depth > _MAX_MODULE_DEPTH:
        location = "::".join(module.module_path) or "<crate root>"
        msg = (
            f"module nesting exceeds {_MAX_MODULE_DEPTH} levels at {location} "
            f"in {module.path}"
        )
        raise InventoryDiscoveryError(msg)


def _walk_items(
    walk: _Walk,
    module: _Module,
    items: cabc.Iterable[Item],
    *,
    depth: int,
) -> None:
    """Record proofs and follow module declarations in one file."""
    for item in items:
        if isinstance(item, ProofItem):
            walk.proofs.append(
                SourceProof(
                    module_path=module.module_path,
                    function=item.function,
                    line=item.line,
                    attributes=item.attributes,
                    conditional=item.conditional,
                    source=module.source_relative,
                )
            )
        elif isinstance(item, InlineModItem):
            # An inline module is a directory for its children. A `#[path]`
            # on that module replaces the directory name, and it is relative
            # to the containing file's parent, even in a non-mod-rs file.
            inline_directory = (
                module.path_root / item.path_attribute
                if item.path_attribute is not None
                else module.directory / item.name
            )
            inline = dc.replace(
                module,
                module_path=(*module.module_path, item.name),
                conditional=item.conditional,
                directory=inline_directory,
                path_root=inline_directory,
            )
            _require_depth(inline, depth + 1)
            _walk_items(walk, inline, item.items, depth=depth + 1)
        else:
            _walk_file(walk, _child_module(walk, module, item), depth=depth + 1)


def _child_module(walk: _Walk, parent: _Module, item: ModItem) -> _Module:
    """Resolve one ``mod`` declaration to the module it introduces."""
    child = _module_file(parent, item)
    # A `#[path]` module is located explicitly, so its children resolve beside
    # the selected file, exactly as they do for mod.rs. A conventionally
    # located non-mod-rs file keeps the directory named after its stem.
    explicitly_located = item.path_attribute is not None
    directory = (
        child.parent
        if child.name == "mod.rs" or explicitly_located
        else child.parent / child.stem
    )
    return _Module(
        path=child,
        module_path=(*parent.module_path, item.name),
        conditional=item.conditional,
        source_relative=_relative(child, walk.repository_root),
        directory=directory,
        path_root=child.parent,
    )


def _module_file(parent: _Module, item: ModItem) -> Path:
    """Resolve one ``mod`` declaration to its file, or refuse an ambiguity."""
    if item.path_attribute is not None:
        candidate = (parent.path_root / item.path_attribute).absolute()
        if not candidate.is_file():
            msg = (
                f"the #[path] module {item.path_attribute!r} declared at "
                f"{parent.path}:{item.line} does not exist"
            )
            raise InventoryDiscoveryError(msg)
        return candidate
    plain = parent.directory / f"{item.name}.rs"
    nested = parent.directory / item.name / "mod.rs"
    plain_exists, nested_exists = plain.is_file(), nested.is_file()
    if plain_exists and nested_exists:
        msg = (
            f"module {item.name!r} declared at {parent.path}:{item.line} is "
            f"ambiguous: both {plain} and {nested} exist"
        )
        raise InventoryDiscoveryError(msg)
    if plain_exists:
        return plain
    if nested_exists:
        return nested
    msg = f"module {item.name!r} declared at {parent.path}:{item.line} has no file"
    raise InventoryDiscoveryError(msg)
