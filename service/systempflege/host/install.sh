#!/bin/sh
# Richtet den SSH-Zugang der Systempflege auf einem Host ein (Debian, Ubuntu, Raspberry Pi OS, Proxmox).
#
#   curl -fsSL https://raw.githubusercontent.com/quidong/HA-container-maintenance/main/service/systempflege/host/install.sh \
#     | sudo sh -s -- "<öffentlicher Schlüssel>" [<IP des Dienstes>]
#
# Legt den Benutzer "systempflege" an. Sein Schlüssel darf nur entry.sh ausführen (restrict, command=),
# optional nur von der angegebenen Adresse. Per sudo darf er nur host-inner.sh und update-script.sh starten.
set -eu
KEY=${1:-}
FROM=${2:-}
USER_NAME=systempflege
ROOT=${SYSTEMPFLEGE_ROOT:-}                 # nur für Tests: alles unterhalb dieses Verzeichnisses
LIB=$ROOT/usr/local/lib/systempflege
SUDOERS=$ROOT/etc/sudoers.d/systempflege
SRC=${SYSTEMPFLEGE_SRC:-https://raw.githubusercontent.com/quidong/HA-container-maintenance/main/service/systempflege/host}
HERE=$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo .)

say() { echo "systempflege: $*"; }
fail() { echo "systempflege: FEHLER: $*" >&2; exit 1; }

case "$KEY" in
  ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*) ;;
  *) fail "Aufruf: install.sh \"<öffentlicher Schlüssel>\" [<IP des Dienstes>]" ;;
esac
case "$FROM" in
  ""|*[!0-9a-fA-F.:/,*]*) [ -z "$FROM" ] || fail "ungültige Adresse: $FROM" ;;
esac
[ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || fail "bitte mit sudo bzw. als root ausführen"

holen() {  # holen <datei> <ziel>: lokale Kopie neben install.sh, sonst aus dem Repo
  if [ -f "$HERE/$1" ]; then cp "$HERE/$1" "$2"
  elif command -v curl >/dev/null 2>&1; then curl -fsSL "$SRC/$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then wget -qO "$2" "$SRC/$1"
  else fail "weder curl noch wget vorhanden"; fi
}

if [ -z "$ROOT" ]; then
  command -v sudo >/dev/null 2>&1 || { say "installiere sudo"; apt-get install -y -qq sudo >/dev/null; }
  if ! id "$USER_NAME" >/dev/null 2>&1; then
    say "lege Benutzer $USER_NAME an"
    useradd --system --create-home --home-dir /var/lib/systempflege-ssh --shell /bin/sh "$USER_NAME"
  fi
  passwd -l "$USER_NAME" >/dev/null 2>&1 || true
  HOME_DIR=$(getent passwd "$USER_NAME" | cut -d: -f6)
else
  HOME_DIR=$ROOT/home/$USER_NAME
fi

mkdir -p "$LIB"
for f in entry.sh update-script.sh host-inner.sh; do
  holen "$f" "$LIB/$f.neu"
  sh -n "$LIB/$f.neu" || fail "$f ist fehlerhaft"
  chmod 0755 "$LIB/$f.neu"
  mv -f "$LIB/$f.neu" "$LIB/$f"
done
[ -n "$ROOT" ] || chown -R root:root "$LIB"
chmod 0755 "$LIB"

mkdir -p "$(dirname "$SUDOERS")"
cat > "$SUDOERS.neu" <<EOF
# Systempflege: nur das Host-Skript und dessen Erneuerung, ohne Passwort
$USER_NAME ALL=(root) NOPASSWD: /usr/local/lib/systempflege/host-inner.sh, /usr/local/lib/systempflege/update-script.sh
EOF
chmod 0440 "$SUDOERS.neu"
if [ -z "$ROOT" ]; then
  visudo -cf "$SUDOERS.neu" >/dev/null || { rm -f "$SUDOERS.neu"; fail "sudoers-Eintrag ungültig"; }
fi
mv -f "$SUDOERS.neu" "$SUDOERS"

opts="restrict,command=\"/usr/local/lib/systempflege/entry.sh\""
[ -z "$FROM" ] || opts="$opts,from=\"$FROM\""
mkdir -p "$HOME_DIR/.ssh"
echo "$opts $KEY" > "$HOME_DIR/.ssh/authorized_keys"
chmod 0700 "$HOME_DIR/.ssh"
chmod 0600 "$HOME_DIR/.ssh/authorized_keys"
[ -n "$ROOT" ] || chown -R "$USER_NAME:" "$HOME_DIR/.ssh"

if [ -z "$ROOT" ] && command -v sshd >/dev/null 2>&1; then
  if sshd -T 2>/dev/null | grep -qi '^allowusers' && ! sshd -T 2>/dev/null | grep -i '^allowusers' | grep -qw "$USER_NAME"; then
    say "HINWEIS: sshd erlaubt nur bestimmte Benutzer (AllowUsers). $USER_NAME dort ergänzen."
  fi
fi
say "fertig. Zugang nur für entry.sh${FROM:+, nur von $FROM}."
