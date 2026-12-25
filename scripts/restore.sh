#!/usr/bin/env bash
# Bring a service back from its copy, in place of what is there now.
#
#   scripts/restore.sh mattermost              from the newest copy
#   scripts/restore.sh mattermost 828b53cf     from this one; to see them all:
#                                              docker compose exec runner accessops restic snapshots
#   scripts/restore.sh --back mattermost       what was there before the restore, once more
#   scripts/restore.sh --forget mattermost     delete what was there before
#   scripts/restore.sh --all                   everything, on a new server that has nothing yet
#
# What was there stays beside the restored data under another name, so a restore that was a
# mistake can be taken back. The desk itself cannot do any of this: it only reads live databases.
set -euo pipefail
cd "$(dirname "$0")/.."

readonly WAIT_SECONDS=180
readonly FETCHED=/work/restore # in the volume of the runner
readonly ALL=(gitea grafana keycloak mattermost desk)

die() {
  echo "restore: $*" >&2
  exit 1
}

# A deploy or a second restore would pull the same containers from under this one.
exec 9<stack
flock --nonblock 9 || die "another restore or a deploy is running"
uv run stack/networks.py || exit 1 # and it has said what to do

know() { # SERVICE: which containers use it, and which database it lives in
  service=$1
  case $service in
    desk) parts=(web runner) database=accessops ;;
    gitea | grafana | keycloak | mattermost) parts=("$service") database=$service ;;
    *) die "$service has no copy; the ones that have: desk gitea grafana keycloak mattermost" ;;
  esac
  kept=${database}_before_restore
}

in_runner() { # COMMAND..., in a container of its own, because the runner may be stopped
  docker compose run --rm --no-deps -T runner "$@"
}

gitea_files() { # aside | back | forget
  docker compose run --rm --no-deps -T --entrypoint sh gitea -s "$1" /var/lib/gitea \
    <scripts/gitea-files.sh
}

sql() { # STATEMENT [DATABASE]
  docker compose exec -T -e PGOPTIONS="-c client_min_messages=warning" postgres \
    psql -U postgres -qAt -v ON_ERROR_STOP=1 -d "${2:-postgres}" -c "$1"
}

exists() { # DATABASE; no answer is not a no
  local found
  found=$(sql "SELECT count(*) FROM pg_database WHERE datname = '$1'") ||
    die "PostgreSQL does not answer, and $service may be stopped: docs/uk/runbooks/backups.md"
  [ "$found" = 1 ]
}

rename() { # DATABASE NAME
  sql "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$1'" >/dev/null &&
    sql "ALTER DATABASE \"$1\" RENAME TO \"$2\""
}

start() {
  docker compose up --detach --no-deps --wait --wait-timeout "$WAIT_SECONDS" "${parts[@]}"
}

# Every step says itself whether it worked: inside a condition bash ignores `set -e`.

set_aside() {
  if exists "$database"; then rename "$database" "$kept" || return 1; fi
  [ "$service" != gitea ] || gitea_files aside
}

bring_in() {
  in_runner cat "$FETCHED/$service/databases/$database.dump" |
    docker compose exec -T postgres \
      pg_restore -U postgres --create --exit-on-error --dbname postgres || return 1
  # The copy may come from an older version of the desk.
  [ "$service" != desk ] || docker compose run --rm --no-deps -T migrate || return 1
  [ "$service" != gitea ] || in_runner tar -C "$FETCHED/gitea/files/gitea" -cf - . |
    docker compose run --rm --no-deps -T --entrypoint tar gitea -C /var/lib/gitea -xf -
}

put_back() {
  if exists "$kept"; then
    sql "DROP DATABASE IF EXISTS \"$database\" WITH (FORCE)" || return 1
    rename "$kept" "$database" || return 1
  fi
  [ "$service" != gitea ] || gitea_files back
}

restore() { # SNAPSHOT or nothing
  if exists "$kept"; then
    die "something is still kept from an earlier restore: --back or --forget $service first"
  fi
  in_runner accessops fetch-copy "$service" "$@" || die "$service was not touched"
  SECONDS=0
  docker compose stop "${parts[@]}"
  if ! { set_aside && bring_in; }; then
    put_back || die "neither the copy nor what was there is in place: docs/uk/runbooks/backups.md"
    start || die "what was there is back, but $service does not get well"
    die "the copy could not be brought in; $service runs with what was there"
  fi
  in_runner rm -rf "$FETCHED"
  start || die "$service does not get well with the copy; what was there: --back $service"
  echo "restore: $service is back after $SECONDS s; what was there is kept until --forget $service"
  # The copy may be older than the password that the desk uses there now.
  uv run stack/bootstrap.py
  docker compose up --detach --wait
  # And it knows nothing of the accounts that were opened or closed since.
  docker compose exec -T runner accessops ask access
}

restore_all() {
  local tables name
  docker compose up --detach --wait postgres backup-server
  for name in "${ALL[@]}"; do
    know "$name"
    tables=$(sql "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'" "$database")
    [ "$tables" = 0 ] || die "$name is not empty here ($tables tables), so this is not a new server"
  done
  SECONDS=0
  for name in "${ALL[@]}"; do
    know "$name"
    in_runner accessops fetch-copy "$name" || die "there is no good copy of $name"
    sql "DROP DATABASE \"$database\""
    bring_in || die "$name did not come back; empty the volumes of this server and start again"
  done
  in_runner rm -rf "$FETCHED"
  make --old-file=images up
  docker compose exec -T runner accessops ask access
  echo "restore: everything is back after $SECONDS s"
}

case ${1:-} in
  --all)
    [ $# -eq 1 ] || die "--all goes alone"
    restore_all
    ;;
  --back)
    [ $# -eq 2 ] || die "say which service"
    know "$2"
    exists "$kept" || die "nothing is kept from before a restore of $service"
    docker compose stop "${parts[@]}"
    put_back || die "what was there could not be put back: docs/uk/runbooks/backups.md"
    start || die "what was there is back, but $service does not get well"
    uv run stack/bootstrap.py
    echo "restore: $service has what was there before the restore"
    ;;
  --forget)
    [ $# -eq 2 ] || die "say which service"
    know "$2"
    sql "DROP DATABASE IF EXISTS \"$kept\" WITH (FORCE)"
    [ "$service" != gitea ] || gitea_files forget
    echo "restore: nothing is kept from before the restore of $service"
    ;;
  "" | -*) die "say which service" ;;
  *)
    [ $# -le 2 ] || die "a service and one snapshot"
    know "$1"
    restore "${@:2}"
    ;;
esac
