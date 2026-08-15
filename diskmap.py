#!/usr/bin/env python3
"""diskmap – SequoiaView-artige Speicherplatz-Visualisierung fuer macOS.

Start:  python3 diskmap.py [PFAD]

Bedienung
    Linksklick        in einen Ordner hineinzoomen
    Backspace / ⌘↑    eine Ebene hoch
    Rechtsklick       Kontextmenue (Finder, Terminal, Papierkorb)
    Doppelklick       im Finder anzeigen
"""

from __future__ import annotations

import argparse
import os
import platform
import queue
import threading
import zlib
from typing import Dict, List, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import diskmap_core as core

# ---------------------------------------------------------------------------
# Darstellungskonstanten
# ---------------------------------------------------------------------------

BACKGROUND = "#1b1d21"
DIR_BACKGROUND = "#2a2d33"
MAX_RECTS = 5000        # Obergrenze fuer Canvas-Items (Rendering-Budget)
MAX_DRAW_DEPTH = 9      # Verschachtelungstiefe der Darstellung
MIN_RECT = 2.0          # kleinere Rechtecke werden weggelassen
MIN_SPLIT = 12.0        # ab dieser Kantenlaenge wird weiter unterteilt
TOP_FILES = 200


def _hex_to_rgb(color: str):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _rgb_to_hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(c))) for c in rgb)


def shade(color: str, factor: float) -> str:
    return _rgb_to_hex([c * factor for c in _hex_to_rgb(color)])


def name_jitter(name: str) -> float:
    """Deterministische Helligkeitsvariation, damit benachbarte Dateien
    derselben Kategorie unterscheidbar bleiben."""
    return 0.86 + (zlib.crc32(name.encode("utf-8", "replace")) % 29) / 100.0


# ---------------------------------------------------------------------------
# Anwendung
# ---------------------------------------------------------------------------


class DiskMapApp(ttk.Frame):
    def __init__(self, master: tk.Tk, initial_path: str) -> None:
        super().__init__(master, padding=0)
        self.master.title("diskmap")
        self.pack(fill="both", expand=True)

        self.result: Optional[core.ScanResult] = None
        self.root_node: Optional[core.Node] = None
        self.current: Optional[core.Node] = None
        self.menu_node: Optional[core.Node] = None

        self._rect_nodes: Dict[int, core.Node] = {}
        self._row_nodes: Dict[str, core.Node] = {}
        self._budget = 0
        self._resize_job: Optional[str] = None
        self._scanning = False
        self._cancel: Optional[threading.Event] = None
        self._queue: "queue.Queue" = queue.Queue()

        self.path_var = tk.StringVar(value=initial_path)
        self.status_var = tk.StringVar(value="Bereit.")
        self.hover_var = tk.StringVar(value="")
        self.allocated_var = tk.BooleanVar(value=True)

        self._build_toolbar()
        self._build_body()
        self._build_legend()
        self._build_statusbar()
        self._build_menu()
        self._bind_keys()

    # -- Aufbau ------------------------------------------------------------

    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self, padding=(8, 6))
        bar.pack(fill="x")

        ttk.Button(bar, text="Ordner…", command=self.choose_folder).pack(side="left")
        ttk.Entry(bar, textvariable=self.path_var).pack(
            side="left", fill="x", expand=True, padx=6)
        self.scan_button = ttk.Button(bar, text="Scannen", command=self.start_scan)
        self.scan_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="Stop", command=self.stop_scan,
                                      state="disabled")
        self.stop_button.pack(side="left", padx=(4, 8))
        ttk.Button(bar, text="▲ Hoch", command=self.go_up).pack(side="left")
        ttk.Checkbutton(bar, text="belegt statt logisch",
                        variable=self.allocated_var).pack(side="left", padx=8)

    def _build_body(self) -> None:
        panes = ttk.PanedWindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8)

        self.canvas = tk.Canvas(panes, bg=BACKGROUND, highlightthickness=0,
                                bd=0, width=760, height=520)
        panes.add(self.canvas, weight=4)

        right = ttk.Frame(panes)
        panes.add(right, weight=1)
        ttk.Label(right, text="Groesste Objekte").pack(anchor="w", padx=6, pady=(0, 2))
        self.tree = ttk.Treeview(right, columns=("size", "name"),
                                 show="headings", selectmode="browse")
        self.tree.heading("size", text="Groesse")
        self.tree.heading("name", text="Name")
        self.tree.column("size", width=90, anchor="e", stretch=False)
        self.tree.column("name", width=220, anchor="w")
        scroll = ttk.Scrollbar(right, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(6, 0))
        scroll.pack(side="right", fill="y")

        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Leave>", lambda _e: self.hover_var.set(""))
        self.canvas.bind("<Button-1>", self._on_left_click)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        for sequence in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
            self.canvas.bind(sequence, self._on_canvas_context)
            self.tree.bind(sequence, self._on_tree_context)
        self.tree.bind("<Double-Button-1>", self._on_tree_double)

        self.context_menu = tk.Menu(self, tearoff=0)

    def _build_legend(self) -> None:
        legend = ttk.Frame(self, padding=(8, 6))
        legend.pack(fill="x")
        entries = list(core.CATEGORIES) + [core.OTHER, core.DIRECTORY]
        columns = 6
        for index, category in enumerate(entries):
            cell = ttk.Frame(legend)
            cell.grid(row=index // columns, column=index % columns,
                      sticky="w", padx=(0, 12), pady=1)
            tk.Label(cell, background=category.color, width=2,
                     relief="flat").pack(side="left")
            ttk.Label(cell, text=category.label).pack(side="left", padx=4)

    def _build_statusbar(self) -> None:
        bar = ttk.Frame(self, padding=(8, 4))
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.hover_var).pack(side="left")
        ttk.Label(bar, textvariable=self.status_var).pack(side="right")

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.master)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Ordner waehlen…", accelerator="Cmd+O",
                              command=self.choose_folder)
        file_menu.add_command(label="Benutzerordner scannen",
                              command=lambda: self._scan_path(os.path.expanduser("~")))
        file_menu.add_command(label="Datenvolume scannen",
                              command=lambda: self._scan_path("/System/Volumes/Data"))
        menubar.add_cascade(label="Datei", menu=file_menu)
        self.master.configure(menu=menubar)

    def _bind_keys(self) -> None:
        self.master.bind("<Command-o>", lambda _e: self.choose_folder())
        self.master.bind("<Control-o>", lambda _e: self.choose_folder())
        self.master.bind("<BackSpace>", lambda _e: self.go_up())
        self.master.bind("<Return>", lambda _e: self.start_scan())

    # -- Scan --------------------------------------------------------------

    def choose_folder(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.path_var.get() or "~")
        if selected:
            self._scan_path(selected)

    def _scan_path(self, path: str) -> None:
        self.path_var.set(path)
        self.start_scan()

    def start_scan(self) -> None:
        if self._scanning:
            return
        path = os.path.abspath(os.path.expanduser(self.path_var.get().strip()))
        if not os.path.isdir(path):
            messagebox.showerror("Ungueltiger Pfad", "Kein Verzeichnis: %s" % path)
            return

        self._scanning = True
        self._cancel = threading.Event()
        self._queue = queue.Queue()
        self.scan_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_var.set("Scanne …")

        worker = threading.Thread(
            target=self._scan_worker,
            args=(path, self.allocated_var.get(), self._cancel, self._queue),
            daemon=True,
        )
        worker.start()
        self.after(120, self._poll_queue)

    @staticmethod
    def _scan_worker(path: str, allocated: bool, cancel: threading.Event,
                     out: "queue.Queue") -> None:
        def progress(files: int, current: str) -> None:
            out.put(("progress", files, current))

        try:
            result = core.scan(path, allocated=allocated, cancel=cancel,
                               progress=progress)
            out.put(("done", result))
        except Exception as exc:  # bewusst breit: Thread darf nicht sterben
            out.put(("error", exc))

    def _poll_queue(self) -> None:
        try:
            while True:
                message = self._queue.get_nowait()
                kind = message[0]
                if kind == "progress":
                    _, files, current = message
                    self.status_var.set("Scanne … %d Dateien" % files)
                    self.hover_var.set(self._shorten(current, 90))
                elif kind == "done":
                    self._finish_scan(message[1])
                elif kind == "error":
                    self._scanning = False
                    self._reset_buttons()
                    messagebox.showerror("Scan fehlgeschlagen", str(message[1]))
                    self.status_var.set("Fehler.")
        except queue.Empty:
            pass
        if self._scanning:
            self.after(120, self._poll_queue)

    def stop_scan(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.status_var.set("Abbruch angefordert …")

    def _reset_buttons(self) -> None:
        self.scan_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def _finish_scan(self, result: core.ScanResult) -> None:
        self._scanning = False
        self._reset_buttons()
        self.result = result
        self.root_node = result.root
        self.hover_var.set("")
        self._update_status()
        self._fill_top_list()
        self.set_current(result.root)

    def _update_status(self) -> None:
        if self.result is None or self.root_node is None:
            return
        parts = [
            core.format_size(self.root_node.size),
            "%d Dateien" % self.result.files,
            "%.1fs" % self.result.duration,
        ]
        if self.result.errors:
            parts.append("%d nicht lesbar" % self.result.errors)
        if self.result.cancelled:
            parts.append("abgebrochen")
        self.status_var.set(" · ".join(parts))

    # -- Zeichnen ----------------------------------------------------------

    def _on_resize(self, _event=None) -> None:
        if self._resize_job is not None:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(160, self.draw)

    def draw(self) -> None:
        self._resize_job = None
        self.canvas.delete("all")
        self._rect_nodes.clear()
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if width < 20 or height < 20:
            return
        if self.current is None or self.current.size <= 0:
            self.canvas.create_text(width / 2, height / 2, fill="#868e96",
                                    text="Kein Inhalt – Pfad waehlen und scannen.")
            return
        self._budget = MAX_RECTS
        self._draw_node(self.current, 0, 0, width, height, 0)

    def _draw_node(self, node: core.Node, x: float, y: float,
                   width: float, height: float, depth: int) -> None:
        if self._budget <= 0:
            return
        items = [(child.size, child) for child in node.children if child.size > 0]
        if not items:
            self._draw_leaf(node, x, y, width, height)
            return

        pad = 1.0 if (width > 14 and height > 14 and depth < 5) else 0.0
        if pad:
            item = self.canvas.create_rectangle(
                x, y, x + width, y + height, fill=DIR_BACKGROUND, outline="")
            self._rect_nodes[item] = node

        inner_w, inner_h = width - 2 * pad, height - 2 * pad
        if inner_w <= 0 or inner_h <= 0:
            return

        for child, cx, cy, cw, ch in core.squarify(
                items, x + pad, y + pad, inner_w, inner_h):
            if self._budget <= 0:
                return
            if cw < MIN_RECT or ch < MIN_RECT:
                continue
            deeper = (child.children and depth + 1 < MAX_DRAW_DEPTH
                      and cw >= MIN_SPLIT and ch >= MIN_SPLIT)
            if deeper:
                self._draw_node(child, cx, cy, cw, ch, depth + 1)
            else:
                self._draw_leaf(child, cx, cy, cw, ch)

    def _draw_leaf(self, node: core.Node, x: float, y: float,
                   width: float, height: float) -> None:
        base = core.category_for(node).color
        fill = shade(base, name_jitter(node.name))
        outline = shade(fill, 0.55) if (width >= 4 and height >= 4) else ""
        item = self.canvas.create_rectangle(
            x, y, x + width, y + height, fill=fill, outline=outline, width=1)
        self._rect_nodes[item] = node
        self._budget -= 1

    # -- Interaktion -------------------------------------------------------

    def _node_at_pointer(self) -> Optional[core.Node]:
        items = self.canvas.find_withtag("current")
        if not items:
            return None
        return self._rect_nodes.get(items[0])

    def _on_hover(self, _event) -> None:
        node = self._node_at_pointer()
        if node is None:
            self.hover_var.set("")
            return
        self.hover_var.set("%s — %s" % (self._shorten(node.path, 80),
                                        core.format_size(node.size)))

    def set_current(self, node: Optional[core.Node]) -> None:
        """Einziger Ort, an dem die betrachtete Ebene wechselt."""
        self.current = node
        if node is not None:
            self.path_var.set(node.path)
        self.draw()

    def _on_left_click(self, _event) -> None:
        node = self._node_at_pointer()
        if node is not None and node.children:
            self.set_current(node)

    def _on_double_click(self, _event) -> None:
        node = self._node_at_pointer()
        if node is not None:
            core.reveal_in_finder(node.path)

    def go_up(self) -> None:
        if self.current is not None and self.current.parent is not None:
            self.set_current(self.current.parent)

    def _on_canvas_context(self, event) -> None:
        node = self._node_at_pointer()
        if node is not None:
            self._popup_menu(node, event)

    def _on_tree_context(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        node = self._row_nodes.get(row)
        if node is not None:
            self._popup_menu(node, event)

    def _on_tree_double(self, _event) -> None:
        selection = self.tree.selection()
        if selection:
            node = self._row_nodes.get(selection[0])
            if node is not None:
                core.reveal_in_finder(node.path)

    def _popup_menu(self, node: core.Node, event) -> None:
        self.menu_node = node
        menu = self.context_menu
        menu.delete(0, "end")
        menu.add_command(label="Im Finder anzeigen",
                         command=lambda: core.reveal_in_finder(node.path))
        menu.add_command(label="Oeffnen",
                         command=lambda: core.open_with_default_app(node.path))
        menu.add_command(label="Im Terminal oeffnen",
                         command=lambda: core.open_terminal_at(node.path))
        menu.add_command(label="Pfad kopieren",
                         command=lambda: self._copy_path(node))
        if node.children:
            menu.add_separator()
            menu.add_command(label="Hierher zoomen",
                             command=lambda: self._zoom_to(node))
        menu.add_separator()
        menu.add_command(label="In den Papierkorb …",
                         command=lambda: self.trash_node(node))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _copy_path(self, node: core.Node) -> None:
        self.clipboard_clear()
        self.clipboard_append(node.path)

    def _zoom_to(self, node: core.Node) -> None:
        self.set_current(node)

    # -- Loeschen ----------------------------------------------------------

    def trash_node(self, node: core.Node) -> None:
        path = node.path
        blocked = core.deletion_blocked_reason(path)
        if blocked:
            messagebox.showwarning("Nicht erlaubt", blocked)
            return
        if self.root_node is not None and node is self.root_node:
            messagebox.showwarning("Nicht erlaubt",
                                   "Der Scan-Wurzelordner wird nicht geloescht.")
            return

        what = "Ordner" if node.is_dir else "Datei"
        confirmed = messagebox.askyesno(
            "In den Papierkorb verschieben",
            "%s in den Papierkorb verschieben?\n\n%s\nGroesse: %s"
            % (what, path, core.format_size(node.size)),
            icon="warning", default="no",
        )
        if not confirmed:
            return

        try:
            core.move_to_trash(path)
        except Exception as exc:
            messagebox.showerror("Fehlgeschlagen", str(exc))
            return

        fallback = node.parent or self.root_node
        affected = self._is_ancestor(node, self.current)
        node.detach()
        self._update_status()
        self._fill_top_list()
        self.set_current(fallback if affected else self.current)

    @staticmethod
    def _is_ancestor(candidate: core.Node,
                     node: Optional[core.Node]) -> bool:
        while node is not None:
            if node is candidate:
                return True
            node = node.parent
        return False

    # -- Top-Liste ---------------------------------------------------------

    def _fill_top_list(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._row_nodes.clear()
        if self.root_node is None:
            return
        for node in core.largest_leaves(self.root_node, TOP_FILES):
            row = self.tree.insert(
                "", "end",
                values=(core.format_size(node.size), self._shorten(node.name, 60)))
            self._row_nodes[row] = node

    # -- Hilfen ------------------------------------------------------------

    @staticmethod
    def _shorten(text: str, limit: int) -> str:
        return text if len(text) <= limit else "…" + text[-(limit - 1):]


def main() -> None:
    parser = argparse.ArgumentParser(description="Speicherplatz-Treemap fuer macOS")
    parser.add_argument("path", nargs="?", default=os.path.expanduser("~"),
                        help="zu scannender Startpfad (Standard: Benutzerordner)")
    parser.add_argument("--scan", action="store_true",
                        help="Scan sofort beim Start ausfuehren")
    args = parser.parse_args()

    if platform.system() != "Darwin":
        print("Hinweis: Finder-/Papierkorb-Aktionen funktionieren nur auf macOS.")

    root = tk.Tk()
    root.geometry("1180x820")
    try:
        ttk.Style().theme_use("aqua")
    except tk.TclError:
        pass
    app = DiskMapApp(root, args.path)
    if args.scan:
        root.after(200, app.start_scan)
    root.mainloop()


if __name__ == "__main__":
    main()
