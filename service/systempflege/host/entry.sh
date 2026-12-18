#!/bin/sh
# Einziger Befehl, den der SSH-Schlüssel der Systempflege ausführen darf (command= in authorized_keys).
# Erlaubt sind die Modi des Host-Skripts mit einem einfachen Argument und "install" für ein neues Skript.
set -u
LIB=${SYSTEMPFLEGE_LIB:-/usr/local/lib/systempflege}
# shellcheck disable=SC2086
set -- ${SSH_ORIGINAL_COMMAND:-}
mode=${1:-}
arg=${2:-}
[ $# -le 2 ] || { echo "error=zu viele Argumente"; exit 1; }
case "$arg" in
  ""|refresh|security|all) ;;
  *) echo "error=Argument nicht erlaubt"; exit 1 ;;
esac
case "$mode" in
  collect|metrics|status|apply|restart)
    exec sudo -n "$LIB/host-inner.sh" "$mode" $arg ;;
  install)
    [ -z "$arg" ] || { echo "error=Argument nicht erlaubt"; exit 1; }
    exec sudo -n "$LIB/update-script.sh" ;;
  *)
    echo "error=Befehl nicht erlaubt"; exit 1 ;;
esac
