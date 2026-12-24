#!/bin/sh
# Move Gitea's files aside for a restore, and back again. Runs inside Gitea's own image, because
# only its user may touch them: scripts/restore.sh sends it there.
#
#   gitea-files.sh aside|back|forget FOLDER
#
# Three names beside Gitea's own, so that a step that broke off can simply be repeated:
#   before-restore        everything that was there, and complete
#   before-restore.part   the same on its way there or back
#   thrown-away           what a copy had brought, on its way out
set -eu
cd "$2"

move() { # FROM TO
  for one in "$1"/* "$1"/.[!.]*; do
    case ${one##*/} in before-restore | before-restore.part | thrown-away) continue ;; esac
    [ ! -e "$one" ] || mv "$one" "$2"/
  done
}

case $1 in
  aside)
    mkdir before-restore.part
    move . before-restore.part
    mv before-restore.part before-restore
    ;;
  back)
    if [ -d before-restore ]; then
      mkdir -p thrown-away
      move . thrown-away
      mv before-restore before-restore.part
    fi
    if [ -d before-restore.part ]; then
      move before-restore.part .
      rmdir before-restore.part
    fi
    rm -rf thrown-away
    ;;
  forget) rm -rf before-restore ;;
  *) exit 2 ;;
esac
