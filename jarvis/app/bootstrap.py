"""Einrichtung beim Start: Schlüssel, Integration in Home Assistant kopieren, Add-on melden."""
import json
import logging
import os
import secrets
import shutil
from pathlib import Path

import aiohttp

log = logging.getLogger("jarvis.setup")

DATA_DIR = Path(os.environ.get("JARVIS_DATA", "/data"))
INTEGRATION_SRC = Path(__file__).parent / "integration" / "jarvis"
# Neuere Supervisor-Versionen binden die HA-Konfiguration unter /homeassistant ein, ältere unter /config
CONFIG_DIRS = [Path("/homeassistant"), Path("/config")]


def load_token() -> str:
    path = DATA_DIR / "jarvis_token"
    try:
        token = path.read_text().strip()
        if token:
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(token)
        path.chmod(0o600)
    except OSError as err:
        log.warning("Schlüssel konnte nicht gespeichert werden: %s", err)
    return token


def _version(path: Path) -> str | None:
    try:
        return json.loads((path / "manifest.json").read_text()).get("version")
    except (OSError, ValueError):
        return None


def install_integration() -> str:
    """Kopiert die Jarvis-Integration nach custom_components. Rückgabe: Status für das HUD."""
    config_dir = next((d for d in CONFIG_DIRS if (d / "configuration.yaml").exists()), None)
    if config_dir is None:
        return "no_config"
    target = config_dir / "custom_components" / "jarvis"
    new_version = _version(INTEGRATION_SRC)
    if _version(target) == new_version:
        return "current"
    try:
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(INTEGRATION_SRC, target, ignore=shutil.ignore_patterns("__pycache__"))
    except OSError as err:
        log.warning("Integration konnte nicht installiert werden: %s", err)
        return "failed"
    log.info("Jarvis-Integration %s installiert. Home Assistant muss neu gestartet werden.", new_version)
    return "installed"


ADDON_URL = {"url": None}


async def announce(session: aiohttp.ClientSession, token: str, port: int):
    """Meldet das Add-on per Supervisor-Discovery, damit Home Assistant 'Jarvis gefunden' anzeigt."""
    sup = os.environ.get("SUPERVISOR_TOKEN")
    if not sup:
        return
    headers = {"Authorization": f"Bearer {sup}"}
    try:
        async with session.get("http://supervisor/addons/self/info", headers=headers) as resp:
            info = (await resp.json()).get("data", {})
        host = info.get("hostname") or info.get("ip_address")
        ADDON_URL["url"] = f"http://{host}:{port}"
        body = {"service": "jarvis", "config": {"host": host, "port": port, "token": token}}
        async with session.post("http://supervisor/discovery", headers=headers, json=body) as resp:
            if resp.status >= 400:
                log.info("Discovery nicht angenommen (%s), Integration bitte von Hand hinzufügen", resp.status)
            else:
                log.info("Jarvis bei Home Assistant gemeldet (%s:%s)", host, port)
    except Exception as err:  # noqa: BLE001
        log.info("Discovery fehlgeschlagen: %s", err)


async def ensure_sidebar(session: aiohttp.ClientSession, wanted: bool):
    """Setzt 'In Seitenleiste anzeigen' (ingress_panel) der eigenen App über die Supervisor-API."""
    sup = os.environ.get("SUPERVISOR_TOKEN")
    if not sup:
        return
    headers = {"Authorization": f"Bearer {sup}"}
    try:
        async with session.get("http://supervisor/addons/self/info", headers=headers) as resp:
            info = (await resp.json()).get("data", {})
        if bool(info.get("ingress_panel")) == wanted:
            return
        async with session.post("http://supervisor/addons/self/options", headers=headers,
                                json={"ingress_panel": wanted}) as resp:
            text = await resp.text()
            if resp.status >= 400:
                log.warning("Seitenleiste konnte nicht gesetzt werden (%s): %s", resp.status, text[:200])
            else:
                log.info("Jarvis %s der Seitenleiste", "erscheint jetzt in" if wanted else "entfernt aus")
    except Exception as err:  # noqa: BLE001
        log.warning("Seitenleiste konnte nicht gesetzt werden: %s", err)
