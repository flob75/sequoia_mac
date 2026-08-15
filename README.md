# diskmap

Treemap-Visualisierung des Speicherverbrauchs für macOS – funktional an
SequoiaView / WinDirStat angelehnt, ohne externe Abhängigkeiten.

## Start

```bash
python3 diskmap.py                      # Benutzerordner
python3 diskmap.py ~/Movies --scan      # Pfad direkt scannen
python3 test_core.py                    # Tests der Kernlogik
```

Voraussetzung ist Python 3.9+ **mit Tk**. Das System-Python von macOS bringt
ein altes Tk 8.5 mit, das optisch und bei Menüs schwach ist. Empfehlung:

```bash
brew install python-tk
```

Für Pfade wie `~/Library/Mail`, `~/Library/Messages` oder das ganze
Datenvolume braucht das ausführende Programm (Terminal bzw. Python) in den
Systemeinstellungen unter *Datenschutz & Sicherheit → Festplattenvollzugriff*
eine Freigabe. Ohne sie wird still übersprungen; die Statuszeile zeigt die
Anzahl nicht lesbarer Einträge.

Beim ersten Papierkorb-Vorgang fragt macOS einmalig nach der
Automation-Berechtigung für den Finder.

## Bedienung

| Aktion | Wirkung |
| --- | --- |
| Linksklick | in Ordner hineinzoomen |
| Backspace / „▲ Hoch“ | eine Ebene zurück |
| Doppelklick | im Finder anzeigen |
| Rechtsklick (auch Ctrl+Klick) | Kontextmenü |
| Mausbewegung | Pfad + Größe in der Statuszeile |

Kontextmenü: *Im Finder anzeigen*, *Öffnen*, *Im Terminal öffnen*,
*Pfad kopieren*, *Hierher zoomen*, *In den Papierkorb*.

Rechts steht zusätzlich eine Liste der 200 größten Einzelobjekte mit
demselben Kontextmenü – die Treemap zeigt Verteilung, die Liste die konkreten
Kandidaten.

## Aufbau

```
diskmap_core.py   Scanner, Kategorien, Squarified-Treemap, macOS-Aktionen
diskmap.py        tkinter-GUI (Canvas, Legende, Liste, Kontextmenü)
test_core.py      Tests für Layout-Invarianten und Scanner
```

Die Kernlogik ist frei von tkinter, damit sie ohne Display testbar bleibt.

## Designentscheidungen

- **Squarified Treemap** (Bruls/Huizing/van Wijk) statt Slice-and-Dice:
  Seitenverhältnisse nahe 1 sind deutlich besser klickbar.
- **Löschen = Papierkorb** über den Finder (`osascript`), nie `rm`.
  Zusätzlich gesperrt: Scan-Wurzel, `/`, Benutzerordner, `/System`, `/usr`,
  `/bin`, `/sbin`, `/Library/Apple`.
- **Belegter statt logischer Speicherplatz**: `st_blocks * 512`, wie `du`.
  Umschaltbar über die Checkbox (wirkt beim nächsten Scan). Abgleich gegen
  `du` liegt im Promillebereich.
- **Symlinks** werden nie verfolgt, **Hardlinks** nur einmal gezählt,
  Mount-Grenzen nicht überschritten – sonst entstehen Zyklen und
  Doppelzählungen (auf macOS besonders über Firmlinks).
- **Bundles** (`.app`, `.photoslibrary`, `.fcpbundle`, …) gelten als ein
  Objekt. Sonst zerfällt eine 3-GB-App in tausende unbrauchbare Rechtecke.
- **Rendering-Budget** von 5000 Rechtecken plus Mindestgröße 2 px. Ohne
  Deckelung wird der Tk-Canvas bei großen Bäumen zäh.
- Farbe = Kategorie, leichte deterministische Helligkeitsvariation pro Name,
  damit benachbarte Dateien gleicher Kategorie unterscheidbar bleiben.

## Bekannte Grenzen

- **Keine Cushion-Shading-Optik** wie im Original. Der weiche 3D-Effekt
  erfordert Rendering pro Pixel; im Tk-Canvas ist das ohne Pillow/NumPy
  nicht performant. Stattdessen: dunklere Kanten und Helligkeits-Jitter.
- `/` zeigt auf modernem macOS nur das schreibgeschützte Systemvolume
  (~10 GB). Für Nutzdaten `/System/Volumes/Data` scannen – dafür gibt es
  einen Menüpunkt unter *Datei*.
- Der Scan ist single-threaded. Für ein Home-Verzeichnis reicht das; bei
  mehreren Millionen Dateien wäre ein Worker-Pool über die Top-Level-Ordner
  der nächste sinnvolle Schritt.
- Nach dem Löschen wird der Baum nur lokal korrigiert, nicht neu gescannt.
  Änderungen von außen erfordern einen erneuten Scan.
- APFS-Clones (z. B. kopierte Dateien) werden doppelt gezählt; `st_blocks`
  kennt die geteilten Extents nicht.
