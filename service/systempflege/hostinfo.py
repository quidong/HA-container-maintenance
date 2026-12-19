"""Betriebssystem, Pakete und Kennzahlen eines Hosts: Ausgabe von host-inner.sh auswerten."""
import re


# Bits von vcgencmd get_throttled (Raspberry Pi)
THROTTLE_NOW = {0: "Unterspannung", 1: "Takt begrenzt", 2: "gedrosselt", 3: "Temperaturgrenze"}
THROTTLE_SINCE = {16: "Unterspannung", 17: "Takt begrenzt", 18: "gedrosselt", 19: "Temperaturgrenze"}


class HostError(Exception):
    pass


def parse(text):
    """schlüssel=wert-Zeilen; mehrfache Schlüssel werden zu Listen."""
    out, multi = {}, ("disk", "temp", "upd", "raid", "log", "use_top")
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[a-z_]+", key):
            continue
        if key in multi:
            out.setdefault(key, []).append(value)
        else:
            out[key] = value
    return out


def _vkey(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def flavor(kernel):
    return re.sub(r"^[\d.]+(?:-\d+)?[-+.]?", "", kernel)


def restart_needed(info):
    if info.get("reboot_flag"):
        return True
    running = info.get("kernel", "")
    same = [m for m in info.get("modules", "").split() if flavor(m) == flavor(running)]
    return bool(same) and max(same, key=_vkey) != running


def throttle(value):
    try:
        bits = int(value, 16)
    except (TypeError, ValueError):
        return None
    return {
        "now": [t for b, t in THROTTLE_NOW.items() if bits >> b & 1],
        "since_boot": [t for b, t in THROTTLE_SINCE.items() if bits >> b & 1],
        "undervoltage": bool(bits & 0x10001),
    }


def summarize(info):
    """Rohwerte in das Format für Zustand und API."""
    host = {
        "os": info.get("os"), "os_id": info.get("os_id"), "os_version": info.get("os_version"),
        "kernel": info.get("kernel"), "boot_id": info.get("boot_id"),
        "uptime_s": int(float(info.get("uptime") or 0)),
    }
    if "cpus" in info:
        cpus = int(info["cpus"])
        load = [float(x) for x in info.get("load", "0 0 0").split()]
        total, avail = (int(x) for x in info.get("mem", "0 0").split())
        temps = [int(t) / 1000 for t in info.get("temp", []) if t.lstrip("-").isdigit()]
        host["metrics"] = {
            "cpus": cpus, "load": load, "cpu_pct": round(min(100.0, load[0] / cpus * 100), 1),
            "mem_total_mb": total // 1024, "mem_pct": round((1 - avail / total) * 100, 1) if total else None,
            "temp_c": round(max(temps), 1) if temps else None,
            "disks": [{"mount": d.split()[0], "size_gb": round(int(d.split()[1]) / 1048576, 1),
                       "pct": round(int(d.split()[2]) / int(d.split()[1]) * 100, 1)}
                      for d in info.get("disk", []) if len(d.split()) == 3],
            "raid": [{"device": r.split()[0], "ok": "_" not in r.split()[1], "status": r.split()[1]}
                     for r in info.get("raid", []) if len(r.split()) == 2],
            "throttle": throttle(info.get("throttled")),
        }
    if info.get("pkg") == "apt":
        updates = [u.split() for u in info.get("upd", [])]
        host["packages"] = {
            "count": len(updates), "security": sum(1 for u in updates if u[1:] == ["1"]),
            "names": [u[0] for u in updates][:200], "lists_time": int(info.get("lists_time") or 0),
            "restart_needed": restart_needed(info),
            "installed": int(info["pkg_count"]) if str(info.get("pkg_count", "")).isdigit() else None,
            "removable": int(info["pkg_removable"]) if str(info.get("pkg_removable", "")).isdigit() else None,
        }
    elif info.get("pkg") == "none":
        host["packages"] = None
    if any(k.startswith("use_") for k in info):
        num = lambda k: int(info[k]) if str(info.get(k, "")).isdigit() else None  # noqa: E731
        top = [t.split(" ", 1) for t in info.get("use_top", [])]
        host["usage"] = {
            "journal": num("use_journal"), "varlog": num("use_varlog"), "apt": num("use_apt"),
            "dockerlogs": num("use_dockerlogs"),
            "top": [{"path": p, "bytes": int(b)} for b, p in top if b.isdigit()],
            "cleaned_time": num("clean_time"),
            "cleaned_freed": int(info["clean_freed"]) if str(info.get("clean_freed", "")).lstrip("-").isdigit() else None,
            "trimmed": num("clean_trimmed"),
        }
    if str(info.get("grown", "")).isdigit():
        host["grown_bytes"] = int(info["grown"])
    if info.get("grow_error"):
        host["grow_error"] = info["grow_error"]
    if "apt_running" in info or "apt_rc" in info:
        host["job"] = {"running": "apt_running" in info, "rc": info.get("apt_rc"),
                       "time": int(info.get("apt_time") or 0), "log": info.get("log", [])}
    return host
