"""app2usb.ini parser/writer, dry-run planner, and GoldHEN BinLoader payload sender."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import socket
from typing import Optional

from .ftp_client import GameInfo, PS4FTPClient

TITLE_ID_RE = re.compile(r"^[A-Z]{4}\d{5}$")

DEFAULT_INI_HEADER = """To skip copying pkg files to this hdd uncomment the line below.
//SKIP_DRIVE

MOUNT_POINT=0

CHECK_USB

//RENAME_APP

//DISABLE_META

//IGNORE_UPDATES

MOVE_DLC

MODE_MOVE

Example ignore or move usage.
"""


@dataclass
class App2USBIni:
    """Representation of app2usb.ini preserving header options and Title ID list."""

    raw_header: str
    mode_move: bool
    title_ids: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "App2USBIni":
        lines = text.splitlines()
        header_lines: list[str] = []
        title_ids: list[str] = []
        mode_move = False
        in_ids = False

        for line in lines:
            stripped = line.strip()
            if stripped == "MODE_MOVE":
                mode_move = True
            if TITLE_ID_RE.match(stripped):
                in_ids = True
                if stripped not in title_ids:
                    title_ids.append(stripped)
                continue
            if not in_ids:
                header_lines.append(line)

        while header_lines and not header_lines[-1].strip():
            header_lines.pop()

        raw_header = "\r\n".join(header_lines) if header_lines else DEFAULT_INI_HEADER.strip()
        return cls(raw_header=raw_header, mode_move=mode_move, title_ids=title_ids)

    def set_mode_move(self, enabled: bool) -> None:
        """Toggle between Opt-in (MODE_MOVE) and Opt-out (ignore list)."""
        lines = self.raw_header.splitlines()
        new_lines: list[str] = []
        found = False
        for line in lines:
            s = line.strip()
            if s in ("MODE_MOVE", "//MODE_MOVE"):
                found = True
                new_lines.append("MODE_MOVE" if enabled else "//MODE_MOVE")
            else:
                new_lines.append(line)
        if not found:
            new_lines.append("MODE_MOVE" if enabled else "//MODE_MOVE")
        self.raw_header = "\r\n".join(new_lines)
        self.mode_move = enabled

    def render(self) -> str:
        ids_block = "\r\n".join(sorted(set(self.title_ids)))
        if ids_block:
            return f"{self.raw_header}\r\n\r\n{ids_block}\r\n"
        return f"{self.raw_header}\r\n"


@dataclass
class MigrationPlan:
    """Dry-run summary of pending INT->USB and USB->INT actions."""

    to_usb: list[GameInfo]
    to_internal: list[GameInfo]
    already_usb: list[GameInfo]
    stay_internal: list[GameInfo]

    @property
    def to_usb_bytes(self) -> int:
        return sum(g.app_size for g in self.to_usb)

    @property
    def to_internal_bytes(self) -> int:
        return sum(g.app_size for g in self.to_internal)


def build_migration_plan(games: list[GameInfo], desired_usb_ids: set[str]) -> MigrationPlan:
    """Compute exact INT->USB and USB->INT sets from desired USB Title IDs."""
    to_usb: list[GameInfo] = []
    to_internal: list[GameInfo] = []
    already_usb: list[GameInfo] = []
    stay_internal: list[GameInfo] = []

    for g in games:
        if g.is_homebrew:
            continue
        want_usb = g.title_id in desired_usb_ids
        if want_usb and g.location == "INT":
            to_usb.append(g)
        elif not want_usb and g.location == "USB":
            to_internal.append(g)
        elif want_usb and g.location == "USB":
            already_usb.append(g)
        else:
            stay_internal.append(g)

    return MigrationPlan(
        to_usb=to_usb,
        to_internal=to_internal,
        already_usb=already_usb,
        stay_internal=stay_internal,
    )


def get_bundled_payload() -> bytes:
    """Return the bundled ps4-app2usb.bin payload bytes."""
    path = Path(__file__).resolve().parent / "payloads" / "ps4-app2usb.bin"
    return path.read_bytes()


def send_payload_binloader(
    ps4_ip: str,
    binloader_port: int = 9090,
    ftp_port: int = 2121,
    remote_payload_path: str = "/data/payloads/ps4-app2usb.bin",
    local_payload_bytes: Optional[bytes] = None,
) -> int:
    """Ensure ps4-app2usb.bin is on PS4 (uploads bundled fallback if missing) and send to BinLoader.
    Never opens a dummy probe socket on binloader_port first, as one-shot BinLoaders close on empty connects.
    """
    if local_payload_bytes is not None:
        payload = local_payload_bytes
    else:
        bundled = get_bundled_payload()
        payload = bundled
        try:
            with PS4FTPClient(ps4_ip, ftp_port) as ftp:
                try:
                    payload = ftp.read_bytes(remote_payload_path)
                except Exception:
                    try:
                        assert ftp.ftp is not None
                        ftp.ftp.mkd("/data/payloads")
                    except Exception:
                        pass
                    ftp.write_bytes(remote_payload_path, bundled)
                    payload = bundled
        except Exception:
            payload = bundled

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10.0)
    try:
        sock.connect((ps4_ip, binloader_port))
        sock.sendall(payload)
    finally:
        sock.close()
    return len(payload)
