"""PS4 Remote Package Installer (RPI, Port 12800) client helpers."""

from __future__ import annotations

import json
import socket
from typing import Any
from urllib.request import Request, urlopen

DEFAULT_RPI_PORT = 12800


def is_rpi_online(ps4_ip: str, port: int = DEFAULT_RPI_PORT, timeout: float = 1.0) -> bool:
    """Return True if Remote Package Installer is listening on port 12800."""
    if not ps4_ip:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ps4_ip, port))
        return True
    except Exception:
        return False
    finally:
        s.close()


def get_local_ip_for(target_ip: str) -> str:
    """Return the local IPv4 address used to reach target_ip."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 2121))
        return s.getsockname()[0]
    finally:
        s.close()


def _rpi_post(ps4_ip: str, path: str, payload: dict[str, Any], port: int = DEFAULT_RPI_PORT) -> dict[str, Any]:
    url = f"http://{ps4_ip}:{port}{path}"
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=15) as r:
        raw = r.read().decode("utf-8", errors="replace").strip()
        return json.loads(raw) if raw else {"status": "ok"}


def rpi_is_exists(ps4_ip: str, title_id: str, port: int = DEFAULT_RPI_PORT) -> bool:
    """Return True if title_id is currently registered on the PS4."""
    res = _rpi_post(ps4_ip, "/api/is_exists", {"title_id": title_id}, port=port)
    return str(res.get("exists", "false")).lower() == "true"


def rpi_uninstall_game(ps4_ip: str, title_id: str, port: int = DEFAULT_RPI_PORT) -> dict[str, Any]:
    """Uninstall an existing game shortcut (keeps save data) via RPI."""
    return _rpi_post(ps4_ip, "/api/uninstall_game", {"title_id": title_id}, port=port)


def rpi_install_urls(ps4_ip: str, urls: list[str], port: int = DEFAULT_RPI_PORT) -> dict[str, Any]:
    """Trigger native PS4 background installation from HTTP PKG URLs via RPI."""
    return _rpi_post(ps4_ip, "/api/install", {"type": "direct", "packages": urls}, port=port)
