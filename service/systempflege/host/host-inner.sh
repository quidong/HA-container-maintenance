# Läuft direkt im Host. Ausgabe: eine Zeile "schlüssel=wert" pro Angabe.
set -u
MODE=${1:-collect}
ARG=${2:-}
R=${SYSTEMPFLEGE_ROOT:-}   # nur für Tests: anderes Wurzelverzeichnis
D=$R/var/lib/systempflege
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
  kv pkg_count "$(dpkg-query -W -f='${Status}\n' 2>/dev/null | grep -c ' installed$')"
  kv pkg_removable "$(apt-get -s -o Debug::NoLocking=1 autoremove 2>/dev/null | grep -c '^Remv ')"
  [ -e /var/run/reboot-required ] && kv reboot_flag 1
  laufstatus
}

# --- Bereinigung --------------------------------------------------------------------------------
# Jeder Host räumt täglich selbst auf (eigener systemd-Timer), auch wenn der Dienst nicht läuft:
# Journal auf 200 MB / 30 Tage begrenzen, apt-Cache leeren, alte rotierte Logs löschen,
# Docker-Logs über 100 MB leeren. Eingerichtet wird das beim nächsten "collect".
AUFR=$R/usr/local/lib/systempflege/aufraeumen.sh
JCONF=$R/etc/systemd/journald.conf.d/50-systempflege.conf

aufraeumen_skript() {
  cat <<'EOS'
#!/bin/sh
# Tägliche Bereinigung der Systempflege. Ergebnis in /var/lib/systempflege/aufraeumen.txt
set -u
belegt() { df -P -k / | awk 'NR==2{print $3}'; }
vorher=$(belegt)
journalctl --vacuum-size=200M --vacuum-time=30d >/dev/null 2>&1
command -v apt-get >/dev/null 2>&1 && apt-get clean >/dev/null 2>&1
find /var/log -type f \( -name '*.gz' -o -name '*.[0-9]' -o -name '*.old' -o -name '*.xz' \) -mtime +30 -delete 2>/dev/null
if command -v docker >/dev/null 2>&1; then
  root=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)
  [ -n "$root" ] && find "$root/containers" -name '*-json.log' -size +100M -exec truncate -s 0 {} + 2>/dev/null
fi
# Sonntags ungenutzte Blöcke freigeben (bei VMs gibt das Platz im Proxmox-Speicher zurück,
# sofern die virtuelle Platte "discard" erlaubt)
getrimmt=
if [ "$(date +%u)" = 7 ] && command -v fstrim >/dev/null 2>&1; then
  getrimmt=$(fstrim -a 2>/dev/null | awk '{gsub(/[()]/,"",$4); s+=$4} END {print s+0}')
fi
nachher=$(belegt)
mkdir -p /var/lib/systempflege
printf 'time=%s\nfreed=%s\n' "$(date +%s)" "$(( (vorher - nachher) * 1024 ))" > /var/lib/systempflege/aufraeumen.txt
if [ -n "$getrimmt" ]; then printf 'trimmed=%s\n' "$getrimmt" >> /var/lib/systempflege/aufraeumen.txt; fi
exit 0
EOS
}

einrichten() {
  # Nur schreiben, was sich geändert hat; Fehler stören die Datenerfassung nicht.
  mkdir -p "$(dirname "$AUFR")"
  neu=$(aufraeumen_skript)
  if [ "$(cat "$AUFR" 2>/dev/null)" != "$neu" ]; then
    printf '%s\n' "$neu" > "$AUFR" && chmod 0755 "$AUFR"
  fi
  jneu=$(printf '[Journal]\nSystemMaxUse=200M\nMaxRetentionSec=1month\n')
  if [ "$(cat "$JCONF" 2>/dev/null)" != "$jneu" ]; then
    mkdir -p "$(dirname "$JCONF")" && printf '%s\n' "$jneu" > "$JCONF" && systemctl restart systemd-journald >/dev/null 2>&1
  fi
  u=$R/etc/systemd/system/systempflege-aufraeumen
  mkdir -p "$(dirname "$u")"
  sneu=$(printf '[Unit]\nDescription=Systempflege: Logs und Caches bereinigen\n\n[Service]\nType=oneshot\nExecStart=%s\nNice=10\nIOSchedulingClass=idle\n' "${AUFR#"$R"}")
  tneu=$(printf '[Unit]\nDescription=Systempflege: tägliche Bereinigung\n\n[Timer]\nOnCalendar=*-*-* 04:30\nRandomizedDelaySec=20m\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n')
  if [ "$(cat "$u.service" 2>/dev/null)" != "$sneu" ] || [ "$(cat "$u.timer" 2>/dev/null)" != "$tneu" ]; then
    printf '%s\n' "$sneu" > "$u.service"; printf '%s\n' "$tneu" > "$u.timer"
    systemctl daemon-reload >/dev/null 2>&1
    systemctl enable --now systempflege-aufraeumen.timer >/dev/null 2>&1
  fi
  return 0
}

# Ungenutzten Platz nutzen: liegt / auf LVM und hat die Volume-Gruppe mehr als 1 GiB frei (typisch bei
# Ubuntu, das bei der Installation nur die Hälfte der Platte einrichtet), wird / online vergrößert.
platz_nutzen() {
  command -v lvextend >/dev/null 2>&1 || return 0
  src=$(findmnt -n -o SOURCE / 2>/dev/null)
  case "$src" in /dev/mapper/*|/dev/dm-*) ;; *) return 0 ;; esac
  vg=$(lvs --noheadings -o vg_name "$src" 2>/dev/null | tr -d ' ')
  [ -n "$vg" ] || return 0
  # Volume-Gruppen mit Thin-Pool (Proxmox: local-lvm) nicht anfassen: dort ist der freie Platz Reserve.
  lvs --noheadings -o lv_attr "$vg" 2>/dev/null | grep -q '^ *t' && return 0
  free=$(vgs --noheadings --units b --nosuffix -o vg_free "$vg" 2>/dev/null | tr -d ' ')
  [ "${free:-0}" -gt 1073741824 ] 2>/dev/null || return 0
  if lvextend -r -l +100%FREE "$src" >/dev/null 2>&1; then
    kv grown "$free"
  else
    kv grow_error "lvextend fehlgeschlagen"
  fi
  return 0
}

# Belegung durch Logs und Caches (Bytes), damit sichtbar wird, was wächst
belegung() {
  kv use_journal "$(du -sb /var/log/journal /run/log/journal 2>/dev/null | awk '{s+=$1}END{print s+0}')"
  kv use_varlog "$(du -sb --exclude=journal /var/log 2>/dev/null | cut -f1)"
  [ -d /var/cache/apt/archives ] && kv use_apt "$(du -sb /var/cache/apt/archives 2>/dev/null | cut -f1)"
  if command -v docker >/dev/null 2>&1; then
    root=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)
    [ -n "$root" ] && kv use_dockerlogs "$(find "$root/containers" -name '*-json.log' -printf '%s\n' 2>/dev/null | awk '{s+=$1}END{print s+0}')"
  fi
  # Die größten Verzeichnisse auf / (zwei Ebenen, ohne andere Dateisysteme). du ist teuer: einmal am Tag.
  mkdir -p "$D"
  if [ -z "$(find "$D/top.txt" -mmin -1440 2>/dev/null)" ]; then
    nice -n 19 du -x -b -d 2 / 2>/dev/null | sort -rn | awk 'NR>1 && NR<=9 {print $1" "$2}' > "$D/top.txt.neu" &&
      mv -f "$D/top.txt.neu" "$D/top.txt"
  fi
  [ -f "$D/top.txt" ] && sed 's/^/use_top=/' "$D/top.txt"
  [ -f "$D/aufraeumen.txt" ] && sed 's/^/clean_/' "$D/aufraeumen.txt"
  return 0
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
# Überflüssige Pakete entfernen – aber nie, wenn dabei etwas Wichtiges mitginge (laufender Kernel,
# Raspberry-Pi-Basis, Netzwerk, SSH, Docker, Proxmox, Oberfläche des Kalender-Pi).
if [ \$rc -eq 0 ]; then
  weg=\$(apt-get -s autoremove 2>/dev/null | awk '/^Remv /{print \$2}')
  if [ -n "\$weg" ]; then
    # laufender Kernel als fester Text (die Version enthält "+", das in einem Muster etwas anderes bedeutet)
    schutz=\$(printf '%s\\n' \$weg | grep -xF "linux-image-\$(uname -r)"; printf '%s\\n' \$weg | grep -E "^(linux-image-rpi-|raspi-|rpi-eeprom|raspberrypi-|openssh|ssh\$|sudo\$|docker|containerd|network-manager|netplan|systemd|ifupdown|proxmox-|pve-|qemu-server|lightdm|chromium|labwc|wayfire|mdadm|lvm2|cloud-init)")
    if [ -n "\$schutz" ]; then
      # Geschützte als "behalten" markieren, dann den Rest entfernen
      echo "Systempflege: behalte \$(echo \$schutz)" >> $D/apt.log
      apt-mark manual \$schutz >> $D/apt.log 2>&1
      weg=\$(apt-get -s autoremove 2>/dev/null | awk '/^Remv /{print \$2}')
    fi
    if [ -n "\$weg" ]; then
      echo "Systempflege: entferne überflüssige Pakete: \$(echo \$weg)" >> $D/apt.log
      apt-get -y autoremove --purge >> $D/apt.log 2>&1
    fi
  fi
  apt-get clean >> $D/apt.log 2>&1
fi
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
  collect) basis; platz_nutzen; metrics; pakete; einrichten; belegung ;;
  metrics) basis; metrics ;;
  status) basis; laufstatus ;;
  apply) apply ;;
  restart)
    basis
    systemd-run --on-active=5 --unit=systempflege-neustart systemctl reboot >/dev/null 2>&1 && kv started 1 || kv error "Neustart nicht ausgelöst" ;;
  *) kv error "unbekannter Modus $MODE"; exit 1 ;;
esac
