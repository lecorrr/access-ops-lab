#!/usr/bin/env bash
# Put another version of the desk in the place of the running one.
#
#   scripts/deploy.sh 0.2.0     its images have to be here: make build VERSION=0.2.0
#   scripts/deploy.sh --back    the version that ran before this one
#
# The tables change first, while the old version still works with them, so a migration that fails
# leaves everything running as it was. If the new version does not get well, the old one comes back.
set -euo pipefail
cd "$(dirname "$0")/.."

readonly WAIT_SECONDS=180
readonly PARTS=(web runner)

die() {
  echo "deploy: $*" >&2
  exit 1
}

# A restore or a second deploy would pull the same containers from under this one.
exec 9<stack
flock --nonblock 9 || die "another deploy or a restore is running"

setting() { # NAME, its value in .env or nothing
  sed -n "s/^$1=//p" .env
}

remember() { # NAME=VALUE..., all of them in one step
  local fresh name
  fresh=$(mktemp .env.new.XXXXXX) # only its owner can read a file that mktemp makes
  cp .env "$fresh"
  for pair in "$@"; do
    name=${pair%%=*}
    sed -i "/^$name=/d" "$fresh"
    echo "$pair" >>"$fresh"
  done
  mv "$fresh" .env
}

start() { # VERSION
  DESK_VERSION=$1 docker compose up --detach --no-deps --wait --wait-timeout "$WAIT_SECONDS" \
    "${PARTS[@]}" &&
    # It has no version. A lab older than it has none yet, and one that runs is left as it is.
    docker compose up --detach --no-deps --wait --wait-timeout "$WAIT_SECONDS" front
}

have_images() { # VERSION
  for part in "${PARTS[@]}"; do
    docker image inspect "access-ops-lab/$part:$1" >/dev/null 2>&1 ||
      die "there is no image access-ops-lab/$part:$1: make build VERSION=$1"
  done
}

[ $# -eq 1 ] || die "say which version, or --back"
[ -f .env ] || die "there is no .env, so nothing runs here yet: make up"
uv run stack/networks.py || exit 1 # and it has said what to do
running=$(setting DESK_VERSION)
running=${running:-dev}

if [ "$1" = --back ]; then
  wanted=$(setting DESK_PREVIOUS_VERSION)
  [ -n "$wanted" ] || die "no version ran before $running"
  have_images "$wanted"
else
  wanted=$1
  have_images "$wanted"
  echo "deploy: a copy of the database first"
  docker compose exec -T runner accessops back-up desk ||
    die "without a copy the tables stay as they are; $running keeps running"
  DESK_VERSION=$wanted docker compose run --rm -T migrate ||
    die "the migration failed; $running keeps running"
fi

echo "deploy: $running -> $wanted"
if ! start "$wanted"; then
  docker compose logs --tail 20 "${PARTS[@]}" >&2 || true
  start "$running" || die "$wanted did not get well, and neither did $running"
  die "$wanted did not get well; $running is back"
fi
remember "DESK_VERSION=$wanted" "DESK_PREVIOUS_VERSION=$running"
echo "deploy: $wanted runs; make rollback brings $running back"
