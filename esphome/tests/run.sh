#!/bin/sh
# Prüft das Paket systempflege.yaml mit ESPHome auf drei typischen Geräten.
set -e
cd "$(dirname "$0")"
for f in geraet-*.yaml; do
  echo "== $f"
  esphome config "$f" > /dev/null
done
echo "ESPHome-Paket ok"
