"""CLI entry point for PS4 App2USB Manager."""

from __future__ import annotations

import argparse
import sys

from .app2usb import App2USBIni, send_payload_binloader
from .config import AppConfig, discover_ps4_ftp, load_config, save_config
from .ftp_client import PS4FTPClient
from .gui_web import run_web_gui
from .tui import run_tui


def _resolve_ip(cfg: AppConfig, ip_arg: str | None) -> str:
    if ip_arg:
        cfg.ps4_ip = ip_arg
        save_config(cfg)
        return ip_arg
    if cfg.ps4_ip:
        return cfg.ps4_ip
    found = discover_ps4_ftp(port=cfg.ftp_port)
    if found:
        cfg.ps4_ip = found[0][0]
        save_config(cfg)
        print(f"PS4 automatisch gefunden: {cfg.ps4_ip} ({found[0][1]})")
        return cfg.ps4_ip
    raise SystemExit("Keine PS4-IP angegeben und keine PS4 im LAN gefunden. Bitte --ip angeben.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ps4-app2usb", description="PS4 App2USB Manager (Web-GUI, TUI & CLI)")
    parser.add_argument("--ip", help="PS4 IP-Adresse (z. B. 192.168.2.164)")
    parser.add_argument("--ftp-port", type=int, help="GoldHEN FTP Port (Standard: 2121)")
    parser.add_argument("--usb", choices=["usb0", "usb1"], help="USB Mount-Punkt (Standard: usb0)")

    sub = parser.add_subparsers(dest="cmd")

    p_gui = sub.add_parser("gui", help="Web-GUI im Heimnetz starten")
    p_gui.add_argument("--host", default="0.0.0.0", help="Bind-Adresse (Standard: 0.0.0.0)")
    p_gui.add_argument("--port", type=int, default=8765, help="HTTP Port (Standard: 8765)")

    sub.add_parser("tui", help="Interaktive Headless-TUI mit Leertasten-Auswahl starten")
    sub.add_parser("discover", help="PS4 GoldHEN FTP im lokalen Netz suchen")

    p_scan = sub.add_parser("scan", help="Installierte Spiele und Speicherort anzeigen")
    p_scan.add_argument("--homebrew", action="store_true", help="Auch Homebrew/Tools anzeigen")

    p_sync = sub.add_parser("sync-ini", help="app2usb.ini anhand Groessenschwelle aktualisieren")
    p_sync.add_argument("--min-gb", type=float, default=10.0, help="Mindestgroesse in GB fuer USB (Standard: 10)")
    p_sync.add_argument("--exclude", default="", help="Komma-getrennte Title IDs, die intern bleiben")
    p_sync.add_argument("--opt-out", action="store_true", help="Ignore-Liste statt MODE_MOVE schreiben")
    p_sync.add_argument("--send-payload", action="store_true", help="Danach ps4-app2usb.bin via BinLoader senden")

    p_back = sub.add_parser("move-back", help="USB-Spiele unterhalb einer Groesse auf Intern zurueckholen")
    p_back.add_argument("--max-gb", type=float, default=10.0, help="Alle USB-Spiele unter X GB zurueckholen")
    p_back.add_argument("--yes", action="store_true", help="Ohne Rueckfrage starten")

    sub.add_parser("clean-orphans", help="Verwaiste USB-Metadaten-Ordner (ohne .pkg) bereinigen")
    sub.add_parser("trigger-payload", help="ps4-app2usb.bin per GoldHEN BinLoader (Port 9090) senden")

    args = parser.parse_args(argv)
    cfg = load_config()
    if args.ftp_port:
        cfg.ftp_port = args.ftp_port
    if args.usb:
        cfg.usb_mount = args.usb
    if args.ip:
        cfg.ps4_ip = args.ip
        save_config(cfg)

    cmd = args.cmd or "gui"

    if cmd == "discover":
        found = discover_ps4_ftp(port=cfg.ftp_port)
        if not found:
            print("Keine PS4 gefunden.")
            return 1
        for ip, banner in found:
            print(f"{ip}:{cfg.ftp_port} -> {banner}")
        return 0

    if cmd == "gui":
        run_web_gui(cfg, bind_host=args.host, port=args.port)
        return 0

    ip = _resolve_ip(cfg, args.ip)

    if cmd == "tui":
        run_tui(cfg)
        return 0

    if cmd == "scan":
        with PS4FTPClient(ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
            games = sorted(ftp.scan_games(), key=lambda g: g.app_size, reverse=True)
        for g in games:
            if g.is_homebrew and not args.homebrew:
                continue
            orp = " [!USB-Rest]" if g.has_orphan_usb else ""
            print(f"{g.title_id:10s} | {g.location} | {g.app_gb:6.2f} GB | {g.title}{orp}")
        return 0

    if cmd == "sync-ini":
        excludes = set(cfg.pinned_ids) | {x.strip() for x in args.exclude.split(",") if x.strip()}
        with PS4FTPClient(ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
            games = ftp.scan_games()
            try:
                ini = App2USBIni.parse(ftp.read_bytes(cfg.ini_path).decode("utf-8", errors="replace"))
            except Exception:
                ini = App2USBIni.parse("")
            ini.set_mode_move(not args.opt_out)
            usb_ids = {g.title_id for g in games if not g.is_homebrew and g.app_gb >= args.min_gb and g.title_id not in excludes}
            if ini.mode_move:
                ini.title_ids = sorted(usb_ids)
            else:
                ini.title_ids = sorted(g.title_id for g in games if not g.is_homebrew and g.title_id not in usb_ids)
            ftp.write_bytes(cfg.ini_path, ini.render().encode("utf-8"))
        print(f"app2usb.ini aktualisiert: {len(ini.title_ids)} Eintraege ({'MODE_MOVE' if ini.mode_move else 'Opt-Out'}).")
        if args.send_payload:
            sent = send_payload_binloader(ip, cfg.binloader_port, cfg.ftp_port)
            print(f"Payload ({sent} Bytes) an {ip}:{cfg.binloader_port} gesendet.")
        return 0

    if cmd == "move-back":
        with PS4FTPClient(ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
            games = [g for g in ftp.scan_games() if not g.is_homebrew and g.location == "USB" and g.app_gb < args.max_gb]
            if not games:
                print(f"Keine USB-Spiele unter {args.max_gb} GB gefunden.")
                return 0
            for g in games:
                print(f"  {g.title_id} | {g.app_gb:5.2f} GB | {g.title}")
            if not args.yes:
                ans = input(f"{len(games)} Spiele jetzt auf Intern zurueckholen? [y/N] ").strip().lower()
                if ans != "y":
                    return 0
            for idx, g in enumerate(games, 1):
                print(f"[{idx}/{len(games)}] {g.title_id} ({g.title})...", flush=True)
                ftp.move_game_to_internal(g.title_id)
        print("Fertig!")
        return 0

    if cmd == "clean-orphans":
        with PS4FTPClient(ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
            orphans = [g.title_id for g in ftp.scan_games() if g.has_orphan_usb]
            if not orphans:
                print("Keine verwaisten USB-Ordner gefunden.")
                return 0
            removed = ftp.clean_orphan_usb_folders(orphans)
            print(f"Bereinigt ({len(removed)} Pfade) fuer: {', '.join(orphans)}")
        return 0

    if cmd == "trigger-payload":
        sent = send_payload_binloader(ip, cfg.binloader_port, cfg.ftp_port)
        print(f"Payload ({sent} Bytes) an {ip}:{cfg.binloader_port} gesendet.")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
