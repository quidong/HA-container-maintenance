# Container-Pflege

Zeigt für alle in Portainer verbundenen Docker-Hosts, welche Container ein Update haben, und spielt es auf Wunsch ein, auch für Portainer selbst und seine Agenten. Einmal pro Woche prüft die App, ob die eingesetzten Images noch gepflegt werden.

## Einrichtung

1. In Portainer unter **Mein Konto > Zugriffstoken** einen Token anlegen. Der Benutzer muss Administrator sein.
2. In der App unter **Konfiguration** die Portainer-Adresse (am besten direkt `https://<IP>:9443`) und den Token eintragen. Bei selbst signiertem Zertifikat „Zertifikat prüfen“ ausschalten.
3. App starten.

## So läuft ein Update ab

Auf dem Zielhost startet ein kurzlebiger Container `container-pflege-helfer` (Image `nickfedor/watchtower`). Er lädt das neue Image, legt den Nachfolger an und stoppt erst danach den alten Container. Er spricht direkt mit Docker und arbeitet deshalb weiter, wenn Portainer oder der Agent kurz weg sind. Danach prüft die App, ob der Container stabil läuft, und entfernt den Helfer.

- Vor einem Portainer-Update wird eine Portainer-Sicherung unter `/data/portainer-sicherung` in der App abgelegt. Die letzten drei bleiben erhalten und sind im Home-Assistant-Backup der App enthalten.
- Schlägt Portainer oder ein Agent fehl, werden die übrigen Updates nicht mehr ausgeführt.
- Eine automatische Rückkehr zur alten Version gibt es nicht. Das alte Image bleibt liegen, bis es aufgeräumt wird.
- Datenbanken werden nur einzeln ausgewählt, nie über die Sammelauswahl.
- Ausgenommen sind Container aus der Ausnahmeliste und solche mit dem Label `com.centurylinklabs.watchtower.enable=false`.

## Wann gilt ein Image als ungepflegt?

- Das GitHub-Projekt ist archiviert, oder
- auf Docker Hub gab es für das verwendete Tag länger als eingestellt (Standard: 12 Monate) kein neues Image.

„Beobachten“ heißt: Das Image ist neu genug, am Projekt selbst hat sich aber lange nichts getan. Jedes ungepflegte Image wird einmal gemeldet.

## Sensoren

`sensor.container_pflege_updates` und `sensor.container_pflege_ungepflegt` enthalten die Anzahl, die Namen stehen im Attribut `liste`.

## Sicherheit

Der Portainer-Token gibt volle Kontrolle über alle Hosts. Die App gibt ihn nie an die Oberfläche weiter und ist nur über Home Assistant erreichbar.
