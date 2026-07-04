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
