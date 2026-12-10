"""
main.py

Application entry point for YouTube Playlist Organizer.
Configures rotating file + console logging and launches MainWindow.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from main_window import MainWindow


def configure_logging() -> None:
    log_dir = Path.home() / ".youtube_playlist_organizer" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "organizer.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file, maxBytes=1_048_576, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)


def main() -> None:
    configure_logging()
    app = MainWindow()
    app.run()


if __name__ == "__main__":
    main()
