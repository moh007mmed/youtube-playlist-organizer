"""
folder_scanner.py

Scans a local directory (optionally recursively) for supported video files,
preserving original extensions and extracting embedded YouTube video IDs
when present in filenames.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Set

logger = logging.getLogger(__name__)

SUPPORTED_VIDEO_EXTENSIONS: Set[str] = {
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".m4v",
    ".flv",
}

# Common yt-dlp / youtube-dl video ID patterns in filenames:
# e.g. "My Video [dQw4w9WgXcQ].mp4", "My Video (dQw4w9WgXcQ).mp4", "My Video-dQw4w9WgXcQ.mp4"
_BRACKET_ID_RE = re.compile(r"[\[\(]([A-Za-z0-9_-]{11})[\]\)]")
_SUFFIX_ID_RE = re.compile(r"(?:^|[\s_-])([A-Za-z0-9_-]{11})$")


class FolderScanError(Exception):
    """Raised when the target folder is invalid or unreadable."""


@dataclass(frozen=True)
class LocalVideoFile:
    """Represents a discovered local video file."""

    path: Path
    filename: str
    stem: str
    extension: str
    size_bytes: int
    relative_path: str
    extracted_video_id: Optional[str] = None


def extract_video_id_from_stem(stem: str) -> Optional[str]:
    """
    Attempt to extract an 11-character YouTube video ID from a filename stem.
    Prioritizes bracketed/parenthesized IDs like `[dQw4w9WgXcQ]` or `(dQw4w9WgXcQ)`.
    """
    if not stem:
        return None

    bracket_matches = _BRACKET_ID_RE.findall(stem)
    if bracket_matches:
        return bracket_matches[-1]

    suffix_match = _SUFFIX_ID_RE.search(stem)
    if suffix_match:
        candidate = suffix_match.group(1)
        # Avoid false positives on purely alphabetic common words of length 11
        if any(ch.isdigit() or ch in {"-", "_"} for ch in candidate):
            return candidate

    return None


class FolderScanner:
    """Scans a local folder for supported video files."""

    def __init__(self, supported_extensions: Optional[Set[str]] = None) -> None:
        self.supported_extensions = {
            ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            for ext in (supported_extensions or SUPPORTED_VIDEO_EXTENSIONS)
        }

    def scan(
        self,
        folder_path: str | Path,
        recursive: bool = False,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[LocalVideoFile]:
        """
        Scan `folder_path` for supported video files.

        Args:
            folder_path: Root directory to scan.
            recursive: Whether to scan subdirectories recursively.
            progress_callback: Optional callback `(count, message)`.
            cancel_event: Optional threading.Event to cancel scanning.

        Returns:
            Sorted list of LocalVideoFile objects.
        """
        root = Path(folder_path)
        if not root.exists():
            raise FolderScanError(f"Folder does not exist: {root}")
        if not root.is_dir():
            raise FolderScanError(f"Selected path is not a directory: {root}")

        logger.info("Scanning folder '%s' (recursive=%s)", root, recursive)
        iterator = root.rglob("*") if recursive else root.iterdir()
        discovered: List[LocalVideoFile] = []

        try:
            for item in iterator:
                if cancel_event and cancel_event.is_set():
                    raise FolderScanError("Folder scan was cancelled by the user.")

                if not item.is_file():
                    continue

                ext = item.suffix.lower()
                if ext not in self.supported_extensions:
                    continue

                try:
                    size_bytes = item.stat().st_size
                except OSError:
                    size_bytes = 0

                rel_path = str(item.relative_to(root))
                stem = item.stem
                video_id = extract_video_id_from_stem(stem)

                discovered.append(
                    LocalVideoFile(
                        path=item,
                        filename=item.name,
                        stem=stem,
                        extension=item.suffix,  # Preserve exact original case
                        size_bytes=size_bytes,
                        relative_path=rel_path,
                        extracted_video_id=video_id,
                    )
                )

                if progress_callback and len(discovered) % 25 == 0:
                    progress_callback(len(discovered), f"Found {len(discovered)} video files...")
        except PermissionError as exc:
            raise FolderScanError(f"Permission denied while scanning folder: {exc}") from exc

        discovered.sort(key=lambda f: f.relative_path.lower())
        if progress_callback:
            progress_callback(len(discovered), f"Scan complete: {len(discovered)} video files found.")

        logger.info("Found %d supported video files in '%s'", len(discovered), root)
        return discovered
