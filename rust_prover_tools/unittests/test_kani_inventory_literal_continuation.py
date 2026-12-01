"""Hold an escaped newline in a Rust string literal to its whitespace rule."""

from __future__ import annotations

from rust_prover_tools.kani_inventory.rust_literals import decode_string_literal

#: A non-breaking space, which Rust keeps as ordinary string content.
NON_BREAKING_SPACE = "\N{NO-BREAK SPACE}"


def test_a_continuation_removes_ordinary_indentation() -> None:
    """Spaces and tabs beginning the next line are the indentation Rust drops."""
    assert decode_string_literal('"sub/\\\n\t  proofs.rs"') == "sub/proofs.rs"


def test_a_continuation_preserves_non_rust_whitespace() -> None:
    """U+00A0 is content, not indentation a continuation may remove.

    Rust removes only tab, line feed, carriage return, and space after an
    escaped newline. Python's ``str.isspace`` also accepts U+00A0, so using it
    here would silently shorten a module path that carries one.
    """
    literal = f'"sub/\\\n{NON_BREAKING_SPACE}proofs.rs"'

    assert decode_string_literal(literal) == f"sub/{NON_BREAKING_SPACE}proofs.rs"
