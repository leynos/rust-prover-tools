"""Tests for the deterministic Kani frontend archive packer."""

from __future__ import annotations

import gzip
import hashlib
import os
import subprocess
import sys
import tarfile
import typing as typ

import pytest

import rust_prover_tools.kani_frontend_pack as pack_module
from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_archive import extract_frontend
from rust_prover_tools.kani_frontend_pack import ARCHIVE_MTIME, main, pack_frontend

if typ.TYPE_CHECKING:
    from pathlib import Path


def _bin_dir(root: Path, *, kani: bytes = b"kani-bytes") -> Path:
    """Create a bin directory holding both frontend executables."""
    bin_dir = root / "bin"
    bin_dir.mkdir()
    (bin_dir / "cargo-kani").write_bytes(b"cargo-kani-bytes")
    (bin_dir / "kani").write_bytes(kani)
    return bin_dir


def test_pack_is_byte_identical_across_directories_and_times(tmp_path: Path) -> None:
    """Two packs of the same bytes agree even when file mtimes differ."""
    first_root = tmp_path / "a"
    first_root.mkdir()
    first = _bin_dir(first_root)
    second_root = tmp_path / "b"
    second_root.mkdir()
    second = _bin_dir(second_root)
    for path in second.iterdir():
        path.touch()
    one = pack_frontend(first, tmp_path / "one.tar.gz")
    two = pack_frontend(second, tmp_path / "two.tar.gz")
    assert one == two
    assert (tmp_path / "one.tar.gz").read_bytes() == (
        tmp_path / "two.tar.gz"
    ).read_bytes()
    assert one == hashlib.sha256((tmp_path / "one.tar.gz").read_bytes()).hexdigest()


def test_pack_normalises_headers(tmp_path: Path) -> None:
    """Members are sorted, root-owned, executable and carry the fixed time."""
    archive = tmp_path / "frontend.tar.gz"
    pack_frontend(_bin_dir(tmp_path), archive)
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
    assert [member.name for member in members] == ["cargo-kani", "kani"]
    for member in members:
        assert (member.uid, member.gid, member.uname, member.gname) == (0, 0, "", "")
        assert member.mode == 0o755
        assert member.mtime == ARCHIVE_MTIME
        assert member.isfile()
        assert not member.pax_headers


def test_pack_gzip_header_has_no_timestamp_or_name(tmp_path: Path) -> None:
    """Bytes 4 to 8 (MTIME) are zero and the FNAME flag is unset."""
    archive = tmp_path / "frontend.tar.gz"
    pack_frontend(_bin_dir(tmp_path), archive)
    header = archive.read_bytes()[:10]
    assert header[:2] == b"\x1f\x8b"
    assert header[3] == 0, "no FNAME, FEXTRA, FCOMMENT or FHCRC flag"
    assert header[4:8] == b"\x00\x00\x00\x00"
    with gzip.open(archive) as stream:
        assert stream.read(4)


def test_pack_changes_digest_when_an_executable_changes(tmp_path: Path) -> None:
    """The digest follows the content, so a changed binary is never hidden."""
    one_root = tmp_path / "one"
    one_root.mkdir()
    two_root = tmp_path / "two"
    two_root.mkdir()
    one = pack_frontend(_bin_dir(one_root), tmp_path / "one.tar.gz")
    two = pack_frontend(_bin_dir(two_root, kani=b"other"), tmp_path / "two.tar.gz")
    assert one != two


def test_installer_extracts_the_packed_archive(tmp_path: Path) -> None:
    """The archive satisfies the prebuilt installer's extraction contract."""
    archive = tmp_path / "frontend.tar.gz"
    pack_frontend(_bin_dir(tmp_path), archive)
    install_dir = tmp_path / "install"
    written = extract_frontend(archive, install_dir)
    assert written == len(b"cargo-kani-bytes") + len(b"kani-bytes")
    assert (install_dir / "kani").read_bytes() == b"kani-bytes"


@pytest.mark.parametrize("missing", ["cargo-kani", "kani"])
def test_pack_refuses_a_missing_executable(tmp_path: Path, missing: str) -> None:
    """A missing member fails with a message naming it."""
    bin_dir = _bin_dir(tmp_path)
    (bin_dir / missing).unlink()
    with pytest.raises(ProverToolError, match=missing):
        pack_frontend(bin_dir, tmp_path / "frontend.tar.gz")


def test_main_prints_the_digest_and_reports_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command prints the digest on success and exits 1 on failure."""
    bin_dir = _bin_dir(tmp_path)
    archive = tmp_path / "frontend.tar.gz"
    assert main([str(bin_dir), str(archive)]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == hashlib.sha256(archive.read_bytes()).hexdigest()
    (bin_dir / "kani").unlink()
    assert main([str(bin_dir), str(archive)]) == 1
    assert "kani" in capsys.readouterr().err


def test_pack_refuses_a_directory_in_place_of_an_executable(tmp_path: Path) -> None:
    """A directory named like a member is not a regular file."""
    bin_dir = _bin_dir(tmp_path)
    (bin_dir / "kani").unlink()
    (bin_dir / "kani").mkdir()
    with pytest.raises(ProverToolError, match="not a regular file"):
        pack_frontend(bin_dir, tmp_path / "frontend.tar.gz")
    assert main([str(bin_dir), str(tmp_path / "frontend.tar.gz")]) == 1


def test_pack_enforces_the_member_size_limit_at_its_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member at the limit packs, and one byte more is refused by name."""
    monkeypatch.setattr(pack_module, "KANI_FRONTEND_MEMBER_MAX_BYTES", 10)
    bin_dir = _bin_dir(tmp_path, kani=b"x" * 10)
    (bin_dir / "cargo-kani").write_bytes(b"y" * 10)
    pack_frontend(bin_dir, tmp_path / "ok.tar.gz")
    (bin_dir / "kani").write_bytes(b"x" * 11)
    with pytest.raises(ProverToolError, match=r"kani is 11 bytes.*10-byte"):
        pack_frontend(bin_dir, tmp_path / "big.tar.gz")


def test_pack_sorts_members_whatever_the_input_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archive lists members sorted even if the names arrive reversed."""
    monkeypatch.setattr(pack_module, "KANI_FRONTEND_MEMBERS", ("kani", "cargo-kani"))
    archive = tmp_path / "frontend.tar.gz"
    pack_frontend(_bin_dir(tmp_path), archive)
    with tarfile.open(archive, "r:gz") as tar:
        assert tar.getnames() == ["cargo-kani", "kani"]


def test_pack_reports_an_unreadable_executable(tmp_path: Path) -> None:
    """A read failure is a packing error, not a traceback."""
    bin_dir = _bin_dir(tmp_path)
    (bin_dir / "kani").chmod(0)
    if os.access(bin_dir / "kani", os.R_OK):
        pytest.skip("the test user can read a mode 0 file")
    with pytest.raises(ProverToolError, match="cannot read"):
        pack_frontend(bin_dir, tmp_path / "frontend.tar.gz")
    assert main([str(bin_dir), str(tmp_path / "frontend.tar.gz")]) == 1


def test_pack_reports_an_unwritable_output(tmp_path: Path) -> None:
    """A write failure is a packing error and the command exits 1."""
    output = tmp_path / "missing-directory" / "frontend.tar.gz"
    with pytest.raises(ProverToolError, match="cannot write"):
        pack_frontend(_bin_dir(tmp_path), output)
    assert main([str(tmp_path / "bin"), str(output)]) == 1


def test_command_line_end_to_end(tmp_path: Path) -> None:
    """`python -m` prints the digest, writes a usable archive, and fails on error."""
    bin_dir = _bin_dir(tmp_path)
    archive = tmp_path / "frontend.tar.gz"
    command = [sys.executable, "-m", "rust_prover_tools.kani_frontend_pack"]
    done = subprocess.run(
        [*command, str(bin_dir), str(archive)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout.strip() == hashlib.sha256(archive.read_bytes()).hexdigest()
    extract_frontend(archive, tmp_path / "install")
    (bin_dir / "kani").unlink()
    failed = subprocess.run(
        [*command, str(bin_dir), str(archive)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1
    assert "kani" in failed.stderr
    assert not failed.stdout
