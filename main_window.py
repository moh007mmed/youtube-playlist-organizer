"""
main_window.py

Modern, responsive Windows desktop GUI for YouTube Playlist Organizer.
Uses CustomTkinter when available (with automatic ttk fallback) and supports
Dark/Light themes, background threading, preview confirmation, optional
move-to-playlist-folder organization, results dashboard, missing/unmatched
inspection, operation history, undo, and JSON/CSV report export.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

from folder_scanner import FolderScanError, FolderScanner, LocalVideoFile
from history import HistoryManager, OrganizerReport, export_report_csv, export_report_json
from matcher import MatchingReport, MatchStatus, VideoMatcher
from playlist_fetcher import PlaylistData, PlaylistFetcher, PlaylistFetchError
from preview import PreviewTableFrame
from renamer import RenameExecutionResult, SafeRenamer, build_playlist_subfolder
from undo_manager import UndoManager

try:
    import customtkinter as ctk
except ImportError:  # pragma: no cover
    ctk = None  # type: ignore[assignment]

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

logger = logging.getLogger(__name__)


class MainWindow:
    """Main desktop application window."""

    def __init__(self) -> None:
        self.use_ctk = ctk is not None
        if self.use_ctk:
            ctk.set_appearance_mode("Dark")
            ctk.set_default_color_theme("blue")
            self.root = ctk.CTk()
        else:
            self.root = tk.Tk()

        self.root.title("YouTube Playlist Organizer")
        self.root.geometry("1140x780")
        self.root.minsize(960, 640)

        self.undo_manager = UndoManager()
        self.history_manager = HistoryManager(self.undo_manager)
        self.fetcher = PlaylistFetcher()
        self.scanner = FolderScanner()
        self.matcher = VideoMatcher()
        self.renamer = SafeRenamer(undo_manager=self.undo_manager)

        self.playlist_data: Optional[PlaylistData] = None
        self.local_files: list[LocalVideoFile] = []
        self.matching_report: Optional[MatchingReport] = None
        self.last_rename_result: Optional[RenameExecutionResult] = None
        self.cancel_event = threading.Event()
        self.current_theme = "Dark"

        self.url_var = tk.StringVar()
        self.folder_var = tk.StringVar()
        self.recursive_var = tk.BooleanVar(value=False)
        self.move_to_folder_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Ready. Paste a YouTube playlist URL and select a local folder.")
        self.approved_count_var = tk.StringVar(value="Approved for organize: 0")

        self.kpi_vars = {
            "total": tk.StringVar(value="0"),
            "matched": tk.StringVar(value="0"),
            "renamed": tk.StringVar(value="0"),
            "missing": tk.StringVar(value="0"),
            "unmatched": tk.StringVar(value="0"),
            "failed": tk.StringVar(value="0"),
        }

        self._build_ui()
        self._refresh_history_table()
        self.root.after(250, self._check_interrupted_operations)

    def _build_ui(self) -> None:
        top_bar = self._frame(self.root)
        top_bar.pack(fill="x", padx=16, pady=(14, 8))

        title_lbl = self._label(top_bar, "YouTube Playlist Organizer", font=("Segoe UI", 20, "bold"))
        title_lbl.pack(side="left")

        self.theme_btn = self._button(top_bar, "Light Theme", command=self._toggle_theme, width=110)
        self.theme_btn.pack(side="right", padx=(8, 0))

        self.undo_btn = self._button(top_bar, "Undo Last Batch", command=self._on_undo_last, width=130)
        self.undo_btn.pack(side="right", padx=6)

        # Input controls
        input_card = self._frame(self.root)
        input_card.pack(fill="x", padx=16, pady=6)

        url_row = self._frame(input_card)
        url_row.pack(fill="x", padx=10, pady=6)
        self._label(url_row, "Playlist URL:", width=110, anchor="w").pack(side="left")
        self.url_entry = self._entry(url_row, textvariable=self.url_var)
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(6, 8))
        self.fetch_btn = self._button(url_row, "Fetch Playlist", command=self._on_fetch_playlist, width=140)
        self.fetch_btn.pack(side="right")

        folder_row = self._frame(input_card)
        folder_row.pack(fill="x", padx=10, pady=6)
        self._label(folder_row, "Local Folder:", width=110, anchor="w").pack(side="left")
        self.folder_entry = self._entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(6, 8))
        self.browse_btn = self._button(folder_row, "Browse...", command=self._on_browse_folder, width=100)
        self.browse_btn.pack(side="left", padx=(0, 8))
        self.preview_btn = self._button(folder_row, "Preview Changes", command=self._on_preview_changes, width=140)
        self.preview_btn.pack(side="right")

        options_row = self._frame(input_card)
        options_row.pack(fill="x", padx=10, pady=(0, 6))
        self.recursive_chk = self._checkbox(options_row, "Scan subfolders", variable=self.recursive_var)
        self.recursive_chk.pack(side="left", padx=(116, 18))
        self.move_chk = self._checkbox(
            options_row,
            "Move matched videos into new playlist folder",
            variable=self.move_to_folder_var,
            command=self._on_move_option_toggled,
        )
        self.move_chk.pack(side="left")

        # KPI Dashboard
        kpi_frame = self._frame(self.root)
        kpi_frame.pack(fill="x", padx=16, pady=6)
        kpi_specs = [
            ("Total Entries", "total"),
            ("Matched", "matched"),
            ("Organized", "renamed"),
            ("Missing", "missing"),
            ("Unmatched Local", "unmatched"),
            ("Failed", "failed"),
        ]
        for label_text, key in kpi_specs:
            card = self._frame(kpi_frame, bordered=True)
            card.pack(side="left", fill="x", expand=True, padx=4)
            self._label(card, label_text, font=("Segoe UI", 10)).pack(pady=(6, 0))
            self._label(card, textvariable=self.kpi_vars[key], font=("Segoe UI", 16, "bold")).pack(pady=(0, 6))

        # Tabs: Preview | Missing & Unmatched | Operation History
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=16, pady=6)

        preview_tab = ttk.Frame(self.notebook)
        missing_tab = ttk.Frame(self.notebook)
        history_tab = ttk.Frame(self.notebook)

        self.notebook.add(preview_tab, text="Preview & Organize")
        self.notebook.add(missing_tab, text="Missing & Unmatched")
        self.notebook.add(history_tab, text="Operation History")

        self.preview_table = PreviewTableFrame(preview_tab, on_selection_changed=self._on_approved_changed)
        self.preview_table.pack(fill="both", expand=True, padx=6, pady=6)

        # Missing & Unmatched tab
        self.missing_text = tk.Text(missing_tab, wrap="word", state="disabled", font=("Consolas", 10))
        self.missing_text.pack(fill="both", expand=True, padx=8, pady=8)

        # Operation History tab
        hist_cols = ("batch_id", "playlist", "status", "renamed", "failed", "started_at")
        self.history_tree = ttk.Treeview(history_tab, columns=hist_cols, show="headings")
        for col, heading, width in [
            ("batch_id", "Batch ID", 140),
            ("playlist", "Playlist Title", 280),
            ("status", "Status", 120),
            ("renamed", "Organized", 80),
            ("failed", "Failed", 70),
            ("started_at", "Started At (UTC)", 180),
        ]:
            self.history_tree.heading(col, text=heading)
            self.history_tree.column(col, width=width, anchor="w" if col in {"batch_id", "playlist"} else "center")
        self.history_tree.pack(fill="both", expand=True, padx=8, pady=8)

        # Bottom action bar & progress indicator
        bottom_bar = self._frame(self.root)
        bottom_bar.pack(fill="x", padx=16, pady=(4, 14))

        self.progress = ttk.Progressbar(bottom_bar, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 6))

        controls_row = self._frame(bottom_bar)
        controls_row.pack(fill="x")

        self._label(controls_row, textvariable=self.status_var, anchor="w").pack(side="left", fill="x", expand=True)
        self._label(controls_row, textvariable=self.approved_count_var).pack(side="left", padx=12)

        self.export_json_btn = self._button(controls_row, "Export JSON", command=self._on_export_json, width=105)
        self.export_json_btn.pack(side="right", padx=(4, 0))
        self.export_csv_btn = self._button(controls_row, "Export CSV", command=self._on_export_csv, width=105)
        self.export_csv_btn.pack(side="right", padx=4)
        self.cancel_btn = self._button(controls_row, "Cancel", command=self._on_cancel, width=90)
        self.cancel_btn.pack(side="right", padx=4)
        self.organize_btn = self._button(controls_row, "Start Organizing", command=self._on_start_organizing, width=145)
        self.organize_btn.pack(side="right", padx=4)

    # --- Lightweight widget factories for CTk / ttk parity ---
    def _frame(self, parent: tk.Misc, bordered: bool = False):
        if self.use_ctk:
            return ctk.CTkFrame(parent, border_width=1 if bordered else 0)
        return ttk.Frame(parent, relief="groove" if bordered else "flat", padding=2)

    def _label(self, parent: tk.Misc, text: str = "", textvariable=None, font=None, width=None, anchor="center"):
        if self.use_ctk:
            kw = {"text": text, "anchor": anchor}
            if textvariable is not None:
                kw["textvariable"] = textvariable
            if font is not None:
                kw["font"] = font
            if width is not None:
                kw["width"] = width
            return ctk.CTkLabel(parent, **kw)
        kw = {"text": text, "anchor": anchor}
        if textvariable is not None:
            kw["textvariable"] = textvariable
        if font is not None:
            kw["font"] = font
        return ttk.Label(parent, **kw)

    def _entry(self, parent: tk.Misc, textvariable):
        if self.use_ctk:
            return ctk.CTkEntry(parent, textvariable=textvariable)
        return ttk.Entry(parent, textvariable=textvariable)

    def _button(self, parent: tk.Misc, text: str, command, width: int = 120):
        if self.use_ctk:
            return ctk.CTkButton(parent, text=text, command=command, width=width)
        return ttk.Button(parent, text=text, command=command)

    def _checkbox(self, parent: tk.Misc, text: str, variable, command=None):
        if self.use_ctk:
            kw = {"text": text, "variable": variable}
            if command is not None:
                kw["command"] = command
            return ctk.CTkCheckBox(parent, **kw)
        kw = {"text": text, "variable": variable}
        if command is not None:
            kw["command"] = command
        return ttk.Checkbutton(parent, **kw)

    # --- UI Actions ---
    def _toggle_theme(self) -> None:
        self.current_theme = "Light" if self.current_theme == "Dark" else "Dark"
        if self.use_ctk:
            ctk.set_appearance_mode(self.current_theme)
            self.theme_btn.configure(text="Dark Theme" if self.current_theme == "Light" else "Light Theme")

    def _on_browse_folder(self) -> None:
        selected = filedialog.askdirectory(title="Select Downloaded Videos Folder")
        if selected:
            self.folder_var.set(selected)

    def _on_move_option_toggled(self) -> None:
        if self.matching_report is not None:
            self.preview_table.load_report(
                self.matching_report,
                move_to_playlist_folder=self.move_to_folder_var.get(),
            )

    def _on_approved_changed(self, count: int) -> None:
        self.approved_count_var.set(f"Approved for organize: {count}")

    def _on_cancel(self) -> None:
        self.cancel_event.set()
        self.status_var.set("Cancelling active operation...")

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for btn in (self.fetch_btn, self.preview_btn, self.organize_btn, self.undo_btn):
            try:
                btn.configure(state=state)
            except Exception:
                pass

    def _on_fetch_playlist(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Please paste a YouTube playlist URL first.")
            return

        self.cancel_event.clear()
        self._set_busy(True)
        self.progress.configure(mode="indeterminate")
        self.progress.start(10)

        def worker() -> None:
            try:
                data = self.fetcher.fetch(
                    url,
                    progress_callback=lambda count, msg: self.root.after(0, self.status_var.set, msg),
                    cancel_event=self.cancel_event,
                )
                self.root.after(0, self._on_fetch_complete, data)
            except PlaylistFetchError as exc:
                self.root.after(0, self._on_worker_error, "Playlist Fetch Error", str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_fetch_complete(self, data: PlaylistData) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self._set_busy(False)
        self.playlist_data = data
        self.kpi_vars["total"].set(str(data.total_count))
        self.status_var.set(
            f"Fetched '{data.title}': {data.total_count} entries "
            f"({data.available_count} available, {data.unavailable_count} unavailable)."
        )

    def _on_preview_changes(self) -> None:
        if self.playlist_data is None:
            messagebox.showwarning("No Playlist", "Please fetch a YouTube playlist first.")
            return
        folder = self.folder_var.get().strip()
        if not folder:
            messagebox.showwarning("No Folder", "Please select a local folder first.")
            return

        self.cancel_event.clear()
        self._set_busy(True)
        self.progress.configure(mode="indeterminate")
        self.progress.start(10)

        def worker() -> None:
            try:
                files = self.scanner.scan(
                    folder,
                    recursive=self.recursive_var.get(),
                    progress_callback=lambda c, msg: self.root.after(0, self.status_var.set, msg),
                    cancel_event=self.cancel_event,
                )
                report = self.matcher.match(self.playlist_data, files)  # type: ignore[arg-type]
                self.root.after(0, self._on_preview_ready, files, report)
            except FolderScanError as exc:
                self.root.after(0, self._on_worker_error, "Folder Scan Error", str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_preview_ready(self, files: list[LocalVideoFile], report: MatchingReport) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self._set_busy(False)
        self.local_files = files
        self.matching_report = report

        self.preview_table.load_report(
            report,
            move_to_playlist_folder=self.move_to_folder_var.get(),
        )
        self.kpi_vars["total"].set(str(report.total_playlist_entries))
        self.kpi_vars["matched"].set(str(report.matched_count))
        self.kpi_vars["missing"].set(str(report.missing_count))
        self.kpi_vars["unmatched"].set(str(len(report.unmatched_files)))

        self._populate_missing_unmatched(report)
        self.status_var.set(
            f"Preview ready: {report.matched_count} matched, {report.uncertain_count} uncertain "
            f"(double-click rows to toggle), {report.missing_count} missing."
        )

    def _populate_missing_unmatched(self, report: MatchingReport) -> None:
        lines = ["=== MISSING PLAYLIST VIDEOS ==="]
        missing_items = [i for i in report.items if i.status == MatchStatus.MISSING and i.playlist_entry]
        if not missing_items:
            lines.append("None")
        else:
            for item in missing_items:
                entry = item.playlist_entry
                lines.append(f"  #{entry.position}: {entry.title} (ID: {entry.video_id or 'N/A'})")

        lines.append("\n=== UNAVAILABLE / DELETED YOUTUBE ENTRIES ===")
        unavail = [i for i in report.items if i.status == MatchStatus.UNAVAILABLE and i.playlist_entry]
        if not unavail:
            lines.append("None")
        else:
            for item in unavail:
                entry = item.playlist_entry
                lines.append(f"  #{entry.position}: {entry.title} ({entry.status_reason})")

        lines.append("\n=== UNMATCHED LOCAL FILES (UNCHANGED) ===")
        if not report.unmatched_files:
            lines.append("None")
        else:
            for lf in report.unmatched_files:
                lines.append(f"  - {lf.relative_path}")

        self.missing_text.configure(state="normal")
        self.missing_text.delete("1.0", "end")
        self.missing_text.insert("1.0", "\n".join(lines))
        self.missing_text.configure(state="disabled")

    def _on_start_organizing(self) -> None:
        if self.matching_report is None or self.playlist_data is None:
            messagebox.showwarning("No Preview", "Please preview changes before organizing files.")
            return

        base_folder = self.folder_var.get().strip()
        target_dir: Optional[Path] = None
        if self.move_to_folder_var.get():
            target_dir = build_playlist_subfolder(base_folder, self.playlist_data.title)

        plan = self.renamer.build_plan(self.matching_report.items, target_directory=target_dir)
        if not plan:
            messagebox.showinfo("Nothing to Organize", "No approved file renames or moves are pending.")
            return

        if target_dir is not None:
            confirm_msg = (
                f"You are about to move and rename {len(plan)} matched file(s) into:\n"
                f"{target_dir}\n\n"
                "Unmatched files will remain untouched in the source folder.\n"
                "Proceed?"
            )
        else:
            confirm_msg = (
                f"You are about to rename {len(plan)} file(s) in:\n{base_folder}\n\n"
                "Original extensions and playlist positions will be preserved.\n"
                "Proceed with renaming?"
            )

        if not messagebox.askyesno("Confirm File Organization", confirm_msg):
            return

        self.cancel_event.clear()
        self._set_busy(True)
        self.progress.configure(mode="determinate", value=0)

        def worker() -> None:
            result = self.renamer.execute_plan(
                plan=plan,
                playlist_url=self.playlist_data.url,  # type: ignore[union-attr]
                playlist_title=self.playlist_data.title,  # type: ignore[union-attr]
                folder_path=base_folder,
                progress_callback=lambda cur, tot, name: self.root.after(
                    0, self._on_rename_progress, cur, tot, name
                ),
                cancel_event=self.cancel_event,
            )
            self.root.after(0, self._on_rename_complete, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_rename_progress(self, current: int, total: int, filename: str) -> None:
        pct = int((current / max(total, 1)) * 100)
        self.progress.configure(value=pct)
        self.status_var.set(f"Organizing ({current}/{total}): {filename}")

    def _on_rename_complete(self, result: RenameExecutionResult) -> None:
        self._set_busy(False)
        self.last_rename_result = result
        self.kpi_vars["renamed"].set(str(result.renamed_count))
        self.kpi_vars["failed"].set(str(result.failed_count))
        self._refresh_history_table()
        state_msg = "cancelled" if result.cancelled else "completed"
        self.status_var.set(
            f"Organizing {state_msg}: {result.renamed_count} organized, {result.failed_count} failed."
        )
        messagebox.showinfo(
            "Organization Complete",
            f"Organized: {result.renamed_count}\nFailed: {result.failed_count}\nCancelled: {result.cancelled}",
        )

    def _on_undo_last(self) -> None:
        batch_id = self.undo_manager.get_last_undoable_batch_id()
        if not batch_id:
            messagebox.showinfo("Nothing to Undo", "No completed rename batches are available to undo.")
            return

        if not messagebox.askyesno("Confirm Undo", f"Undo all renames/moves in batch {batch_id[:8]}...?"):
            return

        res = self.undo_manager.undo_batch(batch_id)
        self._refresh_history_table()
        messagebox.showinfo(
            "Undo Complete",
            f"Restored: {res.restored_count} file(s)\nFailed: {res.failed_count}",
        )

    def _check_interrupted_operations(self) -> None:
        interrupted = self.undo_manager.get_interrupted_batches()
        if not interrupted:
            return
        latest = interrupted[0]
        if messagebox.askyesno(
            "Interrupted Operation Detected",
            f"An interrupted batch ('{latest.playlist_title}') was found.\n"
            "Would you like to roll back (undo) its completed changes now?",
        ):
            self.undo_manager.undo_batch(latest.batch_id)
            self._refresh_history_table()

    def _refresh_history_table(self) -> None:
        for item_id in self.history_tree.get_children():
            self.history_tree.delete(item_id)
        for batch in self.history_manager.get_recent_batches():
            self.history_tree.insert(
                "",
                "end",
                values=(
                    batch.batch_id[:8],
                    batch.playlist_title,
                    batch.status,
                    batch.renamed_count,
                    batch.failed_count,
                    batch.started_at,
                ),
            )

    def _build_report(self) -> Optional[OrganizerReport]:
        if self.matching_report is None or self.playlist_data is None:
            messagebox.showwarning("No Report Data", "Run Preview Changes first to generate a report.")
            return None
        return OrganizerReport.from_results(
            playlist_url=self.playlist_data.url,
            folder_path=self.folder_var.get().strip(),
            matching_report=self.matching_report,
            rename_result=self.last_rename_result,
        )

    def _on_export_json(self) -> None:
        report = self._build_report()
        if report is None:
            return
        target = filedialog.asksaveasfilename(
            title="Export Report as JSON",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json")],
        )
        if target:
            export_report_json(report, target)
            self.status_var.set(f"Exported JSON report to {Path(target).name}")

    def _on_export_csv(self) -> None:
        report = self._build_report()
        if report is None:
            return
        target = filedialog.asksaveasfilename(
            title="Export Report as CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
        )
        if target:
            export_report_csv(report, target)
            self.status_var.set(f"Exported CSV report to {Path(target).name}")

    def _on_worker_error(self, title: str, message: str) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self._set_busy(False)
        self.status_var.set(message)
        messagebox.showerror(title, message)

    def run(self) -> None:
        self.root.mainloop()
