# Läuft direkt im Host. Ausgabe: eine Zeile "schlüssel=wert" pro Angabe.
set -u
MODE=${1:-collect}
ARG=${2:-}
D=/var/lib/systempflege
UNIT=systempflege-apt
kv() { printf '%s=%s\n' "$1" "$2"; }

basis() {
  . /etc/os-release
  kv os "$PRETTY_NAME"; kv os_id "$ID"; kv os_version "${VERSION_ID:-}"
  kv kernel "$(uname -r)"; kv boot_id "$(cat /proc/sys/kernel/random/boot_id)"
  kv uptime "$(cut -d' ' -f1 /proc/uptime)"
  # Nur beim Aufruf als Datei (SSH-Zugang): Stand des Skripts für den Abgleich mit dem Dienst
  [ -f "$0" ] && kv script_sha "$(sha256sum "$0" | cut -d' ' -f1)"
  return 0
}

metrics() {
  kv cpus "$(nproc)"; kv load "$(cut -d' ' -f1-3 /proc/loadavg)"
  kv mem "$(awk '/^MemTotal/{t=$2}/^MemAvailable/{a=$2}END{print t" "a}' /proc/meminfo)"
  df -P -k -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs -x vfat -x fuse.rclone 2>/dev/null |
    awk 'NR>1 && $2>0 {print "disk="$6" "$2" "$3}'
  for z in /sys/class/thermal/thermal_zone*/temp; do [ -r "$z" ] && kv temp "$(cat "$z")"; done
  command -v vcgencmd >/dev/null 2>&1 && kv throttled "$(vcgencmd get_throttled | cut -d= -f2)"
  [ -r /proc/mdstat ] && awk '/^md/{n=$1} /\[[U_]+\]/{print "raid="n" "$NF}' /proc/mdstat
  return 0
}

pakete() {
  command -v apt-get >/dev/null 2>&1 || { kv pkg none; return 0; }
  kv pkg apt
  [ "$ARG" = refresh ] && apt-get update -qq >/dev/null 2>&1 && kv refreshed 1
  newest=$(ls -t /var/lib/apt/lists/*Release 2>/dev/null | head -1)
  [ -n "$newest" ] && kv lists_time "$(stat -c %Y "$newest")"
  apt-get -s -o Debug::NoLocking=1 dist-upgrade 2>/dev/null |
    awk '/^Inst /{print "upd="$2" "(($0 ~ /[Ss]ecurity/) ? 1 : 0)}'
  kv modules "$(ls /lib/modules 2>/dev/null | tr '\n' ' ')"
  [ -e /var/run/reboot-required ] && kv reboot_flag 1
  laufstatus
}

laufstatus() {
  systemctl is-active --quiet "$UNIT" && kv apt_running 1
  [ -f "$D/apt.rc" ] && kv apt_rc "$(cat "$D/apt.rc")" && kv apt_time "$(stat -c %Y "$D/apt.rc")"
  [ -f "$D/apt.log" ] && tail -n 12 "$D/apt.log" | sed 's/^/log=/'
  return 0
}

apply() {
  command -v apt-get >/dev/null 2>&1 || { kv error "kein apt"; exit 1; }
  systemctl is-active --quiet "$UNIT" && { kv error "Update läuft bereits"; exit 1; }
  if [ "$ARG" = security ]; then
    apt-get update -qq >/dev/null 2>&1
    list=$(apt-get -s -o Debug::NoLocking=1 dist-upgrade 2>/dev/null | awk '/^Inst / && /[Ss]ecurity/ {print $2}' | tr '\n' ' ')
    [ -n "$list" ] || { kv nothing 1; exit 0; }
    cmd="apt-get install -y --only-upgrade $list"
  else
    cmd="apt-get dist-upgrade -y"
  fi
  mkdir -p "$D"
  rm -f "$D/apt.rc"
  cat > "$D/apt.sh" <<EOS
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
{ apt-get update -q && $cmd -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold; } > $D/apt.log 2>&1
rc=\$?
# Neues containerd oder Docker: Dienste neu starten, sonst lassen sich keine Container mehr starten.
# Gilt auch, wenn apt danach abbricht: entpackt ist entpackt.
if grep -q -E '^Unpacking (containerd\.io|containerd|docker-ce|docker\.io|runc) ' $D/apt.log; then
  echo "Systempflege: containerd/Docker erneuert, starte beide neu" >> $D/apt.log
  systemctl restart containerd docker >> $D/apt.log 2>&1 || echo "Systempflege: Neustart von Docker fehlgeschlagen" >> $D/apt.log
fi
echo \$rc > $D/apt.rc
EOS
  # Als eigene systemd-Einheit, damit ein Docker-Update den Lauf nicht abbricht
  systemctl reset-failed "$UNIT" >/dev/null 2>&1
  if systemd-run --unit="$UNIT" --collect --description="Systempflege Paket-Update" sh "$D/apt.sh" >/dev/null 2>&1; then
    kv started 1
  else
    kv error "systemd-run fehlgeschlagen"; exit 1
  fi
}

case "$MODE" in
  collect) basis; metrics; pakete ;;
  metrics) basis; metrics ;;
  status) basis; laufstatus ;;
  apply) apply ;;
  restart)
    basis
    systemd-run --on-active=5 --unit=systempflege-neustart systemctl reboot >/dev/null 2>&1 && kv started 1 || kv error "Neustart nicht ausgelöst" ;;
  *) kv error "unbekannter Modus $MODE"; exit 1 ;;
esac
