"""Zugang zu den Hosts per SSH.

Auf jedem Host gibt es einen Benutzer ``systempflege``, dessen Schlüssel fest an
``entry.sh`` gebunden ist (``command=…,restrict``). Damit kann der Dienst nur die
Modi des Host-Skripts aufrufen und das Skript selbst erneuern, sonst nichts.
"""
import hashlib
import os
import subprocess
import threading
from pathlib import Path

from .hostinfo import HostError, parse

HERE = Path(__file__).parent
HOST_SCRIPT = HERE / "host" / "host-inner.sh"
MODES = ("collect", "metrics", "status", "apply", "restart")


def script_sha():
    return hashlib.sha256(HOST_SCRIPT.read_bytes()).hexdigest()


def ensure_key(path):
    """Legt beim ersten Start ein eigenes Schlüsselpaar an und liefert den öffentlichen Teil."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "systempflege", "-f", str(path)],
                       check=True, capture_output=True)
    return Path(str(path) + ".pub").read_text().strip()


class SshRunner:
    def __init__(self, key, known_hosts, user="systempflege", command="ssh", run=subprocess.run):
        self.key, self.known_hosts, self.user = str(key), str(known_hosts), user
        self.command, self._run = command, run
        self.locks, self.guard = {}, threading.Lock()

    def argv(self, address, *args):
        return [self.command, "-i", self.key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "LogLevel=ERROR", f"{self.user}@{address}", *args]

    def _call(self, address, args, timeout, stdin=None):
        with self.guard:
            lock = self.locks.setdefault(address, threading.Lock())
        with lock:
            try:
                res = self._run(self.argv(address, *args), input=stdin, capture_output=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise HostError("Zeit überschritten") from None
            except OSError as err:
                raise HostError(f"ssh nicht startbar: {err}") from None
        out = res.stdout.decode(errors="replace") if isinstance(res.stdout, bytes) else (res.stdout or "")
        err = res.stderr.decode(errors="replace") if isinstance(res.stderr, bytes) else (res.stderr or "")
        if res.returncode == 255:
            # 255 meldet ssh selbst: keine Verbindung, Schlüssel abgelehnt, Hostschlüssel geändert
            raise HostError("SSH: " + (err.strip().splitlines() or ["keine Verbindung"])[-1])
        return out, res.returncode

    def run(self, address, mode, arg="", timeout=300):
        if mode not in MODES:
            raise ValueError(mode)
        out, _ = self._call(address, [mode] + ([arg] if arg else []), timeout)
        return parse(out)

    def install_script(self, address, timeout=60):
        """Spielt das Host-Skript dieser Version auf den Host."""
        out, rc = self._call(address, ["install"], timeout, stdin=HOST_SCRIPT.read_bytes())
        info = parse(out)
        if rc != 0 or info.get("installed") != script_sha():
            raise HostError("Skript nicht installiert: " + info.get("error", out.strip()[-200:]))
        return True
