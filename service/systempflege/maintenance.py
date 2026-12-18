"""Prüft, ob ein Image noch gepflegt wird."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Quellprojekte für Images, die keines als Label nennen
SOURCES = {
    "docker.io/containrrr/watchtower": "containrrr/watchtower",
    "docker.io/nickfedor/watchtower": "nicholas-fedor/watchtower",
    "docker.io/mvance/unbound": "MatthewVance/unbound-docker",
    "docker.io/mvance/unbound-rpi": "MatthewVance/unbound-docker-rpi",
    "docker.io/cturra/ntp": "cturra/docker-ntp",
    "docker.io/bmartin5692/bumper": "bmartin5692/bumper",
    "docker.io/jc21/nginx-proxy-manager": "NginxProxyManager/nginx-proxy-manager",
    "docker.io/portainer/agent": "portainer/agent",
    "docker.io/portainer/portainer-ce": "portainer/portainer",
    "docker.io/timescale/timescaledb": "timescale/timescaledb-docker",
    "docker.n8n.io/n8nio/n8n": "n8n-io/n8n",
}
# Geprüfte Nachfolger bzw. gepflegte Alternativen
SUCCESSORS = {
    "docker.io/containrrr/watchtower": "nickfedor/watchtower (Fork, gleiche Optionen)",
    "docker.io/mvance/unbound": "klutchell/unbound (Konfiguration anpassen)",
    "docker.io/mvance/unbound-rpi": "klutchell/unbound (Konfiguration anpassen)",
    "docker.io/cturra/ntp": "simonrupf/chronyd oder dockurr/chrony",
    "docker.io/bmartin5692/bumper": "GitHub-Projekt MVladislav/bumper",
    "docker.io/palamar/mx-php-fpm": "serversideup/php (Aufbau anders, vorher testen)",
}


class LookupFailed(Exception):
    pass


def fetch(url, token=None):
    """None bei 404; LookupFailed, wenn die Frage offen bleibt."""
    req = urllib.request.Request(url, headers={"User-Agent": "container-pflege"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise LookupFailed(f"HTTP {err.code}") from None
    except (OSError, ValueError) as err:
        raise LookupFailed(str(err)) from None


def months(stamp, now):
    if not stamp:
        return None
    then = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return (now - then).days / 30.44


def github_repo(key, source):
    if key in SOURCES:
        return SOURCES[key]
    match = re.search(r"github\.com[/:]([\w.-]+/[\w.-]+)", source or "")
    return re.sub(r"\.git$", "", match.group(1)) if match else None


def rate(tag, limit, archived, tag_age, repo_age, code_age):
    """Ergebnis: (Stufe, Grund). Stufen: ok, beobachten, ungepflegt, unbekannt."""
    if archived:
        return "ungepflegt", "Projekt ist archiviert"
    if tag_age is not None and tag_age > limit:
        if repo_age is not None and repo_age <= limit:
            return "ungepflegt", f"Tag „{tag}“ seit {tag_age:.0f} Monaten unverändert, andere Tags sind neuer"
        return "ungepflegt", f"seit {tag_age:.0f} Monaten kein neues Image"
    if code_age is not None and code_age > limit:
        return "beobachten", f"seit {code_age:.0f} Monaten keine Änderung am Projekt"
    if tag_age is None and code_age is None:
        return "unbekannt", "keine Angaben gefunden"
    return "ok", ""


class Checker:
    def __init__(self, limit_months=12, github_token=None, fetcher=fetch, now=None):
        self.limit = limit_months
        self.token = github_token
        self.fetch = fetcher
        self.now = now or datetime.now(timezone.utc)

    def check(self, key, tag, source=""):
        archived, tag_age, repo_age, code_age, problems = False, None, None, None, []
        registry, _, repo = key.partition("/")
        if registry == "docker.io":
            base = f"https://hub.docker.com/v2/repositories/{repo}"
            try:
                info = self.fetch(f"{base}/tags/{urllib.parse.quote(tag)}")
                tag_age = months((info or {}).get("last_updated"), self.now)
                if tag_age is not None and tag_age > self.limit:
                    info = self.fetch(base)
                    repo_age = months((info or {}).get("last_updated"), self.now)
            except LookupFailed as err:
                problems.append(f"Docker Hub: {err}")
        project = None if repo.startswith("library/") else github_repo(key, source)
        if project:
            try:
                info = self.fetch(f"https://api.github.com/repos/{project}", self.token) or {}
                archived = bool(info.get("archived"))
                code_age = months(info.get("pushed_at"), self.now)
            except LookupFailed as err:
                problems.append(f"GitHub: {err}")
        level, reason = rate(tag, self.limit, archived, tag_age, repo_age, code_age)
        if level == "unbekannt" and problems:
            reason = "Abfrage fehlgeschlagen (" + "; ".join(problems) + ")"
        return {
            "image": f"{key}:{tag}", "level": level, "reason": reason, "project": project,
            "successor": SUCCESSORS.get(key) if level in ("ungepflegt", "beobachten") else None,
            "complete": not problems,
        }


def os_support(os_id, version, now=None, fetcher=fetch):
    """Ende der Sicherheitsupdates laut endoflife.date. None, wenn unbekannt."""
    product = {"debian": "debian", "ubuntu": "ubuntu", "raspbian": "debian"}.get(os_id or "")
    if not product or not version:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        cycles = fetcher(f"https://endoflife.date/api/{product}.json") or []
    except LookupFailed:
        return None
    for cycle in cycles:
        if str(cycle.get("cycle")) == str(version) or str(version).startswith(str(cycle.get("cycle")) + "."):
            eol = cycle.get("extendedSupport") if product == "debian" and isinstance(cycle.get("extendedSupport"), str) else None
            eol = eol or cycle.get("eol")
            if not isinstance(eol, str):
                return {"eol": None, "days_left": None}
            left = (datetime.fromisoformat(eol).replace(tzinfo=timezone.utc) - now).days
            return {"eol": eol, "days_left": left}
    return None
