# PS4 App2USB Manager

Ein leichtgewichtiges Open-Source-Tool (reines Python 3.10+, **ohne externe Abhängigkeiten**) für jailbroken PS4-Konsolen mit **GoldHEN**, um Spiele komfortabel zwischen **interner HDD (`INT`)** und **externer USB-Platte (`USB`)** in **beide Richtungen** zu verwalten.

---

## Screenshots

| Desktop Web-GUI (EN / DE) | Mobile Ansicht |
| :---: | :---: |
| ![Desktop Web-GUI](docs/screenshots/desktop.png) | <img src="docs/screenshots/mobile.png" width="260" alt="Mobile Web-GUI"> |

---

## Features

* **Web-GUI (im ganzen Heimnetz erreichbar):**
  * Übersicht aller installierten Spiele inkl. **ausgeschriebener Titel** (`param.sfo`), Version, Größe und Speicherort (`INT` / `USB`)
  * **Spiele-Icons (`icon0.png`)** direkt per FTP geladen (gedrosselt auf max. 2 parallele Verbindungen + lokaler Disk-Cache unter `~/.cache/ps4-app2usb/icons/`)
  * **Opt-In (`MODE_MOVE`) & Opt-Out (`Ignore-Liste`)** direkt umschaltbar
  * **Größen-Regeln & Pin-Funktion:** z. B. *„Alle Spiele ≥ 10 GB auf USB, Rest intern“* + feste Ausnahmen (`📌`)
  * **Dry-Run-Vorschau:** zeigt vorab genau, wie viele Spiele/GB nach USB bzw. zurück auf Intern wandern
  * **`app2usb.ini`-Editor** mit automatischer Read-Back-Verifizierung
  * **Payload-Trigger:** sendet `/data/payloads/ps4-app2usb.bin` direkt an den GoldHEN BinLoader (`Port 9090`)
  * **Rückweg (`USB → Intern`):** streamt Base-PKG, Updates (`patch.pkg`) und DLCs (`ac.pkg`) per FTP zurück auf Intern (ohne lokalen Zwischenspeicher, mit 64-Bit-Größenprüfung)
  * **Orphan-Cleaner:** erkennt und bereinigt verwaiste/unvollständige USB-Metadaten-Ordner (ohne `.pkg`), die `app2usb` sonst blockieren
* **Headless TUI (`curses`):**
  * Ideal für SSH / Server ohne Desktop
  * Navigation mit Pfeiltasten/`j`/`k`, **Leertaste** zum An-/Abwählen der ausgeschriebenen Titel, `/` Suche, `f` Filter, `p` Pin, `Enter` Dry-Run & Ausführung
* **CLI:** Skriptbare Befehle für Automatisierung (`discover`, `scan`, `sync-ini`, `move-back`, `clean-orphans`, `trigger-payload`)

---

## Schnellstart (ohne `pip install`)

```bash
git clone https://github.com/Snikeman-hub/ps4-app2usb-manager.git
cd ps4-app2usb-manager

# 1. Web-GUI starten (im Heimnetz unter http://<PC-IP>:8765 erreichbar)
python3 -m ps4_manager gui --host 0.0.0.0 --port 8765

# 2. Headless TUI (z. B. per SSH) mit Leertasten-Auswahl
python3 -m ps4_manager --ip 192.168.2.164 tui
```

Optional als Paket installierbar (`pip install -e .`), danach steht direkt `ps4-app2usb` als Befehl bereit.

---

## Docker / Docker Compose (Empfohlen für Homelab / Server)

Mit `network_mode: host` funktionieren Web-GUI (`Port 8765`), FTP-Transfers und das LAN Auto-Discovery direkt im Heimnetz:

```bash
docker compose up -d --build
```

Danach ist die Web-GUI unter `http://<Server-IP>:8765` erreichbar.  
Die Headless-TUI lässt sich bei Bedarf direkt im laufenden Container öffnen:

```bash
docker exec -it ps4-app2usb-manager python3 -m ps4_manager tui
```

Config und gecachte Icons liegen persistent unter `./data/config` und `./data/cache`.

---

## CLI-Befehle

```bash
# PS4 mit aktivem GoldHEN FTP im lokalen Netz suchen
python3 -m ps4_manager discover

# Installierte Spiele inkl. Ort (INT/USB) und Größe auflisten
python3 -m ps4_manager --ip 192.168.2.164 scan

# app2usb.ini aktualisieren (z. B. alles >= 10 GB auf USB, Yakuza-IDs ausnehmen)
python3 -m ps4_manager --ip 192.168.2.164 sync-ini --min-gb 10 --exclude CUSA06997,CUSA10634,CUSA54714

# USB-Spiele unter 10 GB sauber per FTP zurück auf Intern holen
python3 -m ps4_manager --ip 192.168.2.164 move-back --max-gb 10

# Verwaiste USB-Metadaten-Ordner bereinigen
python3 -m ps4_manager --ip 192.168.2.164 clean-orphans

# ps4-app2usb.bin über GoldHEN BinLoader (Port 9090) starten
python3 -m ps4_manager --ip 192.168.2.164 trigger-payload
```

---

## Funktionsweise: Opt-In (`MODE_MOVE`) vs. Opt-Out, Lock & USB-Reste

* **Opt-In (`MODE_MOVE` aktiviert – Standard):**  
  Die `app2usb.ini` arbeitet als **Positivliste (Whitelist)**. `app2usb` verschiebt **nur** die Titel auf USB, die in der `app2usb.ini` stehen (alle angehakten Checkboxen in der UI). Neu installierte Spiele bleiben automatisch auf der internen HDD, bis du sie explizit anhakst. Beim Speichern bleiben alle bereits auf USB liegenden, angehakten Spiele ebenfalls in der Liste erhalten.
* **Opt-Out (`MODE_MOVE` deaktiviert / `//MODE_MOVE`):**  
  Die `app2usb.ini` arbeitet als **Ausschlussliste (Blacklist)**. `app2usb` verschiebt **alle** Spiele auf USB – **außer** den Titeln, die in der `app2usb.ini` stehen (also alle *nicht* angehakten Spiele).
* **Gegen Verschieben sperren (`🔒` Lock):**  
  Gesperrte Spiele bleiben immer intern – ihre Checkbox ist deaktiviert und weder *Select All* noch die Größen-Regel (`Rule >= X GB`) können sie versehentlich für USB markieren.
* **USB-Reste (`! USB Leftover`):**  
  Leere Ordner oder unvollständige Metadaten-Ordner (ohne `.pkg`) auf `/mnt/usb0/PS4/`, z. B. durch frühere Abbrüche oder Rücktransfers. Diese können `app2usb` blockieren und lassen sich über den Cleanup-Button nach Bestätigung gefahrlos entfernen (löscht niemals `.pkg`-Dateien).

---

## Technische Hinweise (GoldHEN)

* **4-GB-`SIZE`-Bug in GoldHEN FTP:** Der FTP-Befehl `SIZE` läuft bei Dateien > 4 GB über (`uint32_t`). Dieses Tool nutzt deshalb für alle Größenprüfungen ausschließlich 64-Bit-`LIST`-Einträge.
* **BinLoader (`Port 9090`):** Manche BinLoader schließen sich nach leeren Verbindungen oder Timeouts. Falls `Port 9090` ablehnt, auf der PS4 unter *GoldHEN → Server Settings → Enable BinLoader Server* aktivieren oder `ps4-app2usb.bin` über *Payload Guest* starten.

---

## Tests

```bash
python3 -m unittest discover -s tests -v
```
