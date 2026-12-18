"""Reparatur-Hinweise für Dinge, die nur selten auftreten und eine Entscheidung brauchen."""
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

# Nur diese Arten werden Reparaturen; laufende Zustände zeigen die Entitäten
KINDS = ("unmaintained", "eol", "restartfail", "raid", "voltage")


@callback
def async_sync_issues(hass: HomeAssistant, data: dict | None) -> None:
    if not data:
        return
    wanted = {}
    for item in data.get("issues", []):
        kind = item["key"].split(":", 1)[0]
        if kind in KINDS:
            wanted["i_" + "".join(ch if ch.isalnum() else "_" for ch in item["key"]).lower()[:200]] = item
    registry = ir.async_get(hass)
    for issue in list(registry.issues.values()):
        if issue.domain == DOMAIN and issue.issue_id not in wanted:
            ir.async_delete_issue(hass, DOMAIN, issue.issue_id)
    for issue_id, item in wanted.items():
        ir.async_create_issue(
            hass, DOMAIN, issue_id, is_fixable=False,
            severity=ir.IssueSeverity.ERROR if item["level"] == "error" else ir.IssueSeverity.WARNING,
            translation_key="hinweis", translation_placeholders={"text": item["text"]},
        )
