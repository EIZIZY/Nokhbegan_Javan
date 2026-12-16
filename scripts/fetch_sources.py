"""Dev-only one-time RSS snapshot fetcher.

NEVER imported or invoked by runtime code under ``src/``.
Fetches raw RSS XML bytes untouched into ``data/sources/websites/<source_id>.xml``.
"""

from __future__ import annotations

import argparse
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

FEEDS: dict[str, str] = {
    "yjc_konkur": "https://www.yjc.ir/fa/rss/7/168",
    "yjc_edu": "https://www.yjc.ir/fa/rss/7/158",
    "yjc_sci": "https://www.yjc.ir/fa/rss/7",
    "irib_edu": "https://www.iribnews.ir/fa/rss/8/26",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def _configure_utf8_stdio() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def fetch_feed(source_id: str, url: str, out_dir: Path, timeout: int = 20) -> int:
    """Download raw XML bytes untouched, validate XML structure, and return item count."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read()

    root = ET.fromstring(raw_bytes)
    items = root.findall(".//item")
    if not items:
        # Fallback for Atom feeds
        items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    if not items:
        raise ValueError(f"Feed {source_id!r} parsed as XML but contains 0 items/entries")

    out_path = out_dir / f"{source_id}.xml"
    out_path.write_bytes(raw_bytes)
    return len(items)


def main() -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Fetch raw Iranian RSS XML feeds once.")
    parser.add_argument(
        "--source",
        action="append",
        choices=sorted(FEEDS.keys()),
        help="Optional specific feed ID(s) to fetch; defaults to all feeds.",
    )
    args = parser.parse_args()

    selected = {k: FEEDS[k] for k in args.source} if args.source else FEEDS
    root_dir = Path(__file__).resolve().parent.parent
    out_dir = root_dir / "data" / "sources" / "websites"
    out_dir.mkdir(parents=True, exist_ok=True)

    succeeded: list[str] = []
    for source_id, url in selected.items():
        try:
            count = fetch_feed(source_id, url, out_dir)
            print(f"[OK] {source_id}: saved {source_id}.xml ({count} items)")
            succeeded.append(source_id)
        except (urllib.error.URLError, TimeoutError, ET.ParseError, ValueError, OSError) as exc:
            print(f"[WARN] {source_id} ({url}) failed: {exc}", file=sys.stderr)

    min_required = 1 if args.source else 2
    if len(succeeded) < min_required:
        print(
            f"[ERROR] Need at least {min_required} valid RSS feed(s), only fetched {len(succeeded)}.",
            file=sys.stderr,
        )
        return 1

    print(f"[DONE] Fetched {len(succeeded)} feeds into {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
