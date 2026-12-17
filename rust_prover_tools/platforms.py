"""Platform checks, target detection and C library detection for prebuilt binaries.

This module answers three questions about the machine that runs the installer:
whether it is a Linux x86_64 host (`require_linux_x86_64`), which Rust target
triple selects the Kani release assets for it (`kani_target`), and which C
library it runs on (`detect_host_libc`).

`detect_host_libc` returns a `HostLibc` and never runs a subprocess. It checks
`os.confstr("CS_GNU_LIBC_VERSION")` first and reports `glibc` with its
`(major, minor)` version when that parses. Otherwise it reports `musl` when the
interpreter's `HOST_GNU_TYPE` build triple names musl, and `unknown` when
neither applies. Its two optional parameters replace those two sources so tests
do not depend on the machine they run on.

`rust_prover_tools.kani_binary` calls `detect_host_libc` to enforce a release's
`min_glibc` floor before it downloads anything.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import os
import platform
import re
import sysconfig
import typing as typ
from types import MappingProxyType

from rust_prover_tools.errors import ProverToolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ("HostLibc", "detect_host_libc", "kani_target", "require_linux_x86_64")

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


_GLIBC_VERSION = re.compile(r"^glibc (?P<major>\d+)\.(?P<minor>\d+)")


@dc.dataclass(frozen=True, slots=True)
class HostLibc:
    """The C library of the running host.

    Attributes
    ----------
    family : str
        `"glibc"`, `"musl"`, or `"unknown"` when neither could be established.
    version : tuple[int, int] | None
        The glibc `(major, minor)` version, or `None` for any other family.
    """

    family: str
    version: tuple[int, int] | None = None


def detect_host_libc(
    confstr: cabc.Callable[[str], str | None] | None = None,
    host_gnu_type: str | None = None,
) -> HostLibc:
    """Report the C library of this host without running a subprocess.

    Parameters
    ----------
    confstr : Callable[[str], str | None] | None
        Replacement for `os.confstr`, for tests.
    host_gnu_type : str | None
        Replacement for the interpreter's `HOST_GNU_TYPE` build variable, for
        tests.

    Returns
    -------
    HostLibc
        `glibc` with its version when `confstr("CS_GNU_LIBC_VERSION")` reports
        one, `musl` when the interpreter was built for a musl target, and
        `unknown` otherwise.
    """
    query = confstr if confstr is not None else getattr(os, "confstr", None)
    raw: str | None = None
    if query is not None:
        with contextlib.suppress(ValueError, OSError):
            raw = query("CS_GNU_LIBC_VERSION")
    match = _GLIBC_VERSION.match(raw or "")
    if match is not None:
        return HostLibc("glibc", (int(match["major"]), int(match["minor"])))
    build = (
        host_gnu_type
        if host_gnu_type is not None
        else sysconfig.get_config_var("HOST_GNU_TYPE")
    )
    if "musl" in str(build or ""):
        return HostLibc("musl")
    return HostLibc("unknown")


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
