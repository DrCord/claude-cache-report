"""Read Claude Code transcripts (~/.claude/projects/**/*.jsonl) into request and compaction records."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import astuple, dataclass
from datetime import datetime
from pathlib import Path


@dataclass(slots=True)
class Request:
    ts: float  # epoch seconds
    thread: str  # one per transcript file: a main thread or one sub-agent
    session: str
    project: str
    sub: bool
    model: str
    inp: int  # uncached input tokens
    cr: int  # cache read
    cw5: int  # cache write, 5 minute TTL
    cw1: int  # cache write, 1 hour TTL
    out: int

    @property
    def cached(self) -> int:
        return self.cr + self.cw5 + self.cw1

    @property
    def ctx(self) -> int:
        """Total prompt size of this request."""
        return self.inp + self.cached


@dataclass(slots=True)
class Compaction:
    ts: float
    session: str
    project: str
    sub: bool
    kind: str  # "manual" | "idle" | "auto"
    pre: int
    post: int
    threads: list[str]  # every transcript file holding this compaction (forks copy it)


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _request(d: dict, thread: str, session: str, project: str, sub: bool) -> Request | None:
    msg = d.get("message") or {}
    u = msg.get("usage")
    model = msg.get("model") or ""
    ts = _ts(d.get("timestamp"))
    if not u or ts is None or model.startswith("<") or d.get("isApiErrorMessage"):
        return None
    cc = u.get("cache_creation") or {}
    total_w = u.get("cache_creation_input_tokens") or 0
    cw1 = cc.get("ephemeral_1h_input_tokens") or 0
    cw5 = cc.get("ephemeral_5m_input_tokens")
    cw5 = (total_w - cw1) if cw5 is None else cw5
    r = Request(
        ts,
        thread,
        session,
        project,
        sub,
        model,
        u.get("input_tokens") or 0,
        u.get("cache_read_input_tokens") or 0,
        cw5,
        cw1,
        u.get("output_tokens") or 0,
    )
    return r if r.ctx or r.out else None


def _parse_file(path: Path, sub: bool, session: str) -> tuple[list[Request], list[Compaction]]:
    project = path.parent.name if not sub else path.parent.parent.parent.name
    # Records of one API response are logged once per content block; keep the last (final usage).
    by_msg: dict[str, tuple[Request, int]] = {}
    boundaries: list[tuple[int, dict, float]] = []
    idle_marks: list[int] = []
    cwd_name: str | None = None
    n = 0
    with path.open("rb") as fh:  # bytes: skip decoding the many lines we don't need
        for n, line in enumerate(fh):
            if b'"usage"' not in line and b"compact_boundary" not in line and b"while idle" not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if cwd_name is None and d.get("cwd"):
                cwd_name = Path(d["cwd"].replace("\\", "/")).name or None
            t = d.get("type")
            if t == "assistant":
                r = _request(d, str(path), session, project, sub)
                mid = (d.get("message") or {}).get("id") or f"{path}:{n}"
                if r:
                    prev = by_msg.get(mid)
                    if prev is None:
                        by_msg[mid] = (r, n)
                    else:  # earliest timestamp, latest usage
                        r.ts = min(r.ts, prev[0].ts)
                        by_msg[mid] = (r, n)
            elif d.get("subtype") == "compact_boundary":
                ts = _ts(d.get("timestamp"))
                if ts is not None:
                    boundaries.append((n, d.get("compactMetadata") or {}, ts))
            elif d.get("subtype") == "informational" and "while idle" in (d.get("content") or ""):
                idle_marks.append(n)
    project = cwd_name or project
    compactions = []
    idle_at: set[int] = set()
    for m in idle_marks:  # the notice sits a few records from its compact_boundary
        near = min(boundaries, key=lambda b: abs(b[0] - m), default=None)
        if near and abs(near[0] - m) <= 60:
            idle_at.add(near[0])
    for n, meta, ts in boundaries:
        idle = n in idle_at
        kind = "idle" if idle else ("manual" if meta.get("trigger") == "manual" else "auto")
        compactions.append(
            Compaction(
                ts,
                session,
                project,
                sub,
                kind,
                meta.get("preTokens") or 0,
                meta.get("postTokens") or 0,
                [str(path)],
            )
        )
    out = [r for r, _ in by_msg.values()]
    for r in out:
        r.project = project
    return out, compactions


def iter_transcripts(root: Path) -> Iterator[tuple[Path, bool, str]]:
    for path in root.rglob("*.jsonl"):
        parts = path.relative_to(root).parts
        if "subagents" in parts:
            yield path, True, parts[parts.index("subagents") - 1]
        elif len(parts) == 2:
            yield path, False, path.stem


def _work(job: tuple[str, bool, str]) -> tuple[list[tuple], list[tuple]]:
    path, sub, session = job
    rs, cs = _parse_file(Path(path), sub, session)
    return [astuple(r) for r in rs], [astuple(c) for c in cs]


def load(root: Path, since: float | None = None) -> tuple[list[Request], list[Compaction], int]:
    """Parse every transcript under root. Returns (requests, compactions, files_read)."""
    seen: set[tuple[str, float, int, int]] = set()
    seen_comps: dict[tuple[float, bool, int, int], Compaction] = {}
    reqs: list[Request] = []
    comps: list[Compaction] = []
    jobs = [
        (str(p), sub, sess)
        for p, sub, sess in sorted(iter_transcripts(root))  # stable order on every OS
        if since is None or p.stat().st_mtime >= since
    ]
    files = len(jobs)
    if len(jobs) > 16:
        with ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
            results = list(pool.map(_work, jobs, chunksize=8))
    else:
        results = [_work(j) for j in jobs]
    for rts, cts in results:
        rs = [Request(*t) for t in rts]
        cs = [Compaction(*t) for t in cts]
        for r in rs:  # forked sessions replay their parent's history: count each response once
            key = (r.model, r.ts, r.cr, r.out)
            if key in seen:
                continue
            seen.add(key)
            if since is None or r.ts >= since:
                reqs.append(r)
        for c in cs:  # forks copy their parent's compact_boundary records too: count each once
            key = (c.ts, c.sub, c.pre, c.post)
            kept = seen_comps.get(key)
            if kept is None:
                seen_comps[key] = c
                if since is None or c.ts >= since:
                    comps.append(c)
                continue
            # Every copy still breaks the cache in its own thread, whichever copy is counted.
            kept.threads += c.threads
            if c.kind == "idle":  # the idle notice may sit near only one of the copies
                kept.kind = "idle"
    reqs.sort(key=lambda r: r.ts)
    comps.sort(key=lambda c: c.ts)
    return reqs, comps, files
