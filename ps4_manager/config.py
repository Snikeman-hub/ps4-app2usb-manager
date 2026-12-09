"""Configuration persistence and LAN auto-discovery for PS4 GoldHEN FTP."""

from __future__ import annotations

import concurrent.futures
import json
import socket
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "ps4-app2usb" / "config.json"


@dataclass
class AppConfig:
    """User configuration for PS4 App2USB Manager."""

    ps4_ip: str = ""
    ftp_port: int = 2121
    binloader_port: int = 9090
    usb_mount: str = "usb0"
    pinned_ids: list[str] = field(default_factory=list)
    show_homebrew: bool = False

    @property
    def usb_ps4_dir(self) -> str:
        return f"/mnt/{self.usb_mount}/PS4"

    @property
    def ini_path(self) -> str:
        return f"{self.usb_ps4_dir}/app2usb.ini"


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Load configuration from disk or return defaults."""
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return AppConfig(
            ps4_ip=str(raw.get("ps4_ip", "")),
            ftp_port=int(raw.get("ftp_port", 2121)),
            binloader_port=int(raw.get("binloader_port", 9090)),
            usb_mount=str(raw.get("usb_mount", "usb0")),
            pinned_ids=sorted(set(str(x) for x in raw.get("pinned_ids", []))),
            show_homebrew=bool(raw.get("show_homebrew", False)),
        )
    except Exception:
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Persist configuration to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(cfg), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _local_subnet_prefix() -> Optional[str]:
    """Detect local /24 IPv4 prefix via UDP socket trick (no packets sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.1.1", 80))
        ip = s.getsockname()[0]
        parts = ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3])
    except Exception:
        return None
    finally:
        s.close()
    return None


def discover_ps4_ftp(port: int = 2121, timeout: float = 0.35) -> list[tuple[str, str]]:
    """Scan local /24 subnet for GoldHEN FTP servers. Returns list of (ip, banner)."""
    prefix = _local_subnet_prefix()
    if not prefix:
        return []

    def _probe(ip: str) -> Optional[tuple[str, str]]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect((ip, port))
            banner = sock.recv(128).decode("utf-8", errors="replace").strip()
            if "FTP" in banner.upper() or "GOLDHEN" in banner.upper() or banner.startswith("220"):
                return (ip, banner)
        except Exception:
            return None
        finally:
            sock.close()
        return None

    found: list[tuple[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=80) as pool:
        futures = [pool.submit(_probe, f"{prefix}.{i}") for i in range(1, 255)]
        for fut in concurrent.futures.as_completed(futures):
            res = fut.result()
            if res:
                found.append(res)

    found.sort(key=lambda x: (0 if "GOLDHEN" in x[1].upper() else 1, x[0]))
    return found
