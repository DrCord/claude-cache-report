"""Single-file HTML report (Plotly inlined when cached, CDN fallback) and terminal summary."""

from __future__ import annotations

import json

from .pricing import PLOTLY_URL

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Claude cache report</title>
<style>
:root{--bg:#fafaf9;--card:#fff;--ink:#1c1917;--mute:#78716c;--line:#e7e5e4;--a:#d97757;--b:#3b82a0}
@media(prefers-color-scheme:dark){:root{--bg:#171615;--card:#211f1e;--ink:#f5f5f4;--mute:#a8a29e;--line:#37332f}}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 64px}
h1{margin:0 0 4px}h2{margin:0 0 4px;font-size:19px}
.sub{color:var(--mute);font-size:13px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin:18px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:18px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:24px}.kpi span{color:var(--mute);font-size:12px}
table{border-collapse:collapse;width:100%;font-size:13px;margin-top:8px}
th,td{text-align:right;padding:5px 8px;border-bottom:1px solid var(--line)}
th:first-child,td:first-child{text-align:left}th{color:var(--mute);font-weight:600}
.verdict{background:color-mix(in srgb,var(--a) 14%,transparent);border-radius:8px;padding:8px 12px;margin:10px 0}
.chart{height:340px}.warn{color:#b45309}
</style></head><body><main>
<h1>Claude cache report</h1>
<div class="sub" id="meta"></div>
<div class="kpis" id="kpis"></div>
<div class="card"><h2>Where the money goes</h2><div class="sub">Daily spend at list price, by token type.</div>
<div id="daily" class="chart"></div></div>
<div class="card"><h2>Cache hit ratio, writes vs reads</h2><div class="sub" id="cache-note"></div>
<div id="cats" class="chart"></div></div>
<div class="card"><h2>Would a 1-hour prompt cache TTL have saved money?</h2>
<div class="sub">Every thread replayed under both TTLs. Main threads and sub-agents are separate because sub-agent TTL is its own setting.</div>
<div id="ttl-verdict"></div><div id="ttl" class="chart"></div><div id="ttl-table"></div></div>
<div class="card"><h2>How long are you away between requests?</h2>
<div class="sub">Under 5 minutes the cache is warm. 5-60 minutes only a 1-hour TTL keeps it. Beyond an hour only idle compaction helps.</div>
<div id="gaps" class="chart"></div><div id="gaps-table"></div></div>
<div class="card"><h2>Where do you compact?</h2><div class="sub">Manual, while idle, or because the context filled up (auto).</div>
<div id="comp" class="chart"></div><div id="comp-table"></div></div>
<div class="card"><h2>The dumb zone</h2><div class="sub" id="dz-note"></div>
<div id="dz" class="chart"></div></div>
<div class="card"><h2>Models</h2><div id="models"></div></div>
<div class="card"><h2>Most expensive sessions</h2><div id="sessions"></div></div>
<p class="sub">Dollar figures are estimates at list price, not your bill. Prices: <span id="psrc"></span>. Nothing leaves your machine.</p>
</main>
<script>__PLOTLY__</script>
<script>
const D = __DATA__;
const $ = id => document.getElementById(id);
const usd = x => '$' + x.toLocaleString(undefined,{maximumFractionDigits:x<10?2:0,minimumFractionDigits:x<10?2:0});
const pct = x => (x*100).toFixed(1) + '%';
const tk = x => x>=1e9?(x/1e9).toFixed(2)+'B':x>=1e6?(x/1e6).toFixed(1)+'M':x>=1e3?(x/1e3).toFixed(0)+'k':String(Math.round(x));
const C = {input:'#a8a29e',cache_read:'#3b82a0',write_5m:'#e9b44c',write_1h:'#d97757',output:'#7c6bb0'};
const NAMES = {input:'Uncached input',cache_read:'Cache reads',write_5m:'Cache writes (5m)',write_1h:'Cache writes (1h)',output:'Output'};
const lay = (o={}) => Object.assign({margin:{t:10,r:10,b:40,l:55},paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',
  font:{color:getComputedStyle(document.body).color},legend:{orientation:'h',y:-0.2}},o);
const cfg = {displayModeBar:false,responsive:true};
const table = (head, rows) => '<table><tr>'+head.map(h=>`<th>${h}</th>`).join('')+'</tr>'+
  rows.map(r=>'<tr>'+r.map(c=>`<td>${c}</td>`).join('')+'</tr>').join('')+'</table>';
const m = D.meta, T = D.totals;
$('meta').textContent = `${m.requests.toLocaleString()} requests, ${m.sessions} sessions, ${m.threads} threads`+
  ` | ${m.since_label} | region ${m.region} | generated ${D.generated.slice(0,16).replace('T',' ')} UTC`;
$('psrc').textContent = m.price_source;
$('kpis').innerHTML = [
  [usd(T.cost),'Estimated spend'],[pct(D.cache.hit_ratio),'Cache hit ratio'],
  [usd(D.cache.write_cost)+' / '+usd(D.cache.read_cost),'Cache writes / reads'],
  [pct(D.dumb_zone.cost_share),`Spend above ${tk(D.dumb_zone.threshold)} tokens`],
  [pct(T.sub.requests/Math.max(m.requests,1)),'Requests from sub-agents'],
].map(([v,l])=>`<div class="kpi"><b>${v}</b><span>${l}</span></div>`).join('');
if (m.unpriced_models.length) $('meta').innerHTML += `<br><span class="warn">No price found, counted as $0: ${m.unpriced_models.join(', ')}</span>`;

Plotly.newPlot('daily', Object.keys(NAMES).map(k=>({type:'bar',name:NAMES[k],x:D.daily.map(d=>d.day),
  y:D.daily.map(d=>d[k]),marker:{color:C[k]}})), lay({barmode:'stack',yaxis:{tickprefix:'$'}}), cfg);

const cat = T.by_category;
$('cache-note').textContent = `${pct(D.cache.hit_ratio)} of prompt tokens were cache reads. ${pct(D.cache.write_1h_share)} of cache-write tokens used the 1-hour TTL. `+
  `Writes cost ${usd(D.cache.write_cost)}; reads cost ${usd(D.cache.read_cost)}.`;
Plotly.newPlot('cats',[{type:'pie',hole:.55,labels:Object.keys(NAMES).map(k=>NAMES[k]),values:Object.keys(NAMES).map(k=>cat[k]),
  marker:{colors:Object.keys(NAMES).map(k=>C[k])},textinfo:'label+percent',sort:false}], lay({margin:{t:10,b:10,l:10,r:10},showlegend:false}), cfg);

const tl = {main:'Main threads',sub:'Sub-agents'};
$('ttl-verdict').innerHTML = ['main','sub'].map(k=>{const t=D.ttl[k]; if(!t.threads) return '';
  const s=t.savings_1h; return `<div class="verdict"><b>${tl[k]}:</b> `+(s>0.005?`a 1-hour TTL would have saved about ${usd(s)} (${pct(s/Math.max(t.ttl_5m.cost,1e-9))} of the 5-minute cost).`
  :`a 1-hour TTL would not have saved money (${usd(-s)} more than 5-minute).`)+'</div>'}).join('');
const tx = ['main','sub'].map(k=>tl[k]);
Plotly.newPlot('ttl',[
  {type:'bar',name:'Actual',x:tx,y:['main','sub'].map(k=>D.ttl[k].actual),marker:{color:'#a8a29e'}},
  {type:'bar',name:'Replayed at 5 min TTL',x:tx,y:['main','sub'].map(k=>D.ttl[k].ttl_5m.cost),marker:{color:C.write_5m}},
  {type:'bar',name:'Replayed at 1 hour TTL',x:tx,y:['main','sub'].map(k=>D.ttl[k].ttl_1h.cost),marker:{color:C.write_1h}}],
  lay({barmode:'group',yaxis:{tickprefix:'$'}}), cfg);
$('ttl-table').innerHTML = table(['','Threads','Actual','5 min TTL','1 hour TTL','1h saves','Tokens re-written (5m / 1h)'],
  ['main','sub'].map(k=>{const t=D.ttl[k];return [tl[k],t.threads,usd(t.actual),usd(t.ttl_5m.cost),usd(t.ttl_1h.cost),usd(t.savings_1h),
  tk(t.ttl_5m.write_tokens)+' / '+tk(t.ttl_1h.write_tokens)]}));

const G = D.gaps.main;
Plotly.newPlot('gaps',[{type:'bar',x:G.map(g=>g.label),y:G.map(g=>g.count),marker:{color:['#3b82a0','#e9b44c','#d97757']},
  text:G.map(g=>g.count.toLocaleString()),textposition:'outside'}], lay({yaxis:{title:'main-thread requests'}}), cfg);
$('gaps-table').innerHTML = table(['Gap before request','Main','Context at stake','Extra cost if rebuilt','Cache missed','Sub-agent'],
  G.map((g,i)=>[g.label,g.count.toLocaleString(),tk(g.cached_tokens),i?usd(g.rebuild_cost):'-',g.missed.toLocaleString(),D.gaps.sub[i].count.toLocaleString()]));

const K = D.compaction.kinds, kn = {manual:'Manual',idle:'While idle',auto:'Context filled (auto)'};
Plotly.newPlot('comp',[{type:'bar',x:Object.keys(kn).map(k=>kn[k]),y:Object.keys(kn).map(k=>K[k].count),
  marker:{color:['#3b82a0','#7c6bb0','#d97757']},text:Object.keys(kn).map(k=>K[k].count),textposition:'outside'}], lay({yaxis:{title:'compactions'}}), cfg);
$('comp-table').innerHTML = table(['Kind','Count','Avg tokens before','Tokens dropped'],
  Object.keys(kn).map(k=>[kn[k],K[k].count,tk(K[k].avg_pre),tk(K[k].dropped)]));

const Z = D.dumb_zone;
$('dz-note').textContent = `Requests with more than ${tk(Z.threshold)} tokens of context: ${Z.requests.toLocaleString()} (${pct(Z.request_share)} of requests) `+
  `costing ${usd(Z.cost)} (${pct(Z.cost_share)} of spend). Above 200k tokens: ${usd(D.long_context.cost)} (${pct(D.long_context.cost_share)}).`;
const H = Z.histogram, lab = h => `${tk(h.lo)}-${h.hi>=1e9?'+':tk(h.hi)}`;
Plotly.newPlot('dz',[{type:'bar',x:H.map(lab),y:H.map(h=>h.cost),customdata:H.map(h=>h.requests),
  hovertemplate:'%{x}<br>%{y:$,.2f}<br>%{customdata} requests<extra></extra>',
  marker:{color:H.map(h=>h.lo>=Z.threshold?'#d97757':'#3b82a0')}}], lay({yaxis:{tickprefix:'$',title:'spend'},xaxis:{title:'context tokens per request'}}), cfg);

$('models').innerHTML = table(['Model','Requests','Spend','Hit ratio'],D.models.map(x=>[x.model,x.requests.toLocaleString(),usd(x.cost),
  pct(x.read/Math.max(x.read+x.write+x.inp,1))]));
$('sessions').innerHTML = table(['Project','Session','Started','Requests','Peak context','Spend','In dumb zone'],
  D.top_sessions.map(s=>[s.project,s.session,s.first,s.requests.toLocaleString(),tk(s.peak),usd(s.cost),pct(s.dz_share)]));
</script></body></html>
"""


def render_html(data: dict, plotly_js: str | None) -> str:
    # "</" inside the JSON would end the script element early.
    payload = json.dumps(data).replace("</", "<\\/")
    tag = f"<script>{plotly_js}</script>" if plotly_js else f'<script src="{PLOTLY_URL}"></script>'
    # Split on the markers rather than .replace() chains so Plotly's own source is never rescanned.
    head, rest = TEMPLATE.split("<script>__PLOTLY__</script>")
    return head + tag + rest.replace("__DATA__", payload)


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def _tk(x: float) -> str:
    for div, s in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if x >= div:
            return f"{x / div:.1f}".removesuffix(".0") + s
    return f"{x:.0f}"


def summary(d: dict) -> str:
    m, t, c, z = d["meta"], d["totals"], d["cache"], d["dumb_zone"]
    L = [
        f"Claude cache report - {m['since_label']}, region {m['region']}",
        f"  {m['requests']:,} requests, {m['sessions']} sessions, {m['files']} transcript files",
        f"  Estimated spend (list price): {_usd(t['cost'])}",
        "",
        f"  Cache hit ratio: {c['hit_ratio'] * 100:.1f}%   writes {_usd(c['write_cost'])}  reads {_usd(c['read_cost'])}"
        f"   ({c['write_1h_share'] * 100:.0f}% of writes at 1h TTL)",
    ]
    for k, name in (("main", "main threads"), ("sub", "sub-agents")):
        x = d["ttl"][k]
        if x["threads"]:
            verb = "saves" if x["savings_1h"] > 0.005 else "would not save"
            L.append(
                f"  1h TTL for {name}: {verb} {_usd(abs(x['savings_1h']))} "
                f"(5m {_usd(x['ttl_5m']['cost'])} vs 1h {_usd(x['ttl_1h']['cost'])})"
            )
    g = d["gaps"]["main"]
    L.append("  Gaps between main-thread requests: " + ", ".join(f"{r['label']} {r['count']:,}" for r in g))
    k = d["compaction"]["kinds"]
    L.append(
        f"  Compactions: manual {k['manual']['count']}, idle {k['idle']['count']}, "
        f"context-filled {k['auto']['count']}"
    )
    L.append(
        f"  Dumb zone (>{_tk(z['threshold'])} ctx): {z['requests']:,} requests, "
        f"{_usd(z['cost'])} = {z['cost_share'] * 100:.1f}% of spend"
    )
    if m["unpriced_models"]:
        L.append("  No price found (counted as $0): " + ", ".join(m["unpriced_models"]))
    return "\n".join(L)
