DOMAIN = "systempflege"
PLATFORMS = ["binary_sensor", "button", "select", "sensor", "switch", "update"]
SCAN_SECONDS = 30


def pending_update(container):
    """Neues Image vorhanden und der Container ist nicht von Updates ausgenommen."""
    return container.get("status") == "update" and not container.get("excluded")
