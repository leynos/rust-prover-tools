"""Bound and render the text that evidence sinks emit.

A proof log can contain a line of arbitrary length, and a JSONL record can
exceed its byte budget through its envelope and escaping alone. These helpers
keep every emitted line within a configured budget, make a JSONL record remain
valid JSON when it must be shortened, and render timestamps and measurements
in forms a human and a machine can both read.

The truncation marker is explicit. A reader must be able to tell a short line
from a cut one, and a cut JSONL record must still parse.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import typing as typ

__all__ = (
    "JSONL_SCHEMA_VERSION",
    "MIN_LINE_BYTES",
    "TRUNCATION_MARKER",
    "bounded_text",
    "fit_record",
    "normalise",
    "utc_text",
)


JSONL_SCHEMA_VERSION: typ.Final[int] = 1

#: Marker appended to a record that exceeded its byte budget.
TRUNCATION_MARKER: typ.Final[str] = "…[truncated]"

#: Smallest accepted record budget. The minimal truncation record must fit.
MIN_LINE_BYTES: typ.Final[int] = 64


def utc_text(moment: dt.datetime) -> str:
    """Render a timestamp in a stable, timezone-explicit form.

    Parameters
    ----------
    moment : datetime.datetime
        Timezone-aware time.

    Returns
    -------
    str
        RFC 3339 text with a ``Z`` suffix and millisecond precision.
    """
    return (
        moment
        .astimezone(tz=dt.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def bounded_text(text: str, limit: int) -> str:
    """Return `text` truncated to at most `limit` bytes with an explicit marker.

    Parameters
    ----------
    text : str
        Text to bound.
    limit : int
        Maximum encoded bytes, including the marker.

    Returns
    -------
    str
        The original text, or a UTF-8-safe prefix followed by the marker.
    """
    marker = TRUNCATION_MARKER.encode("utf-8")
    if limit < len(marker):
        msg = f"a truncation budget must be at least {len(marker)} bytes"
        raise ValueError(msg)
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    room = limit - len(marker)
    return raw[:room].decode("utf-8", errors="ignore") + TRUNCATION_MARKER


#: Record fields that carry arbitrary prover text. Only these are shortened:
#: timestamps, selection identities, and package entries must stay usable.
_FREE_TEXT_FIELDS: typ.Final[frozenset[str]] = frozenset({
    "text",
    "last_output",
    "last_progress",
    "detail",
})


def _shorten_free_text(value: object, budget: int) -> object:
    """Return a copy of `value` with only free-text fields bounded.

    Timestamps, identifiers, measurements, and package names are copied
    unchanged. A record whose typed envelope cannot fit is refused by the
    caller's fallback rather than by degrading those fields.
    """
    if isinstance(value, dict):
        return {
            str(key): (
                bounded_text(item, budget)
                if key in _FREE_TEXT_FIELDS and isinstance(item, str)
                else _shorten_free_text(item, budget)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_shorten_free_text(item, budget) for item in value]
    return value


def fit_record(payload: dict[str, object], limit: int) -> str:
    """Serialize one record as valid JSON within `limit` bytes.

    A serialized record can exceed the budget even when every text field is
    inside it, because the JSON envelope and escaping add bytes. Cutting the
    serialized line would leave invalid JSON, so the free-text values are
    reduced through progressively smaller budgets instead. The final fallback
    is a minimal, valid truncation record carrying the original kind and run
    identifier when they fit.

    Parameters
    ----------
    payload : dict[str, object]
        Record to serialize.
    limit : int
        Maximum encoded bytes of the returned line.

    Returns
    -------
    str
        A JSON line no longer than `limit` bytes.

    Raises
    ------
    ValueError
        Raised when even the minimal truncation record does not fit `limit`.
        No shorter line can remain valid JSON, so the caller's budget is the
        error rather than a silently invalid record.
    """
    line = json.dumps(payload, ensure_ascii=False)
    if len(line.encode("utf-8")) <= limit:
        return line
    for budget in (4096, 2048, 1024, 512, 256, 128, 64, 32, 16):
        candidate = typ.cast(
            "dict[str, object]",
            _shorten_free_text(payload, budget),
        )
        line = json.dumps(candidate, ensure_ascii=False)
        if len(line.encode("utf-8")) <= limit:
            return line
    minimal = {
        "schema": JSONL_SCHEMA_VERSION,
        "record": "truncated",
        "marker": TRUNCATION_MARKER,
    }
    kind = payload.get("record")
    run_id = payload.get("run_id")
    # Only context the input actually supplied is copied. An absent `run_id`
    # must stay absent: the reader refuses an empty optional context string,
    # so writing `""` would make the fallback a record no reader accepts.
    supplied: dict[str, str] = {}
    if isinstance(kind, str) and kind:
        supplied["original_kind"] = kind
    if isinstance(run_id, str) and run_id:
        supplied["run_id"] = run_id
    attempts = (
        dict(supplied),
        {key: value for key, value in supplied.items() if key == "original_kind"},
        {},
    )
    for context in attempts:
        fallback = {
            **minimal,
            **{
                key: bounded_text(value, MIN_LINE_BYTES // 2)
                for key, value in context.items()
            },
        }
        line = json.dumps(fallback, separators=(",", ":"), ensure_ascii=False)
        if len(line.encode("utf-8")) <= limit:
            return line
    msg = f"max_line_bytes={limit} is too small for a valid record"
    raise ValueError(msg)


def normalise(value: object) -> object:
    """Render a record value as JSON-compatible data.

    A non-finite float (``nan``, ``inf``, ``-inf``) has no JSON spelling, so
    it is converted to its string form rather than emitted as invalid JSON.
    A value exposing a string ``value`` attribute, such as an enum member, is
    rendered as that stable name; any other object becomes its string form.

    Parameters
    ----------
    value : object
        Value to render.

    Returns
    -------
    object
        A JSON-compatible scalar, list, dict, or string rendering.
    """
    if isinstance(value, dict):
        return {str(key): normalise(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [normalise(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, bool | int | float | str) or value is None:
        return value
    text = getattr(value, "value", None)
    if isinstance(text, str):
        # An enum member is evidence only through its stable name.
        return text
    return str(value)
