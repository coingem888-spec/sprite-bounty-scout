"""Bounty Scout — the agent service. Written 2026-11-28, Hacksgiving 2026.

One Python process, stdlib only:

  * every CHECK_INTERVAL (default 6h) it fetches the public bounty feeds,
    enriches programs with DefiLlama TVL/listing date, dedupes against the
    local seen-list (new = never seen, or first seen within 14 days),
    scores each new program with the rule-based lane gate, asks the LLM
    (Sprites OpenRouter gateway when configured, rule-based fallback
    otherwise) for a one-line assessment, and stores the digest.
  * it serves the digest over HTTP:  /         the digest page
                                      /health   JSON: feed health + last run
                                      /recheck  run a check now, return JSON

Run locally:  python3 scout.py            (listens on $PORT, default 8080)
Run on a Sprite (once Boss has an account — see DEPLOY-CHECKLIST.md):
  sprite-env services create bounty-scout \
      --cmd "python3 scout.py" --http-port 8080

No keys, no secrets, no auth anywhere in this file. The only credential
the agent ever uses is the Sprites-managed OpenRouter connector, reached
through SPRITES_GATEWAY_URL; without it the agent runs fully rule-based.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import digest as digest_mod
import feeds
import llm
import phase0
import scoring

HERE = os.path.dirname(os.path.abspath(__file__))
SEEN_PATH = os.path.join(HERE, "seen.json")
STATE_PATH = os.path.join(HERE, "state.json")
BRIEFS_PATH = os.path.join(HERE, "phase0_briefs.json")
MAX_BRIEFS = 20

PORT = int(os.environ.get("PORT", "8080"))
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL_SECONDS", "21600"))  # 6h

_state_lock = threading.Lock()
_state = {
    "last_run": None, "last_error": None,
    "programs": [],          # scored + assessed new programs (latest run)
    "feed_status": {},       # feeds.FEED_STATUS snapshot
    "runs": 0, "total_new_seen": 0,
    "phase0_briefs": [],     # auto deep-dives, newest first (max 20)
}


def _load_seen():
    try:
        with open(SEEN_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_seen(seen):
    tmp = SEEN_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(seen, fh, indent=1, sort_keys=True)
    os.replace(tmp, SEEN_PATH)


def _load_briefs():
    try:
        with open(BRIEFS_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_briefs(briefs):
    tmp = BRIEFS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(briefs, fh, indent=1)
    os.replace(tmp, BRIEFS_PATH)


def _save_state():
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(_state, fh, indent=1, default=str)
    os.replace(tmp, STATE_PATH)


def _key(program):
    return f"{program['platform']}:{program['slug']}"


def _enrich(programs, llama):
    """Attach DefiLlama TVL + listedAt by best-effort name matching."""
    import re
    for p in programs:
        name = (p.get("name") or "").lower()
        slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
        flat = re.sub(r"[^a-z0-9]+", "", name)
        hit = llama.get(slug) or llama.get(flat) or llama.get(name)
        if hit:
            tvl, listed = hit
            p["tvl_usd"] = tvl
            p["listed_at"] = listed


def _price_lookup_factory():
    cache = {}

    def lookup(coingecko_id):
        if coingecko_id in cache:
            return cache[coingecko_id]
        price = feeds.token_price_usd(coingecko_id)
        cache[coingecko_id] = price
        return price

    return lookup


def run_check():
    """One full scout pass. Returns a small summary dict."""
    started = time.time()
    seen = _load_seen()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        programs, feed_status = feeds.fetch_all()
        llama = feeds.fetch_defillama()
        feed_status.update(feeds.FEED_STATUS)
        _enrich(programs, llama)
        price_lookup = _price_lookup_factory()

        fresh = []
        for p in programs:
            key = _key(p)
            if not scoring.is_new(key, seen):
                continue
            seen.setdefault(key, now_iso)
            p["result"] = scoring.score(p, price_lookup)
            assessment, src = llm.assess(p, p["result"])
            p["assessment"] = assessment
            p["assessment_source"] = src
            fresh.append(p)

        fresh.sort(key=lambda p: (
            0 if p["result"]["verdict"] == "GO" else 1,
            -p["result"]["score"],
            p.get("name") or "",
        ))

        # --- auto Phase-0 briefs: every GO + the round's top 3 by score.
        # fresh is already sorted GO-first then score desc, so the top 3
        # are fresh[:3]; GO programs are always included whatever their
        # rank. A program is only re-briefed when its brief key moves
        # (slug + feed updated_at). A failed brief never breaks the run.
        briefs = _load_briefs()
        have_keys = {b.get("brief_key") for b in briefs}
        picks, picked = [], set()
        for p in fresh:
            k = _key(p)
            if k in picked:
                continue
            if p["result"]["verdict"] == "GO" or len(picks) < 3:
                picked.add(k)
                picks.append(p)
        for i, p in enumerate(picks):
            if phase0.brief_key(p) in have_keys:
                continue
            if i:
                time.sleep(1)  # pace program-page fetches; don't burst the host
            try:
                brief = phase0.build_brief(p, {"price_lookup": price_lookup})
            except Exception as exc:  # noqa: BLE001 — brief failure is not fatal
                print(f"[{now_iso}] phase0 brief FAILED for {_key(p)}: "
                      f"{type(exc).__name__}: {exc}", flush=True)
                continue
            briefs.insert(0, brief)
            have_keys.add(brief["brief_key"])
        briefs = briefs[:MAX_BRIEFS]
        _save_briefs(briefs)

        _save_seen(seen)
        summary = {
            "checked_at": now_iso,
            "feeds_ok": sum(1 for s in feed_status.values()
                            if s["status"] == "OK"),
            "feeds_total": len(feed_status),
            "programs_fetched": len(programs),
            "new_programs": len(fresh),
            "go": sum(1 for p in fresh if p["result"]["verdict"] == "GO"),
            "phase0_briefs": len(briefs),
            "duration_s": round(time.time() - started, 1),
        }
        with _state_lock:
            _state.update({
                "last_run": now_iso, "last_error": None,
                "programs": fresh, "feed_status": feed_status,
                "runs": _state["runs"] + 1,
                "total_new_seen": len(seen),
                "last_summary": summary,
                "phase0_briefs": briefs,
            })
            _save_state()
        print(f"[{now_iso}] check done: {summary}", flush=True)
        return summary
    except Exception as exc:  # noqa: BLE001 — a failed run must not kill the service
        with _state_lock:
            _state["last_error"] = f"{type(exc).__name__}: {exc}"
            _save_state()
        print(f"[{now_iso}] check FAILED: {type(exc).__name__}: {exc}",
              flush=True)
        return {"error": f"{type(exc).__name__}: {exc}"}


def _loop():
    while True:
        run_check()
        time.sleep(CHECK_INTERVAL)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep stdout for scout runs, not requests
        pass

    def _send(self, code, body, ctype):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with _state_lock:
                snap = dict(_state)
            page = digest_mod.render(
                snap["programs"], snap["feed_status"],
                briefs=snap.get("phase0_briefs") or [],
                next_hours=CHECK_INTERVAL // 3600)
            self._send(200, page, "text/html; charset=utf-8")
        elif self.path == "/health":
            with _state_lock:
                snap = {k: v for k, v in _state.items()}
            self._send(200, json.dumps(snap, indent=1, default=str),
                       "application/json")
        elif self.path == "/recheck":
            summary = run_check()
            self._send(200, json.dumps(summary, indent=1),
                       "application/json")
        else:
            self._send(404, "not found\n", "text/plain")

    def do_POST(self):
        if self.path == "/recheck":
            summary = run_check()
            self._send(200, json.dumps(summary, indent=1),
                       "application/json")
        else:
            self._send(404, "not found\n", "text/plain")


def main():
    print("bounty-scout starting — first check now, then every "
          f"{CHECK_INTERVAL // 3600}h; HTTP on :{PORT}", flush=True)
    threading.Thread(target=_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
