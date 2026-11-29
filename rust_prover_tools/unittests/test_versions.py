"""Tests for version and checksum parsing helpers."""

from __future__ import annotations

import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.versions import (
    expected_sha256,
    parse_tool_version,
    parse_verus_toolchain,
    read_required_file,
    read_version_pin,
    validate_semver,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_read_version_pin_trims_and_validates(tmp_path: Path) -> None:
    """Version pins are read as trimmed semantic versions."""
    version_file = tmp_path / "VERSION"
    version_file.write_text(" 1.2.3\n", encoding="utf-8")

    assert read_version_pin(version_file) == "1.2.3", (
        "Version pin should be trimmed of whitespace"
    )


def test_read_version_pin_rejects_missing_file(tmp_path: Path) -> None:
    """Missing version files produce user-facing errors."""
    with pytest.raises(ProverToolError, match="does not exist"):
        read_version_pin(tmp_path / "VERSION")


def test_read_required_file_rejects_invalid_utf8(tmp_path: Path) -> None:
    """Invalid UTF-8 input is reported as a user-facing error."""
    version_file = tmp_path / "VERSION"
    version_file.write_bytes(b"\xff")

    with pytest.raises(ProverToolError, match="is not valid UTF-8"):
        read_required_file(version_file, description="version file")


def test_read_required_file_wraps_os_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filesystem read failures are reported as user-facing errors."""
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.2.3\n", encoding="utf-8")

    def fail_read_text(*_args: object, **_kwargs: object) -> str:
        """Raise a permission error in place of reading the version file."""
        raise PermissionError

    monkeypatch.setattr(type(version_file), "read_text", fail_read_text)

    with pytest.raises(ProverToolError, match="failed to read version file"):
        read_required_file(version_file, description="version file")


def test_parse_tool_version_finds_first_semver() -> None:
    """Tool version parsing accepts surrounding text."""
    assert parse_tool_version("Kani verifier 0.61.0\n", tool_name="Kani") == "0.61.0", (
        "Should extract first semver from tool output"
    )


def test_parse_tool_version_accepts_the_measured_kani_output() -> None:
    """The measured two-line Kani 0.68.0 response yields its release version."""
    output = "Kani Rust Verifier 0.68.0 (cargo plugin)\nCBMC 6.11.0\n"

    assert parse_tool_version(output, tool_name="Kani") == "0.68.0"


@pytest.mark.parametrize(
    "reported",
    ["0.61.0-rc1", "0.61.0+meta", "0.61.0suffix", "0.61.0.1", "0.61.0_rc1"],
)
def test_parse_tool_version_rejects_a_suffixed_version(reported: str) -> None:
    """A prerelease or other suffix cannot masquerade as its base version."""
    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        parse_tool_version(
            f"Kani Rust Verifier {reported} (cargo plugin)\n",
            tool_name="Kani",
        )


@pytest.mark.parametrize(
    "output",
    [
        "Kani verifier [0.68.0]\n",
        "Kani verifier (0.68.0),\n",
        "Kani verifier {0.68.0}\n",
        "Kani verifier 0.68.0; CBMC 6.11.0\n",
    ],
)
def test_parse_tool_version_accepts_punctuation_delimited_versions(
    output: str,
) -> None:
    """Punctuation around a version is not mistaken for a version suffix."""
    assert parse_tool_version(output, tool_name="Kani") == "0.68.0"


def test_parse_tool_version_rejects_a_suffixed_first_token() -> None:
    """A later standalone version cannot repair an earlier suffixed token."""
    output = "Kani Rust Verifier 0.61.0-rc1\nCBMC 0.61.0\n"

    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        parse_tool_version(output, tool_name="Kani")


def test_expected_sha256_uses_archive_column(tmp_path: Path) -> None:
    """Checksum lookup matches the archive column exactly."""
    checksum_file = tmp_path / "SHA256SUMS"
    checksum_file.write_text(
        "abc123 verus-1.0.0-x86-linux.zip\ndef456 verus-1.0.0-aarch64-linux.zip\n",
        encoding="utf-8",
    )

    assert expected_sha256(checksum_file, "verus-1.0.0-x86-linux.zip") == "abc123", (
        "Should match checksum by archive name"
    )


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "Verus\nToolchain: nightly-2025-01-01-x86_64-unknown-linux-gnu\n",
            "nightly-2025-01-01-x86_64-unknown-linux-gnu",
        ),
        (
            (
                "Verus\n  Toolchain: 1.82.0-x86_64-unknown-linux-gnu "
                "(overridden by environment variable RUSTUP_TOOLCHAIN)\n"
            ),
            "1.82.0-x86_64-unknown-linux-gnu",
        ),
        (
            "error: required rust toolchain 1.88.0-x86_64-unknown-linux-gnu is missing",
            "1.88.0-x86_64-unknown-linux-gnu",
        ),
    ],
)
def test_parse_verus_toolchain_supported_formats(
    output: str,
    expected: str,
) -> None:
    """Verus toolchain parsing supports both script-recognized formats."""
    assert parse_verus_toolchain(output) == expected, (
        "Should parse toolchain from both recognised formats"
    )


@given(
    major=st.integers(min_value=0, max_value=9999),
    minor=st.integers(min_value=0, max_value=9999),
    patch=st.integers(min_value=0, max_value=9999),
)
def test_validate_semver_accepts_numeric_triples(
    major: int,
    minor: int,
    patch: int,
) -> None:
    """Numeric major/minor/patch triples are accepted."""
    version = f"{major}.{minor}.{patch}"

    assert validate_semver(version) == version, (
        "Numeric major.minor.patch triples should be accepted"
    )


@given(st.text().filter(lambda value: value.count(".") != 2))
def test_validate_semver_rejects_values_without_three_segments(value: str) -> None:
    """Values without three dot-separated segments are rejected."""
    with pytest.raises(ProverToolError):
        validate_semver(value)


_VERSION_SUFFIX_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+_-"
_VERSION_DELIMITERS = " \t\n,;:()[]{}!?/"
_VERSION_PARTS = st.integers(min_value=0, max_value=999)


def _rendered_version(major: int, minor: int, patch: int) -> str:
    """Render one semantic version from generated components."""
    return f"{major}.{minor}.{patch}"


@given(
    _VERSION_PARTS,
    _VERSION_PARTS,
    _VERSION_PARTS,
    st.sampled_from(_VERSION_SUFFIX_CHARS),
)
def test_parse_tool_version_rejects_any_non_digit_suffix_character(
    major: int,
    minor: int,
    patch: int,
    suffix: str,
) -> None:
    """A token continued by a non-digit suffix is not the release version."""
    version = _rendered_version(major, minor, patch)

    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        parse_tool_version(f"Kani verifier {version}{suffix}\n", tool_name="Kani")


@given(_VERSION_PARTS, _VERSION_PARTS, _VERSION_PARTS, st.integers(0, 9))
def test_parse_tool_version_never_returns_the_token_before_a_digit_suffix(
    major: int,
    minor: int,
    patch: int,
    suffix: int,
) -> None:
    """A digit suffix joins the patch, so it cannot echo the original version."""
    version = _rendered_version(major, minor, patch)

    parsed = parse_tool_version(f"Kani verifier {version}{suffix}\n", tool_name="Kani")

    assert parsed == f"{version}{suffix}"
    assert parsed != version


@given(
    _VERSION_PARTS, _VERSION_PARTS, _VERSION_PARTS, st.sampled_from(_VERSION_DELIMITERS)
)
def test_parse_tool_version_accepts_any_delimiter_character(
    major: int,
    minor: int,
    patch: int,
    delimiter: str,
) -> None:
    """Punctuation outside the suffix set delimits a valid version token."""
    version = _rendered_version(major, minor, patch)

    assert (
        parse_tool_version(f"Kani verifier {version}{delimiter}\n", tool_name="Kani")
        == version
    )


@given(_VERSION_PARTS, _VERSION_PARTS, _VERSION_PARTS, st.integers(0, 9))
def test_parse_tool_version_rejects_an_extra_numeric_component(
    major: int,
    minor: int,
    patch: int,
    extra: int,
) -> None:
    """A period followed by a digit is an extra component, not punctuation."""
    version = _rendered_version(major, minor, patch)

    with pytest.raises(ProverToolError, match="could not parse Kani version"):
        parse_tool_version(
            f"Kani verifier {version}.{extra}\n",
            tool_name="Kani",
        )


def test_parse_tool_version_accepts_a_sentence_ending_period() -> None:
    """A trailing period with no following digit closes the sentence."""
    assert parse_tool_version("Kani verifier 0.68.0.\n", tool_name="Kani") == "0.68.0"
