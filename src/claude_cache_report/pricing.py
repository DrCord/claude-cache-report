"""Model prices from LiteLLM's public price list, cached for a day on disk."""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

PRICES_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
PLOTLY_URL = "https://cdn.plot.ly/plotly-2.35.2.min.js"
MAX_AGE_S = 24 * 3600
# Vertex AI charges ~10% more on regional (non-global) endpoints for current Claude models.
REGIONAL_MARKUP = 1.10


def cache_dir() -> Path:
    d = Path.home() / ".cache" / "claude-cache-report"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _download(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "claude-cache-report"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https URLs)
        return r.read()


def load_prices(directory: Path | None = None) -> tuple[dict, str]:
    """Return (claude price entries, human-readable source note)."""
    path = (directory or cache_dir()) / "prices.json"
    fresh = path.exists() and time.time() - path.stat().st_mtime < MAX_AGE_S
    if not fresh:
        try:
            data = json.loads(_download(PRICES_URL))
            claude = {k: v for k, v in data.items() if "claude" in k and isinstance(v, dict)}
            path.write_text(json.dumps(claude), encoding="utf-8")
        except Exception as e:  # network down, rate limited, bad JSON...
            if not path.exists():
                print(f"warning: could not download prices ({e}); costs will be $0", file=sys.stderr)
                return {}, "unavailable"
            print(f"warning: price refresh failed ({e}); using stale cache", file=sys.stderr)
    return json.loads(path.read_text(encoding="utf-8")), f"LiteLLM, cached {_age(path)}"


def _age(path: Path) -> str:
    h = (time.time() - path.stat().st_mtime) / 3600
    return "just now" if h < 0.1 else f"{h:.0f}h ago"


def ensure_plotly(directory: Path | None = None) -> str | None:
    """Return the Plotly JS source (downloading it once), or None if unavailable offline."""
    path = (directory or cache_dir()) / "plotly.min.js"
    if not path.exists():
        try:
            path.write_bytes(_download(PLOTLY_URL, timeout=120))
        except Exception as e:
            print(
                f"warning: could not download Plotly ({e}); report will load it from CDN",
                file=sys.stderr,
            )
            return None
    return path.read_text(encoding="utf-8")


_DATE = re.compile(r"[-@]\d{8}$")
_TIER = re.compile(r"input_cost_per_token_above_(\d+)k_tokens$")


class Pricer:
    """Per-request dollar cost at list price, with long-context tiers and region markup."""

    def __init__(self, prices: dict, region: str = "global"):
        self.prices = prices
        self.markup = 1.0 if region.lower() == "global" else REGIONAL_MARKUP
        self.region = region
        self._entry: dict[str, dict | None] = {}
        self.unpriced: set[str] = set()

    def entry(self, model: str) -> dict | None:
        if model not in self._entry:
            self._entry[model] = self._find(model)
            if self._entry[model] is None:
                self.unpriced.add(model)
        return self._entry[model]

    def _find(self, model: str) -> dict | None:
        base = re.sub(r"\[.*\]$", "", model)
        stripped = _DATE.sub("", base)
        order = ("vertex_ai/", "anthropic/", "") if self.markup != 1.0 else ("", "anthropic/", "vertex_ai/")
        for name in (base, stripped):
            for prefix in order:
                e = self.prices.get(prefix + name)
                if e and "input_cost_per_token" in e:
                    return e
        return None

    def rates(self, model: str, context: int) -> dict[str, float]:
        """$/token for input, cache read, 5m write, 1h write, output at this context size."""
        p = self.entry(model)
        if p is None:
            return dict(inp=0.0, cr=0.0, w5=0.0, w1=0.0, out=0.0)
        tiers = [int(m.group(1)) for k in p if (m := _TIER.match(k))]
        t = max((x for x in tiers if context > x * 1000), default=None)

        def get(field: str, default: float = 0.0) -> float:
            if t is not None and f"{field}_above_{t}k_tokens" in p:
                return p[f"{field}_above_{t}k_tokens"]
            return p.get(field, default)

        inp = get("input_cost_per_token")
        w5 = get("cache_creation_input_token_cost", inp * 1.25)
        r = dict(
            inp=inp,
            cr=get("cache_read_input_token_cost", inp * 0.1),
            w5=w5,
            w1=get("cache_creation_input_token_cost_above_1hr", inp * 2.0),
            out=get("output_cost_per_token"),
        )
        return {k: v * self.markup for k, v in r.items()}
