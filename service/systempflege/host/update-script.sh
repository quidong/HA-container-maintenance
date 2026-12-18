#!/bin/sh
# Liest ein neues host-inner.sh von stdin und installiert es, wenn es plausibel ist.
set -eu
LIB=${SYSTEMPFLEGE_LIB:-/usr/local/lib/systempflege}
tmp=$(mktemp "$LIB/.neu.XXXXXX")
trap 'rm -f "$tmp"' EXIT
head -c 262144 > "$tmp"
grep -q '^# Läuft direkt im Host' "$tmp" || { echo "error=kein Systempflege-Skript"; exit 1; }
sh -n "$tmp" || { echo "error=Syntaxfehler"; exit 1; }
chmod 0755 "$tmp"
mv -f "$tmp" "$LIB/host-inner.sh"
trap - EXIT
echo "installed=$(sha256sum "$LIB/host-inner.sh" | cut -d' ' -f1)"
