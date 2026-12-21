# Changelog

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/).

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
