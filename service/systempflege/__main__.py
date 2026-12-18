import json
import os
import signal
import subprocess
import threading
from pathlib import Path

from .core import Core
from .remote import ensure_key
from .server import make_server

data = os.environ.get("DATA_DIR", "/data")
# Zugangsdaten aus einer eingebundenen Datei (KEY=wert je Zeile), falls vorhanden
secrets = Path(os.environ.get("SECRETS_FILE", "/run/systempflege/secrets.env"))
if secrets.exists():
    for line in secrets.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip('"'))
cfg_file = Path(data) / "config.json"
options = json.loads(cfg_file.read_text()) if cfg_file.exists() else {}
# Geheimnisse kommen aus der Umgebung, nicht aus der Datei
for key, env in (("portainer_url", "PORTAINER_URL"), ("portainer_token", "PORTAINER_TOKEN"),
                 ("github_token", "GITHUB_TOKEN"), ("proxmox_token", "PROXMOX_TOKEN")):
    if os.environ.get(env):
        options[key] = os.environ[env]
options.setdefault("verify_ssl", os.environ.get("VERIFY_SSL", "true").lower() != "false")
# Eigener SSH-Schlüssel für den Zugang zu den Hosts (öffentlicher Teil: GET /api/ssh-key)
try:
    options["ssh_public_key"] = ensure_key(options.get("ssh_key", str(Path(data) / "ssh" / "id_ed25519")))
except (OSError, subprocess.CalledProcessError) as err:
    print("SSH-Schlüssel nicht anlegbar:", err, flush=True)
core = Core(options, data)
server = make_server(core, os.environ.get("API_TOKEN", ""), int(os.environ.get("PORT", "8100")))
if not core.configured:
    core.log("PORTAINER_URL und PORTAINER_TOKEN fehlen")
threading.Thread(target=core.loop, daemon=True).start()
# Docker beendet mit SIGTERM; ohne Handler wartet es 10 s und tötet den Prozess. Beim Neuausrollen
# hielt der alte Container so den Port, und der neue startete ohne Netz.
signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
core.log("Systempflege gestartet")
server.serve_forever()
server.server_close()
core.log("Systempflege beendet")
