# Systempflege

Wartung für das Heimnetz, bestehend aus zwei Teilen:

- **Dienst** (`service/`): läuft als Docker-Container und verwaltet über Portainer alle Docker-Hosts.
  - Container-Updates, auch für Portainer selbst und seine Agenten
  - Betriebssystem-Updates (apt) mit Regel je Host: nur per Knopf, Sicherheitsupdates automatisch oder alles automatisch
  - Neustart nach Kernel-Updates, je Host nur melden oder nachts automatisch, jeweils mit Nachkontrolle, ob Host und Container wieder laufen
  - Watchdog für gestoppte Container, wöchentliches Aufräumen alter Images
  - Pflege-Check: archivierte oder lange nicht aktualisierte Images, Ende der Sicherheitsupdates des Betriebssystems
  - Kennzahlen je Host (CPU, RAM, Platten, Temperatur, RAID, Unterspannung beim Raspberry Pi) und Erreichbarkeit (HTTP, TCP, Ping)
- **Home-Assistant-Integration** (`custom_components/systempflege`): ein Gerät pro Host und Container mit Sensoren, Update-Entitäten, Knöpfen und Regeln; seltene Dinge (ungepflegte Images, Ende der OS-Updates, fehlgeschlagener Neustart) erscheinen als Reparatur-Hinweis.

## Integration installieren

In HACS dieses Repository als benutzerdefiniertes Repository (Typ Integration) hinzufügen, „Systempflege“ herunterladen, Home Assistant neu starten und unter Einstellungen > Geräte & Dienste die Integration mit Adresse und API-Token des Dienstes einrichten.

## Wie Betriebssystem-Updates ohne SSH funktionieren

Auf dem Host startet ein kurzlebiger, privilegierter Container aus demselben Image. Er führt [`host-inner.sh`](service/systempflege/host-inner.sh) über `nsenter` im Host aus. Das Paket-Update selbst läuft als eigene systemd-Einheit auf dem Host, damit ein Docker-Update den Lauf nicht abbricht. Voraussetzung: Debian oder Ubuntu mit systemd.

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
| POST | `/api/maintenance`, `/api/prune` | Pflege-Check, Images aufräumen |

Optionale `config.json` im Datenordner: `checks` (Liste aus `name`, `type` = `http`/`tcp`/`ping`, `target`), `exclude` (Containernamen), `night` (Beginn des Wartungsfensters, Standard `03:00`), `scan_hours`, `metrics_minutes`, `max_age_months`, `names` (Anzeigenamen für Hosts in Meldungen, z. B. `{"local": "Server"}`).

Ein Prüfziel gilt erst nach drei Fehlversuchen in Folge (rund drei Minuten) als Störung. So lösen kurze Aussetzer keine Meldung aus. Nach einem Host-Neustart und nach dem Start des Dienstes haben die Prüfziele 10 Minuten Anlaufzeit.

Beim Neustart eines Hosts merkt sich der Dienst alle laufenden Container. Container ohne Neustart-Regel, die Docker danach nicht selbst startet, startet er wieder und nennt sie im Ergebnis. Laufende Container ohne Neustart-Regel erscheinen außerdem als Hinweis.

Eigene Geräte: [Statusseite](docs/geraete-status.md).

## Tests

```bash
service/run_tests.sh                                   # Dienst, nur Python nötig
pip install pytest-homeassistant-custom-component && pytest   # Integration
```

## Lizenz

[MIT](LICENSE)
