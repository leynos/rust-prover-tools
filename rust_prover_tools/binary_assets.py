"""Pinned prebuilt assets for Kani and Z3.

The Kani frontend comes from cargo-quickinstall, except where a release of this
repository hosts it (see `HOSTED_FRONTEND_BASE_URL`), and the native bundle
comes from the Kani release. Z3 comes from the official Z3 release. Each asset
records its SHA-256 digest and a compressed-size ceiling so
`rust_prover_tools.downloads` can reject an oversized or altered response.

Kani releases are qualified per version and per Rust target triple. The
registry records every digest that was authenticated against the publisher's
GitHub release-asset digest and re-checked against the downloaded bytes. The
0.67.0 and 0.68.0 releases for Linux x86_64 are the legacy aliases exported for
callers that predate the registry.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ
from types import MappingProxyType

from rust_prover_tools.downloads import PinnedAsset

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = (
    "COPY_CHUNK_SIZE",
    "HOSTED_FRONTEND_BASE_URL",
    "KANI_BUNDLE_ASSET",
    "KANI_BUNDLE_MAX_BYTES",
    "KANI_FRONTEND_ASSET",
    "KANI_FRONTEND_MAX_BYTES",
    "KANI_FRONTEND_MEMBERS",
    "KANI_FRONTEND_MEMBER_MAX_BYTES",
    "KANI_PREBUILT_RELEASES",
    "KANI_TARGET",
    "PREBUILT_KANI_VERSION",
    "PREBUILT_KANI_VERSIONS",
    "Z3_ASSET",
    "Z3_EXTRACTED_MAX_BYTES",
    "Z3_MEMBER",
    "Z3_TARGET",
    "Z3_VERSION",
    "KaniPrebuiltRelease",
    "kani_prebuilt_release",
)

COPY_CHUNK_SIZE: typ.Final[int] = 1024 * 1024

KANI_FRONTEND_MEMBERS: typ.Final[tuple[str, ...]] = ("cargo-kani", "kani")
KANI_FRONTEND_MEMBER_MAX_BYTES: typ.Final[int] = 2 * 1024 * 1024
# The published frontend archives are under 512 KiB; the ceiling leaves room
# for a repacked release without allowing an unbounded response.
KANI_FRONTEND_MAX_BYTES: typ.Final[int] = 4 * 1024 * 1024
# The published bundles are under 137 MiB; the ceiling keeps headroom above
# every qualified target while bounding an altered response.
KANI_BUNDLE_MAX_BYTES: typ.Final[int] = 192 * 1024 * 1024

KANI_TARGET: typ.Final[str] = "x86_64-unknown-linux-gnu"
PREBUILT_KANI_VERSION: typ.Final[str] = "0.67.0"
PREBUILT_KANI_VERSIONS: typ.Final[tuple[str, ...]] = ("0.67.0", "0.68.0")


@dc.dataclass(frozen=True, slots=True)
class KaniPrebuiltRelease:
    """One qualified Kani release for one Rust target triple.

    Attributes
    ----------
    version : str
        Kani release version.
    target : str
        Rust target triple of the frontend and native bundle.
    frontend : PinnedAsset
        Frontend archive, hosted by this repository's release where one is
        recorded and by cargo-quickinstall otherwise.
    bundle : PinnedAsset
        Kani native bundle archive consumed by `cargo kani setup`.
    min_glibc : tuple[int, int] | None
        Oldest host glibc `(major, minor)` whose symbols the frontend needs, or
        `None` when no floor is recorded. The installer refuses a host below it
        before it downloads anything.
    """

    version: str
    target: str
    frontend: PinnedAsset
    bundle: PinnedAsset
    min_glibc: tuple[int, int] | None = None


#: Where this repository's release of the 0.67.0 Linux x86_64 frontend lives.
#: The release is immutable, and the archive was built from the crates.io source
#: by `build-kani-frontend.yml` (see docs/kani-frontend-hosting.md). Its binaries
#: need glibc 2.39 or newer, unlike cargo-quickinstall's, which need 2.16.
HOSTED_FRONTEND_BASE_URL: typ.Final[str] = (
    "https://github.com/leynos/rust-prover-tools/releases/download/"
    "kani-frontend-0.67.0-r1"
)


def _kani_release(
    version: str,
    target: str,
    *,
    frontend_sha256: str,
    bundle_sha256: str,
) -> KaniPrebuiltRelease:
    """Build one release record from its pinned digests."""
    frontend_name = f"kani-verifier-{version}-{target}.tar.gz"
    bundle_name = f"kani-{version}-{target}.tar.gz"
    frontend_base_url = (
        "https://github.com/cargo-bins/cargo-quickinstall/releases/"
        f"download/kani-verifier-{version}"
    )
    return KaniPrebuiltRelease(
        version=version,
        target=target,
        frontend=PinnedAsset(
            name=frontend_name,
            url=f"{frontend_base_url}/{frontend_name}",
            sha256=frontend_sha256,
            max_bytes=KANI_FRONTEND_MAX_BYTES,
        ),
        bundle=PinnedAsset(
            name=bundle_name,
            url=(
                "https://github.com/model-checking/kani/releases/download/"
                f"kani-{version}/{bundle_name}"
            ),
            sha256=bundle_sha256,
            max_bytes=KANI_BUNDLE_MAX_BYTES,
        ),
    )


def _hosted_frontend(
    release: KaniPrebuiltRelease,
    *,
    sha256: str,
    min_glibc: tuple[int, int],
) -> KaniPrebuiltRelease:
    """Return `release` with its frontend served by this repository's release.

    The hosted binaries are linked on the builder, so `min_glibc` records the
    builder's glibc as the host floor.
    """
    frontend = dc.replace(
        release.frontend,
        url=f"{HOSTED_FRONTEND_BASE_URL}/{release.frontend.name}",
        sha256=sha256,
    )
    return dc.replace(release, frontend=frontend, min_glibc=min_glibc)


_KANI_067_LINUX_X86_64 = _hosted_frontend(
    _kani_release(
        "0.67.0",
        "x86_64-unknown-linux-gnu",
        # The quickinstall digest is replaced below; the registry never serves it.
        frontend_sha256="0" * 64,
        bundle_sha256=(
            "3b5f7afd3b51603ee720db7bc1bc4fe46b5a4f5d36daad9939c4b4c658b51ac0"
        ),
    ),
    sha256="b348f060fb266ebaefc43cc7ee8e4764f09f6b340e0ffbc198ad193904f28de9",
    min_glibc=(2, 39),
)

# The legacy names remain bound to the original 0.67.0 Linux x86_64 release.
KANI_FRONTEND_ASSET: typ.Final[PinnedAsset] = _KANI_067_LINUX_X86_64.frontend
KANI_BUNDLE_ASSET: typ.Final[PinnedAsset] = _KANI_067_LINUX_X86_64.bundle

_REGISTRY = (
    _KANI_067_LINUX_X86_64,
    _kani_release(
        "0.67.0",
        "aarch64-unknown-linux-gnu",
        frontend_sha256=(
            "bbc9e39f8cbbef694c38a9cfb56f8afad0533e2135236c163f5f11412e65e698"
        ),
        bundle_sha256=(
            "974128f44dd43618a06d21e5fe6d9ff67188de5986fe0bc57b534b0e4639efb9"
        ),
    ),
    _kani_release(
        "0.67.0",
        "x86_64-apple-darwin",
        frontend_sha256=(
            "31f8aae6ff3483e02ceba420f6c557b6ca16c5ccd46fd9d0fde16fa08a18b56d"
        ),
        bundle_sha256=(
            "e394c3d940ed9df4f67ef5388c5612f1bf63e671670b193844d6b59c92544bc9"
        ),
    ),
    _kani_release(
        "0.67.0",
        "aarch64-apple-darwin",
        frontend_sha256=(
            "316061b92334895190ff5426f5526c866b080cca08b40f641b0b91a17688f352"
        ),
        bundle_sha256=(
            "7fd0b71130aa37bd1e346eba675aad09e9b66e4b383f707fc657330ceb29eeec"
        ),
    ),
    _kani_release(
        "0.68.0",
        "x86_64-unknown-linux-gnu",
        frontend_sha256=(
            "26d0c41bc091bfbfe64064659143d97cf14e374e0cc8638dc35f6fb082c5494d"
        ),
        bundle_sha256=(
            "32e2b484d73ede0bbf64a2cf0879c4259422497d8aec4ee67d448de9ae7843d3"
        ),
    ),
    _kani_release(
        "0.68.0",
        "aarch64-unknown-linux-gnu",
        frontend_sha256=(
            "ed1c68675529611ffd97c3e7f97dd0817bf691c20d8a6dd6028df2317c1e6024"
        ),
        bundle_sha256=(
            "0042d2688bf1550270def4a79c96aaeea138631818cb4ab5480120f2d51a942c"
        ),
    ),
    _kani_release(
        "0.68.0",
        "x86_64-apple-darwin",
        frontend_sha256=(
            "30adf9759cea5ac68e3a183122d3f193d193b4245cf96626ff54f342578f13fa"
        ),
        bundle_sha256=(
            "b1367f694c1350abcae133701f78b3be3fd6e9beb66681a22ea0bcac0cc34808"
        ),
    ),
    _kani_release(
        "0.68.0",
        "aarch64-apple-darwin",
        frontend_sha256=(
            "647ab2ca6692adbc450cd9c80ee1001acfbf745411ed7d91b0fff7dd3c38db38"
        ),
        bundle_sha256=(
            "a5d39a5d5e748253a553aa62f295c6c397287927a28e5e32691d7ff2eda0c398"
        ),
    ),
)

KANI_PREBUILT_RELEASES: typ.Final[
    cabc.Mapping[tuple[str, str], KaniPrebuiltRelease]
] = MappingProxyType({
    (release.version, release.target): release for release in _REGISTRY
})


def kani_prebuilt_release(version: str, target: str) -> KaniPrebuiltRelease | None:
    """Return the qualified release for a version and target, if one is pinned.

    Parameters
    ----------
    version : str
        Kani release version.
    target : str
        Rust target triple reported for the host.

    Returns
    -------
    KaniPrebuiltRelease | None
        The complete release record, or `None` when either the version or the
        target has not been qualified.
    """
    return KANI_PREBUILT_RELEASES.get((version, target))


Z3_VERSION: typ.Final[str] = "4.16.0"
Z3_TARGET: typ.Final[str] = "x64-glibc-2.39"
_Z3_ASSET_NAME: typ.Final[str] = f"z3-{Z3_VERSION}-{Z3_TARGET}.zip"

Z3_ASSET: typ.Final[PinnedAsset] = PinnedAsset(
    name=_Z3_ASSET_NAME,
    url=(
        "https://github.com/Z3Prover/z3/releases/download/"
        f"z3-{Z3_VERSION}/{_Z3_ASSET_NAME}"
    ),
    sha256="7288c49a5bd6dbafd7b0b0d1f65956b91672da24b08f09242919af159be3418e",
    # The published zip is about 50 MiB.
    max_bytes=96 * 1024 * 1024,
)

Z3_MEMBER: typ.Final[str] = f"z3-{Z3_VERSION}-{Z3_TARGET}/bin/z3"
Z3_EXTRACTED_MAX_BYTES: typ.Final[int] = 512 * 1024 * 1024
