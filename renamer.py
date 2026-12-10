"""
renamer.py

Safe, collision-resistant file renaming and organizing engine for Windows.
- Preserves original file extensions and playlist positions (including gaps).
- Optionally moves matched files into a dedicated subfolder named after the playlist.
- Sanitizes filenames and folder names for Windows compatibility.
- Uses two-phase staging when swaps/collisions occur within a batch.
- Never overwrites existing files and never deletes files.
- Supports cancellation and logs every step to UndoManager for recovery.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from matcher import MatchItem
from undo_manager import UndoManager

logger = logging.getLogger(__name__)

_WINDOWS_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MULTI_SPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(frozen=True)
class RenamePlanItem:
    """Represents a single planned file rename (and optional move)."""

    position: int
    source_path: Path
    target_path: Path
    original_filename: str
    proposed_filename: str
    confidence: float
    method: str


@dataclass
class RenameExecutionResult:
    """Summary of a rename/organize batch execution."""

    batch_id: str
    total_planned: int
    renamed_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    cancelled: bool = False
    target_folder: Optional[str] = None
    failures: List[tuple[str, str]] = field(default_factory=list)


def sanitize_windows_filename(title: str, max_length: int = 180) -> str:
    """Sanitize a video or playlist title so it is safe on Windows NTFS/FAT filesystems."""
    if not title:
        return "Untitled"

    cleaned = _WINDOWS_INVALID_CHARS_RE.sub("_", title)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    cleaned = cleaned.rstrip(". ")

    if not cleaned:
        cleaned = "Untitled"

    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(". ")

    return cleaned or "Untitled"


def build_proposed_filename(position: int, title: str, extension: str) -> str:
    """Format the proposed filename as `<position>. <sanitized_title><extension>`."""
    safe_title = sanitize_windows_filename(title)
    ext = extension if extension.startswith(".") else f".{extension}"
    return f"{position}. {safe_title}{ext}"


def build_playlist_subfolder(base_folder: str | Path, playlist_title: str) -> Path:
    """Build a sanitized subfolder path inside `base_folder` named after the playlist."""
    safe_folder_name = sanitize_windows_filename(playlist_title, max_length=120)
    return Path(base_folder) / safe_folder_name


def resolve_non_colliding_path(target_path: Path, reserved_paths: set[Path]) -> Path:
    """
    If `target_path` already exists on disk (outside the current batch's sources)
    or is already reserved in this batch, append ` (2)`, ` (3)`, etc.
    """
    candidate = target_path
    counter = 2
    while candidate.exists() or candidate in reserved_paths:
        candidate = target_path.with_name(f"{target_path.stem} ({counter}){target_path.suffix}")
        counter += 1
    return candidate


def _move_or_rename(src: Path, dst: Path) -> None:
    """Move/rename `src` to `dst`, creating destination parent directory if needed."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        src.rename(dst)
    except OSError:
        # Fallback if moving across volumes/filesystems
        shutil.move(str(src), str(dst))


class SafeRenamer:
    """Executes approved rename/move plans safely with two-phase collision avoidance."""

    def __init__(self, undo_manager: Optional[UndoManager] = None) -> None:
        self.undo_manager = undo_manager

    def build_plan(
        self,
        match_items: List[MatchItem],
        target_directory: Optional[str | Path] = None,
    ) -> List[RenamePlanItem]:
        """
        Build a concrete RenamePlanItem list from approved MatchItems.

        Args:
            match_items: List of MatchItem objects from VideoMatcher.
            target_directory: Optional destination folder (e.g. a playlist-named subfolder).
                              If omitted, files are renamed in place in their current folder.
        """
        plan: List[RenamePlanItem] = []
        dest_dir = Path(target_directory) if target_directory else None
        source_paths = {
            item.local_file.path
            for item in match_items
            if item.approved and item.local_file is not None and item.playlist_entry is not None
        }
        reserved_targets: set[Path] = set()

        for item in match_items:
            if not item.approved or item.local_file is None or item.playlist_entry is None:
                continue

            src = item.local_file.path
            proposed_name = build_proposed_filename(
                position=item.playlist_entry.position,
                title=item.playlist_entry.title,
                extension=item.local_file.extension,
            )
            parent_dir = dest_dir if dest_dir is not None else src.parent
            desired_target = parent_dir / proposed_name

            if desired_target == src:
                continue

            if (desired_target.exists() and desired_target not in source_paths) or (
                desired_target in reserved_targets
            ):
                desired_target = resolve_non_colliding_path(desired_target, reserved_targets | source_paths)

            reserved_targets.add(desired_target)
            display_proposed = (
                f"{parent_dir.name}/{desired_target.name}"
                if dest_dir is not None
                else desired_target.name
            )
            plan.append(
                RenamePlanItem(
                    position=item.playlist_entry.position,
                    source_path=src,
                    target_path=desired_target,
                    original_filename=src.name,
                    proposed_filename=display_proposed,
                    confidence=item.confidence,
                    method=item.method.value,
                )
            )

        return plan

    def execute_plan(
        self,
        plan: List[RenamePlanItem],
        playlist_url: str = "",
        playlist_title: str = "",
        folder_path: str = "",
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> RenameExecutionResult:
        """
        Execute a rename/move plan safely using two-phase renaming when needed to avoid
        overwrites or cyclic swaps.
        """
        batch_id = str(uuid.uuid4())
        target_folder_str = str(plan[0].target_path.parent) if plan else None
        result = RenameExecutionResult(
            batch_id=batch_id,
            total_planned=len(plan),
            target_folder=target_folder_str,
        )

        if not plan:
            return result

        if self.undo_manager:
            self.undo_manager.start_batch(
                batch_id=batch_id,
                playlist_url=playlist_url,
                playlist_title=playlist_title,
                folder_path=folder_path,
            )

        total = len(plan)
        source_set = {item.source_path for item in plan}
        staged: List[tuple[RenamePlanItem, Path]] = []

        # Phase 1: Stage files whose target path is currently occupied by another source in this batch
        for item in plan:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                break

            if not item.source_path.exists():
                msg = f"Source file no longer exists: {item.source_path}"
                logger.warning(msg)
                result.failed_count += 1
                result.failures.append((item.original_filename, msg))
                if self.undo_manager:
                    self.undo_manager.record_operation(
                        batch_id=batch_id,
                        position=item.position,
                        original_path=str(item.source_path),
                        new_path=str(item.target_path),
                        confidence=item.confidence,
                        status="FAILED",
                        error_message=msg,
                    )
                continue

            if item.target_path in source_set:
                temp_path = item.source_path.with_name(
                    f".__ytpo_tmp_{uuid.uuid4().hex[:8]}_{item.source_path.name}"
                )
                try:
                    item.source_path.rename(temp_path)
                    staged.append((item, temp_path))
                except OSError as exc:
                    msg = f"Staging rename failed: {exc}"
                    logger.error(msg)
                    result.failed_count += 1
                    result.failures.append((item.original_filename, msg))
            else:
                staged.append((item, item.source_path))

        # Phase 2: Move/rename each staged/source path to its final target_path
        for idx, (item, current_path) in enumerate(staged, start=1):
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                if current_path != item.source_path and current_path.exists() and not item.source_path.exists():
                    try:
                        current_path.rename(item.source_path)
                    except OSError:
                        pass
                continue

            final_target = item.target_path
            if final_target.exists():
                final_target = resolve_non_colliding_path(final_target, set())

            try:
                _move_or_rename(current_path, final_target)
                result.renamed_count += 1
                if self.undo_manager:
                    self.undo_manager.record_operation(
                        batch_id=batch_id,
                        position=item.position,
                        original_path=str(item.source_path),
                        new_path=str(final_target),
                        confidence=item.confidence,
                        status="RENAMED",
                    )
            except OSError as exc:
                msg = f"Rename/move failed: {exc}"
                logger.error("Failed to move/rename '%s' -> '%s': %s", current_path, final_target, exc)
                result.failed_count += 1
                result.failures.append((item.original_filename, msg))
                if current_path != item.source_path and current_path.exists() and not item.source_path.exists():
                    try:
                        current_path.rename(item.source_path)
                    except OSError:
                        pass
                if self.undo_manager:
                    self.undo_manager.record_operation(
                        batch_id=batch_id,
                        position=item.position,
                        original_path=str(item.source_path),
                        new_path=str(final_target),
                        confidence=item.confidence,
                        status="FAILED",
                        error_message=msg,
                    )

            if progress_callback:
                progress_callback(idx, total, item.proposed_filename)

        if self.undo_manager:
            final_status = "CANCELLED" if result.cancelled else "COMPLETED"
            self.undo_manager.finish_batch(batch_id, status=final_status)

        return result
