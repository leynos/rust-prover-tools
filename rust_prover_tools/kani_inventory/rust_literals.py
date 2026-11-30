r"""Decode the Rust string literals an attribute value may carry.

A ``path`` value is a Rust string literal, which may be raw (``r"..."``) or
escaped (``"\\u{70}roofs.rs"``). Keeping the escape grammar here lets the
attribute scanner read a module path without re-implementing Rust's literal
rules, and it confines the places a malformed escape can be rejected.
"""

from __future__ import annotations

import re
import string

__all__ = ("decode_string_literal",)

_RAW_STRING = re.compile(r'r(?P<hashes>#*)"(?P<body>.*?)"(?P=hashes)', re.DOTALL)
_HEX_DIGITS = 2
_QUOTE_PAIR = 2
_MAX_UNICODE_DIGITS = 6
_MAX_CODE_POINT = 0x10FFFF
#: The only whitespace Rust removes after an escaped newline. `str.isspace`
#: also accepts U+00A0 and friends, which are literal content in a path.
_CONTINUATION_WHITESPACE = " \t\n\r"
_ESCAPES = {
    "\\": "\\",
    '"': '"',
    "'": "'",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "0": "\0",
}


def decode_string_literal(literal: str) -> str | None:
    """Decode one Rust string literal, or return `None` when unsupported.

    Parameters
    ----------
    literal : str
        Trimmed text beginning at the literal, such as ``r"x.rs"`` or
        ``"x.rs"``.

    Returns
    -------
    str | None
        The decoded value, or `None` for a byte string, an unterminated
        literal, or an escape Rust does not permit here.
    """
    raw = _RAW_STRING.fullmatch(literal)
    if raw is not None:
        return raw["body"]
    if len(literal) >= _QUOTE_PAIR and literal[0] == literal[-1] == '"':
        return _unescape_rust(literal[1:-1])
    return None


def _unescape_rust(text: str) -> str | None:
    """Decode the escapes a Rust string literal permits, or return `None`."""
    decoded: list[str] = []
    index = 0
    while index < len(text):
        if text[index] != "\\":
            decoded.append(text[index])
            index += 1
            continue
        step = _rust_escape(text, index)
        if step is None:
            return None
        value, index = step
        if value is not None:
            decoded.append(value)
    return "".join(decoded)


def _rust_escape(text: str, index: int) -> tuple[str | None, int] | None:
    """Decode one escape at `index`, or return `None` when unsupported."""
    if index + 1 >= len(text):
        return None
    escape = text[index + 1]
    if escape in _ESCAPES:
        return _ESCAPES[escape], index + 2
    if escape == "x":
        return _hex_escape(text, index + 2)
    if escape == "u":
        return _unicode_escape(text, index + 2)
    if escape == "\n":
        return None, _skip_continuation(text, index + 2)
    return None


def _skip_continuation(text: str, start: int) -> int:
    """Skip the whitespace Rust removes after an escaped newline.

    Rust removes only tab, line feed, carriage return, and space. Any other
    whitespace, such as U+00A0, is content and must survive, or a module path
    that carries one names a different file.
    """
    position = start
    while position < len(text) and text[position] in _CONTINUATION_WHITESPACE:
        position += 1
    return position


def _hex_escape(text: str, start: int) -> tuple[str, int] | None:
    r"""Decode ``\xNN`` beginning at `start`."""
    digits = text[start : start + _HEX_DIGITS]
    if len(digits) != _HEX_DIGITS:
        return None
    if not all(char in string.hexdigits for char in digits):
        return None
    return chr(int(digits, 16)), start + _HEX_DIGITS


def _unicode_escape(text: str, start: int) -> tuple[str, int] | None:
    r"""Decode ``\u{...}`` beginning at `start`."""
    if not text.startswith("{", start):
        return None
    close = text.find("}", start + 1)
    if close < 0:
        return None
    digits = text[start + 1 : close].replace("_", "")
    if not digits or len(digits) > _MAX_UNICODE_DIGITS:
        return None
    if not all(char in string.hexdigits for char in digits):
        return None
    value = int(digits, 16)
    if value > _MAX_CODE_POINT:
        return None
    return chr(value), close + 1
