#!/usr/bin/env bash
# Runs ONE pipeline in the worker container: first fetch the tiles
# (python3 -m mapillary_pipeline), then the export for radinfra.de
# (use_cases/radinfra_export.py).
#
#   run_mapillary_notebooks.sh ts   -> Traffic Signs
#   run_mapillary_notebooks.sh mk   -> Map Feature Points (markings)
#
# The name is older than the content: until December 2026 the second step was
# four notebooks under nbconvert (radinfra_1_export, radinfra_2_pmtiles).
set -euo pipefail

PIPELINE="${1:-}"
case "$PIPELINE" in
  ts|mk) ;;
  *)
    echo "❌ Pipeline angeben: ts | mk (bekommen: '$PIPELINE')"
    exit 2
    ;;
esac

# Im Container liegt das Repo unter /app (Bind-Mount); lokal funktioniert das
# Script aus dem Repo-Root heraus genauso.
cd "${APP_DIR:-/app}" 2>/dev/null || cd "$(dirname "$0")/.."
export TQDM_DISABLE=1

# Optional pacing / memory housekeeping.
# - Set SLEEP_BETWEEN_STEPS=10 to sleep 10s between major steps.
# - Set DROP_CACHES=1 to attempt to drop Linux page cache (requires privileges; otherwise no-op).
SLEEP_BETWEEN_STEPS=${SLEEP_BETWEEN_STEPS:-0}
DROP_CACHES=${DROP_CACHES:-0}

maybe_sleep() {
  local seconds="${1:-0}"
  if [[ "$seconds" =~ ^[0-9]+$ ]] && (( seconds > 0 )); then
    echo "⏳ Sleeping ${seconds}s…"
    sleep "$seconds"
  fi
}

maybe_drop_caches() {
  if [[ "$DROP_CACHES" != "1" ]]; then
    return 0
  fi
  # This only drops filesystem page cache (not anonymous RSS) and usually requires root/CAP_SYS_ADMIN.
  if [[ -w /proc/sys/vm/drop_caches ]]; then
    echo "🧹 Dropping Linux page cache…"
    sync || true
    echo 3 > /proc/sys/vm/drop_caches || true
  else
    echo "ℹ️  DROP_CACHES=1 set, but no permission to write /proc/sys/vm/drop_caches (skipping)."
  fi
}

# ---- RAM logger ----
# The total (memory.current) counts the page cache too, which the kernel drops
# once the container reaches its mem_limit - the mk runs sit at the limit week
# after week, so the total says little about how close a run is to failing.
# anon is what the processes hold themselves, swap what of it went to the swap
# file. Both come from cgroup v2 (the server); without it the line has the total only.
memory_detail() {
  local cg=/sys/fs/cgroup swap
  [[ -r $cg/memory.stat ]] || return 0
  swap=$(cat "$cg/memory.swap.current" 2>/dev/null || echo 0)
  awk -v swap="$swap" '
    $1 == "anon" {anon = $2}
    $1 == "file" {file = $2}
    END {printf " (anon %.2f MB, file %.2f MB, swap %.2f MB)", anon / 1048576, file / 1048576, swap / 1048576}
  ' "$cg/memory.stat" 2>/dev/null || true
}

(
  while true; do
    ts=$(date +"%H:%M:%S")
    mem=$(cat /sys/fs/cgroup/memory.current 2>/dev/null || cat /sys/fs/cgroup/memory/memory.usage_in_bytes)
    mem_mb=$(awk "BEGIN {printf \"%.2f\", $mem/1024/1024}")
    echo "[$ts] RAM usage: ${mem_mb} MB$(memory_detail)"
    sleep 5
  done
) &
LOGGER_PID=$!
trap 'kill $LOGGER_PID 2>/dev/null || true' EXIT

echo "🚦 Pipeline $PIPELINE: Tiles holen, dann Export für radinfra.de"
echo

# Schritt 1 ist kein Notebook mehr (bis Oktober 2026: 2_/2b_get_…ipynb, zwei
# Zellen, die nur run_pipeline aufriefen). Als Python-Aufruf steht seine
# Ausgabe live im Cron-Log; nbconvert schriebe sie erst am Ende des Abrufs.
# Scheitert er, bricht set -e hier ab - wie zuvor das Notebook.
echo "▶️  mapillary_pipeline $PIPELINE"
python3 -m mapillary_pipeline "$PIPELINE"
echo "✅ mapillary_pipeline $PIPELINE"
echo
maybe_sleep "$SLEEP_BETWEEN_STEPS"
maybe_drop_caches

# Step 2, the export: GeoJSON, chart, README, history and vector tiles. Its
# output is live in the cron log too; set -e stops here if it fails.
echo "▶️  radinfra_export $PIPELINE"
python3 use_cases/radinfra_export.py "$PIPELINE"
echo "✅ radinfra_export $PIPELINE"
echo

echo "done."
