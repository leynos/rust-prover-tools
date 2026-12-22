"""The prebuilt Kani installer refuses hosts that cannot run the frontend.

The hosted 0.67.0 Linux x86_64 frontend references glibc 2.39 symbols, so the
installer must stop before it downloads anything on an older or non-glibc host.
Every test injects the C library lookup rather than reading the real host.
"""

from __future__ import annotations

import logging
import typing as typ

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from rust_prover_tools import kani_binary
from rust_prover_tools.binary_assets import KANI_PREBUILT_RELEASES
from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_binary import KaniBinaryInstallOptions, install_kani_binary
from rust_prover_tools.platforms import HostLibc, detect_host_libc
from rust_prover_tools.unittests.download_support import events_from

if typ.TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("linux_x86_64_host")

_HOSTED = ("0.67.0", "x86_64-unknown-linux-gnu")


class DownloadReached(Exception):  # ruff: ignore[exception-class-without-error-suffix]
    """Raised by the stub download to show the guard let the install proceed."""


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the download with a sentinel and record each attempt."""
    attempts: list[str] = []

    def fake_download(*_args: object, **_kwargs: object) -> None:
        """Record the attempt and stop the install."""
        attempts.append("download")
        raise DownloadReached

    monkeypatch.setattr(kani_binary, "download_pinned", fake_download)
    return attempts


def _options(tmp_path: Path, version: str) -> KaniBinaryInstallOptions:
    """Return install options whose paths all live under `tmp_path`."""
    return KaniBinaryInstallOptions(
        repo_root=tmp_path,
        version=version,
        version_file=tmp_path / "VERSION",
        install_dir=tmp_path / "bin",
        cache_dir=tmp_path / "cache",
    )


@pytest.mark.parametrize(
    ("libc", "host_text"),
    [
        (HostLibc("glibc", (2, 35)), "glibc 2.35"),
        (HostLibc("glibc", (2, 38)), "glibc 2.38"),
        (HostLibc("glibc", (1, 99)), "glibc 1.99"),
        (HostLibc("musl"), "musl libc"),
        (HostLibc("unknown"), "a C library that could not be identified"),
        (HostLibc("glibc"), "a C library that could not be identified"),
    ],
)
def test_the_hosted_frontend_is_refused_before_any_download(
    tmp_path: Path, downloads: list[str], libc: HostLibc, host_text: str
) -> None:
    """A host below the floor gets an error naming both versions and --compile."""
    with pytest.raises(ProverToolError) as excinfo:
        install_kani_binary(_options(tmp_path, "0.67.0"), libc_lookup=lambda: libc)

    message = str(excinfo.value)
    assert "needs glibc 2.39 or newer" in message, "the error should name the floor"
    assert host_text in message, "the error should name what the host has"
    assert "--compile" in message, "the error should name the compile route"
    assert downloads == [], "nothing may be downloaded on a refused host"
    assert not (tmp_path / "bin").exists(), "nothing may be installed"
    assert not (tmp_path / "cache").exists(), "no cache directory may be created"


@pytest.mark.parametrize("version", [(2, 39), (2, 40), (3, 0)])
def test_the_hosted_frontend_is_allowed_at_or_above_the_floor(
    tmp_path: Path, downloads: list[str], version: tuple[int, int]
) -> None:
    """A host at or above glibc 2.39 reaches the download."""
    with pytest.raises(DownloadReached):
        install_kani_binary(
            _options(tmp_path, "0.67.0"),
            libc_lookup=lambda: HostLibc("glibc", version),
        )

    assert downloads == ["download"], "the install should proceed to the download"


def test_releases_without_a_floor_ignore_the_host_libc(
    tmp_path: Path, downloads: list[str]
) -> None:
    """The cargo-quickinstall frontends keep installing on older hosts."""
    with pytest.raises(DownloadReached):
        install_kani_binary(
            _options(tmp_path, "0.68.0"),
            libc_lookup=lambda: HostLibc("glibc", (2, 17)),
        )

    assert downloads == ["download"], "an unfloored release should not be refused"


def test_only_the_hosted_frontend_records_a_floor() -> None:
    """The registry floors exactly the release whose frontend we host."""
    floored = {
        key: release.min_glibc
        for key, release in KANI_PREBUILT_RELEASES.items()
        if release.min_glibc is not None
    }

    assert floored == {_HOSTED: (2, 39)}, "only the hosted frontend has a floor"


def test_the_default_lookup_is_the_detected_host_libc(
    tmp_path: Path,
    downloads: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an injected lookup the installer asks `detect_host_libc`."""
    monkeypatch.setattr(
        kani_binary, "detect_host_libc", lambda: HostLibc("glibc", (2, 31))
    )

    with pytest.raises(ProverToolError, match=r"glibc 2\.31"):
        install_kani_binary(_options(tmp_path, "0.67.0"))

    assert downloads == [], "the detected host should have been refused"


def test_detect_reads_a_glibc_version() -> None:
    """`CS_GNU_LIBC_VERSION` reports the family and version."""
    libc = detect_host_libc(confstr=lambda name: "glibc 2.39")

    assert libc == HostLibc("glibc", (2, 39)), "a glibc version should be parsed"


@pytest.mark.parametrize(
    ("answer", "build", "expected"),
    [
        (None, "x86_64-linux-musl", HostLibc("musl")),
        ("", "x86_64-pc-linux-musl", HostLibc("musl")),
        (None, "x86_64-pc-linux-gnu", HostLibc("unknown")),
        (None, None, HostLibc("unknown")),
        ("garbage", "x86_64-pc-linux-gnu", HostLibc("unknown")),
        ("glibc", "x86_64-pc-linux-gnu", HostLibc("unknown")),
    ],
)
def test_detect_classifies_hosts_without_a_glibc_answer(
    answer: str | None, build: str | None, expected: HostLibc
) -> None:
    """Musl is named when the interpreter says so; anything else is unknown."""
    libc = detect_host_libc(
        confstr=lambda name: answer, host_gnu_type="" if build is None else build
    )

    assert libc == expected, "the family should follow the interpreter build"


@pytest.mark.parametrize("error", [ValueError("unknown"), OSError("no libc")])
def test_detect_survives_a_failing_confstr(error: Exception) -> None:
    """A failing `confstr` is treated as an unidentified library."""

    def failing(name: str) -> str:
        """Fail the way `os.confstr` does on a host without the variable."""
        raise error

    libc = detect_host_libc(confstr=failing, host_gnu_type="x86_64-pc-linux-gnu")

    assert libc == HostLibc("unknown"), "a failing confstr should not raise"


_VERSION_PART = st.integers(min_value=0, max_value=999)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(major=_VERSION_PART, minor=_VERSION_PART)
def test_the_floor_decision_holds_for_every_glibc_version(
    tmp_path: Path, downloads: list[str], major: int, minor: int
) -> None:
    """A glibc below 2.39 is refused and one at or above it is not."""
    del downloads
    libc = HostLibc("glibc", (major, minor))
    if (major, minor) < (2, 39):
        with pytest.raises(ProverToolError, match=r"needs glibc 2\.39 or newer"):
            install_kani_binary(_options(tmp_path, "0.67.0"), libc_lookup=lambda: libc)
    else:
        with pytest.raises(DownloadReached):
            install_kani_binary(_options(tmp_path, "0.67.0"), libc_lookup=lambda: libc)


@given(major=_VERSION_PART, minor=_VERSION_PART)
def test_detect_parses_every_glibc_version(major: int, minor: int) -> None:
    """Any `glibc MAJOR.MINOR` answer round-trips into a `HostLibc`."""
    libc = detect_host_libc(confstr=lambda _name: f"glibc {major}.{minor}")

    assert libc == HostLibc("glibc", (major, minor)), "the version should round-trip"


def test_a_refusal_emits_one_bounded_event(
    tmp_path: Path, downloads: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The refusal logs its reason and closed-set fields, never a path."""
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools")

    with pytest.raises(ProverToolError):
        install_kani_binary(
            _options(tmp_path, "0.67.0"),
            libc_lookup=lambda: HostLibc("glibc", (2, 35)),
        )

    refusals = [e for e in events_from(caplog) if e["event"] == "kani.install.refused"]
    assert refusals == [
        {
            "event": "kani.install.refused",
            "reason": "host_glibc",
            "version": "0.67.0",
            "libc_family": "glibc",
            "host_glibc": "2.35",
            "required_glibc": "2.39",
        }
    ], "one bounded refusal event should be logged"
    assert downloads == [], "nothing may be downloaded"


def test_an_allowed_host_emits_no_refusal_event(
    tmp_path: Path, downloads: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """A host at the floor logs no refusal."""
    del downloads
    caplog.set_level(logging.DEBUG, logger="rust_prover_tools")

    with pytest.raises(DownloadReached):
        install_kani_binary(
            _options(tmp_path, "0.67.0"),
            libc_lookup=lambda: HostLibc("glibc", (2, 39)),
        )

    assert not [
        e for e in events_from(caplog) if e["event"] == "kani.install.refused"
    ], "an allowed host should log no refusal"
