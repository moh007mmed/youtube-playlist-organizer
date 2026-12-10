# YouTube Playlist Organizer

A modern, safe Windows desktop application built with Python that automatically matches, orders, and renames locally downloaded YouTube playlist videos according to their original playlist order on YouTube.

---

## Step-by-Step User Guide (From Setup to Organizing Files)

### 1. Choose How to Launch the App
- **Option A — One-Click `.exe` (No Python Required):**
  1. Go to the **Releases** (or **Actions**) tab on GitHub and download `YouTubePlaylistOrganizer.exe`.
  2. Double-click `YouTubePlaylistOrganizer.exe` to open the app immediately.
- **Option B — Auto-Setup Launcher (Requires Python 3.10+):**
  1. Download and extract the repository ZIP.
  2. Double-click **`setup_and_run.bat`**. It automatically creates `.venv`, installs all dependencies, and launches the app.

### 2. Organize Your Downloaded Videos
1. **Paste Playlist URL:** Copy the YouTube playlist link (containing `list=...`) and paste it into the **Playlist URL** field.
2. **Fetch Playlist:** Click **Fetch Playlist**. The app retrieves video titles, IDs, and original playlist positions without downloading any video files.
3. **Select Local Folder:** Click **Browse...** and choose the folder containing your downloaded videos.
   - Check **Scan subfolders** if your videos are inside nested directories.
   - Check **Move matched videos into new playlist folder** if your folder contains mixed videos from multiple playlists and you want matched videos moved into a clean subfolder named after the playlist.
4. **Preview Changes:** Click **Preview Changes** to inspect the proposed filenames, confidence scores, and match statuses (`Matched`, `Uncertain - Review`, `Missing`, `Unavailable`).
   - Double-click (or press `Space`) on any row to toggle whether it should be organized. Uncertain matches are unchecked by default for safety.
5. **Confirm & Organize:** Click **Start Organizing** and confirm the dialog. A progress bar tracks the operation, and unmatched files remain untouched.

### 3. Review, Undo, and Export Reports
- **Missing & Unmatched Tab:** Lists playlist videos missing from your folder, deleted/private YouTube entries, and local files that do not belong to the playlist.
- **Operation History Tab & Undo:** Every batch is recorded in SQLite. Click **Undo Last Batch** at any time to safely restore original filenames and locations.
- **Export Reports:** Click **Export CSV** or **Export JSON** to save a full summary of matched, renamed, missing, unmatched, and failed items.

---

## Publishing a New `.exe` Release on GitHub (For Maintainers)

1. Upload all project files (excluding `.venv/`, `dist/`, `build/`) to your GitHub repository.
2. GitHub Actions (`.github/workflows/build-windows.yml`) automatically builds `YouTubePlaylistOrganizer.exe` on every push to `main`—find it under **Actions → Build Windows Executable → Artifacts**.
3. To publish it publicly under **Releases**, create and push a version tag (e.g., `v1.0.0`) or create a Release on GitHub and attach `dist\YouTubePlaylistOrganizer.exe` built locally via **`build_exe.bat`**.

---

## Key Features

- **Metadata-Only Playlist Extraction:** Uses `yt-dlp` flat extraction for speed on large playlists and preserves position gaps for deleted/private entries.
- **Smart Multi-Stage Matching:** Exact Video ID extraction (`[id]`, `(id)`, `-id`) → Normalized title → RapidFuzz fuzzy matching → Keyword fallback.
- **Supported Formats:** `.mp4`, `.mkv`, `.webm`, `.avi`, `.mov`, `.m4v`, `.flv` (original extensions preserved).
- **Safe & Collision-Resistant:** Windows filename sanitization, two-phase swap staging, zero overwrites, cancellation support, and crash recovery.
- **Dark & Light Themes:** Built with CustomTkinter and responsive background threading.

## Architecture

| Module | Responsibility |
| :--- | :--- |
| `playlist_fetcher.py` | Extracts YouTube playlist metadata and preserves original positions via `yt-dlp`. |
| `folder_scanner.py` | Scans local folders (with optional recursion) for supported video formats and embedded IDs. |
| `matcher.py` | 1-to-1 multi-method video matching engine with confidence thresholds. |
| `renamer.py` | Windows-safe filename sanitization, playlist subfolder creation, and two-phase collision-free renaming/moving. |
| `undo_manager.py` | SQLite operation journal supporting full batch undo and crash recovery. |
| `history.py` | Operation history queries and JSON/CSV report generation. |
| `preview.py` | Preview data model and interactive approval table. |
| `main_window.py` | CustomTkinter/Tkinter GUI with Dark/Light themes and background worker threads. |
| `main.py` | Application entry point and rotating log configuration. |

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
