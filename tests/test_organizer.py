"""
Unit tests for YouTube Playlist Organizer core modules.
Run via: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import playlist_fetcher
from folder_scanner import FolderScanner, FolderScanError, extract_video_id_from_stem
from history import OrganizerReport, export_report_csv, export_report_json
from matcher import MatchMethod, MatchStatus, VideoMatcher, normalize_title
from playlist_fetcher import PlaylistData, PlaylistEntry, PlaylistFetcher, extract_playlist_id
from preview import build_preview_rows
from renamer import (
    SafeRenamer,
    build_playlist_subfolder,
    build_proposed_filename,
    sanitize_windows_filename,
)
from undo_manager import UndoManager


class TestPlaylistFetcher(unittest.TestCase):
    def test_extract_playlist_id_valid_and_invalid(self) -> None:
        self.assertEqual(
            extract_playlist_id("https://www.youtube.com/playlist?list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"),
            "PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf",
        )
        self.assertEqual(
            extract_playlist_id("https://youtube.com/watch?v=abc123def45&list=PL123456"),
            "PL123456",
        )
        self.assertIsNone(extract_playlist_id("https://example.com/playlist?list=PL123"))
        self.assertIsNone(extract_playlist_id("not-a-url"))

    def test_fetch_handles_unavailable_entries_and_preserves_positions(self) -> None:
        fake_info = {
            "title": "Web Dev Course",
            "entries": [
                {"id": "vid00000001", "title": "Introduction"},
                None,
                {"id": "vid00000003", "title": "[Private video]", "availability": "private"},
                {"id": "vid00000004", "title": "HTML Forms"},
            ],
        }

        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = fake_info

        with patch.object(playlist_fetcher, "yt_dlp") as mock_yt_dlp:
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            fetcher = PlaylistFetcher()
            data = fetcher.fetch("https://www.youtube.com/playlist?list=PLtest123")

        self.assertEqual(data.title, "Web Dev Course")
        self.assertEqual(data.total_count, 4)
        self.assertEqual(data.available_count, 2)
        self.assertEqual(data.unavailable_count, 2)
        self.assertEqual([e.position for e in data.entries], [1, 2, 3, 4])
        self.assertTrue(data.entries[0].is_available)
        self.assertFalse(data.entries[1].is_available)
        self.assertFalse(data.entries[2].is_available)
        self.assertTrue(data.entries[3].is_available)


class TestFolderScanner(unittest.TestCase):
    def test_extract_video_id_from_stem(self) -> None:
        self.assertEqual(extract_video_id_from_stem("Intro [dQw4w9WgXcQ]"), "dQw4w9WgXcQ")
        self.assertEqual(extract_video_id_from_stem("Intro (abc123XYZ_-)"), "abc123XYZ_-")
        self.assertEqual(extract_video_id_from_stem("Intro-vid00000001"), "vid00000001")
        self.assertIsNone(extract_video_id_from_stem("Just a normal video title"))

    def test_scan_filters_supported_formats_and_recursive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.mp4").write_bytes(b"123")
            (root / "b.MKV").write_bytes(b"123")
            (root / "notes.txt").write_text("ignore", encoding="utf-8")
            sub = root / "nested"
            sub.mkdir()
            (sub / "c.webm").write_bytes(b"123")

            scanner = FolderScanner()
            flat_files = scanner.scan(root, recursive=False)
            self.assertEqual([f.filename for f in flat_files], ["a.mp4", "b.MKV"])
            self.assertEqual(flat_files[1].extension, ".MKV")

            rec_files = scanner.scan(root, recursive=True)
            self.assertEqual([f.filename for f in rec_files], ["a.mp4", "b.MKV", "c.webm"])

    def test_scan_invalid_folder_raises(self) -> None:
        scanner = FolderScanner()
        with self.assertRaises(FolderScanError):
            scanner.scan("/nonexistent/path/xyz_123")


class TestMatcher(unittest.TestCase):
    def test_multi_method_matching_and_gaps(self) -> None:
        playlist = PlaylistData(
            playlist_id="PL1",
            title="Python Course",
            url="https://www.youtube.com/playlist?list=PL1",
            entries=[
                PlaylistEntry(1, "id_intro_01", "Introduction", None, True),
                PlaylistEntry(2, "id_missing2", "Deleted Lesson", None, False, "Deleted"),
                PlaylistEntry(3, "id_basics_3", "HTML Basics", None, True),
                PlaylistEntry(4, "id_forms_04", "HTML Forms & Validation", None, True),
                PlaylistEntry(5, "id_never_dl", "Deployment Guide", None, True),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in [
                "Random Clip [id_intro_01].mp4",
                "02 - HTML Basics (1080p).mkv",
                "HTML Forms and Validation Tutorial.mp4",
                "completely_unrelated_movie.avi",
            ]:
                (root / name).write_bytes(b"video")

            local_files = FolderScanner().scan(root)
            report = VideoMatcher().match(playlist, local_files)

        by_pos = {i.position: i for i in report.items}
        self.assertEqual(by_pos[1].status, MatchStatus.MATCHED)
        self.assertEqual(by_pos[1].method, MatchMethod.VIDEO_ID)
        self.assertEqual(by_pos[1].confidence, 100.0)

        self.assertEqual(by_pos[2].status, MatchStatus.UNAVAILABLE)

        self.assertEqual(by_pos[3].status, MatchStatus.MATCHED)
        self.assertEqual(by_pos[3].method, MatchMethod.NORMALIZED_TITLE)

        self.assertIn(by_pos[4].status, {MatchStatus.MATCHED, MatchStatus.UNCERTAIN})
        self.assertEqual(by_pos[5].status, MatchStatus.MISSING)
        self.assertEqual([u.filename for u in report.unmatched_files], ["completely_unrelated_movie.avi"])

    def test_normalize_title(self) -> None:
        self.assertEqual(normalize_title("01. HTML Basics [1080p]"), "html basics")


class TestRenamerAndUndo(unittest.TestCase):
    def test_sanitize_windows_filename(self) -> None:
        self.assertEqual(
            sanitize_windows_filename('C++: Intro <Part 1> / "Test"?*'),
            "C++_ Intro _Part 1_ _ _Test___",
        )
        self.assertEqual(sanitize_windows_filename("CON"), "_CON")
        self.assertEqual(build_proposed_filename(3, "HTML Forms", ".mp4"), "3. HTML Forms.mp4")

    def test_safe_rename_swap_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "history.db"
            undo_mgr = UndoManager(db_path=db_path)
            renamer = SafeRenamer(undo_manager=undo_mgr)

            f1 = root / "2. Alpha.mp4"
            f2 = root / "1. Beta.mp4"
            f1.write_text("alpha-content", encoding="utf-8")
            f2.write_text("beta-content", encoding="utf-8")

            playlist = PlaylistData(
                playlist_id="PL_SWAP",
                title="Swap Test",
                url="https://www.youtube.com/playlist?list=PL_SWAP",
                entries=[
                    PlaylistEntry(1, "aaaaaaaaaaa", "Alpha", None, True),
                    PlaylistEntry(2, "bbbbbbbbbbb", "Beta", None, True),
                ],
            )
            local_files = FolderScanner().scan(root)
            report = VideoMatcher().match(playlist, local_files)
            for item in report.items:
                item.approved = True

            plan = renamer.build_plan(report.items)
            res = renamer.execute_plan(
                plan=plan,
                playlist_url=playlist.url,
                playlist_title=playlist.title,
                folder_path=str(root),
            )

            self.assertEqual(res.renamed_count, 2)
            self.assertEqual(res.failed_count, 0)
            self.assertEqual((root / "1. Alpha.mp4").read_text(encoding="utf-8"), "alpha-content")
            self.assertEqual((root / "2. Beta.mp4").read_text(encoding="utf-8"), "beta-content")

            undo_res = undo_mgr.undo_batch(res.batch_id)
            self.assertEqual(undo_res.restored_count, 2)
            self.assertEqual(undo_res.failed_count, 0)
            self.assertEqual((root / "2. Alpha.mp4").read_text(encoding="utf-8"), "alpha-content")
            self.assertEqual((root / "1. Beta.mp4").read_text(encoding="utf-8"), "beta-content")
            undo_mgr.close()

    def test_move_to_playlist_subfolder_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "history.db"
            undo_mgr = UndoManager(db_path=db_path)
            renamer = SafeRenamer(undo_manager=undo_mgr)

            (root / "Intro [vid_a_11111].mp4").write_text("video-a", encoding="utf-8")
            (root / "Other_Playlist_Video.mkv").write_text("other-playlist", encoding="utf-8")

            playlist = PlaylistData(
                playlist_id="PL_MOVE",
                title="Web: Basics",
                url="https://www.youtube.com/playlist?list=PL_MOVE",
                entries=[
                    PlaylistEntry(1, "vid_a_11111", "Intro", None, True),
                ],
            )
            local_files = FolderScanner().scan(root)
            report = VideoMatcher().match(playlist, local_files)

            target_dir = build_playlist_subfolder(root, playlist.title)
            plan = renamer.build_plan(report.items, target_directory=target_dir)
            self.assertEqual(len(plan), 1)
            self.assertEqual(plan[0].proposed_filename, "Web_ Basics/1. Intro.mp4")

            res = renamer.execute_plan(
                plan=plan,
                playlist_url=playlist.url,
                playlist_title=playlist.title,
                folder_path=str(root),
            )
            self.assertEqual(res.renamed_count, 1)
            self.assertTrue((root / "Web_ Basics" / "1. Intro.mp4").exists())
            self.assertFalse((root / "Intro [vid_a_11111].mp4").exists())
            # Unmatched file from another playlist stays untouched in root
            self.assertTrue((root / "Other_Playlist_Video.mkv").exists())

            undo_res = undo_mgr.undo_batch(res.batch_id)
            self.assertEqual(undo_res.restored_count, 1)
            self.assertTrue((root / "Intro [vid_a_11111].mp4").exists())
            self.assertFalse((root / "Web_ Basics" / "1. Intro.mp4").exists())
            undo_mgr.close()


class TestHistoryAndPreview(unittest.TestCase):
    def test_preview_and_report_exports(self) -> None:
        playlist = PlaylistData(
            playlist_id="PL_EXP",
            title="Export Test",
            url="https://www.youtube.com/playlist?list=PL_EXP",
            entries=[
                PlaylistEntry(1, "id111111111", "Intro", None, True),
                PlaylistEntry(2, "id222222222", "Missing Video", None, True),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Intro [id111111111].mp4").write_bytes(b"123")
            (root / "extra.mkv").write_bytes(b"456")

            files = FolderScanner().scan(root)
            match_report = VideoMatcher().match(playlist, files)
            preview_rows = build_preview_rows(match_report, move_to_playlist_folder=True)
            self.assertEqual(len(preview_rows), 2)
            self.assertEqual(preview_rows[0].proposed_filename, "Export Test/1. Intro.mp4")
            self.assertEqual(preview_rows[1].status_display, "Missing")

            report = OrganizerReport.from_results(
                playlist_url=playlist.url,
                folder_path=str(root),
                matching_report=match_report,
            )
            json_path = export_report_json(report, root / "report.json")
            csv_path = export_report_csv(report, root / "report.csv")

            loaded_json = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded_json["total_playlist_entries"], 2)
            self.assertEqual(loaded_json["successfully_matched_videos"], 1)
            self.assertEqual(len(loaded_json["missing_videos"]), 1)
            self.assertEqual(loaded_json["unmatched_local_files"], ["extra.mkv"])

            with csv_path.open("r", encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))
            self.assertTrue(any(r[0] == "Missing Video" for r in rows))
            self.assertTrue(any(r[0] == "Unmatched Local File" for r in rows))


if __name__ == "__main__":
    unittest.main()
