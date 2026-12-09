"""Unit tests for PS4 App2USB Manager."""

from __future__ import annotations

import json
import struct
import threading
import unittest
from http.server import HTTPServer
from urllib.request import Request, urlopen

from ps4_manager.app2usb import App2USBIni, build_migration_plan
from ps4_manager.config import AppConfig
from ps4_manager.ftp_client import GameInfo, parse_list_line
from ps4_manager.gui_web import AppState, make_handler
from ps4_manager.sfo import parse_sfo


def _build_sfo(entries: dict[str, str | int]) -> bytes:
    keys = b""
    data = b""
    index = b""
    for k, v in entries.items():
        k_off = len(keys)
        keys += k.encode("utf-8") + b"\x00"
        d_off = len(data)
        if isinstance(v, int):
            fmt = 0x0404
            val_b = struct.pack("<I", v)
            length = 4
            max_len = 4
        else:
            fmt = 0x0204
            val_b = v.encode("utf-8") + b"\x00"
            length = len(val_b)
            max_len = length
        data += val_b
        index += struct.pack("<HHIII", k_off, fmt, length, max_len, d_off)

    key_table_start = 20 + len(index)
    # align to 4 bytes
    pad = (4 - (len(keys) % 4)) % 4
    keys += b"\x00" * pad
    data_table_start = key_table_start + len(keys)
    header = struct.pack("<4sIIII", b"\x00PSF", 0x0101, key_table_start, data_table_start, len(entries))
    return header + index + keys + data


class TestPS4Manager(unittest.TestCase):
    def test_parse_sfo(self) -> None:
        blob = _build_sfo({"TITLE": "YAKUZA KIWAMI 2", "TITLE_ID": "CUSA10634", "APP_VER": "01.04", "PARENTAL_LEVEL": 9})
        parsed = parse_sfo(blob)
        self.assertEqual(parsed["TITLE"], "YAKUZA KIWAMI 2")
        self.assertEqual(parsed["TITLE_ID"], "CUSA10634")
        self.assertEqual(parsed["APP_VER"], "01.04")
        self.assertEqual(parsed["PARENTAL_LEVEL"], 9)
        self.assertEqual(parse_sfo(b"BAD!"), {})

    def test_parse_list_line_64bit(self) -> None:
        int_line = "-rwxrwx--- 1 0 0 100432871424 Nov 30 2026 app.pkg"
        e1 = parse_list_line(int_line)
        self.assertIsNotNone(e1)
        assert e1 is not None
        self.assertEqual(e1.size, 100432871424)
        self.assertFalse(e1.is_usb)
        self.assertFalse(e1.is_dir)

        usb_line = "-rwxrwxrwx 1 -1 -1 84822917120 Nov 25 2026 app.pkg"
        e2 = parse_list_line(usb_line)
        self.assertIsNotNone(e2)
        assert e2 is not None
        self.assertTrue(e2.is_usb)
        self.assertEqual(e2.size, 84822917120)

        self.assertIsNone(parse_list_line("drwxrwx--- 2 0 0 512 Nov 30 2026 ."))

    def test_app2usb_ini_roundtrip(self) -> None:
        sample = "MOUNT_POINT=0\r\nCHECK_USB\r\nMOVE_DLC\r\nMODE_MOVE\r\n\r\nCUSA00018\r\nCUSA24769\r\n"
        ini = App2USBIni.parse(sample)
        self.assertTrue(ini.mode_move)
        self.assertEqual(ini.title_ids, ["CUSA00018", "CUSA24769"])
        ini.set_mode_move(False)
        self.assertFalse(ini.mode_move)
        rendered = ini.render()
        self.assertIn("//MODE_MOVE", rendered)
        self.assertIn("CUSA00018", rendered)

    def test_migration_plan(self) -> None:
        games = [
            GameInfo("CUSA00001", "Big Int", "01.00", "gd", "INT", 20 * 1024**3),
            GameInfo("CUSA00002", "Small Usb", "01.00", "gd", "USB", 2 * 1024**3),
            GameInfo("APOL00004", "Apollo", "01.00", "gde", "INT", 20 * 1024**2, is_homebrew=True),
        ]
        plan = build_migration_plan(games, {"CUSA00001"})
        self.assertEqual([g.title_id for g in plan.to_usb], ["CUSA00001"])
        self.assertEqual([g.title_id for g in plan.to_internal], ["CUSA00002"])
        self.assertEqual(plan.to_usb_bytes, 20 * 1024**3)
        self.assertEqual(plan.to_internal_bytes, 2 * 1024**3)

    def test_web_gui_endpoints(self) -> None:
        cfg = AppConfig(ps4_ip="192.168.2.164")
        state = AppState(cfg)
        state.games = [GameInfo("CUSA06997", "YAKUZA KIWAMI", "01.09", "gp", "INT", 18 * 1024**3)]
        server = HTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/") as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b"PS4 App2USB Manager", r.read())
            with urlopen(f"http://127.0.0.1:{port}/api/state") as r:
                data = json.loads(r.read().decode())
                self.assertEqual(data["games"][0]["title_id"], "CUSA06997")
            req = Request(
                f"http://127.0.0.1:{port}/api/config",
                data=json.dumps({"ps4_ip": "192.168.2.164", "pinned_ids": ["CUSA06997"]}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req) as r:
                self.assertEqual(json.loads(r.read().decode())["ok"], True)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
