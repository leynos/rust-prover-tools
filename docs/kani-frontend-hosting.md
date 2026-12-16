# Hosting the Kani frontend archive

## Why this exists

The prebuilt installer downloads the Kani frontend (`cargo-kani` and `kani`)
from cargo-quickinstall and checks it against a pinned SHA-256 digest. On
2026-12-14 cargo-quickinstall replaced the `kani-verifier-0.67.0` asset in
place. The binaries were byte-identical, but the archive wrapper differed, so
every cold-cache install failed its digest check until the pin moved. An asset
that its publisher can change in place cannot carry a durable pin.

This repository now builds the frontend from the crates.io source of
`kani-verifier` and hosts the archive on a release that only this repository
writes. The installer will read that release and nothing else.

## What is pinned already

The Kani native bundle is a separate upstream download from
`model-checking/kani`. The installer already checks it against a pinned SHA-256
digest and a size ceiling (`rust_prover_tools.binary_assets`), exactly like the
frontend. This work does not change it.

## The build workflow

`.github/workflows/build-kani-frontend.yml` is manual (`workflow_dispatch`) and
runs only from `main` in `leynos/rust-prover-tools`.

- The toolchain is the exact release named in
  `tools/kani-frontend/rust-toolchain.toml`; a floating channel fails the run.
- `cargo install --locked kani-verifier --version <version>` runs twice, from
  separate target directories, with path remapping and stripped symbols.
- `python -m rust_prover_tools.kani_frontend_pack` packs each result into a
  deterministic archive: sorted members, uid and gid 0, a fixed modification
  time, mode `0755`, no PAX headers, and a gzip header with no timestamp or
  name. The run fails if the two digests differ.
- The checks live in `tools/kani-frontend/verify.sh`, which the tests run
  against stub inputs. They compare the two digests, require cargo's install
  record to name exactly the requested `kani-verifier` version, and require the
  archive members to equal the built executables byte for byte. The script does
  not run the executables: `cargo-kani --version` starts first-time setup,
  which downloads the Kani bundle on a clean runner.
- A separate job holding the only write token creates a GitHub artefact
  attestation (build provenance) for the archive. No key is managed.
- The archive and its `.sha256` file are uploaded as a run artefact. The
  workflow creates no tag and no release.

The archive keeps its name and its two-member layout, so the existing extractor
reads it unchanged. The name has this form:

```plaintext
kani-verifier-<version>-x86_64-unknown-linux-gnu.tar.gz
```

## Publishing a release (by hand)

1. Dispatch the workflow on `main` with the Kani version, and wait for it.
2. Download the run artefact and verify it:
   `gh attestation verify <archive> --repo leynos/rust-prover-tools`.
3. Check `sha256sum -c <archive>.sha256`.
4. Before the first release, turn on immutable releases in the repository
   settings (a repository owner's setting), so a published asset can never be
   replaced in place, which is the fault this work removes.
5. Create the release and upload the archive:
   `gh release create kani-frontend-<version>-r1 <archive> <archive>.sha256`
   with a title naming the Kani version. Never edit an asset after upload.
6. Give the digest to the follow-up change that pins it.

## Follow-up

A second change pins the published digest, points the frontend URL at the
release, and removes the cargo-quickinstall URL. There is no fallback: if the
hosted asset is missing or its digest differs, the install fails with a message
naming the asset and the expected digest. Consumers then repin to the new
rust-prover-tools revision once. Until that change lands, the current pin stays.
