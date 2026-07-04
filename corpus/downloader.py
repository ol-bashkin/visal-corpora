"""Pick file variants and download the pending queue."""
from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import requests

from . import db
from .danbooru import DanbooruClient

log = logging.getLogger(__name__)


def choose_url(post: dict) -> tuple[str, str] | None:
    """Pick (url, variant): original preferred, large as fallback."""
    if post.get("file_url"):
        return post["file_url"], "original"
    if post.get("large_file_url"):
        return post["large_file_url"], "large"
    return None


def download_pending(conn, client: DanbooruClient, data_dir: Path) -> Counter:
    """Download every pending/failed post; return counters per outcome.

    Per-post HTTP errors (404 etc.) mark the post failed and move on;
    DanbooruError (retries exhausted => network is down) propagates and aborts.
    """
    counts = Counter()
    for row in db.pending_downloads(conn):
        post = json.loads(row["raw_json"])
        choice = choose_url(post)
        if choice is None:
            db.set_download_status(conn, row["id"], "skipped_no_url")
            counts["skipped_no_url"] += 1
            conn.commit()
            continue
        url, variant = choice
        ext = PurePosixPath(urlsplit(url).path).suffix.lstrip(".") or post.get(
            "file_ext", "bin"
        )
        dest = data_dir / "images" / row["query_tag"] / f"{row['id']}.{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.download(url, dest)
        except (requests.HTTPError, OSError) as exc:
            log.warning("post %s: %s", row["id"], exc)
            db.set_download_status(conn, row["id"], "failed")
            counts["failed"] += 1
        else:
            local_path = dest.relative_to(data_dir).as_posix()
            db.mark_downloaded(conn, row["id"], url, variant, local_path)
            counts["downloaded"] += 1
        conn.commit()
    return counts
