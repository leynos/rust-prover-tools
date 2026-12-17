"""End-to-end tests for installing the hosted Kani frontend.

The 0.67.0 Linux x86_64 frontend comes from this repository's immutable
release, not from cargo-quickinstall. These tests drive the real installer
through a real HTTPS loopback server: nothing between `install_kani_binary` and
the socket is replaced, so the URL, the streamed body, the digest check and
the extraction all run as in production. Only the registry record is
substituted, to point the pinned asset names at the loopback origin and at a
fixture archive's digest; the production record is covered by
`rust_prover_tools/unittests/test_kani_binary.py`.
"""

from __future__ import annotations

import dataclasses as dc
import hashlib
import typing as typ

import pytest

from rust_prover_tools import kani_binary, platforms
from rust_prover_tools.binary_assets import KANI_PREBUILT_RELEASES
from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_binary import KaniBinaryInstallOptions, install_kani_binary
from rust_prover_tools.kani_frontend_pack import pack_frontend
from tests.kani_snapshot_tls_fixtures import (
    PRIVATE_KEY_PEM,
    Reply,
    tls_server,
    trust_loopback_certificate,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from rust_prover_tools.binary_assets import KaniPrebuiltRelease

_HOSTED = KANI_PREBUILT_RELEASES["0.67.0", "x86_64-unknown-linux-gnu"]
_BUNDLE = b"kani bundle stand-in"


class Fixture(typ.NamedTuple):
    """A fixture archive, its digest and the paths the installer will use."""

    frontend: bytes
    repo_root: Path
    install_dir: Path
    cache_dir: Path
    certificate: Path
    private_key: Path


@pytest.fixture
def fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Fixture:
    """Build a fixture frontend archive and trust the loopback certificate."""
    monkeypatch.setattr(platforms.platform, "system", lambda: "Linux")
    monkeypatch.setattr(platforms.platform, "machine", lambda: "x86_64")
    bin_dir = tmp_path / "built" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "cargo-kani").write_bytes(b"cargo-kani build")
    (bin_dir / "kani").write_bytes(b"kani build")
    archive = tmp_path / "frontend.tar.gz"
    pack_frontend(bin_dir, archive)
    trust_loopback_certificate(monkeypatch, tmp_path)
    private_key = tmp_path / "loopback-key.pem"
    private_key.write_text(PRIVATE_KEY_PEM, encoding="utf-8")
    return Fixture(
        archive.read_bytes(),
        tmp_path / "repo",
        tmp_path / "bin",
        tmp_path / "cache",
        tmp_path / "loopback-cert.pem",
        private_key,
    )


def _release(origin: str, frontend: bytes) -> KaniPrebuiltRelease:
    """Return the hosted record re-pointed at `origin` with the fixture digests."""
    return dc.replace(
        _HOSTED,
        frontend=dc.replace(
            _HOSTED.frontend,
            url=f"{origin}/releases/{_HOSTED.frontend.name}",
            sha256=hashlib.sha256(frontend).hexdigest(),
            max_bytes=len(frontend) + 1024,
        ),
        bundle=dc.replace(
            _HOSTED.bundle,
            url=f"{origin}/bundle/{_HOSTED.bundle.name}",
            sha256=hashlib.sha256(_BUNDLE).hexdigest(),
            max_bytes=len(_BUNDLE) + 1024,
        ),
    )


def _install(
    fixture: Fixture, release: KaniPrebuiltRelease, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the real installer against `release` without setup or verification."""
    monkeypatch.setattr(kani_binary, "kani_prebuilt_release", lambda *_: release)
    install_kani_binary(
        KaniBinaryInstallOptions(
            repo_root=fixture.repo_root,
            version="0.67.0",
            version_file=fixture.repo_root / "tools" / "kani" / "VERSION",
            install_dir=fixture.install_dir,
            cache_dir=fixture.cache_dir,
            should_setup=False,
            should_verify=False,
        )
    )


def _routes(frontend: Reply) -> dict[str, typ.Any]:
    """Serve the frontend reply and the bundle."""
    return {
        f"/releases/{_HOSTED.frontend.name}": lambda _hit: frontend,
        f"/bundle/{_HOSTED.bundle.name}": lambda _hit: Reply(body=_BUNDLE),
    }


def test_the_installer_downloads_verifies_and_extracts_the_hosted_frontend(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matching digest installs both executables and asks only the server."""
    routes = _routes(Reply(body=fixture.frontend))
    with tls_server(routes, fixture.certificate, fixture.private_key) as server:
        _install(fixture, _release(server.origin, fixture.frontend), monkeypatch)
    assert (fixture.install_dir / "cargo-kani").read_bytes() == b"cargo-kani build"
    assert (fixture.install_dir / "kani").read_bytes() == b"kani build"
    assert sorted(server.requests) == sorted(routes), "unexpected extra requests"
    assert not any("quickinstall" in request for request in server.requests)


def test_a_digest_mismatch_names_the_asset_and_installs_nothing(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Served bytes that differ from the pin fail naming the asset and digests."""
    routes = _routes(Reply(body=fixture.frontend + b"tampered"))
    with tls_server(routes, fixture.certificate, fixture.private_key) as server:
        release = _release(server.origin, fixture.frontend)
        with pytest.raises(ProverToolError, match="SHA-256 mismatch") as raised:
            _install(fixture, release, monkeypatch)
    message = str(raised.value)
    assert _HOSTED.frontend.name in message
    assert release.frontend.sha256 in message
    assert not (fixture.install_dir / "kani").exists()
    assert all("quickinstall" not in request for request in server.requests)


def test_a_missing_asset_fails_naming_it_without_a_fallback(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 for the hosted asset fails; no other host is tried."""
    routes = _routes(Reply(status=404))
    with tls_server(routes, fixture.certificate, fixture.private_key) as server:
        release = _release(server.origin, fixture.frontend)
        with pytest.raises(ProverToolError, match="HTTP status 404") as raised:
            _install(fixture, release, monkeypatch)
    assert _HOSTED.frontend.name in str(raised.value)
    assert server.requests == [f"/releases/{_HOSTED.frontend.name}"]
