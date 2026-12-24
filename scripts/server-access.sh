#!/usr/bin/env bash
# Who may sign in to this server. Everybody has an account and a key of their own, so its log says
# who came and when. There is one kind of access: an order to Docker is as good as root.
#
#   sudo scripts/server-access.sh in artur.zinchenko < key.pub    the public key that they sent
#   sudo scripts/server-access.sh out artur.zinchenko             and what they have open ends
#   scripts/server-access.sh list                                 the user list, for the desk
set -euo pipefail

readonly KEY='^(sk-)?ssh-ed25519(@openssh\.com)? [A-Za-z0-9+/=]+'

die() {
  echo "server-access: $*" >&2
  exit 1
}

named() { # LOGIN
  [[ ${1:-} =~ ^[a-z][a-z0-9.-]*$ ]] || die "say whose access it is, with the login of the register"
  login=$1
  keys=/home/$1/.ssh/authorized_keys
}

known() {
  id "$login" >/dev/null 2>&1
}

let_in() {
  local line print
  read -r line || die "the public key comes on the standard input"
  [[ $line =~ $KEY ]] || die "only the public half of an ed25519 key: ssh-keygen -t ed25519"
  line="${BASH_REMATCH[0]} $login" # without what somebody wrote after it
  print=$(ssh-keygen -l -f /dev/stdin <<<"$line") || die "this key is damaged"
  known || useradd --create-home --shell /bin/bash "$login"
  usermod --append --groups docker --expiredate "" "$login"
  install -d -m 700 -o "$login" -g "$login" "${keys%/*}"
  install -m 600 -o "$login" -g "$login" /dev/stdin "$keys" <<<"$line"
  echo "server-access: $login may come in with $print"
}

show_out() {
  known || die "$login has no account here"
  # An expired account is refused with any key, wherever else one may still lie.
  usermod --expiredate 1 --groups "" "$login"
  rm -f "$keys"
  pkill -KILL -u "$login" || [ $? -eq 1 ] # 1: nothing of theirs was running
  echo "server-access: $login is out, and so is everything they had open"
}

list() { # whoever can become root here, no matter who let them in
  echo "login,email,role,active,last_seen"
  { getent group docker sudo || true; } | cut -d: -f4 | tr , '\n' | sort -u |
    while read -r login; do [ -z "$login" ] || echo "$login,,admin,true,"; done
}

case ${1:-} in
  in)
    named "${2:-}"
    let_in
    ;;
  out)
    named "${2:-}"
    show_out
    ;;
  list) list ;;
  *) die "in, out or list" ;;
esac
