from __future__ import annotations

import argparse
import json
import re
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from . import __version__
from .analyze import build
from .parse import load
from .pricing import Pricer, cache_dir, ensure_plotly, load_prices
from .render import render_html, summary


def _tokens(s: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKmM]?)", s.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"not a token count: {s!r} (try 300k or 400000)")
    return int(float(m.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2).lower()])


def _since(s: str) -> tuple[float, str]:
    m = re.fullmatch(r"(\d+)\s*d?", s.strip())
    if m:
        return time.time() - int(m.group(1)) * 86400, f"last {int(m.group(1))} days"
    try:
        return datetime.fromisoformat(s).timestamp(), f"since {s}"
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a day count or date: {s!r} (try 30d or 2026-11-01)") from None


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="claude-cache-report",
        description="Report how your Claude Code sessions spend tokens on prompt caching, "
        "compaction and long context. Reads transcripts in ~/.claude/projects; nothing leaves "
        "your machine except the daily price-list and one-time Plotly downloads.",
    )
    p.add_argument(
        "--since",
        type=_since,
        metavar="30d",
        help="only include the last N days (e.g. 30d) or since a date (2026-11-01)",
    )
    p.add_argument(
        "--dumb-zone",
        type=_tokens,
        default=400_000,
        metavar="400k",
        help="flag requests with more context than this (default: 400k)",
    )
    p.add_argument(
        "--region",
        default="global",
        help="Vertex AI region for pricing; non-global adds the regional markup (default: global)",
    )
    p.add_argument("--no-open", action="store_true", help="write the HTML report but don't open it")
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        metavar="FILE",
        help="write the HTML report to FILE instead of opening it",
    )
    p.add_argument("--json", action="store_true", help="print report data as JSON, no HTML")
    p.add_argument(
        "--projects-dir",
        type=Path,
        default=Path.home() / ".claude" / "projects",
        help="transcript folder (default: ~/.claude/projects)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    if not args.projects_dir.is_dir():
        print(f"error: no transcripts at {args.projects_dir}", file=sys.stderr)
        return 1
    since, since_label = args.since or (None, "all time")

    reqs, comps, files = load(args.projects_dir, since)
    if not reqs:
        print(f"No requests found in {args.projects_dir} ({since_label}).", file=sys.stderr)
        return 1
    prices, source = load_prices()
    data = build(
        reqs,
        comps,
        Pricer(prices, args.region),
        dumb_zone=args.dumb_zone,
        meta=dict(since_label=since_label, files=files, price_source=source),
    )

    if args.json:
        json.dump(data, sys.stdout, indent=2)
        print()
        return 0
    print(summary(data))
    html = render_html(data, ensure_plotly())
    out = args.output or (cache_dir() / "report.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"\nReport: {out}")
    if not args.output and not args.no_open:
        webbrowser.open(out.resolve().as_uri())
    return 0
