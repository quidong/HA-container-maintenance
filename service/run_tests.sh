#!/bin/sh
cd "$(dirname "$0")" && exec python3 -m unittest -v tests.test_service tests.test_ssh tests.test_proxmox
