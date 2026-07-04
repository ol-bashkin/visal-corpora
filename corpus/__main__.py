"""CLI: python -m corpus {fetch,stats} [--config config.toml]"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

from . import db, downloader
from .config import Config, ConfigError, load_config
from .danbooru import DanbooruClient, DanbooruError, build_query

log = logging.getLogger("corpus")


def make_client(cfg: Config) -> DanbooruClient:
    auth = (cfg.username, cfg.api_key) if cfg.username and cfg.api_key else None
    return DanbooruClient(user_agent=cfg.user_agent, auth=auth)


def cmd_fetch(cfg: Config) -> int:
    conn = db.connect(cfg.db_path)
    client = make_client(cfg)
    for tag in cfg.query_tags:
        query = build_query(tag, cfg.extra_tags, cfg.rating_letters)
        found = 0
        for page in client.search_pages(query, cfg.posts_per_tag):
            for post in page:
                db.upsert_post(conn, post, tag)
            conn.commit()
            found += len(page)
        log.info("%s: %d posts fetched", tag, found)
    counts = downloader.download_pending(conn, client, cfg.data_dir)
    log.info(
        "downloaded %d, failed %d, skipped %d",
        counts["downloaded"],
        counts["failed"],
        counts["skipped_no_url"],
    )
    _print_stats(conn)
    return 0


def cmd_stats(cfg: Config) -> int:
    _print_stats(db.connect(cfg.db_path))
    return 0


def _print_stats(conn) -> None:
    rows = db.stats_by_query(conn)
    if not rows:
        print("corpus is empty")
        return
    print(
        f"{'query_tag':<24}{'found':>7}{'done':>7}{'pend':>7}{'fail':>7}{'skip':>7}"
    )
    for r in rows:
        print(
            f"{r['query_tag']:<24}{r['found']:>7}{r['downloaded']:>7}"
            f"{r['pending']:>7}{r['failed']:>7}{r['skipped']:>7}"
        )


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=Path("config.toml"))
    parser = argparse.ArgumentParser(
        prog="corpus", description="Danbooru visual corpus fetcher"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", parents=[common], help="fetch metadata and download images")
    sub.add_parser("stats", parents=[common], help="print corpus summary")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        if args.command == "fetch":
            return cmd_fetch(cfg)
        return cmd_stats(cfg)
    except (DanbooruError, requests.HTTPError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
