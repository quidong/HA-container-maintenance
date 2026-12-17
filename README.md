# Container-Pflege für Home Assistant

App-Repository mit einer App: [`container_pflege`](container_pflege/DOCS.md).

- zeigt verfügbare Updates für die Container aller in Portainer verbundenen Docker-Hosts
- aktualisiert sie auf Knopfdruck, auch Portainer selbst und seine Agenten
- prüft wöchentlich, ob die eingesetzten Images noch gepflegt werden, und meldet, wenn nicht

## Installation

Das Repository ist privat, der App-Store von Home Assistant kann es deshalb nicht direkt laden. Es wird als lokale App eingebunden, mit einem Deploy Key, der nur lesen darf.

Im „Advanced SSH & Web Terminal“:

```bash
ssh-keygen -t ed25519 -N "" -C "ha-container-pflege" -f /data/container_pflege_key
cat /data/container_pflege_key.pub
```

Die ausgegebene Zeile auf GitHub unter **Settings > Deploy keys** eintragen, **ohne** Schreibzugriff. Danach:

```bash
git clone -c core.sshCommand="ssh -i /data/container_pflege_key" git@github.com:quidong/HA-container-maintenance.git /addons/ha-container-maintenance
```

Im App-Store **Nach Updates suchen** wählen, dann erscheint „Container-Pflege“ unter den lokalen Apps. Einrichtung und Funktionsweise stehen in der [Dokumentation](container_pflege/DOCS.md).

Neue Version holen, danach im App-Store aktualisieren:

```bash
git -C /addons/ha-container-maintenance pull
```

## Tests

```bash
container_pflege/run_tests.sh
```

Nur Python ist nötig. Die Tests laufen gegen ein nachgebautes Portainer.
