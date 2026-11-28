"""Public bounty-program feed fetchers for the Hacksgiving scout agent.

Written 2026-11-28 for Hacksgiving 2026. Stdlib only — no third-party deps.

Each fetcher returns a list of normalized program dicts:
    {
      "platform": "sherlock" | "hackenproof" | "immunefi" | ...,
      "name": str, "slug": str, "url": str,
      "max_reward_usd": float | None, "reward_asset": str | None,
      "started_at": int (unix) | None, "updated_at": int | None,
      "description": str, "scope_hint": str | None,
      "tvl_usd": float | None,          # filled by enrichment, not by fetchers
      "listed_at": int | None,           # DefiLlama listing date, enrichment
    }

Every fetcher records its endpoint and its live status in FEED_STATUS so the
digest page can show feed health honestly. A feed that is unreachable, needs
auth, or returns no usable data is reported as DEGRADED/BLOCKED — never faked.

Endpoint table (verified live 2026-11-28 from this VM):
  sherlock    GET https://audits.sherlock.xyz/api/contests?page=N
              Public paginated JSON. 301 contests, 10/page. WORKS.
  hackenproof GET https://hackenproof.com/programs
              Server-rendered HTML cards (name, up-to reward, started date,
              last updated, submissions, paid, /programs/<slug>). WORKS.
  immunefi    GET https://immunefi.com/bug-bounty/
              Server-rendered top-programs table only (data-program-slug +
              paid column). No public JSON API found; the full list is
              client-side. PARTIAL — top 10 only.
  cantina     List endpoint NOT discoverable from public pages (2026-11-28):
              /bounties is a marketing page with no program data in HTML;
              every /api/* candidate returned {"type":"not_found"}.
              DEGRADED — no Cantina programs until an endpoint is found.
  hackerone   GET https://hackerone.com/directory/programs returns a ~2KB
              bot-challenge page. BLOCKED.
  defillama   GET https://api.llama.fi/protocols — enrichment only (TVL +
              listedAt per protocol). WORKS, no key.
  coingecko   GET https://api.coingecko.com/api/v3/simple/price — reward-token
              liquidity check, no key. WORKS (rate-limited; best effort).
"""

import html as html_lib
import json
import re
import time
import urllib.error
import urllib.request

USER_AGENT = "bounty-scout-agent/1.0 (hacksgiving-2026; public feeds only)"
TIMEOUT = 25

# Live health of each feed, updated on every run. Keys: platform ->
# {"endpoint": str, "status": "OK"|"DEGRADED"|"BLOCKED"|"ERROR",
#  "detail": str, "programs": int, "checked_at": str}
FEED_STATUS = {}


def _get(url, accept="*/*"):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": accept,
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def _http_get_json(url):
    return json.loads(_get(url, accept="application/json").decode("utf-8"))


def _mark(platform, endpoint, status, detail, programs=0):
    FEED_STATUS[platform] = {
        "endpoint": endpoint, "status": status, "detail": detail,
        "programs": programs,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _parse_date(text):
    """'19 Feb 2022' / '27 Nov 2026' -> unix seconds, or None."""
    if not text:
        return None
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return int(time.mktime(time.strptime(text.strip(), fmt)))
        except ValueError:
            continue
    return None


def _money(text):
    """'$500,000' / '$10,000' -> float, or None."""
    if not text:
        return None
    m = re.search(r"\$([\d,]+(?:\.\d+)?)", text.replace("\u00a0", " "))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


# ---------------------------------------------------------------- Sherlock
def fetch_sherlock(max_pages=35):
    """Public paginated JSON API, sorted by prize pool desc.

    The API lists past contests too — as of 2026-11-28 all 301 are
    FINISHED, so a run usually returns 0 live contests. We paginate the
    whole list (31 pages) and keep only contests that are not finished or
    ended recently, so a newly launched contest is caught the next run.
    """
    endpoint = "https://audits.sherlock.xyz/api/contests"
    out = []
    scanned = 0
    try:
        now = int(time.time())
        window = 60 * 86400
        for page in range(1, max_pages + 1):
            data = _http_get_json(f"{endpoint}?page={page}")
            items = data.get("items", [])
            scanned += len(items)
            if not items:
                break
            for it in items:
                starts = it.get("starts_at")
                ends = it.get("ends_at")
                status = it.get("status") or ""
                if starts is None:
                    continue
                # Live, or ended recently enough to still matter.
                if status == "FINISHED" and ends and ends < now - window:
                    continue
                if status == "FINISHED" and ends is None:
                    continue
                rewards = it.get("rewards") or it.get("prize_pool") or 0
                out.append({
                    "platform": "sherlock",
                    "name": it.get("title") or f"sherlock-{it.get('id')}",
                    "slug": str(it.get("id")),
                    "url": f"https://audits.sherlock.xyz/contests/{it.get('id')}",
                    "max_reward_usd": float(rewards) if rewards else None,
                    "reward_asset": it.get("token") or "USDC",
                    "started_at": starts,
                    "updated_at": ends,
                    "description": (it.get("short_description") or "")[:500],
                    "scope_hint": it.get("type_label") or "",
                    "status": status,
                    "tvl_usd": None, "listed_at": None,
                })
            if not data.get("has_next"):
                break
        _mark("sherlock", endpoint, "OK",
              f"{len(out)} live/recent of {scanned} contests scanned",
              len(out))
    except Exception as exc:  # noqa: BLE001 — feed failure must not kill a run
        _mark("sherlock", endpoint, "ERROR", f"{type(exc).__name__}: {exc}", 0)
    return out


# -------------------------------------------------------------- HackenProof
# Two card layouts on /programs: the "Hidden Gems" slider (name in a
# _name_ span) and the main list (name in an h3._title_ span). Both carry
# the same visible text — "Up to: $X", "Started date: …", "Last updated:
# …" — so each card block is reduced to visible text first and the fields
# are read from that. Verified against the live page 2026-11-28.
_HP_GEM_NAME_RE = re.compile(r'_name_[^"]*"[^>]*><!-{2}\x5b-{2}>([^<]+)')
_HP_H3_NAME_RE = re.compile(r'_title_1t8xe_16[^>]*><!-{2}\x5b-{2}>([^<]+)')
_HP_REWARD_TXT_RE = re.compile(r"Up to:\s*(\$[\d,]+(?:\.\d+)?)")
_HP_STARTED_TXT_RE = re.compile(r"Started date:\s*(\d{1,2} [A-Za-z]+ \d{4})")
_HP_UPDATED_TXT_RE = re.compile(r"Last updated:\s*(\d{1,2} [A-Za-z]+ \d{4})")


def _visible_text(block):
    block = block.replace("<!--[-->", "").replace("<!--]-->", "")
    block = re.sub(r"<[^>]+>", " ", block)
    return re.sub(r"\s+", " ", html_lib.unescape(block)).strip()


def fetch_hackenproof():
    """Parse the server-rendered program cards on /programs."""
    endpoint = "https://hackenproof.com/programs"
    out = []
    seen_slugs = set()
    try:
        page = _get(endpoint, accept="text/html").decode("utf-8", "ignore")
        for block in page.split('<a href="/programs/')[1:]:
            slug = block.split('"', 1)[0].strip()
            if not slug or slug in seen_slugs:
                continue
            name_m = (_HP_GEM_NAME_RE.search(block)
                      or _HP_H3_NAME_RE.search(block))
            text = _visible_text(block)
            reward_m = _HP_REWARD_TXT_RE.search(text)
            if not name_m or not reward_m:
                continue
            seen_slugs.add(slug)
            started_m = _HP_STARTED_TXT_RE.search(text)
            updated_m = _HP_UPDATED_TXT_RE.search(text)
            out.append({
                "platform": "hackenproof",
                "name": html_lib.unescape(name_m.group(1)).strip(),
                "slug": slug,
                "url": f"https://hackenproof.com/programs/{slug}",
                "max_reward_usd": _money(reward_m.group(1)),
                "reward_asset": "USD",
                "started_at": _parse_date(started_m.group(1)) if started_m else None,
                "updated_at": _parse_date(updated_m.group(1)) if updated_m else None,
                "description": "",
                "scope_hint": "",
                "status": "",
                "tvl_usd": None, "listed_at": None,
            })
        if out:
            _mark("hackenproof", endpoint, "OK",
                  f"{len(out)} program cards parsed from server-rendered HTML",
                  len(out))
        else:
            _mark("hackenproof", endpoint, "DEGRADED",
                  "page fetched but no program cards matched the parser "
                  "(site markup may have changed)", 0)
    except Exception as exc:  # noqa: BLE001
        _mark("hackenproof", endpoint, "ERROR", f"{type(exc).__name__}: {exc}", 0)
    return out


# ----------------------------------------------------------------- Immunefi
_IMM_SLUG_RE = re.compile(r'data-program-slug="([^"]+)"')
_IMM_NAME_RE = re.compile(
    r'data-program-slug="([^"]+)".{0,1200}?alt="([^"]+)"', re.S)


def fetch_immunefi():
    """PARTIAL feed: the /bug-bounty/ page server-renders a top-programs
    table (slugs + paid column) but the full list is client-side and no
    public JSON API was found (2026-11-28). Returns the top-table rows.
    """
    endpoint = "https://immunefi.com/bug-bounty/"
    out = []
    try:
        page = _get(endpoint, accept="text/html").decode("utf-8", "ignore")
        names = dict(_IMM_NAME_RE.findall(page))
        for slug in sorted(set(_IMM_SLUG_RE.findall(page))):
            out.append({
                "platform": "immunefi",
                "name": html_lib.unescape(names.get(slug, slug)).strip(),
                "slug": slug,
                "url": f"https://immunefi.com/bug-bounty/{slug}/information/",
                "max_reward_usd": None,  # not in the server-rendered table
                "reward_asset": None,
                "started_at": None,
                "updated_at": None,
                "description": "",
                "scope_hint": "",
                "status": "",
                "tvl_usd": None, "listed_at": None,
            })
        _mark("immunefi", endpoint, "DEGRADED",
              "no public JSON API found; only the server-rendered top-"
              f"programs table is readable ({len(out)} slugs, no reward/date)",
              len(out))
    except Exception as exc:  # noqa: BLE001
        _mark("immunefi", endpoint, "ERROR", f"{type(exc).__name__}: {exc}", 0)
    return out


# ------------------------------------------------------------------ Cantina
def fetch_cantina():
    """DEGRADED: no list endpoint discoverable from public pages.

    Tried 2026-11-28: /bounties is a marketing page (no program data in
    HTML); every /api/* candidate returned {"type":"not_found"} on both
    cantina.xyz and api.cantina.xyz. Recorded, not faked.
    """
    endpoint = "https://cantina.xyz/bounties"
    _mark("cantina", endpoint, "DEGRADED",
          "list endpoint not discoverable from public pages; "
          "/bounties is marketing HTML, all /api/* candidates 404", 0)
    return []


# --------------------------------------------------------------- HackerOne
def fetch_hackerone():
    """BLOCKED: directory returns a ~2KB bot-challenge page."""
    endpoint = "https://hackerone.com/directory/programs"
    _mark("hackerone", endpoint, "BLOCKED",
          "directory returns a bot-challenge page (~2KB), not the list", 0)
    return []


# ------------------------------------------------- enrichment: DefiLlama
def fetch_defillama():
    """GET https://api.llama.fi/protocols -> {slug: (tvl, listedAt)}.

    Used to enrich programs with live TVL + listing date. Best effort:
    returns {} on any failure.
    """
    endpoint = "https://api.llama.fi/protocols"
    try:
        data = _http_get_json(endpoint)
        out = {}
        for p in data:
            slug = (p.get("slug") or "").lower()
            if not slug:
                continue
            out[slug] = (p.get("tvl"), p.get("listedAt"))
            name_key = re.sub(r"[^a-z0-9]+", "", (p.get("name") or "").lower())
            if name_key:
                out[name_key] = (p.get("tvl"), p.get("listedAt"))
        _mark("defillama", endpoint, "OK",
              f"{len(data)} protocols loaded for TVL/listedAt enrichment",
              len(data))
        return out
    except Exception as exc:  # noqa: BLE001
        _mark("defillama", endpoint, "ERROR", f"{type(exc).__name__}: {exc}", 0)
        return {}


# ------------------------------------------- enrichment: CoinGecko (prices)
def token_price_usd(coingecko_id):
    """Best-effort USD price for a CoinGecko id; None if unknown/error."""
    try:
        data = _http_get_json(
            "https://api.coingecko.com/api/v3/simple/price"
            f"?ids={coingecko_id}&vs_currencies=usd")
        return (data.get(coingecko_id) or {}).get("usd")
    except Exception:  # noqa: BLE001 — price lookup must never break scoring
        return None


def fetch_all():
    """Run every fetcher; returns (programs, feed_status)."""
    programs = []
    for fn in (fetch_sherlock, fetch_hackenproof, fetch_immunefi,
               fetch_cantina, fetch_hackerone):
        try:
            programs.extend(fn())
        except Exception as exc:  # noqa: BLE001 — one bad feed kills nothing
            FEED_STATUS.setdefault(fn.__name__, {}).update(
                {"status": "ERROR", "detail": f"{type(exc).__name__}: {exc}"})
    return programs, dict(FEED_STATUS)
