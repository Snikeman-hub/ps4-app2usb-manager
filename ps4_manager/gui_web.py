"""Local-network Web-GUI server (zero external dependencies) for PS4 App2USB Manager."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse

from .app2usb import App2USBIni, send_payload_binloader
from .config import AppConfig, discover_ps4_ftp, save_config
from .ftp_client import GameInfo, PS4FTPClient
from .rpi import get_local_ip_for, is_rpi_online, rpi_install_urls, rpi_is_exists, rpi_uninstall_game


class AppState:
    """Thread-safe shared state for the Web-GUI backend."""

    def __init__(self, cfg: AppConfig, server_port: int = 8765):
        self.cfg = cfg
        self.server_port = server_port
        self.lock = threading.Lock()
        self.games: list[GameInfo] = []
        self.ini: App2USBIni = App2USBIni.parse("")
        self.staged_pkgs: list[dict[str, Any]] = []
        self.rpi_online: bool = False
        self.stream_map: dict[str, tuple[str, int]] = {}
        self.last_scan: Optional[float] = None
        self.last_error: str = ""
        self.icon_cache: dict[str, bytes] = {}
        self.icon_cache_dir = Path.home() / ".cache" / "ps4-app2usb" / "icons"
        self.icon_sem = threading.Semaphore(2)
        self.job: dict[str, Any] = {
            "running": False,
            "kind": "",
            "message": "",
            "current_id": "",
            "current_part": "",
            "done_count": 0,
            "total_count": 0,
            "pct": 0.0,
            "mb_s": 0.0,
            "error": "",
        }

    def scan(self) -> dict[str, Any]:
        if not self.cfg.ps4_ip:
            raise ValueError("Keine PS4-IP konfiguriert. Bitte IP eingeben oder LAN-Suche starten.")
        with PS4FTPClient(self.cfg.ps4_ip, self.cfg.ftp_port, usb_mount=self.cfg.usb_mount) as ftp:
            games = sorted(ftp.scan_games(include_patches_dlc=False), key=lambda g: g.app_size, reverse=True)
            staged = ftp.list_staged_pkgs()
            try:
                ini_raw = ftp.read_bytes(self.cfg.ini_path).decode("utf-8", errors="replace")
                ini = App2USBIni.parse(ini_raw)
            except Exception:
                ini = App2USBIni.parse("")
        rpi_up = is_rpi_online(self.cfg.ps4_ip)
        with self.lock:
            self.games = games
            self.ini = ini
            self.staged_pkgs = staged
            self.rpi_online = rpi_up
            self.last_scan = time.time()
            self.last_error = ""
        return self.snapshot()

    def get_icon(self, title_id: str) -> Optional[bytes]:
        """Return icon0.png from memory/disk cache, or fetch via FTP (throttled to 2 concurrent)."""
        if title_id in self.icon_cache:
            return self.icon_cache[title_id]
        disk_path = self.icon_cache_dir / f"{title_id}.png"
        if disk_path.exists():
            data = disk_path.read_bytes()
            self.icon_cache[title_id] = data
            return data
        if not self.cfg.ps4_ip:
            return None
        with self.icon_sem:
            if title_id in self.icon_cache:
                return self.icon_cache[title_id]
            try:
                with PS4FTPClient(self.cfg.ps4_ip, self.cfg.ftp_port, usb_mount=self.cfg.usb_mount) as ftp:
                    data = ftp.fetch_icon(title_id)
                if data:
                    self.icon_cache[title_id] = data
                    self.icon_cache_dir.mkdir(parents=True, exist_ok=True)
                    disk_path.write_bytes(data)
                return data
            except Exception:
                return None

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "config": {
                    "ps4_ip": self.cfg.ps4_ip,
                    "ftp_port": self.cfg.ftp_port,
                    "binloader_port": self.cfg.binloader_port,
                    "usb_mount": self.cfg.usb_mount,
                    "pinned_ids": self.cfg.pinned_ids,
                    "show_homebrew": self.cfg.show_homebrew,
                },
                "ini": {
                    "mode_move": self.ini.mode_move,
                    "title_ids": self.ini.title_ids,
                },
                "games": [g.to_dict() for g in self.games],
                "staged_pkgs": list(self.staged_pkgs),
                "rpi_online": self.rpi_online,
                "last_scan": self.last_scan,
                "last_error": self.last_error,
                "job": dict(self.job),
            }

    def start_move_back(self, title_ids: list[str]) -> None:
        with self.lock:
            if self.job["running"]:
                raise RuntimeError("A background job is already running.")
            self.job = {
                "running": True,
                "kind": "move_back",
                "message": f"Starting move-back for {len(title_ids)} game(s)...",
                "current_id": "",
                "current_part": "",
                "done_count": 0,
                "total_count": len(title_ids),
                "pct": 0.0,
                "mb_s": 0.0,
                "error": "",
            }

        def _worker() -> None:
            try:
                rpi_up = is_rpi_online(self.cfg.ps4_ip)
                with self.lock:
                    self.rpi_online = rpi_up

                if rpi_up:
                    local_ip = get_local_ip_for(self.cfg.ps4_ip)
                    with PS4FTPClient(self.cfg.ps4_ip, self.cfg.ftp_port, usb_mount=self.cfg.usb_mount) as ftp:
                        for idx, tid in enumerate(title_ids, 1):
                            pkgs = ftp.find_usb_pkg_paths(tid)
                            if not pkgs:
                                raise FileNotFoundError(f"No USB .pkg found for {tid}")
                            # GoldHEN FTP v2.2 REST overflows signed int32 at 2 GiB (0x80000000),
                            # while RPI requires HTTP Range (206). Auto-fallback to /data/pkg/ staging for > 2 GiB.
                            if any(entry.size >= 0x80000000 for _lbl, _d, entry in pkgs):
                                with self.lock:
                                    self.job["current_id"] = tid
                                    self.job["message"] = f"[{idx}/{len(title_ids)}] >2 GiB: staging {tid} to /data/pkg/..."

                                def _prog_big(part: str, done: int, tot: int, mbs: float) -> None:
                                    with self.lock:
                                        self.job["current_part"] = part
                                        self.job["pct"] = round((done / tot * 100.0) if tot else 0.0, 1)
                                        self.job["mb_s"] = round(mbs, 1)

                                ftp.move_game_to_internal(tid, progress_cb=_prog_big)
                                with self.lock:
                                    self.job["done_count"] = idx
                                continue

                            with self.lock:
                                self.job["current_id"] = tid
                                self.job["message"] = f"[{idx}/{len(title_ids)}] RPI: Installing {tid} natively on PS4..."
                                self.job["pct"] = round((idx - 1) / max(len(title_ids), 1) * 100.0, 1)
                            urls: list[str] = []
                            for label, usb_dir, entry in pkgs:
                                token = f"{tid}_{label}.pkg"
                                with self.lock:
                                    self.stream_map[token] = (f"{usb_dir}/{entry.name}", entry.size)
                                urls.append(f"http://{local_ip}:{self.server_port}/api/usb-stream/{token}")
                            try:
                                # CRITICAL: unlink internal symlinks first so PS4 uninstall cannot truncate the real USB .pkg to 0 bytes!
                                ftp.unlink_usb_symlinks(tid)
                                rpi_uninstall_game(self.cfg.ps4_ip, tid)
                                for _ in range(10):
                                    time.sleep(1.5)
                                    try:
                                        if not rpi_is_exists(self.cfg.ps4_ip, tid):
                                            break
                                    except Exception:
                                        pass
                            except Exception:
                                pass
                            last_err: Optional[Exception] = None
                            for attempt in range(3):
                                try:
                                    rpi_install_urls(self.cfg.ps4_ip, urls)
                                    last_err = None
                                    break
                                except Exception as exc:
                                    last_err = exc
                                    time.sleep(3.0)
                            if last_err is not None:
                                raise last_err
                            with self.lock:
                                self.job["done_count"] = idx
                                self.job["pct"] = round(idx / max(len(title_ids), 1) * 100.0, 1)
                    with self.lock:
                        self.job["running"] = False
                        self.job["message"] = (
                            f"Sent {len(title_ids)} game(s) to Remote Package Installer (Port 12800)! "
                            "PS4 is installing natively in background (check PS4 Notifications)."
                        )
                else:
                    with PS4FTPClient(self.cfg.ps4_ip, self.cfg.ftp_port, usb_mount=self.cfg.usb_mount) as ftp:
                        for idx, tid in enumerate(title_ids, 1):
                            with self.lock:
                                self.job["current_id"] = tid
                                self.job["message"] = f"[{idx}/{len(title_ids)}] Staging {tid} to /data/pkg/..."

                            def _prog(part: str, done: int, tot: int, mbs: float) -> None:
                                with self.lock:
                                    self.job["current_part"] = part
                                    self.job["pct"] = round((done / tot * 100.0) if tot else 0.0, 1)
                                    self.job["mb_s"] = round(mbs, 1)

                            ftp.move_game_to_internal(tid, progress_cb=_prog)
                            with self.lock:
                                self.job["done_count"] = idx
                    self.scan()
                    with self.lock:
                        self.job["running"] = False
                        self.job["message"] = (
                            f"Ready in /data/pkg/ ({len(title_ids)} game(s))! "
                            "Uninstall the old USB shortcut on PS4 and install from GoldHEN Package Installer (saves are kept)."
                        )
            except Exception as exc:
                with self.lock:
                    self.job["running"] = False
                    self.job["error"] = str(exc)
                    self.job["message"] = f"Error: {exc}"

        threading.Thread(target=_worker, daemon=True).start()


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PS4 App2USB Manager</title>
<style>
  :root {
    --bg: #0d1117; --card: #161b22; --border: #30363d; --text: #e6edf3;
    --muted: #8b949e; --accent: #2f81f7; --green: #2ea043; --amber: #d29922; --red: #f85149;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }
  header { background: var(--card); border-bottom: 1px solid var(--border); padding: 14px 20px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
  h1 { margin: 0; font-size: 1.2rem; display: flex; align-items: center; gap: 8px; }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 16px; display: flex; flex-direction: column; gap: 14px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  input, select, button { background: #0d1117; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 8px 11px; font-size: 0.9rem; min-height: 38px; }
  input[type="checkbox"] { min-height: auto; width: 18px; height: 18px; accent-color: var(--accent); cursor: pointer; }
  button { cursor: pointer; font-weight: 600; transition: 0.15s; }
  button:hover { border-color: var(--accent); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.success { background: var(--green); border-color: var(--green); color: #fff; }
  button.warn { background: #9e6a03; border-color: var(--amber); color: #fff; }
  button.danger { background: #b62324; border-color: var(--red); color: #fff; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .lang-btn { padding: 6px 10px; font-size: 0.82rem; border-color: var(--accent); }
  .btn-sm { padding: 5px 8px; font-size: 0.8rem; min-height: 32px; }
  .cell-actions { display: flex; gap: 6px; justify-content: flex-end; align-items: center; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  .stat-val { font-size: 1.35rem; font-weight: 700; margin-top: 4px; }
  .muted { color: var(--muted); font-size: 0.85rem; }
  .bar-bg { height: 10px; background: #21262d; border-radius: 99px; overflow: hidden; margin-top: 8px; display: flex; }
  .bar-int { background: var(--accent); height: 100%; }
  .bar-usb { background: var(--green); height: 100%; }
  table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }
  th { color: var(--muted); font-weight: 600; cursor: pointer; user-select: none; }
  tr:hover { background: rgba(255,255,255,0.03); }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 99px; font-size: 0.75rem; font-weight: 700; }
  .b-int { background: rgba(47,129,247,0.2); color: #79c0ff; }
  .b-usb { background: rgba(46,160,67,0.2); color: #7ee787; }
  .b-pin { background: rgba(210,153,34,0.2); color: #e3b341; }
  .b-orp { background: rgba(248,81,73,0.2); color: #ffa198; }
  .icon { width: 42px; height: 42px; border-radius: 6px; object-fit: cover; background: #21262d; display: block; }
  .toast { position: fixed; bottom: 18px; right: 18px; left: auto; max-width: 92vw; background: #1f6feb; color: #fff; padding: 10px 16px; border-radius: 8px; font-weight: 600; box-shadow: 0 6px 20px rgba(0,0,0,0.5); display: none; z-index: 99; }
  .progress-box { display: none; border-left: 4px solid var(--accent); }
  .orphan-box { display: none; border-left: 4px solid var(--red); background: rgba(248,81,73,0.08); }
  .m-loc { display: none; }

  @media (max-width: 768px) {
    header { padding: 12px; }
    .wrap { padding: 10px; gap: 10px; }
    .hdr-controls { width: 100%; }
    .hdr-controls input, .hdr-controls select, .hdr-controls button { flex: 1 1 auto; }
    .actions-bar button { width: 100%; }
    #search { width: 100% !important; }
    thead { display: none; }
    table, tbody, tr, td { display: block; width: 100%; }
    tr { display: grid; grid-template-columns: 32px 48px 1fr auto; grid-template-areas: "chk ico title lock" "chk ico meta size"; gap: 4px 10px; padding: 10px 12px; border-bottom: 1px solid var(--border); align-items: center; }
    td { border: none; padding: 0; }
    td.c-chk { grid-area: chk; }
    td.c-ico { grid-area: ico; }
    td.c-title { grid-area: title; font-size: 0.95rem; }
    td.c-id { grid-area: meta; font-size: 0.8rem; color: var(--muted); }
    td.c-loc { display: none; }
    .m-loc { display: inline-block; }
    td.c-size { grid-area: size; text-align: right; font-weight: 700; font-size: 0.85rem; }
    td.c-pin { grid-area: lock; text-align: right; }
    .toast { left: 12px; right: 12px; bottom: 12px; text-align: center; }
  }
</style>
</head>
<body>
<header>
  <div class="row" style="justify-content:space-between; flex:1 1 auto">
    <h1>🎮 PS4 App2USB Manager</h1>
    <button class="lang-btn" id="langBtn" onclick="toggleLang()">EN / DE</button>
  </div>
  <div class="row hdr-controls">
    <input id="ps4Ip" placeholder="PS4 IP (e.g. 192.168.2.179)" style="width:165px">
    <input id="ftpPort" type="number" value="2121" style="width:76px" title="FTP Port">
    <input id="binPort" type="number" value="9090" style="width:76px" title="BinLoader Port">
    <select id="usbMount"><option value="usb0">usb0</option><option value="usb1">usb1</option></select>
    <button id="btnDiscover" onclick="discover()">🔍 Find PS4</button>
    <button id="btnScan" class="primary" onclick="scanPs4()">🔄 Scan PS4</button>
  </div>
</header>

<div class="wrap">
  <div class="stats">
    <div class="card">
      <div class="muted" id="lblInt">Internal (INT)</div>
      <div class="stat-val" id="statInt">–</div>
    </div>
    <div class="card">
      <div class="muted" id="lblUsb">External (USB)</div>
      <div class="stat-val" id="statUsb">–</div>
    </div>
    <div class="card">
      <div class="muted" id="lblPlan">Selection Preview (Dry-Run)</div>
      <div class="stat-val" id="statPlan" style="font-size:1.05rem">–</div>
      <div class="bar-bg"><div class="bar-int" id="barInt"></div><div class="bar-usb" id="barUsb"></div></div>
    </div>
  </div>

  <div class="card progress-box" id="jobBox">
    <div class="row" style="justify-content:space-between">
      <strong id="jobMsg">Running...</strong>
      <span id="jobStats" class="muted"></span>
    </div>
    <div class="bar-bg" style="margin-top:8px"><div class="bar-usb" id="jobBar" style="width:0%"></div></div>
  </div>

  <div class="card row" style="justify-content:space-between">
    <div class="row" style="flex:1 1 auto">
      <input id="search" placeholder="Search title or CUSA..." oninput="render()" style="width:220px">
      <select id="filterLoc" onchange="render()">
        <option value="ALL" id="optAll">All locations</option>
        <option value="INT" id="optInt">Internal only (INT)</option>
        <option value="USB" id="optUsb">External only (USB)</option>
        <option value="ORPHAN" id="optOrphan">USB Leftovers only (!)</option>
      </select>
      <label class="row muted" style="gap:5px"><input type="checkbox" id="showHb" onchange="toggleHb()"> <span id="lblHb">Homebrew</span></label>
      <button id="btnSelAll" onclick="toggleAllVisible(true)">☑ Select All</button>
      <button id="btnDeselAll" onclick="toggleAllVisible(false)">☐ Deselect All</button>
    </div>
    <div class="row">
      <span class="muted" id="lblRule">Rule ≥</span>
      <input id="ruleGb" type="number" value="10" style="width:64px">
      <span class="muted">GB → USB</span>
      <button id="btnApplyRule" onclick="applySizeRule()">Apply</button>
      <label class="row muted" style="gap:5px"><input type="checkbox" id="modeMove" checked> <span id="lblModeMove">Opt-In (MODE_MOVE)</span></label>
    </div>
  </div>

  <div class="card row actions-bar" style="justify-content:space-between">
    <div class="row actions-bar" style="flex:1 1 auto">
      <button id="btnSaveIni" class="primary" onclick="saveIni()">💾 Save app2usb.ini</button>
      <button id="btnPayload" class="warn" onclick="triggerPayload()">🚀 Run Payload (Port 9090)</button>
      <button id="btnMoveBack" class="success" onclick="moveBack()">⬅️ Move USB → Internal</button>
      <span id="rpiBadge" class="badge b-int">RPI :12800 OFF (/data/pkg)</span>
    </div>
  </div>

  <div class="card progress-box" id="stagedBox" style="border-left-color:var(--green)">
    <div class="row" style="justify-content:space-between; align-items:flex-start">
      <div style="flex:1 1 320px">
        <strong id="stagedTitle">📦 Staged PKGs in /data/pkg/</strong>
        <div class="muted" id="stagedDesc" style="margin-top:4px"></div>
      </div>
      <div class="row" style="gap:8px; flex-wrap:wrap">
        <button class="danger" id="btnUninstallStaged" onclick="uninstallStaged()">🗑️ Uninstall old shortcuts (RPI)</button>
        <button class="warn" id="btnCleanStaged" onclick="cleanStaged()">🧹 Clean /data/pkg/</button>
      </div>
    </div>
  </div>

  <div class="card orphan-box" id="orphanBox">
    <div class="row" style="justify-content:space-between; align-items:flex-start">
      <div style="flex:1 1 320px">
        <strong id="orphanTitle">⚠️ USB Leftovers detected</strong>
        <div class="muted" id="orphanDesc" style="margin-top:4px"></div>
      </div>
      <button class="danger" id="btnOrphan" onclick="cleanOrphans()">🧹 Clean USB leftovers</button>
    </div>
  </div>

  <div class="card" style="overflow-x:auto; padding:0">
    <table>
      <thead>
        <tr>
          <th style="width:42px"><input type="checkbox" id="chkAll" onclick="toggleAllVisible(this.checked)"></th>
          <th style="width:52px" id="thIcon">Icon</th>
          <th id="thTitle" onclick="sortBy('title')">Title</th>
          <th id="thId" onclick="sortBy('title_id')">Title ID</th>
          <th id="thLoc" onclick="sortBy('location')">Location</th>
          <th id="thSize" onclick="sortBy('app_size')">Size</th>
          <th id="thLock">Lock</th>
        </tr>
      </thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const I18N = {
  en: {
    discover: '🔍 Find PS4', scan: '🔄 Scan PS4', lblInt: 'Internal (INT)', lblUsb: 'External (USB)',
    lblPlan: 'Selection Preview (Dry-Run)', searchPh: 'Search title or CUSA...',
    optAll: 'All locations', optInt: 'Internal only (INT)', optUsb: 'External only (USB)', optOrphan: 'USB Leftovers only (!)',
    selAll: '☑ Select All', deselAll: '☐ Deselect All',
    lblRule: 'Rule ≥', applyRule: 'Apply', lblModeMove: 'Opt-In (MODE_MOVE)',
    saveIni: '💾 Save app2usb.ini', triggerPayload: '🚀 Run Payload (Port 9090)', moveBack: '⬅️ Move USB → Internal',
    thIcon: 'Icon', thTitle: 'Title', thId: 'Title ID', thLoc: 'Location', thSize: 'Size', thLock: 'Lock',
    games: 'games', scanning: 'Scanning PS4 via FTP...', searchingLan: 'Searching LAN for PS4...',
    noPs4: 'No PS4 found. Please enter IP manually.', foundPs4: (ip, b) => `Found: ${ip} (${b})`,
    loaded: n => `${n} titles loaded.`, ruleApplied: gb => `Rule >= ${gb} GB applied.`,
    iniSaved: n => `app2usb.ini saved (${n} entries).`, payloadSent: b => `Payload (${b} bytes) sent! If nothing starts after "Payload received", launch ps4-app2usb.bin via Payload Guest.`,
    noneToMove: 'No USB games unchecked for moving back.',
    confirmMove: n => `Move ${n} games from USB back to Internal via FTP?`,
    confirmMoveOne: (title, gb) => `Move "${title}" (${gb} GB) from USB back to Internal via FTP?`,
    oneBackTip: 'Move only this game back to Internal',
    moveStarted: 'Move-back started!', orphanBtn: n => `🧹 Clean ${n} USB leftover folder(s)`,
    orphanTitle: n => `⚠️ ${n} USB leftover folder(s) detected`,
    orphanDesc: 'Empty folders or incomplete metadata (without .pkg) on USB from aborted App2USB runs or previous move-backs. These can cause App2USB to skip games. Cleanup safely deletes only empty folders & metadata (never .pkg files).',
    confirmOrphan: (n, ids) => `Do you really want to delete the ${n} incomplete/empty USB leftover folder(s)?\n\nSafety check: Only empty folders & metadata (no .pkg game files) will be removed.\n\nAffected IDs:\n${ids}`,
    orphanCleaned: n => `${n} leftover entries cleaned.`,
    rpiOn: 'RPI :12800 ON (1-Click Auto)', rpiOff: 'RPI :12800 OFF (Fallback: /data/pkg)',
    stagedTitle: (n, gb) => `📦 ${n} staged PKG(s) in /data/pkg/ (${gb} GB)`,
    stagedDesc: '1) Click "Uninstall old shortcuts" (with RPI open; saves & /data/pkg/ stay 100% safe)  •  2) On PS4: GoldHEN → Package Installer → Install All  •  3) Click "Clean /data/pkg/" to free space.',
    stagedBtn: '🧹 Clean /data/pkg/', confirmStaged: (n, list) => `Delete ${n} staged PKG file(s) from /data/pkg/?\n\n${list}`,
    stagedUninstallBtn: '🗑️ Uninstall old shortcuts (RPI)',
    confirmUninstallStaged: (n, ids) => `Uninstall ${n} old PS4 shortcut(s) via RPI?\n\nSafety check: Their .pkg files are safely stored in /data/pkg/ and save data is kept.\nAfterwards press "Install All" in GoldHEN Package Installer.\n\nIDs: ${ids}`,
    stagedUninstalled: n => `${n} old shortcut(s) uninstalled. Now run "Install All" in GoldHEN Package Installer!`,
    stagedCleaned: n => `${n} staged PKG(s) deleted.`,
    lockBadge: 'LOCKED', lockTip: 'Locked to Internal (click to unlock)', unlockTip: 'Lock to Internal (prevent moving)',
    orphanBadge: '! USB Leftover', orphanTip: 'Incomplete USB folder without .pkg (can block app2usb)'
  },
  de: {
    discover: '🔍 LAN suchen', scan: '🔄 PS4 auslesen', lblInt: 'Intern (INT)', lblUsb: 'Extern (USB)',
    lblPlan: 'Auswahl-Vorschau (Dry-Run)', searchPh: 'Spiel oder CUSA suchen...',
    optAll: 'Alle Orte', optInt: 'Nur Intern (INT)', optUsb: 'Nur Extern (USB)', optOrphan: 'Nur USB-Reste (!)',
    selAll: '☑ Alle wählen', deselAll: '☐ Alle abwählen',
    lblRule: 'Regel ≥', applyRule: 'Anwenden', lblModeMove: 'Opt-In (MODE_MOVE)',
    saveIni: '💾 app2usb.ini speichern', triggerPayload: '🚀 Payload starten (Port 9090)', moveBack: '⬅️ USB → Intern zurückholen',
    thIcon: 'Icon', thTitle: 'Titel', thId: 'Title ID', thLoc: 'Ort', thSize: 'Größe', thLock: 'Sperre',
    games: 'Spiele', scanning: 'Lese Spieleliste von PS4...', searchingLan: 'Suche PS4 im LAN...',
    noPs4: 'Keine PS4 gefunden. Bitte IP manuell eingeben.', foundPs4: (ip, b) => `Gefunden: ${ip} (${b})`,
    loaded: n => `${n} Titel eingelesen.`, ruleApplied: gb => `Regel >= ${gb} GB angewendet.`,
    iniSaved: n => `app2usb.ini gespeichert (${n} Einträge).`, payloadSent: b => `Payload (${b} Bytes) gesendet! Falls nach "Payload received" nichts startet, ps4-app2usb.bin über Payload Guest starten.`,
    noneToMove: 'Keine USB-Spiele zum Zurückholen abgewählt.',
    confirmMove: n => `${n} Spiele jetzt per FTP von USB zurück auf Intern verschieben?`,
    confirmMoveOne: (title, gb) => `"${title}" (${gb} GB) jetzt per FTP von USB zurück auf Intern verschieben?`,
    oneBackTip: 'Nur dieses eine Spiel zurück auf Intern holen',
    moveStarted: 'Rücktransfer gestartet!', orphanBtn: n => `🧹 ${n} USB-Reste bereinigen`,
    orphanTitle: n => `⚠️ ${n} verwaiste USB-Ordner erkannt`,
    orphanDesc: 'Leere Ordner oder unvollständige Metadaten (ohne .pkg) auf USB durch frühere App2USB-Abbrüche oder Rücktransfers. Diese können App2USB blockieren. Das Cleanup löscht sicher nur leere Ordner & Metadaten (niemals .pkg-Dateien).',
    confirmOrphan: (n, ids) => `Möchtest du diese ${n} unvollständigen/leeren USB-Ordner wirklich löschen?\n\nSicherheitscheck: Es werden nur leere Ordner & Metadaten entfernt (keine .pkg-Spieldateien).\n\nBetroffene IDs:\n${ids}`,
    orphanCleaned: n => `${n} Einträge bereinigt.`,
    rpiOn: 'RPI :12800 AN (1-Klick Auto)', rpiOff: 'RPI :12800 AUS (Fallback: /data/pkg)',
    stagedTitle: (n, gb) => `📦 ${n} bereitgestellte PKG(s) in /data/pkg/ (${gb} GB)`,
    stagedDesc: '1) "Alte Kacheln entfernen" klicken (RPI offen; Spielstände & /data/pkg/ bleiben 100 % heil)  •  2) PS4: GoldHEN → Package Installer → Install All  •  3) "/data/pkg/ aufräumen" klicken.',
    stagedBtn: '🧹 /data/pkg/ aufräumen', confirmStaged: (n, list) => `${n} bereitgestellte PKG-Datei(en) aus /data/pkg/ wirklich löschen?\n\n${list}`,
    stagedUninstallBtn: '🗑️ Alte Kacheln entfernen (RPI)',
    confirmUninstallStaged: (n, ids) => `${n} alte PS4-Kachel(n) über RPI deinstallieren?\n\nSicherheitscheck: Die echten .pkg-Dateien liegen sicher in /data/pkg/ und deine Spielstände bleiben erhalten.\nDanach einfach im GoldHEN Package Installer "Install All" drücken.\n\nIDs: ${ids}`,
    stagedUninstalled: n => `${n} alte Kachel(n) entfernt. Jetzt im GoldHEN Package Installer "Install All" starten!`,
    stagedCleaned: n => `${n} PKG(s) aus /data/pkg/ gelöscht.`,
    lockBadge: 'GESPERRT', lockTip: 'Auf Intern gesperrt (Klick zum Entsperren)', unlockTip: 'Auf Intern sperren (Schutz vor Verschieben)',
    orphanBadge: '! USB-Rest', orphanTip: 'Unvollständiger USB-Ordner ohne .pkg (kann app2usb blockieren)'
  }
};

let lang = localStorage.getItem('ps4_lang') || 'en';
const t = () => I18N[lang] || I18N.en;

function applyLang() {
  const L = t();
  document.documentElement.lang = lang;
  document.getElementById('langBtn').textContent = lang === 'en' ? '🌐 EN | de' : '🌐 DE | en';
  document.getElementById('btnDiscover').textContent = L.discover;
  document.getElementById('btnScan').textContent = L.scan;
  document.getElementById('lblInt').textContent = L.lblInt;
  document.getElementById('lblUsb').textContent = L.lblUsb;
  document.getElementById('lblPlan').textContent = L.lblPlan;
  document.getElementById('search').placeholder = L.searchPh;
  document.getElementById('optAll').textContent = L.optAll;
  document.getElementById('optInt').textContent = L.optInt;
  document.getElementById('optUsb').textContent = L.optUsb;
  document.getElementById('optOrphan').textContent = L.optOrphan;
  document.getElementById('btnSelAll').textContent = L.selAll;
  document.getElementById('btnDeselAll').textContent = L.deselAll;
  document.getElementById('lblRule').textContent = L.lblRule;
  document.getElementById('btnApplyRule').textContent = L.applyRule;
  document.getElementById('lblModeMove').textContent = L.lblModeMove;
  document.getElementById('btnSaveIni').textContent = L.saveIni;
  document.getElementById('btnPayload').textContent = L.triggerPayload;
  document.getElementById('btnMoveBack').textContent = L.moveBack;
  document.getElementById('thIcon').textContent = L.thIcon;
  document.getElementById('thTitle').textContent = L.thTitle;
  document.getElementById('thId').textContent = L.thId;
  document.getElementById('thLoc').textContent = L.thLoc;
  document.getElementById('thSize').textContent = L.thSize;
  document.getElementById('thLock').textContent = L.thLock;
}

function toggleLang() {
  lang = lang === 'en' ? 'de' : 'en';
  localStorage.setItem('ps4_lang', lang);
  applyLang();
  render();
}

let state = { config: {}, ini: { mode_move: true, title_ids: [] }, games: [], job: {} };
let desiredUsb = new Set();
let sortKey = 'app_size', sortAsc = false;
let pollTimer = null;

function toast(msg, isErr=false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.background = isErr ? '#b62324' : '#1f6feb';
  el.style.display = 'block';
  setTimeout(() => el.style.display = 'none', 4500);
}

async function api(url, method='GET', body=null) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Request failed');
  return data;
}

function loadStateIntoUI(data) {
  state = data;
  document.getElementById('ps4Ip').value = state.config.ps4_ip || '';
  document.getElementById('ftpPort').value = state.config.ftp_port || 2121;
  document.getElementById('binPort').value = state.config.binloader_port || 9090;
  document.getElementById('usbMount').value = state.config.usb_mount || 'usb0';
  document.getElementById('showHb').checked = !!state.config.show_homebrew;
  document.getElementById('modeMove').checked = !!state.ini.mode_move;

  const pinned = new Set(state.config.pinned_ids || []);
  desiredUsb = new Set();
  for (const g of state.games) {
    if (g.is_homebrew) continue;
    if ((g.location === 'USB' || state.ini.title_ids.includes(g.title_id)) && !pinned.has(g.title_id)) {
      desiredUsb.add(g.title_id);
    }
  }
  updateJobUI(state.job);
  render();
}

function updateJobUI(job) {
  const box = document.getElementById('jobBox');
  if (!job || (!job.running && !job.message)) { box.style.display = 'none'; return; }
  box.style.display = 'block';
  document.getElementById('jobMsg').textContent = job.message || '';
  document.getElementById('jobStats').textContent = job.running ? `${job.current_part} · ${job.pct}% · ${job.mb_s} MB/s` : '';
  document.getElementById('jobBar').style.width = `${job.pct || 0}%`;
  if (job.running && !pollTimer) {
    pollTimer = setInterval(async () => {
      const s = await api('/api/state');
      updateJobUI(s.job);
      if (!s.job.running) { clearInterval(pollTimer); pollTimer = null; loadStateIntoUI(s); }
    }, 1500);
  }
}

async function init() {
  applyLang();
  const data = await api('/api/state');
  loadStateIntoUI(data);
  if (data.config.ps4_ip && data.games.length === 0) {
    scanPs4();
  }
}

async function saveCfg() {
  await api('/api/config', 'POST', {
    ps4_ip: document.getElementById('ps4Ip').value.trim(),
    ftp_port: parseInt(document.getElementById('ftpPort').value, 10),
    binloader_port: parseInt(document.getElementById('binPort').value, 10),
    usb_mount: document.getElementById('usbMount').value,
    pinned_ids: state.config.pinned_ids || [],
    show_homebrew: document.getElementById('showHb').checked,
  });
}

async function discover() {
  try {
    toast(t().searchingLan);
    const res = await api('/api/discover', 'POST', { ftp_port: parseInt(document.getElementById('ftpPort').value, 10) });
    if (res.found.length === 0) return toast(t().noPs4, true);
    document.getElementById('ps4Ip').value = res.found[0].ip;
    toast(t().foundPs4(res.found[0].ip, res.found[0].banner));
    await saveCfg();
    await scanPs4();
  } catch (e) { toast(e.message, true); }
}

async function scanPs4() {
  try {
    await saveCfg();
    toast(t().scanning);
    const data = await api('/api/scan', 'POST');
    loadStateIntoUI(data);
    toast(t().loaded(data.games.length));
  } catch (e) { toast(e.message, true); }
}

function toggleHb() { saveCfg().then(render); }

function applySizeRule() {
  const minGb = parseFloat(document.getElementById('ruleGb').value) || 10;
  const pinned = new Set(state.config.pinned_ids || []);
  desiredUsb.clear();
  for (const g of state.games) {
    if (!g.is_homebrew && g.app_gb >= minGb && !pinned.has(g.title_id)) desiredUsb.add(g.title_id);
  }
  render();
  toast(t().ruleApplied(minGb));
}

function togglePin(tid) {
  const pinned = new Set(state.config.pinned_ids || []);
  if (pinned.has(tid)) pinned.delete(tid);
  else { pinned.add(tid); desiredUsb.delete(tid); }
  state.config.pinned_ids = Array.from(pinned).sort();
  saveCfg();
  render();
}

function toggleDesired(tid, checked) {
  const pinned = new Set(state.config.pinned_ids || []);
  if (pinned.has(tid)) return;
  if (checked) desiredUsb.add(tid); else desiredUsb.delete(tid);
  render();
}

function getVisibleGames() {
  const q = document.getElementById('search').value.trim().toLowerCase();
  const loc = document.getElementById('filterLoc').value;
  const showHb = document.getElementById('showHb').checked;
  return state.games.filter(g => {
    if (g.is_homebrew && !showHb) return false;
    if (loc === 'INT' && g.location !== 'INT') return false;
    if (loc === 'USB' && g.location !== 'USB') return false;
    if (loc === 'ORPHAN' && !g.has_orphan_usb) return false;
    if (q && !g.title.toLowerCase().includes(q) && !g.title_id.toLowerCase().includes(q)) return false;
    return true;
  }).sort((a, b) => {
    const va = a[sortKey], vb = b[sortKey];
    if (va < vb) return sortAsc ? -1 : 1;
    if (va > vb) return sortAsc ? 1 : -1;
    return 0;
  });
}

function toggleAllVisible(checked) {
  const pinned = new Set(state.config.pinned_ids || []);
  for (const g of getVisibleGames()) {
    if (g.is_homebrew || pinned.has(g.title_id)) continue;
    if (checked) desiredUsb.add(g.title_id); else desiredUsb.delete(g.title_id);
  }
  render();
}

function sortBy(k) {
  if (sortKey === k) sortAsc = !sortAsc; else { sortKey = k; sortAsc = false; }
  render();
}

function render() {
  const L = t();
  const pinned = new Set(state.config.pinned_ids || []);
  let intC=0, intB=0, usbC=0, usbB=0, toUsbC=0, toUsbB=0, toIntC=0, toIntB=0;
  const orphans = [];
  for (const g of state.games) {
    if (g.has_orphan_usb) orphans.push(g.title_id);
    if (g.is_homebrew) continue;
    if (g.location === 'INT') { intC++; intB += g.app_size; } else { usbC++; usbB += g.app_size; }
    const want = desiredUsb.has(g.title_id);
    if (want && g.location === 'INT') { toUsbC++; toUsbB += g.app_size; }
    if (!want && g.location === 'USB') { toIntC++; toIntB += g.app_size; }
  }
  const gb = b => (b / (1024**3)).toFixed(2);
  document.getElementById('statInt').textContent = `${intC} ${L.games} (${gb(intB)} GB)`;
  document.getElementById('statUsb').textContent = `${usbC} ${L.games} (${gb(usbB)} GB)`;
  document.getElementById('statPlan').textContent = `→ USB: ${toUsbC} (${gb(toUsbB)} GB) | → INT: ${toIntC} (${gb(toIntB)} GB)`;
  const tot = intB + usbB || 1;
  document.getElementById('barInt').style.width = `${(intB/tot*100).toFixed(1)}%`;
  document.getElementById('barUsb').style.width = `${(usbB/tot*100).toFixed(1)}%`;

  const rpiBadge = document.getElementById('rpiBadge');
  rpiBadge.textContent = state.rpi_online ? L.rpiOn : L.rpiOff;
  rpiBadge.className = 'badge ' + (state.rpi_online ? 'b-usb' : 'b-int');

  const staged = state.staged_pkgs || [];
  const stagedBox = document.getElementById('stagedBox');
  stagedBox.style.display = staged.length ? 'block' : 'none';
  if (staged.length) {
    const sgb = staged.reduce((a, x) => a + x.gb, 0).toFixed(2);
    document.getElementById('stagedTitle').textContent = L.stagedTitle(staged.length, sgb);
    document.getElementById('stagedDesc').textContent = L.stagedDesc;
    document.getElementById('btnCleanStaged').textContent = L.stagedBtn;
    const btnUni = document.getElementById('btnUninstallStaged');
    btnUni.textContent = L.stagedUninstallBtn;
    btnUni.style.display = state.rpi_online ? 'inline-block' : 'none';
  }

  const orphanBox = document.getElementById('orphanBox');
  orphanBox.style.display = orphans.length ? 'block' : 'none';
  if (orphans.length) {
    document.getElementById('orphanTitle').textContent = L.orphanTitle(orphans.length);
    document.getElementById('orphanDesc').textContent = L.orphanDesc;
    document.getElementById('btnOrphan').textContent = L.orphanBtn(orphans.length);
  }

  const tbody = document.getElementById('tbody');
  tbody.innerHTML = '';
  for (const g of getVisibleGames()) {
    const isPin = pinned.has(g.title_id);
    const want = desiredUsb.has(g.title_id);
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="c-chk"><input type="checkbox" ${want?'checked':''} ${isPin||g.is_homebrew?'disabled':''} onchange="toggleDesired('${g.title_id}', this.checked)"></td>
      <td class="c-ico"><img class="icon" loading="lazy" src="/api/icon/${g.title_id}" onerror="this.style.visibility='hidden'"></td>
      <td class="c-title">
        <strong>${g.title}</strong>
        ${isPin ? `<span class="badge b-pin">${L.lockBadge}</span>` : ''}
        ${g.has_orphan_usb ? `<span class="badge b-orp" title="${L.orphanTip}">${L.orphanBadge}</span>` : ''}
      </td>
      <td class="c-id"><code>${g.title_id}</code> <span class="muted">v${g.app_ver}</span> <span class="badge m-loc ${g.location==='INT'?'b-int':'b-usb'}">${g.location}</span></td>
      <td class="c-loc"><span class="badge ${g.location==='INT'?'b-int':'b-usb'}">${g.location}</span></td>
      <td class="c-size">${g.app_gb.toFixed(2)} GB</td>
      <td class="c-pin"><div class="cell-actions">${g.location==='USB'&&!g.is_homebrew?`<button class="btn-sm success" onclick="moveOneBack('${g.title_id}')" title="${L.oneBackTip}">⬅️ INT</button>`:''}<button class="btn-sm" onclick="togglePin('${g.title_id}')" title="${isPin?L.lockTip:L.unlockTip}">${isPin?'🔒':'🔓'}</button></div></td>
    `;
    tbody.appendChild(tr);
  }
}

async function saveIni() {
  try {
    const modeMove = document.getElementById('modeMove').checked;
    const res = await api('/api/apply-ini', 'POST', {
      mode_move: modeMove,
      desired_usb_ids: Array.from(desiredUsb),
    });
    toast(t().iniSaved(res.count));
  } catch (e) { toast(e.message, true); }
}

async function triggerPayload() {
  try {
    await saveIni();
    const res = await api('/api/trigger-payload', 'POST');
    toast(t().payloadSent(res.bytes));
  } catch (e) { toast(e.message, true); }
}

async function moveOneBack(tid) {
  const g = state.games.find(x => x.title_id === tid);
  if (!g) return;
  if (!confirm(t().confirmMoveOne(g.title, g.app_gb.toFixed(2)))) return;
  try {
    desiredUsb.delete(tid);
    render();
    await saveIni();
    const res = await api('/api/move-back', 'POST', { title_ids: [tid] });
    updateJobUI(res.job);
    toast(t().moveStarted);
  } catch (e) { toast(e.message, true); }
}

async function moveBack() {
  const toMove = state.games.filter(g => !g.is_homebrew && g.location === 'USB' && !desiredUsb.has(g.title_id)).map(g => g.title_id);
  if (toMove.length === 0) return toast(t().noneToMove, true);
  if (!confirm(t().confirmMove(toMove.length))) return;
  try {
    await saveIni();
    const res = await api('/api/move-back', 'POST', { title_ids: toMove });
    updateJobUI(res.job);
    toast(t().moveStarted);
  } catch (e) { toast(e.message, true); }
}

async function uninstallStaged() {
  const staged = state.staged_pkgs || [];
  const ids = Array.from(new Set(staged.map(x => x.name.split('_')[0]).filter(Boolean)));
  if (!ids.length) return;
  if (!confirm(t().confirmUninstallStaged(ids.length, ids.join(', ')))) return;
  try {
    const res = await api('/api/uninstall-staged', 'POST', { title_ids: ids });
    toast(t().stagedUninstalled(res.uninstalled.length));
    await scanPs4();
  } catch (e) { toast(e.message, true); }
}

async function cleanStaged() {
  const staged = state.staged_pkgs || [];
  if (!staged.length) return;
  const names = staged.map(x => x.name);
  if (!confirm(t().confirmStaged(names.length, names.join('\n')))) return;
  try {
    const res = await api('/api/clean-staged', 'POST', { filenames: names });
    toast(t().stagedCleaned(res.removed.length));
    await scanPs4();
  } catch (e) { toast(e.message, true); }
}

async function cleanOrphans() {
  const orphans = state.games.filter(g => g.has_orphan_usb).map(g => g.title_id);
  if (!orphans.length) return;
  if (!confirm(t().confirmOrphan(orphans.length, orphans.join(', ')))) return;
  try {
    const res = await api('/api/clean-orphans', 'POST', { title_ids: orphans });
    toast(t().orphanCleaned(res.removed.length));
    await scanPs4();
  } catch (e) { toast(e.message, true); }
}

init();
</script>
</body>
</html>
"""


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _parse_range(self, total_size: int) -> tuple[int, int, bool]:
            rng = self.headers.get("Range")
            if not rng or not rng.startswith("bytes="):
                return 0, total_size - 1, False
            spec = rng[6:].split(",")[0].strip()
            s_str, e_str = spec.split("-", 1)
            start = int(s_str) if s_str else 0
            end = int(e_str) if e_str else total_size - 1
            end = min(end, total_size - 1)
            return start, end, True

        def do_HEAD(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/usb-stream/"):
                token = parsed.path.split("/")[-1].strip()
                info = state.stream_map.get(token)
                if not info:
                    self.send_response(404)
                    self.end_headers()
                    return
                _ftp_path, total_size = info
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total_size))
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/usb-stream/"):
                token = parsed.path.split("/")[-1].strip()
                info = state.stream_map.get(token)
                if not info:
                    self.send_response(404)
                    self.end_headers()
                    return
                ftp_path, total_size = info
                start, end, is_partial = self._parse_range(total_size)
                remaining = end - start + 1
                self.send_response(206 if is_partial else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                if is_partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                self.send_header("Content-Length", str(remaining))
                self.end_headers()
                try:
                    with PS4FTPClient(state.cfg.ps4_ip, state.cfg.ftp_port, timeout=60.0, usb_mount=state.cfg.usb_mount) as ftp:
                        assert ftp.ftp is not None
                        sent_ref = [0]

                        def _cb(chunk: bytes) -> None:
                            left = remaining - sent_ref[0]
                            if left <= 0:
                                raise StopIteration()
                            piece = chunk[:left]
                            self.wfile.write(piece)
                            sent_ref[0] += len(piece)
                            if sent_ref[0] >= remaining:
                                raise StopIteration()

                        try:
                            ftp.ftp.retrbinary(
                                f"RETR {ftp_path}",
                                _cb,
                                blocksize=256 * 1024,
                                rest=start if start > 0 else None,
                            )
                        except StopIteration:
                            pass
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if parsed.path == "/":
                raw = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parsed.path == "/api/state":
                self._send_json(200, state.snapshot())
                return
            if parsed.path.startswith("/api/icon/"):
                tid = parsed.path.split("/")[-1].strip()
                icon = state.get_icon(tid)
                if icon:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(icon)))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    self.wfile.write(icon)
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                body = self._read_json()
                if parsed.path == "/api/config":
                    state.cfg.ps4_ip = str(body.get("ps4_ip", state.cfg.ps4_ip))
                    state.cfg.ftp_port = int(body.get("ftp_port", state.cfg.ftp_port))
                    state.cfg.binloader_port = int(body.get("binloader_port", state.cfg.binloader_port))
                    state.cfg.usb_mount = str(body.get("usb_mount", state.cfg.usb_mount))
                    state.cfg.pinned_ids = sorted(set(str(x) for x in body.get("pinned_ids", state.cfg.pinned_ids)))
                    state.cfg.show_homebrew = bool(body.get("show_homebrew", state.cfg.show_homebrew))
                    save_config(state.cfg)
                    self._send_json(200, {"ok": True})
                    return

                if parsed.path == "/api/discover":
                    port = int(body.get("ftp_port", state.cfg.ftp_port))
                    found = [{"ip": ip, "banner": banner} for ip, banner in discover_ps4_ftp(port=port)]
                    self._send_json(200, {"found": found})
                    return

                if parsed.path == "/api/scan":
                    self._send_json(200, state.scan())
                    return

                if parsed.path == "/api/apply-ini":
                    mode_move = bool(body.get("mode_move", True))
                    desired_usb = set(str(x) for x in body.get("desired_usb_ids", []))
                    state.ini.set_mode_move(mode_move)
                    if mode_move:
                        state.ini.title_ids = sorted(desired_usb)
                    else:
                        state.ini.title_ids = sorted(
                            g.title_id for g in state.games if not g.is_homebrew and g.title_id not in desired_usb
                        )
                    rendered = state.ini.render().encode("utf-8")
                    with PS4FTPClient(state.cfg.ps4_ip, state.cfg.ftp_port, usb_mount=state.cfg.usb_mount) as ftp:
                        ftp.write_bytes(state.cfg.ini_path, rendered)
                        verify = ftp.read_bytes(state.cfg.ini_path)
                        if verify != rendered:
                            raise RuntimeError("app2usb.ini Verifizierung fehlgeschlagen!")
                    self._send_json(200, {"ok": True, "count": len(state.ini.title_ids)})
                    return

                if parsed.path == "/api/trigger-payload":
                    sent = send_payload_binloader(state.cfg.ps4_ip, state.cfg.binloader_port, state.cfg.ftp_port)
                    self._send_json(200, {"ok": True, "bytes": sent})
                    return

                if parsed.path == "/api/move-back":
                    tids = [str(x) for x in body.get("title_ids", [])]
                    state.start_move_back(tids)
                    self._send_json(200, {"ok": True, "job": state.snapshot()["job"]})
                    return

                if parsed.path == "/api/uninstall-staged":
                    tids = [str(x).strip() for x in body.get("title_ids", []) if str(x).strip()]
                    if not is_rpi_online(state.cfg.ps4_ip):
                        raise RuntimeError("Remote Package Installer (Port 12800) is not running on PS4.")
                    uninstalled: list[str] = []
                    with PS4FTPClient(state.cfg.ps4_ip, state.cfg.ftp_port, usb_mount=state.cfg.usb_mount) as ftp:
                        staged_names = {x["name"] for x in ftp.list_staged_pkgs()}
                        for tid in tids:
                            # Safety guard: only uninstall if a matching staged base PKG is safely present in /data/pkg/
                            if not any(name.startswith(tid) and name.endswith(".pkg") for name in staged_names):
                                continue
                            ftp.unlink_usb_symlinks(tid)
                            rpi_uninstall_game(state.cfg.ps4_ip, tid)
                            uninstalled.append(tid)
                            time.sleep(0.5)
                    self._send_json(200, {"ok": True, "uninstalled": uninstalled})
                    return

                if parsed.path == "/api/clean-staged":
                    names = [str(x) for x in body.get("filenames", [])]
                    with PS4FTPClient(state.cfg.ps4_ip, state.cfg.ftp_port, usb_mount=state.cfg.usb_mount) as ftp:
                        removed = ftp.clean_staged_pkgs(names)
                    self._send_json(200, {"ok": True, "removed": removed})
                    return

                if parsed.path == "/api/clean-orphans":
                    tids = [str(x) for x in body.get("title_ids", [])]
                    with PS4FTPClient(state.cfg.ps4_ip, state.cfg.ftp_port, usb_mount=state.cfg.usb_mount) as ftp:
                        removed = ftp.clean_orphan_usb_folders(tids)
                    self._send_json(200, {"ok": True, "removed": removed})
                    return

                self._send_json(404, {"error": "Unknown endpoint"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    return Handler


def run_web_gui(cfg: AppConfig, bind_host: str = "0.0.0.0", port: int = 8765) -> None:
    """Start the local-network Web-GUI HTTP server."""
    state = AppState(cfg, server_port=port)
    server = ThreadingHTTPServer((bind_host, port), make_handler(state))
    print(f"PS4 App2USB Web-GUI laeuft auf http://{bind_host}:{port} (Strg+C zum Beenden)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")
    finally:
        server.server_close()
