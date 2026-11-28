"""Platform checks and target detection for prebuilt prover binaries."""

from __future__ import annotations

import platform
import typing as typ
from types import MappingProxyType

from rust_prover_tools.errors import ProverToolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ("kani_target", "require_linux_x86_64")

SUPPORTED_MACHINES: frozenset[str] = frozenset({"x86_64", "amd64"})

#: Hosts whose Kani release assets have complete, authenticated registry
#: entries. Matching is case-insensitive because `platform.machine` spellings
#: differ between distributions and Python builds.
_KANI_TARGETS: typ.Final[cabc.Mapping[tuple[str, str], str]] = MappingProxyType({
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("linux", "amd64"): "x86_64-unknown-linux-gnu",
    ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("linux", "arm64"): "aarch64-unknown-linux-gnu",
    ("darwin", "x86_64"): "x86_64-apple-darwin",
    ("darwin", "aarch64"): "aarch64-apple-darwin",
    ("darwin", "arm64"): "aarch64-apple-darwin",
})


def kani_target() -> str | None:
    """Return the pinned Kani target triple for this host.

    Returns
    -------
    str | None
        The Rust target triple whose Kani assets are registered, or `None` when
        this host has no qualified prebuilt target.
    """
    return _KANI_TARGETS.get((platform.system().lower(), platform.machine().lower()))


def require_linux_x86_64(
    tool_name: str,
    *,
    fallback_hint: str | None = None,
) -> None:
    """Reject hosts that cannot run the pinned Linux x86_64 binaries.

    Parameters
    ----------
    tool_name : str
        Tool name used in the error message.
    fallback_hint : str | None
        Optional sentence appended to the error, such as an instruction to
        compile from source.

    Returns
    -------
    None
        Returns when the host is Linux x86_64.

    Raises
    ------
    ProverToolError
        Raised when the host is not Linux x86_64.
    """
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Linux" and machine in SUPPORTED_MACHINES:
        return
    msg = (
        f"prebuilt {tool_name} binaries are only available for Linux x86_64; "
        f"this host is {system} {machine}."
    )
    if fallback_hint:
        msg = f"{msg} {fallback_hint}"
    raise ProverToolError(msg)
