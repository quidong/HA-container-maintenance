# Statusseite für Geräte mit eigener Firmware

Geräte, die nicht mit ESPHome laufen, melden ihren Zustand über eine feste Schnittstelle. Die Systempflege fragt sie regelmäßig ab und vergleicht die Firmware mit dem neuesten Release im angegebenen GitHub-Repo.

`GET /status` (HTTPS, sonst HTTP im eigenen Netz) liefert JSON:

```json
{
  "device": "alarmzentrale",
  "firmware": "1.4.2",
  "uptime_s": 86400,
  "heap_free": 182340,
  "temp_c": 41.5,
  "link": {"type": "ethernet", "up": true, "speed_mbit": 100},
  "faults": []
}
```

- `faults`: Liste kurzer Texte für aktuelle Störungen, leer wenn alles in Ordnung ist.
- Die Schnittstelle ist nur lesend. Ob ein Gerät Firmware über die Systempflege annimmt, entscheidet allein das Gerät: Geräte mit Sicherheitsfunktion (z. B. eine Alarmzentrale) bieten keinen Update-Weg über die Systempflege an.
