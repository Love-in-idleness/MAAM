#!/usr/bin/env bash
# Export with a small local progress file and ordinary process logs.
set -euo pipefail
MAAM_EXPORT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$MAAM_EXPORT_ROOT/data"
MAAM_DEFAULT_PROGRESS=0
if [ -z "${MAAM_PROGRESS_FILE:-}" ]; then
  export MAAM_PROGRESS_FILE="$MAAM_EXPORT_ROOT/data/mathlib-progress-$$.txt"
  MAAM_DEFAULT_PROGRESS=1
fi
printf 'starting' > "$MAAM_PROGRESS_FILE"
MAAM_EXPORT_START=$SECONDS
MAAM_EXPORT_PID=""
MAAM_SLEEP_PID=""

cleanup() {
  if [ -n "$MAAM_SLEEP_PID" ] && kill -0 "$MAAM_SLEEP_PID" 2>/dev/null; then
    kill -TERM "$MAAM_SLEEP_PID" 2>/dev/null || true
    wait "$MAAM_SLEEP_PID" 2>/dev/null || true
  fi
  if [ -n "$MAAM_EXPORT_PID" ] && kill -0 "$MAAM_EXPORT_PID" 2>/dev/null; then
    if command -v pkill >/dev/null 2>&1; then
      pkill -TERM -P "$MAAM_EXPORT_PID" 2>/dev/null || true
    fi
    kill -TERM "$MAAM_EXPORT_PID" 2>/dev/null || true
    wait "$MAAM_EXPORT_PID" 2>/dev/null || true
  fi
  if [ "$MAAM_DEFAULT_PROGRESS" -eq 1 ]; then
    rm -f "$MAAM_PROGRESS_FILE"
  fi
}
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
trap 'cleanup' EXIT

/usr/bin/time -v "$MAAM_EXPORT_ROOT/build/maam-paper-export" "$@" &
MAAM_EXPORT_PID=$!

while kill -0 "$MAAM_EXPORT_PID" 2>/dev/null; do
  MAAM_EXPORT_MESSAGE="$(cat "$MAAM_PROGRESS_FILE" 2>/dev/null || printf 'progress unavailable')"
  MAAM_EXPORT_RSS="$( { ps --ppid "$MAAM_EXPORT_PID" -o rss= || true; } | awk '{sum+=$1} END {print int(sum/1024)}')"
  printf '%s\n' "$MAAM_EXPORT_MESSAGE; rss=${MAAM_EXPORT_RSS}MB; elapsed=$((SECONDS-MAAM_EXPORT_START))s"
  sleep "${MAAM_PROGRESS_INTERVAL:-30}" &
  MAAM_SLEEP_PID=$!
  wait "$MAAM_SLEEP_PID" 2>/dev/null || true
  MAAM_SLEEP_PID=""
done
set +e
wait "$MAAM_EXPORT_PID"
MAAM_EXPORT_RESULT=$?
set -e
MAAM_EXPORT_PID=""
MAAM_FINAL_MESSAGE="$(cat "$MAAM_PROGRESS_FILE" 2>/dev/null || printf 'progress unavailable')"
if [ "$MAAM_DEFAULT_PROGRESS" -eq 1 ]; then
  rm -f "$MAAM_PROGRESS_FILE"
fi
if [ "$MAAM_EXPORT_RESULT" -eq 0 ]; then
  printf '%s\n' "$MAAM_FINAL_MESSAGE"
else
  printf '%s\n' "export failed; exit=$MAAM_EXPORT_RESULT; $MAAM_FINAL_MESSAGE"
fi
exit "$MAAM_EXPORT_RESULT"
