#!/usr/bin/env bash
# Delete old copies. Over the network nobody can do that, not even the desk, so this works on the
# disk of the backup server itself. Whoever holds the desk's key can still add copies, with any
# date they like; that is why every copy of the last 60 days stays, however many there are.
#
#   scripts/old-copies.sh             which ones would go
#   scripts/old-copies.sh --delete    let them go, and free the space
set -euo pipefail
cd "$(dirname "$0")/.."

on_the_disk() {
  # Tonight's copy may be on its way just now.
  docker compose run --rm --no-deps -T backup-disk --retry-lock 10m "$@"
}

# Grouped by service: the folder that a copy was made from has another name every night.
readonly RULES=(--group-by "host,tags" --compact
  --keep-within 60d --keep-within-weekly 180d --keep-within-monthly 2y)

case ${1:-} in
  "") on_the_disk forget "${RULES[@]}" --dry-run ;;
  --delete)
    on_the_disk forget "${RULES[@]}"
    # Always, and not only after something was forgotten: the last cleanup may have broken off.
    on_the_disk prune
    ;;
  *)
    echo "old-copies: only --delete" >&2
    exit 1
    ;;
esac
