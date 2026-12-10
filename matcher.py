"""
matcher.py

Intelligent multi-method matching engine connecting YouTube playlist entries
to local video files:
1. Exact Video ID matching
2. Normalized title matching
3. Fuzzy string matching (RapidFuzz)
4. Keyword-based fallback matching

Low-confidence matches are flagged for manual review rather than auto-selected.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from folder_scanner import LocalVideoFile
from playlist_fetcher import PlaylistData, PlaylistEntry

try:
    from rapidfuzz import fuzz as _rapidfuzz_fuzz
except ImportError:  # pragma: no cover - fallback for test environments without rapidfuzz
    _rapidfuzz_fuzz = None  # type: ignore[assignment]

from difflib import SequenceMatcher

logger = logging.getLogger(__name__)

# Confidence thresholds (0 - 100)
HIGH_CONFIDENCE_THRESHOLD = 80.0
UNCERTAIN_CONFIDENCE_THRESHOLD = 55.0

_STOPWORDS: Set[str] = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "for",
    "on",
    "with",
    "at",
    "by",
    "from",
    "is",
    "it",
    "this",
    "that",
    "video",
    "part",
    "episode",
    "ep",
    "hd",
    "4k",
    "1080p",
    "720p",
    "480p",
    "360p",
    "official",
}

_LEADING_INDEX_RE = re.compile(r"^\s*(?:#?\d{1,4}[\s._\-:)]+)+")
_BRACKETED_TAG_RE = re.compile(r"[\[\(][^\]\)]{1,32}[\]\)]")
_QUALITY_TAG_RE = re.compile(r"\b(?:2160p|1440p|1080p|720p|480p|360p|4k|8k|hd|uhd|fhd)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


class MatchMethod(str, Enum):
    VIDEO_ID = "Video ID"
    NORMALIZED_TITLE = "Normalized Title"
    FUZZY = "Fuzzy (RapidFuzz)"
    KEYWORD = "Keyword Fallback"
    NONE = "None"


class MatchStatus(str, Enum):
    MATCHED = "Matched"
    UNCERTAIN = "Uncertain - Review"
    MISSING = "Missing"
    UNAVAILABLE = "Unavailable on YouTube"
    UNMATCHED_LOCAL = "Unmatched Local File"


@dataclass
class MatchItem:
    """Represents a single row in the matching/preview pipeline."""

    playlist_entry: Optional[PlaylistEntry]
    local_file: Optional[LocalVideoFile]
    confidence: float
    method: MatchMethod
    status: MatchStatus
    approved: bool = False

    @property
    def position(self) -> Optional[int]:
        return self.playlist_entry.position if self.playlist_entry else None

    @property
    def original_filename(self) -> str:
        return self.local_file.filename if self.local_file else "-"


@dataclass
class MatchingReport:
    """Complete matching output including matched, uncertain, missing, and unmatched items."""

    playlist_title: str
    total_playlist_entries: int
    items: List[MatchItem] = field(default_factory=list)
    unmatched_files: List[LocalVideoFile] = field(default_factory=list)

    @property
    def matched_count(self) -> int:
        return sum(1 for i in self.items if i.status == MatchStatus.MATCHED)

    @property
    def uncertain_count(self) -> int:
        return sum(1 for i in self.items if i.status == MatchStatus.UNCERTAIN)

    @property
    def missing_count(self) -> int:
        return sum(1 for i in self.items if i.status == MatchStatus.MISSING)

    @property
    def unavailable_count(self) -> int:
        return sum(1 for i in self.items if i.status == MatchStatus.UNAVAILABLE)


def normalize_title(text: str) -> str:
    """Normalize a video title or filename stem for comparison."""
    if not text:
        return ""
    cleaned = text.strip()
    cleaned = _LEADING_INDEX_RE.sub("", cleaned)
    cleaned = _BRACKETED_TAG_RE.sub(" ", cleaned)
    cleaned = _QUALITY_TAG_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("_", " ").replace("-", " ").replace(".", " ")
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip().lower()
    return cleaned


def extract_keywords(normalized_text: str) -> Set[str]:
    """Extract meaningful keywords from already-normalized text."""
    tokens = [tok for tok in normalized_text.split() if len(tok) > 1 and tok not in _STOPWORDS]
    return set(tokens)


def _fuzzy_similarity(a: str, b: str) -> float:
    """Compute fuzzy similarity (0-100) using RapidFuzz when available."""
    if not a or not b:
        return 0.0
    if _rapidfuzz_fuzz is not None:
        token_sort = float(_rapidfuzz_fuzz.token_sort_ratio(a, b))
        wratio = float(_rapidfuzz_fuzz.WRatio(a, b))
        return round(max(token_sort, wratio * 0.95), 2)
    # Pure-Python fallback for environments without rapidfuzz installed
    tokens_a = " ".join(sorted(a.split()))
    tokens_b = " ".join(sorted(b.split()))
    return round(SequenceMatcher(None, tokens_a, tokens_b).ratio() * 100.0, 2)


def _keyword_similarity(a_norm: str, b_norm: str) -> float:
    """Compute keyword-overlap fallback score (0-100)."""
    kw_a = extract_keywords(a_norm)
    kw_b = extract_keywords(b_norm)
    if not kw_a or not kw_b:
        return 0.0
    intersection = kw_a & kw_b
    if not intersection:
        return 0.0
    jaccard = len(intersection) / len(kw_a | kw_b)
    containment = len(intersection) / min(len(kw_a), len(kw_b))
    score = (0.55 * jaccard + 0.45 * containment) * 100.0
    # Cap keyword-only confidence below exact/high fuzzy unless very strong
    return round(min(score, 85.0), 2)


def score_pair(entry: PlaylistEntry, local_file: LocalVideoFile) -> Tuple[float, MatchMethod]:
    """
    Evaluate how well a PlaylistEntry matches a LocalVideoFile.
    Returns `(confidence_0_to_100, MatchMethod)`.
    """
    if entry.video_id and local_file.extracted_video_id:
        if entry.video_id == local_file.extracted_video_id:
            return 100.0, MatchMethod.VIDEO_ID

    entry_norm = normalize_title(entry.title)
    file_norm = normalize_title(local_file.stem)

    if not entry_norm or not file_norm:
        return 0.0, MatchMethod.NONE

    if entry_norm == file_norm:
        return 96.0, MatchMethod.NORMALIZED_TITLE

    fuzzy_score = _fuzzy_similarity(entry_norm, file_norm)
    keyword_score = _keyword_similarity(entry_norm, file_norm)

    if fuzzy_score >= keyword_score:
        return fuzzy_score, MatchMethod.FUZZY
    return keyword_score, MatchMethod.KEYWORD


class VideoMatcher:
    """Matches YouTube playlist entries to local video files with 1-to-1 assignment."""

    def __init__(
        self,
        high_threshold: float = HIGH_CONFIDENCE_THRESHOLD,
        uncertain_threshold: float = UNCERTAIN_CONFIDENCE_THRESHOLD,
    ) -> None:
        self.high_threshold = high_threshold
        self.uncertain_threshold = uncertain_threshold

    def match(self, playlist: PlaylistData, local_files: List[LocalVideoFile]) -> MatchingReport:
        """
        Match playlist entries against discovered local video files.
        Ensures each local file is assigned to at most one playlist entry.
        """
        available_entries = [e for e in playlist.entries if e.is_available]

        # Build all candidate pairs above uncertain_threshold
        candidates: List[Tuple[float, int, int, MatchMethod]] = []
        for e_idx, entry in enumerate(available_entries):
            for f_idx, local_file in enumerate(local_files):
                confidence, method = score_pair(entry, local_file)
                if confidence >= self.uncertain_threshold:
                    candidates.append((confidence, e_idx, f_idx, method))

        # Sort descending by confidence, then prefer Video ID / Normalized Title
        method_priority = {
            MatchMethod.VIDEO_ID: 4,
            MatchMethod.NORMALIZED_TITLE: 3,
            MatchMethod.FUZZY: 2,
            MatchMethod.KEYWORD: 1,
            MatchMethod.NONE: 0,
        }
        candidates.sort(key=lambda c: (c[0], method_priority[c[3]]), reverse=True)

        assigned_entries: Dict[int, Tuple[int, float, MatchMethod]] = {}
        used_files: Set[int] = set()

        for confidence, e_idx, f_idx, method in candidates:
            if e_idx in assigned_entries or f_idx in used_files:
                continue
            assigned_entries[e_idx] = (f_idx, confidence, method)
            used_files.add(f_idx)

        # Map available entry index back to original position
        avail_by_pos = {entry.position: idx for idx, entry in enumerate(available_entries)}
        items: List[MatchItem] = []

        for entry in playlist.entries:
            if not entry.is_available:
                items.append(
                    MatchItem(
                        playlist_entry=entry,
                        local_file=None,
                        confidence=0.0,
                        method=MatchMethod.NONE,
                        status=MatchStatus.UNAVAILABLE,
                        approved=False,
                    )
                )
                continue

            e_idx = avail_by_pos[entry.position]
            if e_idx in assigned_entries:
                f_idx, confidence, method = assigned_entries[e_idx]
                local_file = local_files[f_idx]
                if confidence >= self.high_threshold:
                    status = MatchStatus.MATCHED
                    approved = True
                else:
                    status = MatchStatus.UNCERTAIN
                    approved = False  # Low/uncertain confidence requires manual review

                items.append(
                    MatchItem(
                        playlist_entry=entry,
                        local_file=local_file,
                        confidence=confidence,
                        method=method,
                        status=status,
                        approved=approved,
                    )
                )
            else:
                items.append(
                    MatchItem(
                        playlist_entry=entry,
                        local_file=None,
                        confidence=0.0,
                        method=MatchMethod.NONE,
                        status=MatchStatus.MISSING,
                        approved=False,
                    )
                )

        unmatched_files = [lf for idx, lf in enumerate(local_files) if idx not in used_files]

        logger.info(
            "Matching complete: %d matched, %d uncertain, %d missing, %d unmatched local files",
            sum(1 for i in items if i.status == MatchStatus.MATCHED),
            sum(1 for i in items if i.status == MatchStatus.UNCERTAIN),
            sum(1 for i in items if i.status == MatchStatus.MISSING),
            len(unmatched_files),
        )

        return MatchingReport(
            playlist_title=playlist.title,
            total_playlist_entries=playlist.total_count,
            items=items,
            unmatched_files=unmatched_files,
        )
