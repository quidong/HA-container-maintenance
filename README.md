# Systempflege

Wartung für das Heimnetz, bestehend aus zwei Teilen:

- **Dienst** (`service/`): läuft als Docker-Container und verwaltet über Portainer alle Docker-Hosts.
  - Container-Updates, auch für Portainer selbst und seine Agenten
  - Betriebssystem-Updates (apt) mit Regel je Host: nur per Knopf, Sicherheitsupdates automatisch oder alles automatisch
  - Neustart nach Kernel-Updates, je Host nur melden oder nachts automatisch, jeweils mit Nachkontrolle, ob Host und Container wieder laufen
  - Watchdog für gestoppte Container; jede Nacht werden ungenutzte Images älter als 24 h entfernt, von Hand (`/api/prune`) alle ungenutzten. Die Anzahl ungenutzter Images je Host zeigt der Sensor „Alte Images“
  - Pflege-Check: archivierte oder lange nicht aktualisierte Images, Ende der Sicherheitsupdates des Betriebssystems
  - Kennzahlen je Host (CPU, RAM, Platten, Temperatur, RAID, Unterspannung beim Raspberry Pi) und Erreichbarkeit (HTTP, TCP, Ping)
- **Home-Assistant-Integration** (`custom_components/systempflege`): ein Gerät pro Host und Container mit Sensoren, Update-Entitäten, Knöpfen und Regeln; seltene Dinge (ungepflegte Images, Ende der OS-Updates, fehlgeschlagener Neustart) erscheinen als Reparatur-Hinweis.

## Integration installieren

In HACS dieses Repository als benutzerdefiniertes Repository (Typ Integration) hinzufügen, „Systempflege“ herunterladen, Home Assistant neu starten und unter Einstellungen > Geräte & Dienste die Integration mit Adresse und API-Token des Dienstes einrichten.

## Zugang zu den Hosts (Betriebssystem)

Für Updates, Neustarts und Kennzahlen ruft der Dienst auf jedem Host das Skript [`host-inner.sh`](service/systempflege/host/host-inner.sh) auf. Das Paket-Update selbst läuft als eigene systemd-Einheit, damit ein Docker-Update den Lauf nicht abbricht. Erneuert ein Update containerd oder Docker, startet das Skript beide danach neu. Voraussetzung: Debian, Ubuntu, Raspberry Pi OS oder Proxmox VE mit systemd.

**Zugang per SSH.** Auf dem Host gibt es einen Benutzer `systempflege`. Sein Schlüssel darf nur [`entry.sh`](service/systempflege/host/entry.sh) ausführen (`restrict,command=…`, optional nur von der Adresse des Dienstes). Per sudo darf er nur `host-inner.sh` und `update-script.sh` starten. Docker ist dafür nicht nötig, so lassen sich auch Hosts ohne Portainer anbinden. Neue Versionen des Skripts spielt der Dienst selbst ein.

1. Öffentlichen Schlüssel des Dienstes holen: `curl -H "Authorization: Bearer $API_TOKEN" http://<dienst>:8100/api/ssh-key`
2. Auf dem Host einrichten:
   ```
   curl -fsSL https://raw.githubusercontent.com/quidong/HA-container-maintenance/main/service/systempflege/host/install.sh \
     | sudo sh -s -- "<öffentlicher Schlüssel>" <IP des Dienstes>
   ```
   Auf dem Host, auf dem der Dienst selbst läuft, kommt die Verbindung aus dem Docker-Netz. Dort als Adresse zusätzlich das Docker-Netz angeben, z. B. `<IP des Dienstes>,172.16.0.0/12`.
3. In `/data/config.json` eintragen, Name wie der Portainer-Endpoint oder frei für Hosts ohne Portainer:
   ```json
   "hosts": {"server": {"ssh": "<adresse>"}, "kalender": {"ssh": "<adresse>"}}
   ```

Hosts ohne SSH-Eintrag zeigt der Dienst nur mit ihren Containern an. Betriebssystem-Updates, Kennzahlen und Neustarts gibt es dort nicht. Einen privilegierten Container, der in den Host greift, setzt der Dienst bewusst nicht ein.

## Proxmox VE (VMs und Speicher)

Optional liest der Dienst über die Proxmox-API alle VMs und LXC-Container sowie die Speicher eines Proxmox-Hosts, nur lesend. In HA wird jede VM ein eigenes Gerät unter dem Host, mit „läuft“, CPU, RAM und Startzeit. Läuft eine VM mit Autostart nicht, meldet der Dienst eine Störung; ein Speicher ab 90 % Belegung ebenso.

1. Token mit reinen Leserechten anlegen (Proxmox-Shell):
   ```
   pveum user add systempflege@pve --comment "Systempflege, nur lesen"
   pveum acl modify / --users systempflege@pve --roles PVEAuditor
   pveum user token add systempflege@pve ha --privsep 0
   ```
2. In die Geheimnisdatei des Dienstes: `PROXMOX_TOKEN=systempflege@pve!ha=<secret>`
3. In `/data/config.json`: `"proxmox": {"host": "<Name des Hosts>"}`. Die Adresse kommt aus dessen SSH-Eintrag (`https://<adresse>:8006`), alternativ `"url"` angeben. Das Zertifikat wird nicht geprüft (Proxmox signiert selbst), mit `"verify_ssl": true` schon.

## ESPHome-Firmware

Die Integration bringt neue Firmware aus dem ESPHome Device Builder auf die ESPHome-Geräte. Dafür nutzt sie die Firmware-Update-Entitäten, die die ESPHome-Integration für jedes Gerät des Device Builders anlegt. **Diese sind ab Werk deaktiviert** und müssen einmal je Gerät aktiviert werden; noch deaktivierte stehen im Attribut `deaktiviert` des Sensors.

- Sensor **ESPHome-Updates**: Anzahl der Geräte mit neuer Firmware, je Gerät Versionen, Laufzustand und letzter Versuch.
- Knopf **ESPHome-Firmware einspielen**: alle Geräte mit Update nacheinander kompilieren und flashen.
- Auswahl **ESPHome-Firmware**: „Nur per Knopf“ oder „Nachts nach der Wartung“ (einmal täglich, sobald der Dienst die nächtliche Wartung abgeschlossen hat).
- Je Gerät ein Schalter **„<Gerät> automatisch“** (Gerät „ESPHome-Firmware“): nur Geräte mit eingeschaltetem Schalter kommen in die nächtliche Runde. Gedacht für dauerhaft erreichbare Geräte; ein Gerät, das nur mit Strom versorgt ist, solange die Maschine läuft, bleibt aus und wird per Knopf aktualisiert. Der Knopf nimmt immer alle Geräte mit Update.

Ein Gerät, das gerade arbeitet, wird nicht neu gestartet: Ist am selben Gerät ein Binärsensor mit Geräteklasse `running` oder mit „läuft“/„aktiv“ im Namen an, oder zeigt ein Sensor „Restzeit“ mehr als 0, wird es übersprungen und alle 15 Minuten erneut versucht, höchstens vier Stunden lang. Schlägt ein Gerät fehl, erscheint eine Benachrichtigung; das Protokoll steht im Device Builder.

### Einheitliche Diagnose auf den Geräten

[`esphome/systempflege.yaml`](esphome/systempflege.yaml) ist ein ESPHome-Paket, das jedem Gerät dieselben Diagnose-Sensoren gibt wie den Hosts: Verbindung, WLAN-Signal, Arbeitsspeicher (%), Chiptemperatur, Startzeit und Neustartgrund. Einbinden:

```yaml
packages:
  systempflege: github://quidong/HA-container-maintenance/esphome/systempflege.yaml@main
```

Eigene `wifi_signal`-, `uptime`- und `debug`-Neustartgrund-Sensoren vorher aus der Gerätekonfiguration nehmen, sonst gibt es sie doppelt. Geprüft wird das Paket mit `esphome/tests/run.sh` (ESP32-C6 und ESP32, ESP-IDF und Arduino).

## Betrieb

Siehe [`deploy/docker-compose.yml`](deploy/docker-compose.yml). Die API ist durch ein Token geschützt (`Authorization: Bearer …`).

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/health` | Lebenszeichen, ohne Token |
| GET | `/api/state` | gesamter Zustand inkl. Hinweise (`issues`) |
| POST | `/api/scan` | Container und Systeme jetzt prüfen |
| POST | `/api/containers/update` | `{"targets": [["host", "container"], …]}` |
| POST | `/api/containers/restart` | `{"host": …, "name": …}` |
| POST | `/api/os/update` | `{"host": …, "kind": "security" \| "all"}` |
| POST | `/api/host/restart` | `{"host": …}` |
| POST | `/api/host/policy` | `{"host": …, "os_updates": "manual" \| "security" \| "all", "restart": "notify" \| "auto"}` |
| POST | `/api/maintenance`, `/api/prune` | Pflege-Check, alle ungenutzten Images entfernen |
| POST | `/api/log/clear` | Protokoll und Fehlerliste leeren |

Optionale `config.json` im Datenordner: `checks` (Liste aus `name`, `type` = `http`/`tcp`/`ping`, `target`), `exclude` (Containernamen), `night` (Beginn des Wartungsfensters, Standard `03:00`), `scan_hours`, `metrics_minutes`, `max_age_months`, `names` (Anzeigenamen für Hosts in Meldungen, z. B. `{"local": "Server"}`).

Ein Prüfziel gilt erst nach drei Fehlversuchen in Folge (rund drei Minuten) als Störung. So lösen kurze Aussetzer keine Meldung aus. Nach einem Host-Neustart und nach dem Start des Dienstes haben die Prüfziele 10 Minuten Anlaufzeit.

Container-Updates laufen über alle Hosts parallel, auf einem Host nacheinander. Portainer und Agenten kommen zuerst und einzeln (schlägt eines fehl, bricht die Runde ab), DNS-Container (Pi-hole, unbound, AdGuard …) zum Schluss, damit die anderen Hosts beim Laden der Images Namen auflösen können. Das neue Image lädt der Dienst selbst vorab; daraus ergibt sich der Fortschritt in Prozent je Container (`progress`) und gesamt (`progress_total`), in HA als Fortschritt der Update-Entität und als Sensor „Fortschritt“.

Beim Neustart eines Hosts merkt sich der Dienst alle laufenden Container. Container ohne Neustart-Regel, die Docker danach nicht selbst startet, startet er wieder und nennt sie im Ergebnis. Laufende Container ohne Neustart-Regel erscheinen außerdem als Hinweis.

Eigene Geräte: [Statusseite](docs/geraete-status.md).

## Tests

```bash
service/run_tests.sh                                   # Dienst, nur Python nötig
pip install pytest-homeassistant-custom-component && pytest   # Integration
```

## Lizenz

[MIT](LICENSE)
