#!/usr/bin/env bash
# Exercise a checkout path containing whitespace without altering the checkout.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
ln -s "$root" "$scratch/repo with spaces"
versions="$("$scratch/repo with spaces/hack/bootstrap-tools.sh")"
for name in helm kind terraform; do
  if ! grep -Eq "^${name}=.+" <<<"$versions"; then
    echo "missing $name version" >&2
    exit 1
  fi
done
