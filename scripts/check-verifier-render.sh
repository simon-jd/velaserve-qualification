#!/usr/bin/env bash
# Use the same renderer for both verified reports. Keep sealed inputs read-only.
set -euo pipefail
cd "$(dirname "$0")/.."
python="$("${PYTHON:-python3}" -c 'import sys; print(sys.executable)')"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
scratch="$(cd "$scratch" && pwd)"
export MPLCONFIGDIR="$scratch/mpl" XDG_CACHE_HOME="$scratch/cache"
export PYTHONHASHSEED=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
# Freeze only SVG metadata so byte comparisons are meaningful.
export SOURCE_DATE_EPOCH=1788751618
mkdir "$MPLCONFIGDIR"
printf 'svg.hashsalt: qualification-comparison\n' >"$MPLCONFIGDIR/matplotlibrc"
archive=qualification/results/qualification-v1
render() {
  local tree="$scratch/$1" revision="$2"
  mkdir "$tree"
  git archive "$revision" -- qualification/scripts/{report,measure}.py \
    "$archive" qualification/workloads/matrix-v1.json | tar -xf - -C "$tree"
  (cd "$tree" && "$python" -B qualification/scripts/report.py --evidence "$archive")
}
render before ddef61c16750326687cdf4c5f8b4f4e0a6ee7bd7
render after "${1:-HEAD}"
for file in REPORT.md slo-goodput.png slo-goodput.svg; do
  cmp "$scratch/before/$archive/$file" "$scratch/after/$archive/$file"
  echo "byte-identical: $file"
done
cmp "$archive/REPORT.md" "$scratch/after/$archive/REPORT.md"
"$python" -B qualification/scripts/capture.py verify --evidence "$archive"
