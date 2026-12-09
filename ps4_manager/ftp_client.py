"""FTP client for PS4 GoldHEN: 64-bit LIST parsing, game scanning, orphan cleanup, and USB->Internal streaming."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from ftplib import FTP
import io
import queue
import threading
import time
from typing import Callable, Optional

from .sfo import parse_sfo

GAME_PREFIXES = ("CUSA", "SLUS", "SLES", "SCUS", "SCES", "MKOM")
HOMEBREW_CATS = {"gde"}


@dataclass
class ListEntry:
    """Parsed entry from an FTP LIST line."""

    name: str
    is_dir: bool
    is_usb: bool
    size: int
    raw: str


@dataclass
class GameInfo:
    """Metadata and storage state of an installed PS4 title."""

    title_id: str
    title: str
    app_ver: str
    category: str
    location: str  # "INT" or "USB"
    app_size: int
    patch_size: int = 0
    dlc_size: int = 0
    is_homebrew: bool = False
    has_orphan_usb: bool = False

    @property
    def total_size(self) -> int:
        return self.app_size + self.patch_size + self.dlc_size

    @property
    def app_gb(self) -> float:
        return self.app_size / (1024**3)

    @property
    def total_gb(self) -> float:
        return self.total_size / (1024**3)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["total_size"] = self.total_size
        d["app_gb"] = round(self.app_gb, 2)
        d["total_gb"] = round(self.total_gb, 2)
        return d


def parse_list_line(line: str) -> Optional[ListEntry]:
    """Parse a Unix-style FTP LIST line with 64-bit file size support."""
    parts = line.split(None, 8)
    if len(parts) < 9:
        return None
    perms, _links, uid, gid, size_str, _m, _d, _yt, name = parts
    if name in (".", ".."):
        return None
    try:
        size = int(size_str)
    except ValueError:
        size = 0
    is_dir = perms.startswith("d")
    is_usb = perms.startswith("l") or uid == "-1" or gid == "-1"
    return ListEntry(name=name, is_dir=is_dir, is_usb=is_usb, size=size, raw=line)


def is_homebrew_title(title_id: str, category: str, app_size: int) -> bool:
    """Determine if an entry is a homebrew/tool rather than a game."""
    if title_id.startswith(GAME_PREFIXES):
        return False
    if category in HOMEBREW_CATS or app_size < 256 * 1024 * 1024:
        return True
    return False


class PS4FTPClient:
    """High-level wrapper around ftplib.FTP for PS4 GoldHEN."""

    def __init__(self, host: str, port: int = 2121, timeout: float = 20.0, usb_mount: str = "usb0"):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.usb_mount = usb_mount
        self.ftp: Optional[FTP] = None

    def connect(self) -> None:
        ftp = FTP()
        ftp.connect(self.host, self.port, timeout=self.timeout)
        ftp.login("anonymous", "anonymous")
        self.ftp = ftp

    def close(self) -> None:
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:
                try:
                    self.ftp.close()
                except Exception:
                    pass
            self.ftp = None

    def __enter__(self) -> "PS4FTPClient":
        self.connect()
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def list_dir(self, path: str) -> list[ListEntry]:
        assert self.ftp is not None
        lines: list[str] = []
        self.ftp.dir(path, lines.append)
        entries: list[ListEntry] = []
        for line in lines:
            parsed = parse_list_line(line)
            if parsed is not None:
                entries.append(parsed)
        return entries

    def nlst(self, path: str) -> list[str]:
        assert self.ftp is not None
        return [x for x in self.ftp.nlst(path) if x not in (".", "..")]

    def read_bytes(self, path: str) -> bytes:
        assert self.ftp is not None
        buf = io.BytesIO()
        self.ftp.retrbinary(f"RETR {path}", buf.write)
        return buf.getvalue()

    def write_bytes(self, path: str, data: bytes) -> None:
        assert self.ftp is not None
        self.ftp.storbinary(f"STOR {path}", io.BytesIO(data))

    def get_entry_size_64(self, directory: str, filename: str) -> Optional[int]:
        """Return exact 64-bit size via LIST (avoids GoldHEN's 32-bit SIZE overflow)."""
        for entry in self.list_dir(directory):
            if entry.name == filename:
                return entry.size
        return None

    def scan_games(self, include_patches_dlc: bool = False) -> list[GameInfo]:
        """Scan /user/app and enrich with param.sfo, location, sizes, and orphan USB status."""
        app_ids = sorted(self.nlst("/user/app"))
        usb_ps4_dir = f"/mnt/{self.usb_mount}/PS4"

        usb_dirs: set[str] = set()
        usb_update_dirs: set[str] = set()
        try:
            usb_dirs = set(self.nlst(usb_ps4_dir))
        except Exception:
            pass
        try:
            usb_update_dirs = set(self.nlst(f"{usb_ps4_dir}/updates"))
        except Exception:
            pass

        games: list[GameInfo] = []
        for aid in app_ids:
            try:
                entries = self.list_dir(f"/user/app/{aid}")
            except Exception:
                continue

            app_entry = next((e for e in entries if e.name == "app.pkg"), None)
            if app_entry is None:
                continue

            sfo: dict = {}
            for sfo_path in (
                f"/system_data/priv/appmeta/{aid}/param.sfo",
                f"/user/appmeta/{aid}/param.sfo",
            ):
                try:
                    sfo = parse_sfo(self.read_bytes(sfo_path))
                    if sfo:
                        break
                except Exception:
                    continue

            title = str(sfo.get("TITLE", aid)).replace("\n", " ").replace("\r", "").strip()
            app_ver = str(sfo.get("APP_VER", "?"))
            category = str(sfo.get("CATEGORY", "?"))
            location = "USB" if app_entry.is_usb else "INT"
            is_hb = is_homebrew_title(aid, category, app_entry.size)

            patch_size = 0
            dlc_size = 0
            if include_patches_dlc:
                try:
                    pentries = self.list_dir(f"/user/patch/{aid}")
                    pentry = next((e for e in pentries if e.name == "patch.pkg"), None)
                    if pentry:
                        patch_size = pentry.size
                except Exception:
                    pass
                try:
                    for dlc_dir in self.nlst(f"/user/addcont/{aid}"):
                        dentries = self.list_dir(f"/user/addcont/{aid}/{dlc_dir}")
                        ac = next((e for e in dentries if e.name == "ac.pkg"), None)
                        if ac:
                            dlc_size += ac.size
                except Exception:
                    pass

            has_orphan = False
            if location == "INT" and not is_hb and (aid in usb_dirs or aid in usb_update_dirs):
                # Check if USB folder has no .pkg (incomplete/orphan metadata)
                has_pkg = False
                if aid in usb_dirs:
                    try:
                        has_pkg = any(e.name.endswith(".pkg") for e in self.list_dir(f"{usb_ps4_dir}/{aid}"))
                    except Exception:
                        pass
                if not has_pkg:
                    has_orphan = True

            games.append(
                GameInfo(
                    title_id=aid,
                    title=title,
                    app_ver=app_ver,
                    category=category,
                    location=location,
                    app_size=app_entry.size,
                    patch_size=patch_size,
                    dlc_size=dlc_size,
                    is_homebrew=is_hb,
                    has_orphan_usb=has_orphan,
                )
            )
        return games

    def fetch_icon(self, title_id: str) -> Optional[bytes]:
        """Fetch icon0.png for a title if available."""
        for p in (f"/user/appmeta/{title_id}/icon0.png", f"/system_data/priv/appmeta/{title_id}/icon0.png"):
            try:
                return self.read_bytes(p)
            except Exception:
                continue
        return None

    def _find_usb_pkg(self, directory: str) -> Optional[ListEntry]:
        try:
            for entry in self.list_dir(directory):
                if entry.name.endswith(".pkg") and not entry.is_dir:
                    return entry
        except Exception:
            return None
        return None

    def _rm_tree_safe(self, path: str, refuse_pkg: bool = True) -> list[str]:
        removed: list[str] = []
        try:
            entries = self.list_dir(path)
        except Exception:
            return removed
        assert self.ftp is not None
        for entry in entries:
            full = f"{path}/{entry.name}"
            if entry.is_dir:
                removed.extend(self._rm_tree_safe(full, refuse_pkg=refuse_pkg))
            else:
                if refuse_pkg and entry.name.endswith(".pkg"):
                    raise RuntimeError(f"Refusing to delete .pkg in orphan cleanup: {full}")
                self.ftp.delete(full)
                removed.append(full)
        self.ftp.rmd(path)
        removed.append(path)
        return removed

    def clean_orphan_usb_folders(self, title_ids: list[str]) -> list[str]:
        """Remove metadata-only USB directories (without .pkg) that block app2usb."""
        usb_ps4_dir = f"/mnt/{self.usb_mount}/PS4"
        removed: list[str] = []
        for aid in title_ids:
            for base in (f"{usb_ps4_dir}/{aid}", f"{usb_ps4_dir}/updates/{aid}"):
                removed.extend(self._rm_tree_safe(base, refuse_pkg=True))
        return removed

    def _stream_copy_atomic(
        self,
        src_dir: str,
        src_entry: ListEntry,
        dst_dir: str,
        dst_name: str,
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
    ) -> int:
        """Stream a file from USB to Internal via .tmp, verify 64-bit LIST size, swap atomically, delete USB file."""
        src_path = f"{src_dir}/{src_entry.name}"
        dst_path = f"{dst_dir}/{dst_name}"
        tmp_path = f"{dst_path}.tmp"

        with PS4FTPClient(self.host, self.port, timeout=60.0, usb_mount=self.usb_mount) as dst_client:
            assert self.ftp is not None and dst_client.ftp is not None
            q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=32)
            errors: list[Exception] = []
            transferred = 0
            t0 = time.time()

            def reader() -> None:
                try:
                    assert self.ftp is not None
                    self.ftp.retrbinary(f"RETR {src_path}", q.put, blocksize=1024 * 1024)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    q.put(None)

            class QueueReader:
                def read(self, _n: int) -> bytes:
                    nonlocal transferred
                    chunk = q.get()
                    if chunk is None:
                        return b""
                    transferred += len(chunk)
                    if progress_cb:
                        dt = max(time.time() - t0, 0.01)
                        progress_cb(transferred, src_entry.size, transferred / (1024 * 1024) / dt)
                    return chunk

            th = threading.Thread(target=reader, daemon=True)
            th.start()
            dst_client.ftp.storbinary(f"STOR {tmp_path}", QueueReader(), blocksize=1024 * 1024)
            th.join()
            if errors:
                raise errors[0]

            verified_size = dst_client.get_entry_size_64(dst_dir, f"{dst_name}.tmp")
            if verified_size != src_entry.size:
                raise RuntimeError(
                    f"64-bit size mismatch for {dst_path}: got {verified_size}, expected {src_entry.size}"
                )

            try:
                dst_client.ftp.delete(dst_path)
            except Exception:
                pass
            dst_client.ftp.rename(tmp_path, dst_path)
            self.ftp.delete(src_path)
            return src_entry.size

    def move_game_to_internal(
        self,
        title_id: str,
        progress_cb: Optional[Callable[[str, int, int, float], None]] = None,
    ) -> int:
        """Move base app.pkg, patch.pkg, and DLC ac.pkg for a game from USB back to Internal."""
        usb_ps4_dir = f"/mnt/{self.usb_mount}/PS4"
        moved_bytes = 0

        # 1. Base app.pkg
        app_entries = self.list_dir(f"/user/app/{title_id}")
        app_entry = next((e for e in app_entries if e.name == "app.pkg"), None)
        if app_entry and app_entry.is_usb:
            usb_pkg = self._find_usb_pkg(f"{usb_ps4_dir}/{title_id}")
            if not usb_pkg:
                raise FileNotFoundError(f"No .pkg found in {usb_ps4_dir}/{title_id}")
            moved_bytes += self._stream_copy_atomic(
                f"{usb_ps4_dir}/{title_id}",
                usb_pkg,
                f"/user/app/{title_id}",
                "app.pkg",
                lambda done, tot, mbs: progress_cb("app.pkg", done, tot, mbs) if progress_cb else None,
            )

        # 2. Patch
        try:
            patch_entries = self.list_dir(f"/user/patch/{title_id}")
            patch_entry = next((e for e in patch_entries if e.name == "patch.pkg"), None)
            if patch_entry and patch_entry.is_usb:
                usb_patch = self._find_usb_pkg(f"{usb_ps4_dir}/updates/{title_id}")
                if usb_patch:
                    moved_bytes += self._stream_copy_atomic(
                        f"{usb_ps4_dir}/updates/{title_id}",
                        usb_patch,
                        f"/user/patch/{title_id}",
                        "patch.pkg",
                        lambda done, tot, mbs: progress_cb("patch.pkg", done, tot, mbs) if progress_cb else None,
                    )
        except Exception:
            pass

        # 3. DLCs
        try:
            for dlc_dir in self.nlst(f"/user/addcont/{title_id}"):
                dlc_entries = self.list_dir(f"/user/addcont/{title_id}/{dlc_dir}")
                ac_entry = next((e for e in dlc_entries if e.name == "ac.pkg"), None)
                if ac_entry and ac_entry.is_usb:
                    usb_dlc_dir = f"{usb_ps4_dir}/dlc/{title_id}/{dlc_dir}"
                    usb_dlc = self._find_usb_pkg(usb_dlc_dir)
                    if not usb_dlc:
                        usb_dlc_dir = f"{usb_ps4_dir}/dlc/{title_id}"
                        usb_dlc = self._find_usb_pkg(usb_dlc_dir)
                    if usb_dlc:
                        moved_bytes += self._stream_copy_atomic(
                            usb_dlc_dir,
                            usb_dlc,
                            f"/user/addcont/{title_id}/{dlc_dir}",
                            "ac.pkg",
                            lambda done, tot, mbs, d=dlc_dir: (
                                progress_cb(f"dlc/{d}", done, tot, mbs) if progress_cb else None
                            ),
                        )
        except Exception:
            pass

        # Clean up now-empty metadata folders on USB (refuses if any .pkg remains)
        try:
            self.clean_orphan_usb_folders([title_id])
        except Exception:
            pass

        return moved_bytes
