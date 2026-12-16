#!/usr/bin/env bash
# Checks for the Kani frontend build workflow, kept out of the workflow file so
# the tests can run them against stub inputs.
#
#   verify.sh build VERSION ARCHIVE ROOT_ONE ROOT_TWO OUT_ONE OUT_TWO RELEASE_DIR
#   verify.sh archive ARCHIVE_PATH EXPECTED_SHA256
#
# `build` compares the two builds, then proves what was built is what was
# packed, then stages the archive in RELEASE_DIR and prints `sha256=...` and
# `archive=...` lines for $GITHUB_OUTPUT. It never runs the Kani executables:
# `cargo-kani --version` starts first-time setup, which downloads the Kani
# bundle on a clean runner and says nothing about the executable itself. The
# version is read from cargo's install record instead.
#
# `archive` re-checks a downloaded archive against the digest the build job
# reported, so the attestation job signs only bytes the build produced.
set -euo pipefail

fail() {
  echo "$*" >&2
  exit 1
}

check_installed_version() {
  local root="$1" version="$2" listing
  listing="$(cargo install --list --root "$root")"
  # Compare the whole token, not a substring: `0.67.0` must not match `0.67.01`.
  if ! grep -qxF "kani-verifier v${version}:" <<<"$listing"; then
    fail "cargo recorded a different kani-verifier than $version under $root: $listing"
  fi
}

build() {
  local version="$1" name="$2" root_one="$3" root_two="$4"
  local out_one="$5" out_two="$6" release="$7"
  local one two scratch tool
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
    fail "version must be three numeric components, found '$version'"
  one="$(cat "$out_one/sha256")"
  two="$(cat "$out_two/sha256")"
  if [[ "$one" != "$two" ]]; then
    fail "the two builds disagree: $one and $two"
  fi
  check_installed_version "$root_one" "$version"
  check_installed_version "$root_two" "$version"
  # The archive members must be the built executables, byte for byte.
  scratch="$(mktemp -d)"
  tar -xzf "$out_one/$name" -C "$scratch"
  for tool in cargo-kani kani; do
    cmp "$scratch/$tool" "$root_one/bin/$tool" ||
      fail "$tool in the archive differs from the built executable"
  done
  rm -rf "$scratch"
  mkdir -p "$release"
  cp "$out_one/$name" "$release/$name"
  (cd "$release" && sha256sum "$name" >"$name.sha256")
  echo "sha256=$one"
  echo "archive=$name"
}

archive() {
  local path="$1" expected="$2" actual
  actual="$(sha256sum "$path" | cut -d' ' -f1)"
  if [[ "$actual" != "$expected" ]]; then
    fail "archive digest $actual differs from the built digest $expected"
  fi
}

command="${1:-}"
shift || true
case "$command" in
  build) [[ $# -eq 7 ]] || fail "usage: verify.sh build VERSION ARCHIVE ROOT_ONE ROOT_TWO OUT_ONE OUT_TWO RELEASE_DIR"; build "$@" ;;
  archive) [[ $# -eq 2 ]] || fail "usage: verify.sh archive ARCHIVE_PATH EXPECTED_SHA256"; archive "$@" ;;
  *) fail "usage: verify.sh build|archive ..." ;;
esac
