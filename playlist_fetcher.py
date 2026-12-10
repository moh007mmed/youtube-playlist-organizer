"""
playlist_fetcher.py

Extracts YouTube playlist metadata (entries, original 1-based positions, titles,
video IDs, and availability status) without downloading any video files.
Uses yt-dlp with flat playlist extraction for speed on large playlists.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Callable, List, Optional
from urllib.parse import parse_qs, urlparse

try:
    import yt_dlp
except ImportError:  # pragma: no cover - handled gracefully for environments without yt-dlp
    yt_dlp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

UNAVAILABLE_TITLE_MARKERS = {
    "[deleted video]",
    "[private video]",
    "[unavailable video]",
    "deleted video",
    "private video",
}


class PlaylistFetchError(Exception):
    """Raised when a YouTube playlist URL is invalid or metadata cannot be retrieved."""


@dataclass(frozen=True)
class PlaylistEntry:
    """Represents a single item in a YouTube playlist at its original position."""

    position: int
    video_id: Optional[str]
    title: str
    url: Optional[str]
    is_available: bool = True
    status_reason: Optional[str] = None


@dataclass
class PlaylistData:
    """Container for fetched YouTube playlist metadata and all entries."""

    playlist_id: str
    title: str
    url: str
    entries: List[PlaylistEntry] = field(default_factory=list)

    @property
    def total_count(self) -> int:
        return len(self.entries)

    @property
    def available_count(self) -> int:
        return sum(1 for entry in self.entries if entry.is_available)

    @property
    def unavailable_count(self) -> int:
        return sum(1 for entry in self.entries if not entry.is_available)


def extract_playlist_id(url: str) -> Optional[str]:
    """Validate a YouTube playlist URL and return its playlist ID if present."""
    if not url or not isinstance(url, str):
        return None

    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        return None

    host = (parsed.hostname or "").lower()
    valid_hosts = {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
    }
    if host not in valid_hosts:
        return None

    query_params = parse_qs(parsed.query)
    list_values = query_params.get("list")
    if list_values and list_values[0].strip():
        playlist_id = list_values[0].strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{2,}", playlist_id):
            return playlist_id

    return None


def _is_entry_unavailable(raw_entry: Optional[dict]) -> tuple[bool, Optional[str]]:
    """Determine whether a raw yt-dlp playlist entry is deleted, private, or unavailable."""
    if raw_entry is None:
        return True, "Unavailable or removed entry"

    title = (raw_entry.get("title") or "").strip()
    lower_title = title.lower()
    availability = (raw_entry.get("availability") or "").strip().lower()

    if lower_title in UNAVAILABLE_TITLE_MARKERS:
        return True, title
    if availability in {"private", "unavailable", "needs_auth", "subscriber_only"}:
        return True, f"Availability: {availability}"
    if not raw_entry.get("id") and not title:
        return True, "Missing video ID and title"

    return False, None


class PlaylistFetcher:
    """Fetches YouTube playlist metadata using yt-dlp without downloading media."""

    def fetch(
        self,
        playlist_url: str,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> PlaylistData:
        """
        Fetch playlist metadata and ordered entries from a YouTube playlist URL.

        Args:
            playlist_url: Full YouTube playlist URL containing a `list=` parameter.
            progress_callback: Optional callback receiving `(entries_processed, status_message)`.
            cancel_event: Optional threading.Event to abort extraction early.

        Returns:
            PlaylistData containing ordered PlaylistEntry objects.
        """
        if yt_dlp is None:
            raise PlaylistFetchError(
                "yt-dlp is not installed. Please install dependencies via 'pip install -r requirements.txt'."
            )

        playlist_id = extract_playlist_id(playlist_url)
        if not playlist_id:
            raise PlaylistFetchError(
                "Invalid YouTube playlist URL. Please provide a URL containing a valid 'list=' parameter."
            )

        canonical_url = f"https://www.youtube.com/playlist?list={playlist_id}"
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "ignoreerrors": True,
            "noplaylist": False,
        }

        logger.info("Fetching playlist metadata for ID=%s", playlist_id)
        if progress_callback:
            progress_callback(0, "Connecting to YouTube...")

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(canonical_url, download=False)
        except Exception as exc:
            logger.exception("Failed to fetch playlist %s", playlist_id)
            raise PlaylistFetchError(f"Failed to fetch playlist metadata: {exc}") from exc

        if not info:
            raise PlaylistFetchError(
                "Could not retrieve playlist information. The playlist may be private, deleted, or unreachable."
            )

        raw_entries = info.get("entries")
        if raw_entries is None:
            raise PlaylistFetchError("No playlist entries were returned for this URL.")

        playlist_title = (info.get("title") or f"Playlist {playlist_id}").strip()
        entries: List[PlaylistEntry] = []

        for idx, raw_entry in enumerate(raw_entries, start=1):
            if cancel_event and cancel_event.is_set():
                raise PlaylistFetchError("Playlist fetch was cancelled by the user.")

            unavailable, reason = _is_entry_unavailable(raw_entry)
            if unavailable:
                raw_title = (raw_entry or {}).get("title") or "[Unavailable Video]"
                video_id = (raw_entry or {}).get("id")
                entries.append(
                    PlaylistEntry(
                        position=idx,
                        video_id=video_id,
                        title=str(raw_title).strip(),
                        url=f"https://www.youtube.com/watch?v={video_id}" if video_id else None,
                        is_available=False,
                        status_reason=reason,
                    )
                )
            else:
                video_id = raw_entry.get("id")
                title = (raw_entry.get("title") or f"Video {idx}").strip()
                video_url = raw_entry.get("url") or (
                    f"https://www.youtube.com/watch?v={video_id}" if video_id else None
                )
                entries.append(
                    PlaylistEntry(
                        position=idx,
                        video_id=video_id,
                        title=title,
                        url=video_url,
                        is_available=True,
                        status_reason=None,
                    )
                )

            if progress_callback and (idx % 10 == 0 or idx == 1):
                progress_callback(idx, f"Fetched {idx} playlist entries...")

        if progress_callback:
            progress_callback(len(entries), f"Completed fetching {len(entries)} entries.")

        logger.info(
            "Fetched playlist '%s' (%d total, %d available, %d unavailable)",
            playlist_title,
            len(entries),
            sum(1 for e in entries if e.is_available),
            sum(1 for e in entries if not e.is_available),
        )
        return PlaylistData(
            playlist_id=playlist_id,
            title=playlist_title,
            url=canonical_url,
            entries=entries,
        )
