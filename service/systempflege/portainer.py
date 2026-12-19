"""Zugriff auf Portainer und, darüber, auf die Docker-API jedes Hosts."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 20          # Sekunden für normale Anfragen
PRUNE_TIMEOUT = 1800  # Images löschen kann auf großen Hosts viele Minuten dauern
PULL_TIMEOUT = 1800


class ApiError(Exception):
    """status 0 = keine Verbindung."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def q(value):
    return urllib.parse.quote(value, safe="")


class Portainer:
    def __init__(self, url, token, verify_ssl=True):
        self.url = url.rstrip("/")
        self.token = token
        self.ctx = ssl.create_default_context()
        if not verify_ssl:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def request(self, method, path, body=None, timeout=None, raw=False, lines=None):
        timeout = timeout or TIMEOUT
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + "/api" + path, data=data, method=method)
        req.add_header("X-API-Key", self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                if lines is not None:
                    # Antwort zeilenweise lesen, während sie noch kommt (z. B. Fortschritt eines Pulls)
                    for line in resp:
                        lines(line)
                    return None
                content = resp.read()
        except urllib.error.HTTPError as err:
            text = err.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(text)
                parts = [parsed.get("message"), parsed.get("details")]
                text = " – ".join(p for p in parts if p) or text
            except (ValueError, AttributeError):
                pass
            raise ApiError(err.code, text[:300]) from None
        except (OSError, ValueError) as err:
            # OSError umfasst URLError, Zeitüberschreitung und Verbindungsabbruch
            raise ApiError(0, f"keine Verbindung: {err}") from None
        except Exception as err:  # http.client: abgebrochene Antwort
            raise ApiError(0, f"Antwort abgebrochen: {err}") from None
        if raw:
            return content
        if not content:
            return None
        try:
            return json.loads(content)
        except ValueError:
            raise ApiError(0, "unerwartete Antwort (kein JSON)") from None

    def endpoints(self):
        return self.request("GET", "/endpoints?excludeSnapshots=true")

    def docker(self, ep, method, path, body=None, timeout=None, raw=False):
        return self.request(method, f"/endpoints/{ep}/docker{path}", body, timeout, raw)

    def stacks(self):
        return self.request("GET", "/stacks")

    def containers(self, ep):
        return self.docker(ep, "GET", "/containers/json?all=1")

    def inspect(self, ep, name):
        return self.docker(ep, "GET", f"/containers/{q(name)}/json")

    def image(self, ep, ref):
        return self.docker(ep, "GET", f"/images/{urllib.parse.quote(ref, safe='/:@')}/json")

    def remote_digest(self, ep, ref):
        path = f"/distribution/{urllib.parse.quote(ref, safe='/:@')}/json"
        return self.docker(ep, "GET", path, timeout=30)["Descriptor"]["digest"]

    def pull(self, ep, repo, tag):
        out = self.docker(ep, "POST", f"/images/create?fromImage={q(repo)}&tag={q(tag)}", timeout=600, raw=True)
        for line in out.splitlines():
            try:
                error = json.loads(line).get("error")
            except (ValueError, AttributeError):
                continue
            if error:
                raise ApiError(500, error)

    def pull_progress(self, ep, ref, on_event):
        """Image laden; on_event bekommt jede Fortschrittsmeldung von Docker (dict)."""
        repo, tag = split_ref(ref)
        errors = []

        def line(raw):
            try:
                event = json.loads(raw)
            except ValueError:
                return
            if not isinstance(event, dict):
                return
            if event.get("error"):
                errors.append(event["error"])
            on_event(event)
        self.docker_lines(ep, "POST", f"/images/create?fromImage={q(repo)}&tag={q(tag)}", line, timeout=PULL_TIMEOUT)
        if errors:
            raise ApiError(500, errors[-1])

    def docker_lines(self, ep, method, path, lines, timeout=None):
        return self.request(method, f"/endpoints/{ep}/docker{path}", None, timeout, lines=lines)

    def logs(self, ep, name, tail=60):
        data = self.docker(ep, "GET", f"/containers/{q(name)}/logs?stdout=1&stderr=1&tail={tail}", raw=True)
        return demux(data)

    def backup(self):
        return self.request("POST", "/backup", {"password": ""}, timeout=120, raw=True)


def split_ref(ref):
    """„nginx:alpine“ → (nginx, alpine); ein Port im Registry-Namen ist kein Tag."""
    ref = ref.split("@", 1)[0]
    name, _, tag = ref.rpartition(":")
    if not name or "/" in tag:
        return ref, "latest"
    return name, tag


def demux(data):
    """Docker packt Logzeilen ohne TTY in Rahmen mit 8 Byte Kopf."""
    out, pos = [], 0
    while pos + 8 <= len(data) and data[pos] in (0, 1, 2) and data[pos + 1:pos + 4] == b"\0\0\0":
        size = int.from_bytes(data[pos + 4:pos + 8], "big")
        out.append(data[pos + 8:pos + 8 + size])
        pos += 8 + size
    if pos < len(data):
        out.append(data[pos:])
    return b"".join(out).decode("utf-8", "replace")
