"""diskmap – Kernlogik (Scan, Kategorisierung, Treemap-Layout, macOS-Aktionen).

Bewusst frei von tkinter-Abhaengigkeiten: die gesamte Logik ist ohne GUI
testbar. Ziel-Runtime: Python >= 3.9 (macOS Command Line Tools).
"""

from __future__ import annotations

import heapq
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

# ---------------------------------------------------------------------------
# Dateityp-Kategorien
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    color: str
    extensions: frozenset


CATEGORIES: Tuple[Category, ...] = (
    Category("video", "Video", "#2f9e44", frozenset({
        ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mpg", ".mpeg",
        ".wmv", ".flv", ".prproj", ".fcpbundle", ".braw", ".r3d",
    })),
    Category("image", "Bilder", "#12b8b8", frozenset({
        ".jpg", ".jpeg", ".png", ".heic", ".heif", ".gif", ".tif", ".tiff",
        ".bmp", ".webp", ".svg", ".psd", ".ai", ".raw", ".cr2", ".cr3",
        ".nef", ".arw", ".dng", ".icns",
    })),
    Category("audio", "Audio", "#c026d3", frozenset({
        ".mp3", ".m4a", ".aac", ".wav", ".aiff", ".aif", ".flac", ".ogg",
        ".opus", ".logicx", ".band", ".mid",
    })),
    Category("document", "Dokumente", "#d4b106", frozenset({
        ".pdf", ".doc", ".docx", ".pages", ".txt", ".rtf", ".md", ".epub",
        ".key", ".ppt", ".pptx", ".numbers", ".xls", ".xlsx", ".odt", ".tex",
    })),
    Category("archive", "Archive", "#e8590c", frozenset({
        ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".iso",
        ".pkg", ".jar", ".war", ".zst", ".tgz",
    })),
    Category("code", "Code / Text-Daten", "#1c7ed6", frozenset({
        ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".c", ".h",
        ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".m",
        ".sh", ".json", ".yaml", ".yml", ".xml", ".html", ".css", ".sql",
        ".ipynb", ".toml", ".lock",
    })),
    Category("binary", "Programme / Binaries", "#7048e8", frozenset({
        ".app", ".dylib", ".so", ".o", ".a", ".framework", ".bundle",
        ".kext", ".exe", ".bin", ".wasm", ".pyc", ".class",
    })),
    Category("data", "Datenbanken / Datasets", "#a0522d", frozenset({
        ".db", ".sqlite", ".sqlite3", ".realm", ".csv", ".tsv", ".parquet",
        ".pkl", ".npy", ".npz", ".h5", ".hdf5", ".safetensors", ".gguf",
        ".bin_model", ".pt", ".pth", ".onnx",
    })),
    Category("vm", "VM / Disk-Images", "#c92a2a", frozenset({
        ".vmdk", ".vdi", ".qcow2", ".sparsebundle", ".sparseimage", ".vhd",
        ".vmwarevm", ".utm", ".pvm",
    })),
    Category("library", "Mediatheken / Caches", "#868e96", frozenset({
        ".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary",
        ".aplibrary", ".cache", ".log", ".tmp", ".part", ".download",
    })),
)

OTHER = Category("other", "Sonstiges", "#adb5bd", frozenset())
DIRECTORY = Category("dir", "Ordner (aggregiert)", "#495057", frozenset())

_EXT_INDEX: Dict[str, Category] = {
    ext: cat for cat in CATEGORIES for ext in cat.extensions
}

#: Verzeichnisse mit diesen Endungen werden als *eine* Einheit behandelt.
BUNDLE_EXTENSIONS = frozenset({
    ".app", ".framework", ".bundle", ".kext", ".plugin", ".photoslibrary",
    ".musiclibrary", ".tvlibrary", ".imovielibrary", ".aplibrary",
    ".fcpbundle", ".logicx", ".band", ".sparsebundle", ".vmwarevm", ".utm",
    ".pvm", ".xcodeproj", ".xcworkspace", ".pages", ".numbers", ".key",
    ".rtfd", ".download",
})

#: Pfade, die nie betreten werden (Pseudo-FS, Automount, andere Volumes).
SKIP_PATHS = frozenset({
    "/dev", "/net", "/home", "/.vol", "/Volumes", "/System/Volumes/Preboot",
    "/System/Volumes/VM", "/System/Volumes/Update",
})


def effective_extension(name: str) -> str:
    """Endung ohne Versionssuffixe: ``libfoo.so.20.1`` -> ``.so``."""
    base = name
    ext = os.path.splitext(base)[1].lower()
    for _ in range(5):
        if len(ext) < 2 or not ext[1:].isdigit():
            break
        base = base[: -len(ext)]
        ext = os.path.splitext(base)[1].lower()
    return ext


def category_for(node: "Node") -> Category:
    """Kategorie eines Knotens. Echte Ordner sind neutral, Bundles zaehlen
    ueber ihre Endung (eine .app ist visuell ein Programm, kein Ordner)."""
    if node.is_dir and not node.is_bundle:
        return DIRECTORY
    return _EXT_INDEX.get(effective_extension(node.name), OTHER)


# ---------------------------------------------------------------------------
# Baummodell
# ---------------------------------------------------------------------------


@dataclass
class Node:
    """Ein Eintrag im Dateibaum.

    Der Pfad wird bewusst *nicht* gespeichert, sondern aus der Elternkette
    rekonstruiert – bei Millionen Knoten spart das erheblich Speicher.
    """

    name: str
    size: int = 0
    is_dir: bool = False
    is_bundle: bool = False
    file_count: int = 1
    children: List["Node"] = field(default_factory=list)
    parent: Optional["Node"] = None

    @property
    def path(self) -> str:
        parts: List[str] = []
        node: Optional[Node] = self
        while node is not None:
            parts.append(node.name)
            node = node.parent
        parts.reverse()
        return os.path.join(*parts)

    def depth(self) -> int:
        d, node = 0, self.parent
        while node is not None:
            d += 1
            node = node.parent
        return d

    def detach(self) -> None:
        """Loest den Knoten aus dem Baum und korrigiert alle Elterngroessen."""
        parent = self.parent
        if parent is None:
            return
        try:
            parent.children.remove(self)
        except ValueError:
            return
        self.parent = None
        size, count = self.size, self.file_count
        while parent is not None:
            parent.size -= size
            parent.file_count -= count
            parent = parent.parent


@dataclass
class ScanResult:
    root: Node
    files: int
    errors: int
    duration: float
    cancelled: bool


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


class _ScanState:
    __slots__ = (
        "allocated", "stay_on_device", "collapse_bundles", "cancel",
        "progress", "files", "errors", "seen_inodes", "root_dev", "last_tick",
    )

    def __init__(self) -> None:
        self.allocated = True
        self.stay_on_device = True
        self.collapse_bundles = True
        self.cancel: Optional[threading.Event] = None
        self.progress: Optional[Callable[[int, str], None]] = None
        self.files = 0
        self.errors = 0
        self.seen_inodes: Set[Tuple[int, int]] = set()
        self.root_dev = -1
        self.last_tick = 0.0

    def cancelled(self) -> bool:
        return self.cancel is not None and self.cancel.is_set()

    def tick(self, path: str) -> None:
        now = time.monotonic()
        if self.progress is not None and now - self.last_tick > 0.2:
            self.last_tick = now
            self.progress(self.files, path)


MAX_DEPTH = 128


def scan(
    root_path: str,
    *,
    allocated: bool = True,
    stay_on_device: bool = True,
    collapse_bundles: bool = True,
    cancel: Optional[threading.Event] = None,
    progress: Optional[Callable[[int, str], None]] = None,
) -> ScanResult:
    """Scannt ``root_path`` rekursiv.

    allocated       True  -> belegter Speicher (st_blocks * 512), wie `du`.
                    False -> logische Dateigroesse (st_size).
    stay_on_device  Mount-Grenzen werden nicht ueberschritten. Auf macOS
                    verhindert das Doppelzaehlung ueber Firmlinks.
    """
    root_path = os.path.abspath(os.path.expanduser(root_path))
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))

    state = _ScanState()
    state.allocated = allocated
    state.stay_on_device = stay_on_device
    state.collapse_bundles = collapse_bundles
    state.cancel = cancel
    state.progress = progress

    started = time.monotonic()
    try:
        st = os.stat(root_path)
    except OSError as exc:
        raise OSError("Pfad nicht lesbar: %s (%s)" % (root_path, exc)) from exc

    state.root_dev = st.st_dev

    if os.path.isdir(root_path):
        root = _scan_dir(root_path, root_path, state, 0, st)
    else:
        root = Node(name=root_path, size=_file_size(st, state), is_dir=False)
        state.files = 1

    return ScanResult(
        root=root,
        files=state.files,
        errors=state.errors,
        duration=time.monotonic() - started,
        cancelled=state.cancelled(),
    )


def _file_size(st: os.stat_result, state: _ScanState) -> int:
    if state.allocated:
        return int(getattr(st, "st_blocks", 0)) * 512
    return int(st.st_size)


def _scan_dir(path: str, name: str, state: _ScanState, depth: int,
              own_stat: Optional[os.stat_result] = None) -> Node:
    node = Node(name=name, is_dir=True, file_count=0)
    # Das Verzeichnis selbst belegt ebenfalls Bloecke (wie bei `du`).
    if own_stat is not None:
        node.size = _file_size(own_stat, state) if state.allocated else 0
    if depth >= MAX_DEPTH:
        state.errors += 1
        return node

    try:
        it = os.scandir(path)
    except OSError:
        state.errors += 1
        return node

    with it:
        for entry in it:
            if state.cancelled():
                break
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                state.errors += 1
                continue

            # Symlinks nie folgen: sonst Zyklen und Doppelzaehlung.
            if entry.is_symlink():
                continue

            child_path = os.path.join(path, entry.name)

            if entry.is_dir(follow_symlinks=False):
                if state.stay_on_device and st.st_dev != state.root_dev:
                    continue
                if child_path in SKIP_PATHS:
                    continue
                ext = os.path.splitext(entry.name)[1].lower()
                if state.collapse_bundles and ext in BUNDLE_EXTENSIONS:
                    size, count = _bundle_size(child_path, state)
                    child = Node(
                        name=entry.name, size=size, is_dir=True,
                        is_bundle=True, file_count=count,
                    )
                else:
                    child = _scan_dir(child_path, entry.name, state,
                                      depth + 1, st)
                state.tick(child_path)
            else:
                # Hardlinks nur einmal zaehlen.
                if st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    if key in state.seen_inodes:
                        continue
                    state.seen_inodes.add(key)
                child = Node(name=entry.name, size=_file_size(st, state))
                state.files += 1

            child.parent = node
            node.children.append(child)
            node.size += child.size
            node.file_count += child.file_count

    node.children.sort(key=lambda n: n.size, reverse=True)
    return node


def _bundle_size(path: str, state: _ScanState) -> Tuple[int, int]:
    """Summiert ein Bundle, ohne Kindknoten anzulegen."""
    total = 0
    count = 0
    stack = [path]
    while stack:
        if state.cancelled():
            break
        current = stack.pop()
        try:
            it = os.scandir(current)
        except OSError:
            state.errors += 1
            continue
        with it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    state.errors += 1
                    continue
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if state.stay_on_device and st.st_dev != state.root_dev:
                        continue
                    if state.allocated:
                        total += _file_size(st, state)
                    stack.append(os.path.join(current, entry.name))
                else:
                    if st.st_nlink > 1:
                        key = (st.st_dev, st.st_ino)
                        if key in state.seen_inodes:
                            continue
                        state.seen_inodes.add(key)
                    total += _file_size(st, state)
                    count += 1
                    state.files += 1
    return total, count


# ---------------------------------------------------------------------------
# Auswertung
# ---------------------------------------------------------------------------


def iter_leaves(node: Node) -> Iterator[Node]:
    """Alle Blaetter (Dateien und kollabierte Bundles) unterhalb von ``node``."""
    stack = [node]
    while stack:
        current = stack.pop()
        if current.children:
            stack.extend(current.children)
        elif current is not node or not current.is_dir:
            yield current


def largest_leaves(node: Node, limit: int = 200) -> List[Node]:
    return heapq.nlargest(limit, iter_leaves(node), key=lambda n: n.size)


def format_size(num_bytes: float) -> str:
    """Dezimalpraefixe – konsistent mit dem, was der Finder anzeigt."""
    if num_bytes < 1000:
        return "%d B" % num_bytes
    value = float(num_bytes)
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        value /= 1000.0
        if value < 1000:
            return "%.1f %s" % (value, unit)
    return "%.1f EB" % value


# ---------------------------------------------------------------------------
# Squarified Treemap (Bruls, Huizing, van Wijk 2000)
# ---------------------------------------------------------------------------

Placement = Tuple[object, float, float, float, float]  # payload, x, y, w, h


def squarify(items: Sequence[Tuple[float, object]],
             x: float, y: float, w: float, h: float) -> List[Placement]:
    """Legt gewichtete Elemente flaechentreu in ein Rechteck.

    ``items`` muss absteigend nach Gewicht sortiert sein; Gewichte <= 0
    werden verworfen. Die Summe der Ergebnisflaechen entspricht w*h.
    """
    out: List[Placement] = []
    data = [it for it in items if it[0] > 0]
    if not data or w <= 0 or h <= 0:
        return out

    total = float(sum(v for v, _ in data))
    index = 0
    count = len(data)

    while index < count and total > 0 and w > 0 and h > 0:
        scale = (w * h) / total
        short = min(w, h)

        end = index
        row_sum = row_min = row_max = 0.0
        best = float("inf")
        while end < count:
            value = data[end][0]
            new_sum = row_sum + value
            new_min = value if end == index else min(row_min, value)
            new_max = value if end == index else max(row_max, value)
            ratio = _worst(new_sum * scale, new_min * scale,
                           new_max * scale, short)
            if end > index and ratio > best:
                break
            row_sum, row_min, row_max, best = new_sum, new_min, new_max, ratio
            end += 1

        thickness = (row_sum * scale) / (h if w >= h else w)
        if w >= h:
            _place_row(data, index, end, x, y, thickness, h, True, scale, out)
            x += thickness
            w -= thickness
        else:
            _place_row(data, index, end, x, y, w, thickness, False, scale, out)
            y += thickness
            h -= thickness

        total -= row_sum
        index = end

    return out


def _worst(area: float, min_area: float, max_area: float,
           short: float) -> float:
    if area <= 0 or min_area <= 0 or short <= 0:
        return float("inf")
    s2 = short * short
    a2 = area * area
    return max(s2 * max_area / a2, a2 / (s2 * min_area))


def _place_row(data: Sequence[Tuple[float, object]], start: int, end: int,
               x: float, y: float, w: float, h: float, vertical: bool,
               scale: float, out: List[Placement]) -> None:
    if vertical:
        if w <= 0:
            return
        cursor = y
        for i in range(start, end):
            height = data[i][0] * scale / w
            out.append((data[i][1], x, cursor, w, height))
            cursor += height
    else:
        if h <= 0:
            return
        cursor = x
        for i in range(start, end):
            width = data[i][0] * scale / h
            out.append((data[i][1], cursor, y, width, h))
            cursor += width


# ---------------------------------------------------------------------------
# macOS-Aktionen
# ---------------------------------------------------------------------------

_TRASH_SCRIPT = (
    "on run argv\n"
    "  set p to POSIX file (item 1 of argv)\n"
    '  tell application "Finder" to delete (p as alias)\n'
    "end run"
)


def reveal_in_finder(path: str) -> None:
    subprocess.run(["open", "-R", path], check=False)


def open_with_default_app(path: str) -> None:
    subprocess.run(["open", path], check=False)


def open_terminal_at(path: str) -> None:
    target = path if os.path.isdir(path) else os.path.dirname(path)
    subprocess.run(["open", "-a", "Terminal", target], check=False)


def move_to_trash(path: str) -> None:
    """Verschiebt in den Papierkorb (reversibel) – kein hartes Loeschen.

    Nutzt den Finder via osascript. Beim ersten Aufruf fragt macOS nach der
    Automation-Berechtigung fuer das ausfuehrende Programm.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    result = subprocess.run(
        ["osascript", "-e", _TRASH_SCRIPT, path],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "osascript fehlgeschlagen")
    if os.path.exists(path):
        raise RuntimeError("Pfad existiert weiterhin: %s" % path)


PROTECTED_PREFIXES = ("/System", "/usr", "/bin", "/sbin", "/Library/Apple")


def deletion_blocked_reason(path: str) -> Optional[str]:
    """Gibt einen Grund zurueck, wenn der Pfad nicht geloescht werden darf."""
    norm = os.path.normpath(path)
    home = os.path.expanduser("~")
    if norm in ("/", home, os.path.dirname(home)):
        return "Wurzel- bzw. Benutzerverzeichnis wird nicht geloescht."
    if norm.startswith(PROTECTED_PREFIXES):
        return "Systempfad – Loeschen ist gesperrt."
    return None
