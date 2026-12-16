"""Deterministic packing of the Kani frontend executables.

`cargo install kani-verifier` yields two executables, `cargo-kani` and `kani`.
The prebuilt installer in `rust_prover_tools.kani_archive` reads exactly those
two members from a gzip-compressed tar archive. This module writes that
archive so the same two inputs always give the same bytes: members are sorted,
owned by uid and gid 0 with no names, stamped with a fixed modification time
and mode `0755`, and the gzip header carries no timestamp or file name.

Run it as a module::

    python -m rust_prover_tools.kani_frontend_pack BIN_DIR OUTPUT

It prints the SHA-256 digest of the archive, which is the value the installer
pins.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import sys
import tarfile
import typing as typ
from pathlib import Path

from rust_prover_tools.binary_assets import (
    KANI_FRONTEND_MEMBER_MAX_BYTES,
    KANI_FRONTEND_MEMBERS,
)
from rust_prover_tools.errors import ProverToolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ("ARCHIVE_MTIME", "main", "pack_frontend")

# A fixed instant (2026-01-01T00:00:00Z) so the archive never depends on the
# build clock. Any constant works; this one is not the epoch, which some
# tools treat as "unset".
ARCHIVE_MTIME: typ.Final[int] = 1767225600
_EXECUTABLE_MODE: typ.Final[int] = 0o755


def pack_frontend(bin_dir: Path, output: Path) -> str:
    """Write the deterministic frontend archive and return its SHA-256 digest.

    Parameters
    ----------
    bin_dir : Path
        Directory holding `cargo-kani` and `kani`, such as the `bin` directory
        below a `cargo install --root` prefix.
    output : Path
        Archive path to create. An existing file is replaced.

    Returns
    -------
    str
        Lower-case hexadecimal SHA-256 digest of the written archive.

    Raises
    ------
    ProverToolError
        A required executable is missing, is not a regular file, exceeds the
        installer's per-member size limit, or cannot be read, or the archive
        cannot be written.
    """
    contents = {name: _read_member(bin_dir, name) for name in KANI_FRONTEND_MEMBERS}
    payload = _tar_bytes(contents)
    # `filename=""` and `mtime=0` keep the gzip header free of the build's
    # output name and clock. The digest is taken from the bytes written, not
    # from a second read of the file.
    archive = io.BytesIO()
    with gzip.GzipFile(
        filename="", mode="wb", fileobj=archive, mtime=0, compresslevel=9
    ) as compressed:
        compressed.write(payload)
    data = archive.getvalue()
    try:
        output.write_bytes(data)
    except OSError as exc:
        msg = f"cannot write the Kani frontend archive '{output}': {exc}"
        raise ProverToolError(msg) from exc
    return hashlib.sha256(data).hexdigest()


def _read_member(bin_dir: Path, name: str) -> bytes:
    """Return one executable's bytes or raise a user-facing error."""
    path = bin_dir / name
    if not path.is_file():
        msg = f"cannot pack the Kani frontend: {path} is not a regular file"
        raise ProverToolError(msg)
    try:
        size = path.stat().st_size
        if size > KANI_FRONTEND_MEMBER_MAX_BYTES:
            msg = (
                f"cannot pack the Kani frontend: {path} is {size} bytes, above "
                f"the installer's {KANI_FRONTEND_MEMBER_MAX_BYTES}-byte member limit"
            )
            raise ProverToolError(msg)
        return path.read_bytes()
    except OSError as exc:
        msg = f"cannot read {path} for the Kani frontend archive: {exc}"
        raise ProverToolError(msg) from exc


def _tar_bytes(contents: cabc.Mapping[str, bytes]) -> bytes:
    """Return a tar stream of the named members in sorted order."""
    buffer = io.BytesIO()
    # USTAR keeps the stream free of PAX headers, whose timestamps and
    # extended fields would otherwise vary with the tar implementation.
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(contents):
            info = tarfile.TarInfo(name)
            info.size = len(contents[name])
            info.mtime = ARCHIVE_MTIME
            info.mode = _EXECUTABLE_MODE
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(contents[name]))
    return buffer.getvalue()


def main(argv: cabc.Sequence[str] | None = None) -> int:
    """Pack the frontend named on the command line and print its digest.

    Parameters
    ----------
    argv : Sequence[str] | None
        Command-line arguments; defaults to `sys.argv[1:]`.

    Returns
    -------
    int
        Process exit status: 0 on success, 1 when packing fails.
    """
    parser = argparse.ArgumentParser(
        prog="python -m rust_prover_tools.kani_frontend_pack",
        description="Pack cargo-kani and kani into a deterministic archive.",
    )
    parser.add_argument("bin_dir", type=Path, help="directory holding both executables")
    parser.add_argument("output", type=Path, help="archive to write")
    arguments = parser.parse_args(argv)
    try:
        digest = pack_frontend(arguments.bin_dir, arguments.output)
    except ProverToolError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    sys.stdout.write(f"{digest}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through `main`
    raise SystemExit(main())
