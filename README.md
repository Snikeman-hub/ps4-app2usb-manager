# PS4 App2USB Manager

A lightweight, **zero-dependency Python 3.10+** tool for jailbroken PS4 consoles running **GoldHEN** to manage PS4 games between the **internal HDD (`INT`)** and an **external USB drive (`USB`)** in **both directions**.

---

## Screenshots

| Desktop Web-GUI (EN / DE) | Mobile View |
| :---: | :---: |
| ![Desktop Web-GUI](docs/screenshots/desktop.png) | <img src="docs/screenshots/mobile.png" width="260" alt="Mobile Web-GUI"> |

---

## Features

* **LAN-Accessible Web-GUI (EN / DE, mobile-friendly):**
  * Lists all installed games with **real titles** (`param.sfo`), version, size, and storage location (`INT` / `USB`)
  * Fetches and caches **game icons (`icon0.png`)** over FTP (throttled to max 2 concurrent connections + disk cache under `~/.cache/ps4-app2usb/icons/`)
  * **LAN Auto-Discovery:** Automatically finds your PS4 running GoldHEN FTP (`2121`)
  * **Opt-In (`MODE_MOVE`) & Opt-Out** toggle, **Select All / Deselect All**, search, location filter, and **size rules** (e.g. *"Move games ≥ 10 GB to USB, keep < 10 GB internal"*)
  * **🔒 Lock to Internal:** Lock favorite games so neither *Select All* nor size rules can mark them for USB
  * **Dry-Run preview:** Shows exact game counts and GB moving `→ USB` and `→ INT` before applying
  * **`app2usb.ini` editor** with read-back verification
  * **Bundled `ps4-app2usb.bin` & BinLoader (`Port 9090`):** Uploads `ps4-app2usb.bin` to `/data/payloads/` if missing and triggers it via BinLoader (with a fallback note for *Payload Guest*)
  * **Move Back (`USB → Internal`, automatic smart routing):**
    * **Packages `≤ 2 GiB` with Remote Package Installer (`Port 12800`):** Unlinks internal USB symlinks first (prevents OrbisOS from truncating the real USB `.pkg` to 0 bytes), streams PKGs directly over HTTP (`Range`-capable), and triggers native PS4 background installation automatically (saves kept).
    * **Packages `≥ 2 GiB` or without RPI (`/data/pkg/` staging):** Automatically stages base, patch, and DLC PKGs sequentially into `/data/pkg/` (0 `REST` offsets, 0 GB local disk space, USB files and saves untouched). Then follow the **3-step banner** in the Web-GUI:
      1. Click **`🗑️ Uninstall old shortcuts (RPI)`** (optional, requires RPI open — safely removes only old shortcuts whose `.pkg` is verified in `/data/pkg/`, keeps saves intact).
      2. On PS4: open **GoldHEN → Package Installer → Install All**.
      3. Click **`🧹 Clean /data/pkg/`** to free disk space.
  * **USB Leftover Cleanup:** Detects empty or incomplete metadata-only folders on `/mnt/usb0/PS4/` (without `.pkg`), explains them in a banner, and removes them safely after confirmation
* **Headless TUI (`curses`):**
  * Great over SSH or on headless servers
  * Navigate with arrow keys / `j` / `k`, toggle games with **Spacebar**, search with `/`, filter with `f`, lock with `p`, apply rules with `1`, confirm with `Enter`
* **CLI:** Scriptable commands (`discover`, `scan`, `sync-ini`, `move-back`, `clean-orphans`, `trigger-payload`)

---

## Architecture & File Layout

```text
ps4_app2usb_manager/
├── ps4_manager/
│   ├── sfo.py                 # Pure-Python PS4 param.sfo binary metadata parser
│   ├── config.py              # Config persistence (~/.config/ps4-app2usb/config.json) & LAN FTP auto-discovery
│   ├── ftp_client.py          # 64-bit FTP LIST scanner, icon fetcher, orphan cleaner & USB->INT streaming
│   ├── app2usb.py             # app2usb.ini parser/writer, dry-run planner & BinLoader (9090) sender
│   ├── gui_web.py             # Zero-dependency LAN Web-GUI server (HTTP API + responsive EN/DE UI)
│   ├── tui.py                 # Headless curses TUI with Spacebar multi-select
│   ├── cli.py                 # Scriptable CLI entry point
│   └── payloads/
│       └── ps4-app2usb.bin    # Bundled App2USB payload (auto-uploaded if missing on PS4)
├── tests/test_ps4_manager.py  # Automated unit test suite (unittest)
├── config.example.json        # Anonymized configuration template
├── Dockerfile & docker-compose.yml
├── CHANGELOG.md
└── pyproject.toml
```

---

## Prerequisites & Dependencies

* **Hardware & Peripherals:**
  * Jailbroken **PlayStation 4 / PS4 Pro** running **GoldHEN** (with FTP Server enabled).
  * External **exFAT** USB drive connected to `usb0` (or `usb1`) for `app2usb`.
  * Local network (LAN / Wi-Fi) between the host running this tool and the PS4.
* **System & Runtime Environment:**
  * **Host:** Any Linux, macOS, or Windows machine (or headless homelab Docker host such as LXC/Debian).
  * **Runtime:** **Python 3.10+** (standard library only, **no pip packages required**) **or** **Docker + Docker Compose** (`python:3.12-slim`).
  * **Display / GUI:** **None required** — runs completely headless (`gui` serves a web page; `tui` uses terminal `curses`).
* **External Services, Access & Config Paths (no API keys required):**
  * **PS4 GoldHEN FTP:** Anonymous login (`anonymous`/`anonymous`), default port `2121`.
  * **PS4 GoldHEN BinLoader (optional):** Raw TCP payload port `9090` (*GoldHEN → Server Settings → Enable BinLoader Server*); fallback: **Payload Guest** homebrew on PS4.
  * **Local persistence:** `~/.config/ps4-app2usb/config.json` (see `config.example.json`) and `~/.cache/ps4-app2usb/icons/` (in Docker mapped to `./data/config` and `./data/cache`).
* **Network & Ports:**
  * `TCP 8765` (inbound on host, **LAN-only** — do not expose publicly without authentication).
  * `TCP 2121` (outbound to PS4 FTP) and `TCP 9090` (outbound to PS4 BinLoader).
  * For Docker LAN Auto-Discovery (`discover`), `network_mode: host` is required so the container shares the host subnet.
* **Known Limitations:**
  * FTP cannot create POSIX symlinks on PS4, so **`INT → USB`** always requires running the `app2usb` payload on the console (`USB → INT` works purely via FTP).
  * Retail disc installations without `app.pkg` cannot be moved by `app2usb`.

---

## Quick Start (No `pip install` needed)

```bash
git clone https://github.com/Snikeman-hub/ps4-app2usb-manager.git
cd ps4-app2usb-manager

# 1. Start Web-GUI (reachable on your LAN at http://<host-ip>:8765)
python3 -m ps4_manager gui --host 0.0.0.0 --port 8765

# 2. Start Headless TUI (Spacebar multi-select)
python3 -m ps4_manager --ip 192.168.2.179 tui
```

Optionally install as a package (`pip install -e .`) to expose the `ps4-app2usb` command.

---

## Docker / Docker Compose (Recommended for Homelab)

Using `network_mode: host` enables Web-GUI (`Port 8765`), FTP streaming, and LAN Auto-Discovery out of the box:

```bash
docker compose up -d --build
```

Open `http://<server-ip>:8765` in your browser.  
You can also launch the headless TUI inside the running container:

```bash
docker exec -it ps4-app2usb-manager python3 -m ps4_manager tui
```

Config and cached icons are persisted in `./data/config` and `./data/cache`.

---

## CLI Examples

```bash
# Find PS4 running GoldHEN FTP on the local network
python3 -m ps4_manager discover

# List installed games with location (INT/USB) and size
python3 -m ps4_manager --ip 192.168.2.179 scan

# Update app2usb.ini (e.g. >= 10 GB to USB, keep specific IDs internal)
python3 -m ps4_manager --ip 192.168.2.179 sync-ini --min-gb 10 --exclude CUSA06997,CUSA10634,CUSA54714

# Move USB games smaller than 10 GB back to Internal via FTP
python3 -m ps4_manager --ip 192.168.2.179 move-back --max-gb 10

# Clean incomplete/empty USB metadata folders
python3 -m ps4_manager --ip 192.168.2.179 clean-orphans

# Send ps4-app2usb.bin via GoldHEN BinLoader (Port 9090)
python3 -m ps4_manager --ip 192.168.2.179 trigger-payload
```

---

## How It Works: Opt-In (`MODE_MOVE`) vs. Opt-Out, Lock & USB Leftovers

* **Opt-In (`MODE_MOVE` enabled – default):**  
  `app2usb.ini` acts as an **allowlist (whitelist)**. `app2usb` only moves titles listed in `app2usb.ini` (checked boxes in the UI). Newly installed games stay on Internal until you explicitly check them. Previously moved USB games remain checked so they stay in `app2usb.ini`.
* **Opt-Out (`MODE_MOVE` disabled / `//MODE_MOVE`):**  
  `app2usb.ini` acts as a **blocklist (ignore list)**. `app2usb` moves **all** games to USB **except** those listed in `app2usb.ini` (unchecked games).
* **Lock to Internal (`🔒`):**  
  Locked games always stay on Internal — their checkbox is disabled and neither *Select All* nor size rules (`Rule >= X GB`) can mark them for USB.
* **USB Leftovers (`! USB Leftover`):**  
  Empty or incomplete metadata-only folders (without `.pkg`) on `/mnt/usb0/PS4/` left over from aborted `app2usb` runs or previous move-backs. These can cause `app2usb` to skip games and can be safely removed via the cleanup button after confirmation (never deletes `.pkg` files).

---

## Technical Notes (GoldHEN)

* **4 GB `SIZE` Overflow in GoldHEN FTP:** GoldHEN's FTP `SIZE` command uses a 32-bit unsigned integer (`uint32_t`) and wraps at 4 GB. This tool uses 64-bit `LIST` parsing for all file size checks and verifications.
* **2 GiB `REST` Overflow in GoldHEN FTP v2.2:** GoldHEN FTP `v2.2` fails with `550 File unavailable` on `RETR` after `REST >= 0x80000000` (signed 32-bit overflow). Because Remote Package Installer (`FLTZ00003`) requires HTTP `Range` (`206 Partial Content`), packages `>= 2 GiB` are automatically routed through sequential `/data/pkg/` staging instead.
* **Symlink Safety on Uninstall (`CE-30012-6` / 0-byte fix):** Direct FTP overwrite of `/user/app/<ID>/app.pkg` fails to boot with `CE-30012-6` on OrbisOS. In RPI mode, internal USB symlinks are always unlinked via FTP **before** calling `uninstall_game` so OrbisOS cannot truncate the real `.pkg` on USB to 0 bytes.
* **BinLoader (`Port 9090`):** On some firmware/GoldHEN builds, raw `.bin` payloads sent via BinLoader may show *"Payload received"* without executing. If that happens, run `ps4-app2usb.bin` directly via **Payload Guest** on your PS4.

---

## Tests

```bash
python3 -m unittest discover -s tests -v
```
