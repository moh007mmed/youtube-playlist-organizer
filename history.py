"""
history.py

Generates structured organization reports (JSON and CSV) and provides
access to historical operation batches and per-file logs.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from matcher import MatchingReport, MatchStatus
from renamer import RenameExecutionResult
from undo_manager import BatchRecord, OperationRecord, UndoManager


@dataclass
class OrganizerReport:
    """Comprehensive report of a playlist organization run."""

    generated_at: str
    playlist_title: str
    playlist_url: str
    folder_path: str
    total_playlist_entries: int
    successfully_matched_videos: int
    uncertain_matches: int
    successfully_renamed_files: int
    missing_videos: List[Dict[str, Any]] = field(default_factory=list)
    unavailable_videos: List[Dict[str, Any]] = field(default_factory=list)
    unmatched_local_files: List[str] = field(default_factory=list)
    failed_operations: List[Dict[str, str]] = field(default_factory=list)

    @classmethod
    def from_results(
        cls,
        playlist_url: str,
        folder_path: str,
        matching_report: MatchingReport,
        rename_result: Optional[RenameExecutionResult] = None,
    ) -> "OrganizerReport":
        missing = [
            {
                "position": item.playlist_entry.position,
                "title": item.playlist_entry.title,
                "video_id": item.playlist_entry.video_id,
            }
            for item in matching_report.items
            if item.status == MatchStatus.MISSING and item.playlist_entry is not None
        ]

        unavailable = [
            {
                "position": item.playlist_entry.position,
                "title": item.playlist_entry.title,
                "reason": item.playlist_entry.status_reason or "Unavailable",
            }
            for item in matching_report.items
            if item.status == MatchStatus.UNAVAILABLE and item.playlist_entry is not None
        ]

        unmatched = [lf.relative_path for lf in matching_report.unmatched_files]

        failed_ops = []
        renamed_count = 0
        if rename_result is not None:
            renamed_count = rename_result.renamed_count
            failed_ops = [
                {"filename": fname, "error": err} for fname, err in rename_result.failures
            ]

        return cls(
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            playlist_title=matching_report.playlist_title,
            playlist_url=playlist_url,
            folder_path=folder_path,
            total_playlist_entries=matching_report.total_playlist_entries,
            successfully_matched_videos=matching_report.matched_count,
            uncertain_matches=matching_report.uncertain_count,
            successfully_renamed_files=renamed_count,
            missing_videos=missing,
            unavailable_videos=unavailable,
            unmatched_local_files=unmatched,
            failed_operations=failed_ops,
        )


def export_report_json(report: OrganizerReport, output_path: str | Path) -> Path:
    """Export an OrganizerReport to a formatted JSON file."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(asdict(report), f, indent=2, ensure_ascii=False)
    return path


def export_report_csv(report: OrganizerReport, output_path: str | Path) -> Path:
    """Export an OrganizerReport summary and itemized discrepancies to CSV."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Category", "Position", "Name / Filename", "Details"])
        writer.writerow(["Summary", "", "Playlist Title", report.playlist_title])
        writer.writerow(["Summary", "", "Total Playlist Entries", report.total_playlist_entries])
        writer.writerow(["Summary", "", "Successfully Matched Videos", report.successfully_matched_videos])
        writer.writerow(["Summary", "", "Uncertain Matches", report.uncertain_matches])
        writer.writerow(["Summary", "", "Successfully Renamed Files", report.successfully_renamed_files])
        writer.writerow(["Summary", "", "Missing Videos", len(report.missing_videos)])
        writer.writerow(["Summary", "", "Unmatched Local Files", len(report.unmatched_local_files)])
        writer.writerow(["Summary", "", "Failed Operations", len(report.failed_operations)])

        for item in report.missing_videos:
            writer.writerow(
                ["Missing Video", item["position"], item["title"], item.get("video_id") or ""]
            )
        for item in report.unavailable_videos:
            writer.writerow(
                ["Unavailable Video", item["position"], item["title"], item.get("reason") or ""]
            )
        for fname in report.unmatched_local_files:
            writer.writerow(["Unmatched Local File", "", fname, "Not in playlist"])
        for fail in report.failed_operations:
            writer.writerow(["Failed Operation", "", fail["filename"], fail["error"]])

    return path


class HistoryManager:
    """Reads historical batches and operation logs from UndoManager."""

    def __init__(self, undo_manager: UndoManager) -> None:
        self.undo_manager = undo_manager

    def get_recent_batches(self, limit: int = 50) -> List[BatchRecord]:
        return self.undo_manager.list_batches(limit=limit)

    def get_batch_details(self, batch_id: str) -> List[OperationRecord]:
        return self.undo_manager.get_batch_operations(batch_id)
