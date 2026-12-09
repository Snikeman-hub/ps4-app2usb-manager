"""Headless curses TUI with Spacebar multi-select for PS4 App2USB Manager."""

from __future__ import annotations

import curses
from typing import Optional

from .app2usb import App2USBIni, build_migration_plan, send_payload_binloader
from .config import AppConfig, save_config
from .ftp_client import GameInfo, PS4FTPClient


FILTERS = ("ALL", "INT", "USB", "<10GB", ">=10GB")


def _filter_games(games: list[GameInfo], mode: str, query: str, show_hb: bool) -> list[GameInfo]:
    q = query.strip().lower()
    out: list[GameInfo] = []
    for g in games:
        if g.is_homebrew and not show_hb:
            continue
        if mode == "INT" and g.location != "INT":
            continue
        elif mode == "USB" and g.location != "USB":
            continue
        elif mode == "<10GB" and g.app_gb >= 10.0:
            continue
        elif mode == ">=10GB" and g.app_gb < 10.0:
            continue
        if q and q not in g.title.lower() and q not in g.title_id.lower():
            continue
        out.append(g)
    return out


def _prompt_input(stdscr, prompt: str, initial: str = "") -> str:
    h, w = stdscr.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    stdscr.attron(curses.A_REVERSE)
    stdscr.addstr(h - 1, 0, " " * (w - 1))
    stdscr.addstr(h - 1, 0, f"{prompt}{initial}"[: w - 2])
    stdscr.attroff(curses.A_REVERSE)
    stdscr.refresh()
    val = stdscr.getstr(h - 1, min(len(prompt) + len(initial), w - 2), 64).decode("utf-8", errors="replace")
    curses.noecho()
    curses.curs_set(0)
    return val if val else initial


def run_tui(cfg: AppConfig) -> None:
    """Launch interactive curses TUI."""
    with PS4FTPClient(cfg.ps4_ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
        games = sorted(ftp.scan_games(include_patches_dlc=False), key=lambda g: g.app_size, reverse=True)
        try:
            ini_text = ftp.read_bytes(cfg.ini_path).decode("utf-8", errors="replace")
            ini = App2USBIni.parse(ini_text)
        except Exception:
            ini = App2USBIni.parse("")

    desired_usb: set[str] = {g.title_id for g in games if g.location == "USB"} | set(ini.title_ids)
    pinned: set[str] = set(cfg.pinned_ids)
    desired_usb -= pinned

    def _curses_main(stdscr) -> None:
        nonlocal games, ini, desired_usb, pinned
        curses.curs_set(0)
        curses.use_default_colors()
        if curses.has_colors():
            curses.init_pair(1, curses.COLOR_GREEN, -1)
            curses.init_pair(2, curses.COLOR_CYAN, -1)
            curses.init_pair(3, curses.COLOR_YELLOW, -1)
            curses.init_pair(4, curses.COLOR_RED, -1)

        idx = 0
        scroll = 0
        filter_idx = 0
        query = ""
        show_hb = cfg.show_homebrew
        status_msg = "Leertaste: Ziel USB/INT umschalten | /: Suche | f: Filter | p: Pin | 1: >=10GB->USB | Enter: Ausfuehren | q: Beenden"

        while True:
            stdscr.erase()
            h, w = stdscr.getmaxyx()
            filtered = _filter_games(games, FILTERS[filter_idx], query, show_hb)
            if idx >= len(filtered):
                idx = max(0, len(filtered) - 1)

            plan = build_migration_plan(games, desired_usb)
            header = (
                f" PS4 App2USB TUI ({cfg.ps4_ip}) | Filter: {FILTERS[filter_idx]} | Suche: '{query or '-'}' "
                f"| ->USB: {len(plan.to_usb)} ({plan.to_usb_bytes/(1024**3):.1f}GB) "
                f"| ->INT: {len(plan.to_internal)} ({plan.to_internal_bytes/(1024**3):.1f}GB) "
            )
            stdscr.attron(curses.A_REVERSE)
            stdscr.addstr(0, 0, header[: w - 1].ljust(w - 1))
            stdscr.attroff(curses.A_REVERSE)

            col_hdr = " [USB] Title ID   | Ist |  Groesse | Titel"
            stdscr.addstr(1, 0, col_hdr[: w - 1], curses.A_BOLD)

            list_h = max(1, h - 4)
            if idx < scroll:
                scroll = idx
            elif idx >= scroll + list_h:
                scroll = idx - list_h + 1

            for row in range(list_h):
                item_i = scroll + row
                if item_i >= len(filtered):
                    break
                g = filtered[item_i]
                want_usb = g.title_id in desired_usb
                mark = "[x]" if want_usb else "[ ]"
                pin_tag = "*" if g.title_id in pinned else " "
                orphan_tag = "!" if g.has_orphan_usb else " "
                line = f" {mark}{pin_tag}{g.title_id:9s} | {g.location} | {g.app_gb:5.2f} GB |{orphan_tag}{g.title}"
                attr = curses.A_REVERSE if item_i == idx else curses.A_NORMAL
                if item_i != idx and curses.has_colors():
                    if g.title_id in pinned:
                        attr = curses.color_pair(3)
                    elif want_usb and g.location == "INT":
                        attr = curses.color_pair(2)
                    elif not want_usb and g.location == "USB":
                        attr = curses.color_pair(1)
                stdscr.addstr(2 + row, 0, line[: w - 1], attr)

            stdscr.attron(curses.A_REVERSE)
            stdscr.addstr(h - 2, 0, status_msg[: w - 1].ljust(w - 1))
            stdscr.attroff(curses.A_REVERSE)
            stdscr.addstr(h - 1, 0, " [Space] An/Abwaehlen  [1] >=10GB->USB  [m] Opt-In/Out  [h] Homebrew  [Enter] Uebernehmen  [q] Ende"[: w - 1])
            stdscr.refresh()

            ch = stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_UP, ord("k")):
                idx = max(0, idx - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                idx = min(max(0, len(filtered) - 1), idx + 1)
            elif ch == curses.KEY_PPAGE:
                idx = max(0, idx - list_h)
            elif ch == curses.KEY_NPAGE:
                idx = min(max(0, len(filtered) - 1), idx + list_h)
            elif ch == ord(" "):
                if filtered:
                    tid = filtered[idx].title_id
                    if tid in pinned:
                        status_msg = f"{tid} ist gepinnt (p zum Loesen)."
                    elif tid in desired_usb:
                        desired_usb.remove(tid)
                    else:
                        desired_usb.add(tid)
            elif ch == ord("p"):
                if filtered:
                    tid = filtered[idx].title_id
                    if tid in pinned:
                        pinned.remove(tid)
                        status_msg = f"Pin entfernt: {tid}"
                    else:
                        pinned.add(tid)
                        desired_usb.discard(tid)
                        status_msg = f"Gepinnt (bleibt INT): {tid}"
                    cfg.pinned_ids = sorted(pinned)
                    save_config(cfg)
            elif ch == ord("f"):
                filter_idx = (filter_idx + 1) % len(FILTERS)
                idx = 0
                scroll = 0
            elif ch == ord("/"):
                query = _prompt_input(stdscr, "Suche (leer=alle): ")
                idx = 0
                scroll = 0
            elif ch == ord("h"):
                show_hb = not show_hb
                cfg.show_homebrew = show_hb
                save_config(cfg)
            elif ch == ord("1"):
                desired_usb = {
                    g.title_id
                    for g in games
                    if not g.is_homebrew and g.app_gb >= 10.0 and g.title_id not in pinned
                }
                status_msg = "Regel angewendet: >= 10 GB -> USB, < 10 GB & Pins -> INT"
            elif ch == ord("m"):
                ini.set_mode_move(not ini.mode_move)
                status_msg = f"app2usb.ini Modus: {'Opt-In (MODE_MOVE)' if ini.mode_move else 'Opt-Out (Ignore-Liste)'}"
            elif ch in (10, 13, curses.KEY_ENTER):
                # Confirmation screen
                stdscr.erase()
                stdscr.addstr(0, 0, "=== Dry-Run Zusammenfassung ===", curses.A_BOLD)
                stdscr.addstr(2, 0, f"INI-Modus: {'MODE_MOVE (Opt-in)' if ini.mode_move else 'Ignore-Liste (Opt-out)'}")
                stdscr.addstr(3, 0, f"Neu INT -> USB (ueber app2usb): {len(plan.to_usb)} Spiele ({plan.to_usb_bytes/(1024**3):.2f} GB)")
                stdscr.addstr(4, 0, f"Neu USB -> INT (per FTP zurueck): {len(plan.to_internal)} Spiele ({plan.to_internal_bytes/(1024**3):.2f} GB)")
                stdscr.addstr(6, 0, "[w] Nur app2usb.ini schreiben")
                stdscr.addstr(7, 0, "[b] app2usb.ini schreiben + USB->INT jetzt zurueckholen")
                stdscr.addstr(8, 0, "[t] app2usb.ini schreiben + ps4-app2usb.bin per BinLoader (9090) starten")
                stdscr.addstr(10, 0, "[Abbrechen: beliebige andere Taste]")
                stdscr.refresh()
                action = stdscr.getch()
                if action in (ord("w"), ord("b"), ord("t")):
                    with PS4FTPClient(cfg.ps4_ip, cfg.ftp_port, usb_mount=cfg.usb_mount) as ftp:
                        if ini.mode_move:
                            ini.title_ids = sorted(desired_usb)
                        else:
                            ini.title_ids = sorted(
                                g.title_id for g in games if not g.is_homebrew and g.title_id not in desired_usb
                            )
                        ftp.write_bytes(cfg.ini_path, ini.render().encode("utf-8"))
                        status_msg = f"app2usb.ini gespeichert ({len(ini.title_ids)} Eintraege)."

                        if action == ord("b") and plan.to_internal:
                            for i, g in enumerate(plan.to_internal, 1):
                                stdscr.addstr(12, 0, f"[{i}/{len(plan.to_internal)}] Hole {g.title_id} ({g.title}) zurueck...".ljust(w - 1))
                                stdscr.refresh()

                                def _prog(part: str, done: int, tot: int, mbs: float) -> None:
                                    pct = (done / tot * 100) if tot else 0
                                    stdscr.addstr(13, 0, f"  {part}: {pct:5.1f}% ({mbs:.1f} MB/s)".ljust(w - 1))
                                    stdscr.refresh()

                                ftp.move_game_to_internal(g.title_id, progress_cb=_prog)
                            games = sorted(ftp.scan_games(include_patches_dlc=False), key=lambda g: g.app_size, reverse=True)
                            status_msg = f"Fertig: {len(plan.to_internal)} Spiele nach INT geholt + INI aktualisiert."
                        elif action == ord("t"):
                            try:
                                sent = send_payload_binloader(cfg.ps4_ip, cfg.binloader_port, cfg.ftp_port)
                                status_msg = f"INI gespeichert & Payload ({sent} Bytes) an Port {cfg.binloader_port} gesendet!"
                            except Exception as exc:
                                status_msg = f"INI gespeichert, aber BinLoader Fehler: {exc} (Payload Guest nutzen)"

    curses.wrapper(_curses_main)
