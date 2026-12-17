"""Tests for the prebuilt Kani installation route."""

from __future__ import annotations

import io
import logging
import os
import pathlib
import tarfile
import typing as typ

import pytest

from rust_prover_tools import kani_archive, kani_binary, platforms
from rust_prover_tools.binary_assets import (
    HOSTED_FRONTEND_BASE_URL,
    KANI_BUNDLE_ASSET,
    KANI_BUNDLE_MAX_BYTES,
    KANI_FRONTEND_ASSET,
    KANI_FRONTEND_MAX_BYTES,
    KANI_PREBUILT_RELEASES,
    KANI_TARGET,
    PREBUILT_KANI_VERSION,
    PREBUILT_KANI_VERSIONS,
    KaniPrebuiltRelease,
    kani_prebuilt_release,
)
from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani import KaniInstallOptions, KaniPaths, install_kani
from rust_prover_tools.kani_binary import (
    KaniBinaryInstallOptions,
    default_kani_install_dir,
    install_kani_binary,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from cmd_mox import CmdMox, Invocation

    from rust_prover_tools.downloads import PinnedAsset

pytest_plugins = ("cmd_mox.pytest_plugin",)

# The happy-path installer tests must pass on any contributor host; the
# unsupported-host test overrides the fixture's platform attributes itself.
pytestmark = pytest.mark.usefixtures("linux_x86_64_host")

_RELEASES = tuple(KANI_PREBUILT_RELEASES.values())

#: Host spellings that select each qualified target.
_HOSTS: dict[str, tuple[str, str]] = {
    "x86_64-unknown-linux-gnu": ("Linux", "x86_64"),
    "aarch64-unknown-linux-gnu": ("Linux", "aarch64"),
    "x86_64-apple-darwin": ("Darwin", "x86_64"),
    "aarch64-apple-darwin": ("Darwin", "arm64"),
}

#: The pinned digests: publisher digests captured from the GitHub release-asset
#: records, except the 0.67.0 Linux x86_64 frontend, which this repository
#: builds and hosts (docs/kani-frontend-hosting.md).
_PUBLISHED_DIGESTS: dict[tuple[str, str], tuple[str, str]] = {
    ("0.67.0", "x86_64-unknown-linux-gnu"): (
        "b348f060fb266ebaefc43cc7ee8e4764f09f6b340e0ffbc198ad193904f28de9",
        "3b5f7afd3b51603ee720db7bc1bc4fe46b5a4f5d36daad9939c4b4c658b51ac0",
    ),
    ("0.67.0", "aarch64-unknown-linux-gnu"): (
        "bbc9e39f8cbbef694c38a9cfb56f8afad0533e2135236c163f5f11412e65e698",
        "974128f44dd43618a06d21e5fe6d9ff67188de5986fe0bc57b534b0e4639efb9",
    ),
    ("0.67.0", "x86_64-apple-darwin"): (
        "31f8aae6ff3483e02ceba420f6c557b6ca16c5ccd46fd9d0fde16fa08a18b56d",
        "e394c3d940ed9df4f67ef5388c5612f1bf63e671670b193844d6b59c92544bc9",
    ),
    ("0.67.0", "aarch64-apple-darwin"): (
        "316061b92334895190ff5426f5526c866b080cca08b40f641b0b91a17688f352",
        "7fd0b71130aa37bd1e346eba675aad09e9b66e4b383f707fc657330ceb29eeec",
    ),
    ("0.68.0", "x86_64-unknown-linux-gnu"): (
        "26d0c41bc091bfbfe64064659143d97cf14e374e0cc8638dc35f6fb082c5494d",
        "32e2b484d73ede0bbf64a2cf0879c4259422497d8aec4ee67d448de9ae7843d3",
    ),
    ("0.68.0", "aarch64-unknown-linux-gnu"): (
        "ed1c68675529611ffd97c3e7f97dd0817bf691c20d8a6dd6028df2317c1e6024",
        "0042d2688bf1550270def4a79c96aaeea138631818cb4ab5480120f2d51a942c",
    ),
    ("0.68.0", "x86_64-apple-darwin"): (
        "30adf9759cea5ac68e3a183122d3f193d193b4245cf96626ff54f342578f13fa",
        "b1367f694c1350abcae133701f78b3be3fd6e9beb66681a22ea0bcac0cc34808",
    ),
    ("0.68.0", "aarch64-apple-darwin"): (
        "647ab2ca6692adbc450cd9c80ee1001acfbf745411ed7d91b0fff7dd3c38db38",
        "a5d39a5d5e748253a553aa62f295c6c397287927a28e5e32691d7ff2eda0c398",
    ),
}


#: The one frontend this repository builds and hosts so far.
_HOSTED_RELEASE = ("0.67.0", "x86_64-unknown-linux-gnu")


def test_the_hosted_frontend_comes_from_this_repositorys_immutable_release() -> None:
    """The 0.67.0 Linux x86_64 frontend is not fetched from quickinstall."""
    release = KANI_PREBUILT_RELEASES[_HOSTED_RELEASE]

    assert release.frontend.url == (
        "https://github.com/leynos/rust-prover-tools/releases/download/"
        "kani-frontend-0.67.0-r1/"
        "kani-verifier-0.67.0-x86_64-unknown-linux-gnu.tar.gz"
    )
    assert "quickinstall" not in release.frontend.url


def release_id(release: KaniPrebuiltRelease) -> str:
    """Return a stable test identifier for one registry entry."""
    return f"{release.version}-{release.target}"


def select_release_host(
    release: KaniPrebuiltRelease, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make platform detection report the host for a registry entry."""
    system, machine = _HOSTS[release.target]
    monkeypatch.setattr(platforms.platform, "system", lambda: system)
    monkeypatch.setattr(platforms.platform, "machine", lambda: machine)


def verify_output(release: KaniPrebuiltRelease) -> str:
    """Return the measured `cargo kani --version` output for a release."""
    if release.version == "0.68.0":
        return f"Kani Rust Verifier {release.version} (cargo plugin)\nCBMC 6.11.0\n"
    return f"cargo-kani {release.version}\n"


def write_tar(path: Path, members: dict[str, bytes]) -> Path:
    """Write a gzip-compressed tar archive with executable members."""
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(payload))
    return path


def stub_downloads(
    monkeypatch: pytest.MonkeyPatch,
    frontend: Path,
    bundle: Path,
    release: KaniPrebuiltRelease | None = None,
) -> None:
    """Replace verified downloads with pre-built local archives."""
    selected = release or kani_prebuilt_release(PREBUILT_KANI_VERSION, KANI_TARGET)
    assert selected is not None, "the legacy release must stay registered"
    paths = {
        selected.frontend.name: frontend,
        selected.bundle.name: bundle,
    }

    def fake_download(asset: PinnedAsset, destination: Path) -> Path:
        """Return the local archive standing in for the requested asset."""
        del destination
        return paths[asset.name]

    monkeypatch.setattr(kani_binary, "download_pinned", fake_download)


def events_from(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    """Return the structured events captured during a test."""
    return [
        typ.cast("dict[str, object]", record.event_data)
        for record in caplog.records
        if hasattr(record, "event_data")
    ]


def binary_options(
    tmp_path: Path,
    *,
    install_dir: Path,
    cache_dir: Path,
) -> KaniInstallOptions:
    """Return options selecting the prebuilt route with explicit paths."""
    return KaniInstallOptions(
        paths=KaniPaths(repo_root=tmp_path),
        install_dir=install_dir,
        cache_dir=cache_dir,
    )


@pytest.mark.parametrize("release", _RELEASES, ids=release_id)
def test_install_kani_binary_extracts_and_sets_up(
    tmp_path: Path,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
    release: KaniPrebuiltRelease,
) -> None:
    """Every registry entry installs its verified binaries and runs setup."""
    select_release_host(release, monkeypatch)
    version_file = tmp_path / "tools" / "kani" / "VERSION"
    version_file.parent.mkdir(parents=True)
    version_file.write_text(f"{release.version}\n", encoding="utf-8")
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    install_dir = tmp_path / "bin"
    cache_dir = tmp_path / "cache"
    stub_downloads(monkeypatch, frontend, bundle, release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Answer the version probe with the selected release and succeed otherwise."""
        if invocation.args == ["kani", "--version"]:
            return (verify_output(release), "", 0)
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    lines = install_kani(
        binary_options(
            tmp_path,
            install_dir=install_dir,
            cache_dir=cache_dir,
        )
    )

    assert lines == (
        f"Installing Kani {release.version} prebuilt binaries from {version_file}.",
        f"Extracting Kani {release.version} binaries into {install_dir}.",
        f"Running cargo kani setup for Kani {release.version}.",
        "Verifying cargo kani is callable.",
        verify_output(release).strip(),
    ), "the installer should report each completed step"
    assert [call.args for call in cmd_mox.journal] == [
        ["kani", "setup", "--use-local-bundle", str(bundle)],
        ["kani", "--version"],
    ], "setup must use the verified local bundle before verification"
    for name in ("cargo-kani", "kani"):
        extracted = install_dir / name
        assert extracted.is_file(), f"{name} should be extracted"
        assert os.access(extracted, os.X_OK), f"{name} should be executable"
        assert extracted.read_bytes() == name.encode(), (
            f"{name} should contain the archive payload"
        )


def test_install_kani_binary_can_skip_setup_and_verify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Optional binary-install steps can be skipped."""
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle)
    install_dir = tmp_path / "bin"

    lines = install_kani_binary(
        KaniBinaryInstallOptions(
            repo_root=tmp_path,
            version="0.67.0",
            version_file=tmp_path / "VERSION",
            install_dir=install_dir,
            cache_dir=tmp_path / "cache",
            should_setup=False,
            should_verify=False,
        ),
    )

    assert lines == (
        f"Installing Kani 0.67.0 prebuilt binaries from {tmp_path / 'VERSION'}.",
        f"Extracting Kani 0.67.0 binaries into {install_dir}.",
    ), "skipping setup should report only installation and extraction"
    assert (install_dir / "kani").is_file(), (
        "the extracted kani binary should be present"
    )


def test_install_kani_binary_rejects_an_unpinned_version(
    tmp_path: Path,
) -> None:
    """A version without a pinned prebuilt manifest points at --compile."""
    with pytest.raises(ProverToolError, match=r"--compile") as excinfo:
        install_kani(
            KaniInstallOptions(
                paths=KaniPaths(repo_root=tmp_path),
                version="0.61.0",
            ),
        )

    assert "0.67.0, 0.68.0" in str(excinfo.value), (
        "the error should list every qualified prebuilt release"
    )


def test_install_kani_binary_rejects_unsupported_hosts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prebuilt route names the host and the compile fallback."""
    monkeypatch.setattr(platforms.platform, "system", lambda: "Windows")
    monkeypatch.setattr(platforms.platform, "machine", lambda: "x86_64")

    with pytest.raises(ProverToolError, match="Windows x86_64") as excinfo:
        install_kani_binary(
            KaniBinaryInstallOptions(
                repo_root=tmp_path,
                version="0.67.0",
                version_file=tmp_path / "VERSION",
            ),
        )

    assert "--compile" in str(excinfo.value), (
        "the host error should point at the compile fallback"
    )


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", "x86_64-unknown-linux-gnu"),
        ("Linux", "AMD64", "x86_64-unknown-linux-gnu"),
        ("Linux", "aarch64", "aarch64-unknown-linux-gnu"),
        ("Linux", "arm64", "aarch64-unknown-linux-gnu"),
        ("Darwin", "x86_64", "x86_64-apple-darwin"),
        ("Darwin", "arm64", "aarch64-apple-darwin"),
        ("Darwin", "AARCH64", "aarch64-apple-darwin"),
    ],
)
def test_kani_target_maps_qualified_hosts(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    machine: str,
    expected: str,
) -> None:
    """Qualified host spellings select their registered target triple."""
    monkeypatch.setattr(platforms.platform, "system", lambda: system)
    monkeypatch.setattr(platforms.platform, "machine", lambda: machine)

    assert platforms.kani_target() == expected


@pytest.mark.parametrize(
    ("system", "machine"),
    [("Windows", "x86_64"), ("Linux", "riscv64"), ("FreeBSD", "amd64")],
)
def test_kani_target_rejects_unqualified_hosts(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    machine: str,
) -> None:
    """A host without a complete registry entry has no selected target."""
    monkeypatch.setattr(platforms.platform, "system", lambda: system)
    monkeypatch.setattr(platforms.platform, "machine", lambda: machine)

    assert platforms.kani_target() is None


def test_legacy_aliases_select_the_original_release() -> None:
    """The pre-registry exports still name the 0.67.0 Linux x86_64 assets."""
    release = kani_prebuilt_release(PREBUILT_KANI_VERSION, KANI_TARGET)

    assert release is not None, "the legacy release must remain registered"
    assert PREBUILT_KANI_VERSION == "0.67.0"
    assert KANI_TARGET == "x86_64-unknown-linux-gnu"
    assert KANI_FRONTEND_ASSET is release.frontend
    assert KANI_BUNDLE_ASSET is release.bundle
    assert PREBUILT_KANI_VERSIONS == ("0.67.0", "0.68.0")


def test_prebuilt_versions_match_the_registry() -> None:
    """Every advertised version has at least one complete target entry."""
    registered = tuple(dict.fromkeys(release.version for release in _RELEASES))

    assert registered == PREBUILT_KANI_VERSIONS


def test_every_prebuilt_release_is_structurally_complete() -> None:
    """Each registry entry names both assets and stays inside its ceilings."""
    for release in _RELEASES:
        assert release.frontend.name == (
            f"kani-verifier-{release.version}-{release.target}.tar.gz"
        )
        assert release.bundle.name == f"kani-{release.version}-{release.target}.tar.gz"
        if (release.version, release.target) == _HOSTED_RELEASE:
            assert release.frontend.url == (
                f"{HOSTED_FRONTEND_BASE_URL}/{release.frontend.name}"
            )
        else:
            assert release.frontend.url.endswith(
                f"/kani-verifier-{release.version}/{release.frontend.name}"
            )
        assert release.bundle.url.endswith(
            f"/kani-{release.version}/{release.bundle.name}"
        )
        assert release.frontend.sha256 != release.bundle.sha256
        frontend_digest, bundle_digest = _PUBLISHED_DIGESTS[
            release.version, release.target
        ]
        assert release.frontend.sha256 == frontend_digest
        assert release.bundle.sha256 == bundle_digest
        assert release.frontend.max_bytes == KANI_FRONTEND_MAX_BYTES
        assert release.bundle.max_bytes == KANI_BUNDLE_MAX_BYTES


def test_published_digests_match_the_registry() -> None:
    """The registry carries every publisher digest without a target swap."""
    assert set(_PUBLISHED_DIGESTS) == set(KANI_PREBUILT_RELEASES)


def test_lookup_requires_both_version_and_target() -> None:
    """A partial version or target match is not a qualified release."""
    assert kani_prebuilt_release("0.68.0", "mips64-unknown-linux-gnu") is None
    assert kani_prebuilt_release("0.69.0", "x86_64-unknown-linux-gnu") is None


def test_extract_frontend_rejects_a_missing_member(
    tmp_path: Path,
) -> None:
    """An archive missing either executable is rejected."""
    archive = write_tar(tmp_path / "frontend.tar.gz", {"cargo-kani": b"one"})

    with pytest.raises(ProverToolError, match="missing kani"):
        kani_archive.extract_frontend(archive, tmp_path / "bin")


def test_extract_frontend_rejects_an_oversized_member(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An extracted member cannot exceed its configured ceiling."""
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"12345", "kani": b"12345"},
    )
    monkeypatch.setattr(kani_archive, "KANI_FRONTEND_MEMBER_MAX_BYTES", 4)

    with pytest.raises(ProverToolError, match="extraction limit"):
        kani_archive.extract_frontend(archive, tmp_path / "bin")

    assert not (tmp_path / "bin" / "cargo-kani").exists(), (
        "an oversized member must not be extracted"
    )


def test_extract_frontend_removes_a_partial_member(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member that fails mid-copy leaves no pending file behind."""
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"one", "kani": b"two"},
    )
    install_dir = tmp_path / "bin"

    def fail_copy(
        archive_file: tarfile.TarFile,
        member: tarfile.TarInfo,
        target: Path,
    ) -> int:
        """Write a partial member and then fail the copy with a disk error."""
        del archive_file, member
        target.write_bytes(b"partial")
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(kani_archive, "_copy_member", fail_copy)

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert not (install_dir / ".cargo-kani.download").exists(), (
        "a partial pending member must be removed"
    )


def deny_kani_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make publishing the second frontend executable fail."""
    original_replace = pathlib.Path.replace

    def replace(
        self: pathlib.Path,
        target: pathlib.Path,
    ) -> pathlib.Path:
        """Raise a permission error when publishing the `kani` executable."""
        if self.name.endswith(".download") and target.name == "kani":
            raise PermissionError(13, "permission denied", str(self))
        return original_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", replace)


def test_extract_frontend_restores_previous_executables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed second replacement restores the executable published first."""
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"new-cargo-kani", "kani": b"new-kani"},
    )
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    previous = install_dir / "cargo-kani"
    previous.write_bytes(b"old-cargo-kani")
    (install_dir / "kani").write_bytes(b"old-kani")
    deny_kani_replacement(monkeypatch)

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert previous.read_bytes() == b"old-cargo-kani", (
        "the first executable must be restored"
    )
    assert (install_dir / "kani").read_bytes() == b"old-kani", (
        "the second executable must keep its previous content"
    )
    assert not (install_dir / ".cargo-kani.previous").exists(), (
        "the backup must not remain after rollback"
    )
    assert not (install_dir / ".cargo-kani.download").exists(), (
        "the pending member must be removed"
    )


def test_extract_frontend_removes_new_executables_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rollback removes an executable that had no previous installation."""
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"new-cargo-kani", "kani": b"new-kani"},
    )
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    deny_kani_replacement(monkeypatch)

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert not (install_dir / "cargo-kani").exists(), (
        "a newly published executable must be removed on rollback"
    )


def deny_replacements(
    monkeypatch: pytest.MonkeyPatch,
    blocked: set[tuple[str, str]],
) -> None:
    """Make the listed source-to-target path replacements fail."""
    original_replace = pathlib.Path.replace

    def replace(
        self: pathlib.Path,
        target: pathlib.Path,
    ) -> pathlib.Path:
        """Raise a permission error for each blocked source-to-target pair."""
        if (self.name, target.name) in blocked:
            raise PermissionError(13, "permission denied", str(self))
        return original_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", replace)


def deny_unlink(
    monkeypatch: pytest.MonkeyPatch,
    blocked_name: str,
) -> None:
    """Make removing the named path fail."""
    original_unlink = pathlib.Path.unlink

    def unlink(self: pathlib.Path, *, missing_ok: bool = False) -> None:
        """Raise a permission error when the named path is removed."""
        if self.name == blocked_name:
            raise PermissionError(13, "permission denied", str(self))
        original_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)


def fail_second_member_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make copying the `kani` member fail after its pending file registers."""
    original_copy = kani_archive._copy_member

    def copy(
        archive: tarfile.TarFile,
        member: tarfile.TarInfo,
        target: Path,
    ) -> int:
        """Write a partial `kani` member, then fail the copy with a disk error."""
        if member.name == "kani":
            target.write_bytes(b"partial")
            msg = "disk full"
            raise OSError(msg)
        return original_copy(archive, member, target)

    monkeypatch.setattr(kani_archive, "_copy_member", copy)


def test_extract_frontend_preserves_the_primary_failure_when_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed removal is reported without replacing the extraction error."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_archive")
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"one", "kani": b"two"},
    )
    install_dir = tmp_path / "bin"
    fail_second_member_copy(monkeypatch)
    deny_unlink(monkeypatch, ".cargo-kani.download")

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert (install_dir / ".cargo-kani.download").exists(), (
        "a pending file whose removal failed must be retained"
    )
    assert not (install_dir / ".kani.download").exists(), (
        "every registered removal must be attempted after an earlier failure"
    )
    assert events_from(caplog) == [
        {"event": "kani.cleanup_failed", "reason": "cleanup_error"},
    ], "the secondary cleanup failure must be recorded once"


def test_extract_frontend_reports_a_failed_backup_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A restore that fails leaves the new executable and records the rollback."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_archive")
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"new-cargo-kani", "kani": b"new-kani"},
    )
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    (install_dir / "cargo-kani").write_bytes(b"old-cargo-kani")
    (install_dir / "kani").write_bytes(b"old-kani")
    deny_replacements(
        monkeypatch,
        {(".kani.download", "kani"), (".cargo-kani.previous", "cargo-kani")},
    )

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert (install_dir / "cargo-kani").read_bytes() == b"new-cargo-kani", (
        "a failed restore leaves the new executable in place"
    )
    assert (install_dir / ".cargo-kani.previous").read_bytes() == b"old-cargo-kani", (
        "a failed restore retains the backup for recovery"
    )
    assert (install_dir / "kani").read_bytes() == b"old-kani", (
        "the untouched executable keeps its previous content"
    )
    assert events_from(caplog) == [
        {"event": "kani.cleanup_failed", "reason": "rollback_error"},
    ], "the failed restore must be recorded once as a rollback failure"


def test_extract_frontend_reports_a_failed_rollback_removal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A new executable that cannot be removed is recorded and retained."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_archive")
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"new-cargo-kani", "kani": b"new-kani"},
    )
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    deny_kani_replacement(monkeypatch)
    deny_unlink(monkeypatch, "cargo-kani")

    with pytest.raises(ProverToolError, match="failed to extract"):
        kani_archive.extract_frontend(archive, install_dir)

    assert (install_dir / "cargo-kani").read_bytes() == b"new-cargo-kani", (
        "a failed rollback removal leaves the new executable in place"
    )
    assert events_from(caplog) == [
        {"event": "kani.cleanup_failed", "reason": "rollback_error"},
    ], "the failed rollback removal must be recorded once"


def test_extract_frontend_fails_when_a_backup_cannot_be_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A standalone backup removal failure fails the extraction step."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_archive")
    archive = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"new-cargo-kani", "kani": b"new-kani"},
    )
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    (install_dir / "cargo-kani").write_bytes(b"old-cargo-kani")
    (install_dir / "kani").write_bytes(b"old-kani")
    deny_unlink(monkeypatch, ".cargo-kani.previous")

    with pytest.raises(ProverToolError, match="backup"):
        kani_archive.extract_frontend(archive, install_dir)

    assert (install_dir / "cargo-kani").read_bytes() == b"new-cargo-kani", (
        "a publication that succeeded must be kept"
    )
    assert (install_dir / ".cargo-kani.previous").read_bytes() == b"old-cargo-kani", (
        "the backup must remain when its removal failed"
    )
    assert events_from(caplog) == [
        {"event": "kani.cleanup_failed", "reason": "backup_error"},
    ], "a standalone backup failure must be recorded before it is raised"
    assert all(
        event["event"] != "kani.extract.complete" for event in events_from(caplog)
    ), "a failed cleanup must not report a completed extraction"


def test_install_kani_binary_fails_on_a_backup_removal_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A backup removal failure fails the install without reporting completion."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle)
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    (install_dir / "cargo-kani").write_bytes(b"old-cargo-kani")
    (install_dir / "kani").write_bytes(b"old-kani")
    deny_unlink(monkeypatch, ".cargo-kani.previous")

    with pytest.raises(ProverToolError, match="backup"):
        install_kani_binary(kani_options(tmp_path))

    events = events_from(caplog)
    assert [
        event
        for event in events
        if event["event"] in {"kani.install.failed", "kani.install.complete"}
    ] == [{"event": "kani.install.failed", "reason": "extract"}], (
        "the installer must report exactly one phase failure and no completion"
    )


def test_path_env_puts_the_install_directory_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setup child sees the extracted binaries before the parent PATH."""
    monkeypatch.setenv("PATH", "/usr/bin")
    install_dir = tmp_path / "bin"

    env = kani_binary._path_env(install_dir)

    assert env["PATH"].split(os.pathsep)[0] == str(install_dir), (
        "the install directory should come first on PATH"
    )


def test_default_install_dir_honours_cargo_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CARGO_HOME selects the default binary directory."""
    cargo_home = tmp_path / "cargo-home"
    monkeypatch.setenv("CARGO_HOME", str(cargo_home))

    assert default_kani_install_dir() == cargo_home / "bin", (
        "CARGO_HOME must select the default binary directory"
    )


def kani_options(
    tmp_path: Path,
    *,
    version: str = PREBUILT_KANI_VERSION,
) -> KaniBinaryInstallOptions:
    """Return options selecting the prebuilt route with explicit paths."""
    return KaniBinaryInstallOptions(
        repo_root=tmp_path,
        version=version,
        version_file=tmp_path / "VERSION",
        install_dir=tmp_path / "bin",
        cache_dir=tmp_path / "cache",
    )


@pytest.fixture
def stub_selected_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> cabc.Callable[[KaniPrebuiltRelease], Path]:
    """Create a version pin and stub both archives for a selected release."""

    def install(release: KaniPrebuiltRelease) -> Path:
        """Write the pin and stub the release's frontend and bundle downloads."""
        version_file = tmp_path / "tools" / "kani" / "VERSION"
        version_file.parent.mkdir(parents=True, exist_ok=True)
        version_file.write_text(f"{release.version}\n", encoding="utf-8")
        frontend = write_tar(
            tmp_path / "frontend.tar.gz",
            {"cargo-kani": b"cargo-kani", "kani": b"kani"},
        )
        bundle = tmp_path / "bundle.tar.gz"
        bundle.write_bytes(b"bundle")
        stub_downloads(monkeypatch, frontend, bundle, release)
        return version_file

    return install


def test_install_kani_binary_reports_each_boundary_event(
    tmp_path: Path,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A successful install records extraction, setup, verification, and totals."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_archive")
    release = kani_prebuilt_release("0.68.0", KANI_TARGET)
    assert release is not None, "the measured release must stay registered"
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle, release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Answer the version probe with the selected release and succeed otherwise."""
        if invocation.args == ["kani", "--version"]:
            return (verify_output(release), "", 0)
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    install_kani_binary(kani_options(tmp_path, version=release.version))

    events = events_from(caplog)
    assert [event["event"] for event in events] == [
        "kani.install.start",
        "kani.extract.complete",
        "kani.setup.complete",
        "kani.verify.complete",
        "kani.install.complete",
    ], "each install boundary should record one event in order"
    extract = events[1]
    assert extract["asset"] == release.frontend.name, "extraction names the frontend"
    assert extract["members"] == 2, "extraction reports both members"
    assert extract["bytes"] == len(b"cargo-kani") + len(b"kani"), (
        "extraction reports the bytes written"
    )
    assert events[2]["asset"] == release.bundle.name, "setup names the bundle"
    complete = events[4]
    assert complete["version"] == release.version, "completion reports the version"
    assert complete["bytes"] == len(b"cargo-kani") + len(b"kani"), (
        "completion reports the bytes written"
    )
    elapsed = complete["elapsed_seconds"]
    assert isinstance(elapsed, float), "completion must carry a float duration"
    assert elapsed >= 0.0, "completion must carry a non-negative duration"


def test_install_kani_binary_reports_a_download_failure_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed download reports one bounded reason."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")

    def fail_download(asset: PinnedAsset, destination: Path) -> Path:
        """Raise a digest mismatch in place of downloading the asset."""
        del asset, destination
        msg = "digest mismatch"
        raise ProverToolError(msg)

    monkeypatch.setattr(kani_binary, "download_pinned", fail_download)

    with pytest.raises(ProverToolError, match="digest mismatch"):
        install_kani_binary(kani_options(tmp_path))

    assert events_from(caplog) == [
        {"event": "kani.install.start", "version": "0.67.0"},
        {"event": "kani.install.failed", "reason": "download"},
    ], "a download failure must report its own reason"


def test_install_kani_binary_reports_an_extract_failure_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed frontend archive reports an extraction reason."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")
    frontend = write_tar(tmp_path / "frontend.tar.gz", {"cargo-kani": b"only"})
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle)

    with pytest.raises(ProverToolError, match="missing kani"):
        install_kani_binary(kani_options(tmp_path))

    assert events_from(caplog)[-1] == {
        "event": "kani.install.failed",
        "reason": "extract",
    }, "a malformed archive must report an extraction failure"


def test_install_kani_binary_reports_a_setup_failure_event(
    tmp_path: Path,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing setup command reports its own reason."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle)
    cmd_mox.stub("cargo").returns(stderr="setup failed\n", exit_code=2)

    with pytest.raises(ProverToolError, match="setup failed"):
        install_kani_binary(kani_options(tmp_path))

    assert events_from(caplog)[-1] == {
        "event": "kani.install.failed",
        "reason": "setup",
    }, "a setup failure must not be reported as a download failure"


def test_install_kani_binary_reports_a_verify_failure_event(
    tmp_path: Path,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing verification command reports its own reason."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools.kani_binary")
    frontend = write_tar(
        tmp_path / "frontend.tar.gz",
        {"cargo-kani": b"cargo-kani", "kani": b"kani"},
    )
    bundle = tmp_path / "bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    stub_downloads(monkeypatch, frontend, bundle)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Fail the version probe as an uncallable binary and succeed otherwise."""
        if invocation.args == ["kani", "--version"]:
            return ("", "not callable\n", 1)
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    with pytest.raises(ProverToolError, match="not callable"):
        install_kani_binary(kani_options(tmp_path))

    assert events_from(caplog)[-1] == {
        "event": "kani.install.failed",
        "reason": "verify",
    }, "a verification failure must not be reported as a setup failure"


@pytest.mark.parametrize(
    ("selected", "reported", "output"),
    [
        (
            "0.68.0",
            "0.67.0",
            "cargo-kani 0.67.0\n",
        ),
        (
            "0.67.0",
            "0.68.0",
            "Kani Rust Verifier 0.68.0 (cargo plugin)\nCBMC 6.11.0\n",
        ),
    ],
)
def test_install_kani_binary_rejects_a_verifier_version_mismatch(
    tmp_path: Path,
    cmd_mox: CmdMox,
    stub_selected_install: cabc.Callable[[KaniPrebuiltRelease], Path],
    selected: str,
    reported: str,
    output: str,
) -> None:
    """A post-install probe must report the selected release, not another one."""
    release = kani_prebuilt_release(selected, KANI_TARGET)
    assert release is not None, "the selected release must stay registered"
    stub_selected_install(release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Report a different release from the version probe."""
        if invocation.args == ["kani", "--version"]:
            return (output, "", 0)
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    with pytest.raises(
        ProverToolError,
        match=rf"expected {selected}, found {reported}",
    ):
        install_kani(
            binary_options(
                tmp_path,
                install_dir=tmp_path / "bin",
                cache_dir=tmp_path / "cache",
            )
        )


def test_install_kani_binary_rejects_an_unparseable_verifier_output(
    tmp_path: Path,
    cmd_mox: CmdMox,
    stub_selected_install: cabc.Callable[[KaniPrebuiltRelease], Path],
) -> None:
    """A callable verifier that prints no semantic version cannot be qualified."""
    release = kani_prebuilt_release("0.68.0", KANI_TARGET)
    assert release is not None, "the measured release must stay registered"
    stub_selected_install(release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Answer the version probe with output that carries no version."""
        if invocation.args == ["kani", "--version"]:
            return ("kani is available\n", "", 0)
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        install_kani(
            binary_options(
                tmp_path,
                install_dir=tmp_path / "bin",
                cache_dir=tmp_path / "cache",
            )
        )


@pytest.mark.parametrize(
    "reported",
    ["0.68.0-rc1", "0.68.0+meta", "0.68.0suffix"],
)
def test_install_kani_binary_rejects_a_suffixed_verifier_version(
    tmp_path: Path,
    cmd_mox: CmdMox,
    stub_selected_install: cabc.Callable[[KaniPrebuiltRelease], Path],
    reported: str,
) -> None:
    """A prerelease cannot satisfy the selected MAJOR.MINOR.PATCH release."""
    release = kani_prebuilt_release("0.68.0", KANI_TARGET)
    assert release is not None, "the measured release must stay registered"
    stub_selected_install(release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Report a suffixed version from the probe."""
        if invocation.args == ["kani", "--version"]:
            return (
                f"Kani Rust Verifier {reported} (cargo plugin)\nCBMC 6.11.0\n",
                "",
                0,
            )
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        install_kani(
            binary_options(
                tmp_path,
                install_dir=tmp_path / "bin",
                cache_dir=tmp_path / "cache",
            )
        )


def test_install_kani_binary_accepts_unterminated_stdout_with_stderr(
    tmp_path: Path,
    cmd_mox: CmdMox,
    stub_selected_install: cabc.Callable[[KaniPrebuiltRelease], Path],
) -> None:
    """The prebuilt probe separates the version line from stderr diagnostics."""
    release = kani_prebuilt_release("0.68.0", KANI_TARGET)
    assert release is not None, "the measured release must stay registered"
    stub_selected_install(release)

    def cargo_handler(invocation: Invocation) -> tuple[str, str, int]:
        """Return an unterminated version line beside a diagnostic."""
        if invocation.args == ["kani", "--version"]:
            return (
                "Kani Rust Verifier 0.68.0",
                "warning: diagnostic\n",
                0,
            )
        return ("", "", 0)

    cmd_mox.stub("cargo").runs(cargo_handler)

    lines = install_kani(
        binary_options(
            tmp_path,
            install_dir=tmp_path / "bin",
            cache_dir=tmp_path / "cache",
        )
    )

    assert lines[-1] == "Kani Rust Verifier 0.68.0"
