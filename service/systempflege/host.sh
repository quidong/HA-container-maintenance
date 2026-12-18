#!/bin/sh
# Läuft im Helfer-Container. Führt host-inner.sh im Host aus (PID 1), über alle Namensräume.
exec nsenter -t 1 -m -u -i -n -p -- sh -s -- "$@" < /opt/systempflege/host/host-inner.sh
