import json
import os
import threading

from .core import Core
from .server import make_server

data = os.environ.get("DATA_DIR", "/data")
with open(os.path.join(data, "options.json")) as file:
    core = Core(json.load(file), data)
if not core.configured:
    core.log("Bitte Portainer-Adresse und API-Token in der Konfiguration eintragen")
threading.Thread(target=core.schedule, daemon=True).start()
make_server(core, int(os.environ.get("PORT", "8099"))).serve_forever()
