# Container-Pflege für Home Assistant

App-Repository mit einer App: [`container_pflege`](container_pflege/DOCS.md).

- zeigt verfügbare Updates für die Container aller in Portainer verbundenen Docker-Hosts
- aktualisiert sie auf Knopfdruck, auch Portainer selbst und seine Agenten
- prüft wöchentlich, ob die eingesetzten Images noch gepflegt werden, und meldet, wenn nicht

## Installation

1. In Home Assistant im App-Store unter **Repositorys** diese Adresse eintragen: `https://github.com/quidong/HA-container-maintenance`
2. „Container-Pflege“ installieren.
3. Portainer-Adresse und API-Token eintragen, siehe [Dokumentation](container_pflege/DOCS.md).

## Tests

```bash
container_pflege/run_tests.sh
```

Nur Python ist nötig. Die Tests laufen gegen ein nachgebautes Portainer.

## Lizenz

[MIT](LICENSE)
