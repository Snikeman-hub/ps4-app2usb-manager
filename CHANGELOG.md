# Changelog

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/).

## [v1.3.0] - 2026-12-22
### Added
- **Batch uninstall for staged games (`🗑️ Uninstall old shortcuts (RPI)`):** Safety-guarded endpoint `/api/uninstall-staged` + button in the `/data/pkg/` banner (shown when RPI `12800` is online). Only uninstalls old PS4 shortcuts if their real `.pkg` is safely present in `/data/pkg/` (unlinks USB symlinks first, keeps save data intact).
- Clear **3-step workflow** directly inside the `/data/pkg/` Web-GUI banner (EN/DE) and `README.md`.

## [v1.2.4] - 2026-12-22
### Fixed
- **Auto-route `USB → Internal` by file size:** RPI (`Port 12800`) requires HTTP `Range` (`206 Partial Content`), while GoldHEN FTP `v2.2` overflows signed 32-bit `REST` at `2 GiB` (`0x80000000`). Restored `Accept-Ranges: bytes` + `206` for packages `<= 2 GiB`, and automatically stage packages `>= 2 GiB` sequentially into `/data/pkg/` (zero `REST`, zero local disk space).

## [v1.2.3] - 2026-12-22
### Fixed
- **Bypass GoldHEN FTP v2.2 2 GiB `REST` overflow (`0x80000000`):** `/api/usb-stream/` now advertises `Accept-Ranges: none` and streams sequentially from byte 0 (`512 KiB` chunks) instead of issuing FTP `REST` offsets > 2 GiB (which failed with `550 File unavailable` / PS4 error `0x8099002C`).

## [v1.2.2] - 2026-12-22
### Fixed
- Poll `rpi_is_exists()` after `rpi_uninstall_game()` and retry `/api/install` up to 3 times (3s delay) so OrbisOS finishes unregistering the game before native installation begins.

## [v1.2.1] - 2026-12-21
### Fixed
- **Critical RPI safety fix:** Unlink internal USB symlinks (`/user/app/<ID>/app.pkg`, `patch.pkg`, `ac.pkg`) via FTP **before** calling `rpi_uninstall_game`, preventing OrbisOS `SceAppInstUtil` from truncating the real `.pkg` on USB to 0 bytes.
- Ignore 0-byte `.pkg` files in `find_usb_pkg_paths()`.

## [v1.2.0] - 2026-12-21
### Fixed
- **CE-30012-6 fix for `USB → Internal` move-back:** Direct FTP overwrite of `/user/app/<ID>/app.pkg` fails to boot on OrbisOS (`CE-30012-6`). Replaced with two clean, native PS4 installation paths.

### Added
- **Automatic Remote Package Installer (`Port 12800`) mode (`rpi.py`):** If RPI (`FLTZ00003`) is open on the PS4, streams USB `.pkg` files (base + patch + DLC) directly over HTTP (`/api/usb-stream/...` with `Range` support) and triggers native PS4 background installation automatically.
- **Zero-setup `/data/pkg/` fallback:** If RPI is not running, safely stages base + patch + DLC PKGs into `/data/pkg/` (keeping USB files and save data intact) for installation via GoldHEN Package Installer, plus a `🧹 Clean /data/pkg/` cleanup banner/button.
- Live **RPI :12800 ON/OFF** status badge in Web-GUI.

## [v1.1.0] - 2026-12-21
### Added
- Direct per-game **1-click `⬅️ INT` button** on every USB game row/card (desktop & mobile) to move a single game back from USB to Internal without touching other checkboxes.

## [v1.0.0] - 2026-12-19
### Added
- `config.example.json` anonymized configuration template and hardened `.gitignore` against secrets/runtime data.
- `CHANGELOG.md` and complete reproducible architecture, hardware, network, and prerequisites documentation in `README.md`.
- Private Forgejo primary repository (`timo/ps4-app2usb-manager`) with automatic Push-Mirror to GitHub (`Snikeman-hub/ps4-app2usb-manager`).

### Changed
- Promoted package version to `1.0.0` for production Docker deployment on `Dreadnought`.

## [v0.1.0] - 2026-12-09
### Added
- Zero-dependency Python 3 package (`ps4_manager`) with `param.sfo` parser, 64-bit FTP `LIST` scanner, and LAN Auto-Discovery.
- Mobile-friendly LAN Web-GUI (`gui_web.py`, EN/DE switcher with EN default, game icons cached locally, storage bars, size rules, Lock-to-Internal, Select/Deselect All, Dry-Run preview).
- Headless `curses` TUI (`tui.py`) with Spacebar multi-select and scriptable CLI (`cli.py`).
- Bidirectional storage management: `app2usb.ini` editor (Opt-In `MODE_MOVE` & Opt-Out), bundled `ps4-app2usb.bin` with auto-upload fallback & BinLoader (`9090`) trigger, atomic FTP streaming `USB → Internal` move-back (Base + Patches + DLCs), and safe USB leftover folder cleanup.
- `Dockerfile`, `docker-compose.yml` (`network_mode: host`), and unit test suite (`tests/test_ps4_manager.py`).
