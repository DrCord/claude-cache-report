"""Turn parsed requests into the report data (also the --json output)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from .parse import Compaction, Request
from .pricing import Pricer

TTL_5M, TTL_1H = 300, 3600
GAP_BUCKETS = [
    ("under 5 min", 0, TTL_5M),
    ("5-60 min", TTL_5M, TTL_1H),
    ("over 1 hour", TTL_1H, 1e18),
]
CTX_EDGES = [0, 50_000, 100_000, 200_000, 300_000, 400_000, 500_000, 700_000, 1_000_000, 10**9]


def _costs(r: Request, p: Pricer) -> dict[str, float]:
    k = p.rates(r.model, r.ctx)
    return dict(
        input=r.inp * k["inp"],
        cache_read=r.cr * k["cr"],
        write_5m=r.cw5 * k["w5"],
        write_1h=r.cw1 * k["w1"],
        output=r.out * k["out"],
    )


def _replay(thread: list[Request], p: Pricer, ttl: int, breaks: list[float]) -> dict[str, float]:
    """Re-price a thread as if every cache write used `ttl`. A prefix is reused only if the
    previous request in the thread was within `ttl` seconds and no compaction intervened."""
    cost = reads = writes = 0.0
    prev: Request | None = None
    for r in thread:
        k = p.rates(r.model, r.ctx)
        hit = prev is not None and r.ts - prev.ts <= ttl and not any(prev.ts < b <= r.ts for b in breaks)
        read = min(prev.cached, r.cached) if hit and prev else 0
        write = r.cached - read
        cost += r.inp * k["inp"] + read * k["cr"] + write * (k["w5"] if ttl == TTL_5M else k["w1"])
        cost += r.out * k["out"]
        reads += read
        writes += write
        prev = r
    return dict(cost=cost, read_tokens=reads, write_tokens=writes)


def build(
    reqs: list[Request], comps: list[Compaction], pricer: Pricer, *, dumb_zone: int, meta: dict
) -> dict:
    cats = ("input", "cache_read", "write_5m", "write_1h", "output")
    tot = dict.fromkeys(cats, 0.0)
    tok = dict(input=0, cache_read=0, cache_write=0, output=0)
    by_model: dict[str, dict] = defaultdict(lambda: dict(requests=0, cost=0.0, read=0, write=0, inp=0))
    by_day: dict[str, dict] = defaultdict(lambda: dict.fromkeys(cats, 0.0))
    sessions: dict[str, dict] = {}
    threads: dict[str, list[Request]] = defaultdict(list)
    split = {s: dict.fromkeys(cats, 0.0) | dict(requests=0, cached=0, read=0) for s in ("main", "sub")}
    ctx_hist = [dict(lo=lo, hi=hi, requests=0, cost=0.0) for lo, hi in zip(CTX_EDGES, CTX_EDGES[1:])]
    dz = dict(requests=0, cost=0.0)
    long_ctx = dict(requests=0, cost=0.0)
    total_cost = 0.0

    for r in reqs:
        c = _costs(r, pricer)
        cost = sum(c.values())
        total_cost += cost
        for k in cats:
            tot[k] += c[k]
        tok["input"] += r.inp
        tok["cache_read"] += r.cr
        tok["cache_write"] += r.cw5 + r.cw1
        tok["output"] += r.out
        m = by_model[r.model]
        m["requests"] += 1
        m["cost"] += cost
        m["read"] += r.cr
        m["write"] += r.cw5 + r.cw1
        m["inp"] += r.inp
        day = datetime.fromtimestamp(r.ts).strftime("%Y-%m-%d")
        for k in cats:
            by_day[day][k] += c[k]
        s = split["sub" if r.sub else "main"]
        for k in cats:
            s[k] += c[k]
        s["requests"] += 1
        s["cached"] += r.cached
        s["read"] += r.cr
        threads[r.thread].append(r)
        se = sessions.setdefault(
            r.session,
            dict(
                session=r.session[:8],
                project=r.project,
                requests=0,
                cost=0.0,
                dz_cost=0.0,
                peak=0,
                first=r.ts,
                last=r.ts,
            ),
        )
        se["requests"] += 1
        se["cost"] += cost
        se["peak"] = max(se["peak"], r.ctx)
        se["last"] = max(se["last"], r.ts)
        for h in ctx_hist:
            if h["lo"] <= r.ctx < h["hi"]:
                h["requests"] += 1
                h["cost"] += cost
                break
        if r.ctx > dumb_zone:
            dz["requests"] += 1
            dz["cost"] += cost
            se["dz_cost"] += cost
        if r.ctx > 200_000:
            long_ctx["requests"] += 1
            long_ctx["cost"] += cost

    # --- cache hit ratio -------------------------------------------------------------------
    denom = tok["cache_read"] + tok["cache_write"] + tok["input"]
    cache = dict(
        hit_ratio=tok["cache_read"] / denom if denom else 0.0,
        read_cost=tot["cache_read"],
        write_cost=tot["write_5m"] + tot["write_1h"],
        write_1h_share=(sum(r.cw1 for r in reqs) / tok["cache_write"]) if tok["cache_write"] else 0.0,
    )

    # --- TTL replay, main threads and sub-agents separately --------------------------------
    breaks: dict[str, list[float]] = defaultdict(list)
    for c in comps:
        for th in c.threads:
            breaks[th].append(c.ts)
    ttl = {}
    for name, is_sub in (("main", False), ("sub", True)):
        ts_ = [t for t in threads.values() if t and t[0].sub == is_sub]
        res = {
            5: dict(cost=0.0, read_tokens=0, write_tokens=0),
            60: dict(cost=0.0, read_tokens=0, write_tokens=0),
        }
        for t in ts_:
            t.sort(key=lambda r: r.ts)
            for mins, secs in ((5, TTL_5M), (60, TTL_1H)):
                x = _replay(t, pricer, secs, [] if is_sub else breaks[t[0].thread])
                for k, v in x.items():
                    res[mins][k] += v
        actual = sum(split["sub" if is_sub else "main"][k] for k in cats)
        ttl[name] = dict(
            threads=len(ts_),
            actual=actual,
            ttl_5m=res[5],
            ttl_1h=res[60],
            savings_1h=res[5]["cost"] - res[60]["cost"],
        )

    # --- how often do you come back, and after how long ------------------------------------
    gaps = {}
    for name, is_sub in (("main", False), ("sub", True)):
        rows = [dict(label=b[0], count=0, cached_tokens=0, missed=0, rebuild_cost=0.0) for b in GAP_BUCKETS]
        for t in threads.values():
            if not t or t[0].sub != is_sub:
                continue
            for a, b in zip(t, t[1:]):
                g = b.ts - a.ts
                for row, (_, lo, hi) in zip(rows, GAP_BUCKETS):
                    if lo <= g < hi:
                        row["count"] += 1
                        row["cached_tokens"] += b.cached
                        row["missed"] += b.cr < 0.1 * b.cached
                        k = pricer.rates(b.model, b.ctx)
                        row["rebuild_cost"] += b.cached * (k["w5"] - k["cr"])
                        break
        gaps[name] = rows

    # --- compaction -------------------------------------------------------------------------
    kinds = {k: dict(count=0, pre=0, dropped=0) for k in ("manual", "idle", "auto")}
    for c in comps:
        kd = kinds[c.kind]
        kd["count"] += 1
        kd["pre"] += c.pre
        kd["dropped"] += max(c.pre - c.post, 0)
    for kd in kinds.values():
        kd["avg_pre"] = kd["pre"] / kd["count"] if kd["count"] else 0
    compaction = dict(
        kinds=kinds,
        events=[
            dict(
                ts=datetime.fromtimestamp(c.ts).isoformat(timespec="minutes"),
                kind=c.kind,
                pre=c.pre,
                post=c.post,
                project=c.project,
            )
            for c in comps
        ],
    )

    top = sorted(sessions.values(), key=lambda s: -s["cost"])[:15]
    for s in top:
        s["first"] = datetime.fromtimestamp(s["first"]).strftime("%Y-%m-%d %H:%M")
        s["dz_share"] = s["dz_cost"] / s["cost"] if s["cost"] else 0.0
    return dict(
        meta=meta
        | dict(
            requests=len(reqs),
            sessions=len(sessions),
            threads=len(threads),
            unpriced_models=sorted(pricer.unpriced),
            region=pricer.region,
            dumb_zone=dumb_zone,
        ),
        totals=dict(cost=total_cost, by_category=tot, tokens=tok, main=split["main"], sub=split["sub"]),
        cache=cache,
        ttl=ttl,
        gaps=gaps,
        compaction=compaction,
        dumb_zone=dict(
            threshold=dumb_zone,
            **dz,
            cost_share=dz["cost"] / total_cost if total_cost else 0.0,
            request_share=dz["requests"] / len(reqs) if reqs else 0.0,
            histogram=ctx_hist,
        ),
        long_context=dict(
            threshold=200_000,
            **long_ctx,
            cost_share=long_ctx["cost"] / total_cost if total_cost else 0.0,
        ),
        daily=[dict(day=d, **v) for d, v in sorted(by_day.items())],
        models=sorted(({"model": k, **v} for k, v in by_model.items()), key=lambda m: -m["cost"]),
        top_sessions=top,
        generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
