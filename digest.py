"""Self-contained digest page renderer. Written 2026-11-28, Hacksgiving 2026.

No external JS/CSS/fonts — one inline <style> block, so the page renders
identically on a Sprite's *.sprites.app URL and on localhost.
"""

import html as html_lib
import time

CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
margin:0;background:#0e1116;color:#e6e8eb}
header{padding:28px 24px 8px;max-width:960px;margin:auto}
h1{font-size:26px;margin:0 0 4px}
.sub{color:#9aa3ad;font-size:14px}
main{max-width:960px;margin:auto;padding:12px 24px 40px}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;
font-size:12px;font-weight:700;letter-spacing:.04em}
.go{background:#14532d;color:#86efac}
.nogo{background:#3f1d1d;color:#fca5a5}
.card{background:#171b22;border:1px solid #262c36;border-radius:12px;
padding:16px 18px;margin:14px 0}
.card h2{margin:0 0 2px;font-size:19px}
.card h2 a{color:#7dd3fc;text-decoration:none}
.meta{color:#9aa3ad;font-size:13px;margin:4px 0 8px}
.score{font-weight:700}
.note{font-size:14px;line-height:1.5}
.reason{font-size:13px;color:#c9d1d9;margin-top:8px}
.flags{font-size:12px;color:#8b949e;margin-top:6px}
table{border-collapse:collapse;font-size:13px;margin:10px 0}
td,th{border:1px solid #2a313c;padding:6px 10px;text-align:left}
th{color:#9aa3ad}
.ok{color:#86efac}.bad{color:#fca5a5}.warn{color:#fbbf24}
.empty{color:#9aa3ad;padding:30px 0;font-size:15px}
footer{color:#6b7280;font-size:12px}
code{background:#22272f;padding:1px 5px;border-radius:4px}
"""

_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bounty Scout — new programs digest</title>
<style>{css}</style></head><body>
<header><h1>&#128269; Bounty Scout — new programs</h1>
<div class="sub">Watches Immunefi / Cantina / Sherlock / HackerOne / HackenProof
for newly launched programs, scores them with the lane gate, and ranks them.
Generated {generated} &middot; next re-check in ~{next_h}h &middot;
<a href="/health" style="color:#7dd3fc">health JSON</a> &middot;
<a href="/recheck" style="color:#7dd3fc">re-check now</a></div></header>
<main>
<h3>Feed health</h3>
<table><tr><th>Feed</th><th>Status</th><th>Programs</th><th>Detail</th></tr>
{feed_rows}</table>
{cards}
<footer>Built during Hacksgiving week (Nov 23&ndash;29, 2026) on Fly.io Sprites.
Scores are rule-based; the one-line assessment is LLM-assisted when the
Sprites OpenRouter connector is configured, rule-based otherwise.
A GO means &ldquo;worth a human Phase-0&rdquo; — the audit index is always
built by hand before any hunt. No program here was contacted.</footer>
</main></body></html>"""

_CARD = """<div class="card">
<h2><a href="{url}">{name}</a>
<span class="badge {cls}">{verdict}</span></h2>
<div class="meta">{platform} &middot; <span class="score">{score}/10</span>
&middot; max reward {reward} &middot; TVL {tvl} &middot; {age}</div>
<div class="note">{assessment}</div>
<div class="reason"><b>Why:</b> {reason}</div>
<div class="flags">Flags: {flags}</div>
</div>"""


def _money(v):
    return f"${v:,.0f}" if v is not None else "unknown"


def _age(program):
    for key in ("started_at", "listed_at"):
        ts = program.get(key)
        if ts:
            days = (time.time() - int(ts)) / 86400.0
            return f"launched {days:.0f}d ago" if days >= 0 else "launch date in future"
    return "launch date unknown"


def _feed_rows(feed_status):
    rows = []
    order = ["sherlock", "hackenproof", "immunefi", "cantina", "hackerone",
             "defillama", "coingecko"]
    for name in order:
        st = feed_status.get(name)
        if not st:
            continue
        cls = {"OK": "ok", "DEGRADED": "warn", "BLOCKED": "bad",
               "ERROR": "bad"}.get(st["status"], "warn")
        rows.append(
            f"<tr><td>{html_lib.escape(name)}</td>"
            f"<td class=\"{cls}\">{html_lib.escape(st['status'])}</td>"
            f"<td>{st.get('programs', 0)}</td>"
            f"<td>{html_lib.escape(st.get('detail', ''))}</td></tr>")
    return "\n".join(rows) or "<tr><td colspan=4>No feed data yet.</td></tr>"


def render(programs, feed_status, next_hours=6):
    """programs: list of dicts already scored + assessed, sorted GO first
    then by score desc. Each has keys from feeds + 'result' + 'assessment'."""
    generated = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    if not programs:
        cards = ('<div class="empty">No new programs in the last 14 days. '
                 "The scout re-checks every 6 hours.</div>")
    else:
        parts = []
        for p in programs:
            r = p["result"]
            cls = "go" if r["verdict"] == "GO" else "nogo"
            parts.append(_CARD.format(
                url=html_lib.escape(p["url"]),
                name=html_lib.escape(p["name"]),
                cls=cls, verdict=r["verdict"],
                platform=html_lib.escape(p["platform"]),
                score=r["score"],
                reward=_money(p.get("max_reward_usd")),
                tvl=_money(p.get("tvl_usd")),
                age=_age(p),
                assessment=html_lib.escape(p.get("assessment", "")),
                reason=html_lib.escape(r["reason"]),
                flags=html_lib.escape(", ".join(r["flags"]) or "none"),
            ))
        cards = "\n".join(parts)
    return _PAGE.format(
        css=CSS, generated=generated, next_h=next_hours,
        feed_rows=_feed_rows(feed_status), cards=cards)
