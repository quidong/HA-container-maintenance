"""Erreichbarkeit: HTTP, TCP und Ping."""
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


def check(item, timeout=5):
    kind, target = item.get("type", "http"), item["target"]
    start = time.monotonic()
    try:
        if kind == "http":
            ctx = ssl.create_default_context()
            if not item.get("verify_ssl", True):
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            try:
                with urllib.request.urlopen(urllib.request.Request(target, method="GET"), timeout=timeout,
                                            context=ctx) as resp:
                    code = resp.status
            except urllib.error.HTTPError as err:
                code = err.code
            ok, detail = code < 500, f"HTTP {code}"
        elif kind == "tcp":
            host, _, port = target.rpartition(":")
            with socket.create_connection((host, int(port)), timeout=timeout):
                ok, detail = True, "offen"
        elif kind == "ping":
            res = subprocess.run(["ping", "-c", "1", "-W", str(timeout), target], capture_output=True, timeout=timeout + 2)
            ok, detail = res.returncode == 0, "antwortet" if res.returncode == 0 else "keine Antwort"
        else:
            return {"ok": False, "detail": f"unbekannter Typ {kind}", "ms": None}
    except (OSError, ValueError, subprocess.TimeoutExpired) as err:
        return {"ok": False, "detail": str(err)[:200], "ms": None}
    return {"ok": ok, "detail": detail, "ms": round((time.monotonic() - start) * 1000)}


def target_address(item):
    """(Adresse, Port) des Ziels; Port None bei Ping."""
    kind, target = item.get("type", "http"), item["target"]
    if kind == "http":
        u = urlparse(target)
        return u.hostname, u.port or (443 if u.scheme == "https" else 80)
    if kind == "tcp":
        host, _, port = target.rpartition(":")
        return host, int(port) if port.isdigit() else None
    return target, None
