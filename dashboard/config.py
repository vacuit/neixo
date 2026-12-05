# dashboard/config.py
import os
import secrets

DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "127.0.0.1")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT") or "8765")
DASHBOARD_ENABLED = os.getenv("DASHBOARD_ENABLED", "1").strip().lower() in ("1", "true", "yes")

DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", "")
# Ephemeral fallback keeps sessions signed even if the env var is missing;
# sessions then reset on restart until DASHBOARD_SECRET is configured.
SESSION_SECRET = os.getenv("DASHBOARD_SECRET") or secrets.token_urlsafe(32)

SESSION_COOKIE = "neixo_session"
STATE_COOKIE_NAME = "neixo_oauth_state"
SESSION_MAX_AGE = 7 * 24 * 3600
# Default restart command uses systemd; override via DASHBOARD_RESTART_CMD in `.env`.
RESTART_CMD = os.getenv("DASHBOARD_RESTART_CMD", "sudo -n systemctl restart neixo")
TRUSTED_PROXIES: set[str] = {
    x.strip()
    for x in os.getenv("DASHBOARD_TRUSTED_PROXIES", "").split(",")
    if x.strip()
}


def get_restart_cmd() -> str:
    """Return the configured process restart command, respecting runtime env overrides."""
    return os.getenv("DASHBOARD_RESTART_CMD") or RESTART_CMD

DASHBOARD_ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("DASHBOARD_ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
