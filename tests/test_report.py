import json
import time

from claude_cache_report.analyze import build
from claude_cache_report.cli import _since, _tokens, main
from claude_cache_report.parse import load
from claude_cache_report.pricing import Pricer

PRICES = {
    "claude-x": {
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 5e-6,
        "cache_read_input_token_cost": 1e-7,
        "cache_creation_input_token_cost": 1.25e-6,
        "cache_creation_input_token_cost_above_1hr": 2e-6,
        "input_cost_per_token_above_200k_tokens": 2e-6,
    }
}


def msg(mid, ts, cr, cw, out=10):
    return {
        "type": "assistant",
        "timestamp": ts,
        "cwd": "C:\\work\\proj",
        "message": {
            "id": mid,
            "model": "claude-x",
            "usage": {
                "input_tokens": 1,
                "cache_read_input_tokens": cr,
                "cache_creation_input_tokens": cw,
                "output_tokens": out,
                "cache_creation": {"ephemeral_1h_input_tokens": cw, "ephemeral_5m_input_tokens": 0},
            },
        },
    }


def write(root, name, records):
    d = root / "proj"
    d.mkdir(exist_ok=True)
    (d / name).write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")


def test_dedupe_replay_compaction(tmp_path):
    t = "2026-01-01T00:%02d:00Z"
    write(
        tmp_path,
        "s1.jsonl",
        [
            msg("a", t % 0, 0, 1000, 1),
            msg("a", t % 0, 0, 1000, 50),  # one response, two blocks
            msg("b", t % 2, 1000, 100),  # warm (2 min)
            msg("c", "2026-01-01T00:30:00Z", 1100, 0),  # 28 min gap: only 1h TTL keeps it
            {
                "type": "system",
                "subtype": "compact_boundary",
                "timestamp": "2026-01-01T00:31:00Z",
                "compactMetadata": {"trigger": "auto", "preTokens": 900, "postTokens": 100},
            },
            {"type": "system", "subtype": "informational", "content": "Compacted while idle, x"},
            {
                "type": "system",
                "subtype": "compact_boundary",
                "timestamp": "2026-01-01T00:32:00Z",
                "compactMetadata": {"trigger": "manual", "preTokens": 500, "postTokens": 50},
            },
        ],
    )
    reqs, comps, files = load(tmp_path)
    assert files == 1 and len(reqs) == 3 and reqs[0].out == 50
    assert reqs[0].project == "proj" and not reqs[0].sub
    assert [c.kind for c in comps] == ["idle", "manual"]
    d = build(reqs, comps, Pricer(PRICES), dumb_zone=500, meta={})
    assert d["ttl"]["main"]["savings_1h"] > 0
    assert d["gaps"]["main"][1]["count"] == 1
    assert d["dumb_zone"]["requests"] == 3 and d["compaction"]["kinds"]["idle"]["count"] == 1


def boundary(ts, pre, post=100, trigger="auto"):
    return {
        "type": "system",
        "subtype": "compact_boundary",
        "timestamp": ts,
        "compactMetadata": {"trigger": trigger, "preTokens": pre, "postTokens": post},
    }


def test_forked_session_counts_shared_history_once(tmp_path):
    shared = [
        msg("a", "2026-01-01T00:00:00Z", 0, 1000),
        boundary("2026-01-01T00:10:00.123Z", 900),
        msg("b", "2026-01-01T00:11:00Z", 100, 50),
    ]
    write(tmp_path, "parent.jsonl", shared)
    # A fork (or an older-style resume) copies the parent's history into its own file, then goes on.
    write(
        tmp_path,
        "fork.jsonl",
        [*shared, msg("c", "2026-01-01T01:00:00Z", 150, 20), boundary("2026-01-01T01:05:00Z", 800)],
    )
    reqs, comps, files = load(tmp_path)
    assert files == 2 and len(reqs) == 3
    assert [c.pre for c in comps] == [900, 800]
    d = build(reqs, comps, Pricer(PRICES), dumb_zone=500, meta={})
    assert d["compaction"]["kinds"]["auto"]["count"] == 2


def test_fork_from_compaction_keeps_cache_break_in_both_files(tmp_path):
    # A fork that starts at a compaction, while the parent goes on. Whichever file is read first,
    # both threads must see the compaction as a cache break, so the replay can't depend on order.
    compaction = boundary("2026-01-01T00:10:00Z", 900)
    b = msg("b", "2026-01-01T00:11:00Z", 100, 0)
    parent = [
        msg("a", "2026-01-01T00:00:00Z", 0, 1000),
        compaction,
        b,
        msg("d", "2026-01-01T00:20:00Z", 100, 0),
    ]
    fork = [compaction, b, msg("c", "2026-01-01T00:30:00Z", 100, 0)]
    results = []
    for parent_name, fork_name in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
        root = tmp_path / parent_name.removesuffix(".jsonl")
        root.mkdir()
        write(root, parent_name, parent)
        write(root, fork_name, fork)
        reqs, comps, _ = load(root)
        assert len(reqs) == 4 and len(comps) == 1
        d = build(reqs, comps, Pricer(PRICES), dumb_zone=500, meta={})
        results.append(d["ttl"]["main"]["ttl_1h"]["read_tokens"])
    assert results[0] == results[1]


def test_idle_notice_in_one_copy_marks_the_compaction_idle(tmp_path):
    compaction = boundary("2026-01-01T00:10:00Z", 900)
    idle = {"type": "system", "subtype": "informational", "content": "Compacted while idle, x"}
    write(tmp_path, "a.jsonl", [msg("a", "2026-01-01T00:00:00Z", 0, 1000), compaction])
    write(tmp_path, "b.jsonl", [compaction, idle])
    _, comps, _ = load(tmp_path)
    assert [c.kind for c in comps] == ["idle"]


def test_long_context_tier():
    p = Pricer(PRICES)
    assert p.rates("claude-x", 1000)["inp"] == 1e-6
    assert p.rates("claude-x", 300_000)["inp"] == 2e-6
    assert Pricer(PRICES, "us-east5").rates("claude-x", 1)["inp"] > 1e-6
    assert p.rates("claude-unknown", 1)["inp"] == 0 and "claude-unknown" in p.unpriced


def test_arg_parsing():
    assert _tokens("300k") == 300_000 and _tokens("1.5m") == 1_500_000
    ts, label = _since("30d")
    assert abs(ts - (time.time() - 30 * 86400)) < 5 and label == "last 30 days"


def test_cli_json_and_html(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("claude_cache_report.cli.load_prices", lambda: (PRICES, "test"))
    monkeypatch.setattr("claude_cache_report.cli.ensure_plotly", lambda: None)
    write(tmp_path, "s.jsonl", [msg("a", "2026-01-01T00:00:00Z", 0, 100)])
    assert main(["--projects-dir", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["meta"]["requests"] == 1
    out = tmp_path / "r.html"
    assert main(["--projects-dir", str(tmp_path), "-o", str(out)]) == 0
    assert "cdn.plot.ly" in out.read_text(encoding="utf-8")
