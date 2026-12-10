"""
preview.py

Preview data model and UI table component.
Displays proposed changes before any file is modified:
- Playlist position
- Original filename
- Proposed filename (including target subfolder when moving to a playlist folder)
- Matching confidence
- Match status
Requires explicit user confirmation before renaming.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

from matcher import MatchItem, MatchingReport, MatchStatus
from renamer import build_proposed_filename, sanitize_windows_filename

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # pragma: no cover - headless test environments without tkinter
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]


@dataclass
class PreviewRow:
    """UI-ready representation of a single match/preview row."""

    index: int
    position_display: str
    original_filename: str
    proposed_filename: str
    confidence_display: str
    status_display: str
    approved: bool
    can_toggle: bool
    match_item: MatchItem


def build_preview_rows(
    report: MatchingReport,
    move_to_playlist_folder: bool = False,
) -> List[PreviewRow]:
    """Convert a MatchingReport into structured PreviewRow objects."""
    rows: List[PreviewRow] = []
    subfolder_name = (
        sanitize_windows_filename(report.playlist_title, max_length=120)
        if move_to_playlist_folder
        else None
    )

    for idx, item in enumerate(report.items):
        pos_str = str(item.playlist_entry.position) if item.playlist_entry else "-"
        orig_name = item.local_file.filename if item.local_file else "-"

        if item.local_file and item.playlist_entry and item.status in {
            MatchStatus.MATCHED,
            MatchStatus.UNCERTAIN,
        }:
            base_proposed = build_proposed_filename(
                position=item.playlist_entry.position,
                title=item.playlist_entry.title,
                extension=item.local_file.extension,
            )
            proposed = f"{subfolder_name}/{base_proposed}" if subfolder_name else base_proposed
            can_toggle = True
        else:
            proposed = "-"
            can_toggle = False

        if item.confidence > 0:
            conf_str = f"{item.confidence:.0f}% ({item.method.value})"
        else:
            conf_str = "-"

        rows.append(
            PreviewRow(
                index=idx,
                position_display=pos_str,
                original_filename=orig_name,
                proposed_filename=proposed,
                confidence_display=conf_str,
                status_display=item.status.value,
                approved=item.approved,
                can_toggle=can_toggle,
                match_item=item,
            )
        )
    return rows


if tk is not None and ttk is not None:

    class PreviewTableFrame(ttk.Frame):
        """Interactive Treeview table for previewing and approving proposed renames."""

        def __init__(
            self,
            master: tk.Misc,
            on_selection_changed: Optional[Callable[[int], None]] = None,
        ) -> None:
            super().__init__(master)
            self.on_selection_changed = on_selection_changed
            self._rows: List[PreviewRow] = []

            columns = ("approve", "position", "original", "proposed", "confidence", "status")
            self.tree = ttk.Treeview(
                self,
                columns=columns,
                show="headings",
                selectmode="browse",
            )

            self.tree.heading("approve", text="Organize?")
            self.tree.heading("position", text="#")
            self.tree.heading("original", text="Original Filename")
            self.tree.heading("proposed", text="Proposed Path / Filename")
            self.tree.heading("confidence", text="Confidence")
            self.tree.heading("status", text="Match Status")

            self.tree.column("approve", width=75, anchor="center", stretch=False)
            self.tree.column("position", width=55, anchor="center", stretch=False)
            self.tree.column("original", width=240, anchor="w")
            self.tree.column("proposed", width=300, anchor="w")
            self.tree.column("confidence", width=155, anchor="center", stretch=False)
            self.tree.column("status", width=150, anchor="center", stretch=False)

            vsb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
            hsb = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
            self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

            self.tree.grid(row=0, column=0, sticky="nsew")
            vsb.grid(row=0, column=1, sticky="ns")
            hsb.grid(row=1, column=0, sticky="ew")

            self.grid_rowconfigure(0, weight=1)
            self.grid_columnconfigure(0, weight=1)

            self.tree.tag_configure("matched", foreground="#1b7f3b")
            self.tree.tag_configure("uncertain", foreground="#b26a00")
            self.tree.tag_configure("missing", foreground="#b3261e")
            self.tree.tag_configure("unavailable", foreground="#6c757d")

            self.tree.bind("<Double-1>", self._on_double_click)
            self.tree.bind("<space>", self._on_space_toggle)

        def load_report(
            self,
            report: MatchingReport,
            move_to_playlist_folder: bool = False,
        ) -> None:
            self._rows = build_preview_rows(report, move_to_playlist_folder=move_to_playlist_folder)
            self._render()

        def _render(self) -> None:
            for item_id in self.tree.get_children():
                self.tree.delete(item_id)

            for row in self._rows:
                check_mark = "[x]" if row.approved else ("[ ]" if row.can_toggle else "-")
                status = row.match_item.status
                tag = "unavailable"
                if status == MatchStatus.MATCHED:
                    tag = "matched"
                elif status == MatchStatus.UNCERTAIN:
                    tag = "uncertain"
                elif status == MatchStatus.MISSING:
                    tag = "missing"

                self.tree.insert(
                    "",
                    "end",
                    iid=str(row.index),
                    values=(
                        check_mark,
                        row.position_display,
                        row.original_filename,
                        row.proposed_filename,
                        row.confidence_display,
                        row.status_display,
                    ),
                    tags=(tag,),
                )
            self._notify_count()

        def _toggle_row(self, iid: str) -> None:
            idx = int(iid)
            row = self._rows[idx]
            if not row.can_toggle:
                return
            row.approved = not row.approved
            row.match_item.approved = row.approved
            check_mark = "[x]" if row.approved else "[ ]"
            self.tree.set(iid, "approve", check_mark)
            self._notify_count()

        def _on_double_click(self, event: tk.Event) -> None:
            iid = self.tree.identify_row(event.y)
            if iid:
                self._toggle_row(iid)

        def _on_space_toggle(self, _event: tk.Event) -> None:
            selected = self.tree.selection()
            if selected:
                self._toggle_row(selected[0])

        def _notify_count(self) -> None:
            if self.on_selection_changed:
                approved_count = sum(1 for r in self._rows if r.approved)
                self.on_selection_changed(approved_count)
