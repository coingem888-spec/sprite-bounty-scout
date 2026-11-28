"""Automatic Phase-0 briefs for the most promising new programs.

Written 2026-11-28, Hacksgiving 2026. Stdlib only.

When the scout's scoring pass flags a program as GO (>= 6/10) — or it lands
in the round's top 3 by score — this module deep-dives it automatically by
fetching its public program page and extracting what can be established
from the page alone:

  * identity + gate result (taken from the scoring pass, not re-derived),
  * reward tiers and range, scope targets (name / type / severity),
  * GitHub repo links, links mentioning "audit",
  * live / published / updated dates, KYC / fee / stake / reputation notes,
  * reward-token price via the CoinGecko helper in feeds.py (best effort).

Everything a fetch cannot establish is recorded as such — a repo, audit,
date, price or tier is NEVER invented. This is an automated first pass,
not a substitute for a hand-built Phase-0: link-based audit counting can
miss audits hosted elsewhere, a program page can be stale, and the brief
key (slug + updated_at) only re-briefs when the feed's updated date moves.

Test:  python3 phase0.py --test <slug> [<slug> ...]
"""

import html as html_lib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin

import feeds
import scoring

USER_AGENT = "bounty-scout-agent/1.0 (hacksgiving-2026; public feeds only)"
TIMEOUT = 15
DISCLAIMER = "Automated brief — verify by hand before hunting."

_SEVERITY = ("Critical", "High", "Medium", "Low", "Informational")
_TYPE_WORDS = ("Smart Contract", "Web", "API", "Mobile", "Android", "iOS",
               "Infrastructure", "Blockchain")
_SCOPE_NOISE = ("Target Type Severity", "Search targets", "Copy")
_KEYWORDS = ("kyc", "reputation", "submission fee", "stake", "deposit",
             "poc required", "proof of concept")
_TIER_RE = re.compile(
    r"^(Critical|High|Medium|Low)\s+\$([\d,]+(?:\.\d+)?)"
    r"(?:\s*[-\u2013]\s*\$([\d,]+(?:\.\d+)?))?\s*$")
_RANGE_RE = re.compile(
    r"Range of bounty\s+\$([\d,]+(?:\.\d+)?)\s*-\s*\$([\d,]+(?:\.\d+)?)")
_DATE_RES = {
    "live_since": re.compile(r"^Live since\s+(.+)$"),
    "published": re.compile(r"^Published date\s+(.+)$"),
    "last_updated": re.compile(r"^Last updated\s+(.+)$"),
}
_DATE_LIKE = re.compile(r"\d{1,2}\s+[A-Za-z]+\s+\d{4}")
_GH_REPO_RE = re.compile(r"https://github\.com/([^/\s#?]+)/([^/\s#?]+)")
_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")


def brief_key(program):
    """Identity a brief is cached under: slug + the feed's updated date.

    A program is only re-briefed when updated_at moves (or was unknown
    before); a page edit that does not move the feed date is missed —
    recorded limit, see module docstring.
    """
    updated = program.get("updated_at")
    return (f"{program.get('platform')}:{program.get('slug')}|"
            f"{updated if updated is not None else ''}")


# ---------------------------------------------------------------- fetching
def _fetch(url):
    """GET with a 15s timeout; two retries with backoff.

    A single transient stall (seen live 2026-11-28: the first program-page
    fetch right after the heavy feed run timed out twice while the same
    URL fetched in <1s standalone) must not blank a brief. After the
    retries the error is raised and recorded in the brief, not hidden.
    """
    last = None
    for attempt, pause in ((1, 2), (2, 5), (3, 0)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001 — retried, then reported
            last = exc
            if pause:
                time.sleep(pause)
    raise last


def _visible_lines(raw):
    """Visible text of an HTML page, one stripped line per block."""
    t = re.sub(r"<(script|style|svg)[^>]*>.*?</\1>", " ",
               raw, flags=re.S | re.I)
    t = re.sub(r"<(br|p|div|tr|h[1-6]|li|td|section|article)[^>]*>", "\n",
               t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html_lib.unescape(re.sub(r"[ \t\r]+", " ", t))
    return [ln.strip() for ln in t.split("\n") if ln.strip()]


def _clean_url(u):
    u = html_lib.unescape(u).strip()
    u = re.split(r"\\[rn]", u)[0]  # cut escaped newlines left in JSON blobs
    return u.rstrip(")]}.,;:'\"!? \t")


def _extract_urls(raw, base_url):
    """All absolute http(s) URLs on the page: hrefs + bare URLs in text.

    Program pages are often Nuxt apps whose scope text lives in a JSON
    blob, so bare URLs matter as much as hrefs.
    """
    found, seen = [], set()
    cands = re.findall(r'href="([^"]+)"', raw)
    cands += _URL_RE.findall(raw)
    for c in cands:
        u = _clean_url(urljoin(base_url, c)) if c.startswith("/") else _clean_url(c)
        if u.startswith(("http://", "https://")) and u not in seen:
            seen.add(u)
            found.append(u)
    return found


def _looks_like_audit_link(url, page_host):
    """A URL mentioning 'audit' that is plausibly a program audit, not
    platform navigation (e.g. hackenproof.com/audit-types)."""
    from urllib.parse import urlparse
    host = urlparse(url).netloc.lower()
    path = urlparse(url).path
    if "audit" not in url.lower():
        return False
    if host and host != page_host:
        return True
    # Same host: only count deep paths or real files.
    depth = len([s for s in path.split("/") if s])
    return depth >= 3 or path.lower().endswith((".pdf", ".md"))


# ------------------------------------------------------------------ parsing
def _parse_description(lines):
    """Program description: long lines between 'Submit report' and 'Scope'.

    Falls back to 'not extractable' — never guessed from the nav text.
    """
    try:
        start = next(i for i, ln in enumerate(lines)
                     if "Submit report" in ln)
    except StopIteration:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j] == "Scope":
            end = j
            break
    long_lines = [ln for ln in lines[start + 1:end]
                  if len(ln) > 80
                  and not ("Focus Area" in ln and "Program Rules" in ln)]
    if not long_lines:
        return None
    return " ".join(long_lines[:2])[:600]


def _parse_scope(lines):
    """HackenProof-style scope table: target / type / severity rows.

    Returns (targets, note). Other platforms' layouts are not recognised
    and come back empty — recorded, not faked.
    """
    try:
        start = next(i for i, ln in enumerate(lines) if ln == "In scope")
    except StopIteration:
        return [], "no scope table found on the program page"
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j] in ("Focus Area", "Reward Structure"):
            end = j
            break
    targets, name, typ = [], None, None
    for ln in lines[start + 1:end]:
        if (ln in _SCOPE_NOISE
                or ln.startswith(("address:", "code:", "Url:"))):
            continue
        if ln in _SEVERITY:
            if name:
                targets.append({"name": name, "type": typ or "not stated",
                                "severity": ln})
            name, typ = None, None
        elif ln in _TYPE_WORDS:
            # A target can itself be named "API" or "Web": a type word
            # only counts as the type once the name is already set.
            if name is None:
                name = ln
            else:
                typ = ln
        elif name is None:
            name = ln
    if targets:
        return targets, (f"{len(targets)} in-scope target(s) parsed "
                         "from the program page")
    return [], "scope section found but no targets parsed (layout not recognised)"


def _parse_tiers(lines):
    """Reward tiers + range, e.g. 'Critical $10,000 - $50,000'."""
    tiers, rng = {}, None
    for ln in lines:
        m = _TIER_RE.match(ln)
        if m and m.group(1) not in tiers:
            tiers[m.group(1)] = f"${m.group(2)}" + (
                f" - ${m.group(3)}" if m.group(3) else "")
        m2 = _RANGE_RE.search(ln)
        if m2 and rng is None:
            rng = f"${m2.group(1)} - ${m2.group(2)}"
    return tiers, rng


def _parse_dates(lines):
    dates = {"live_since": "not found", "published": "not found",
             "last_updated": "not found"}
    for ln in lines:
        for key, rx in _DATE_RES.items():
            m = rx.match(ln)
            if m and dates[key] == "not found":
                val = m.group(1).strip()
                dates[key] = val if _DATE_LIKE.search(val) else "not found"
    return dates


def _parse_requirements(lines):
    """KYC / fee / stake / reputation notes, quoted verbatim.

    Skips leaderboard lines ("@user KYC Verified") — those describe other
    researchers, not the program's requirements.
    """
    out = []
    for ln in lines:
        low = ln.lower()
        if len(ln) > 200 or ln.startswith("@") or "kyc verified" in low:
            continue
        if any(re.search(r"\b" + re.escape(k) + r"\b", low)
               for k in _KEYWORDS) and ln not in out:
            out.append(ln)
        if len(out) >= 6:
            break
    return out


def _is_fresh(program):
    started = program.get("started_at") or program.get("listed_at")
    if not started:
        return False
    return (time.time() - int(started)) < 30 * 86400


def _next_step(program, brief):
    """Rule-based 1-2 lines from the evidence only."""
    result = program.get("result") or {}
    steps = []
    if result.get("verdict") != "GO":
        steps.append(
            f"Gate verdict is {result.get('verdict')} "
            f"({result.get('reason')}) — watch-list only, not a hunt target.")
    audits = brief.get("audit_count", 0)
    if audits >= 3:
        steps.append("Several audit links found — read the audits first "
                     "and hunt the post-audit delta, not the audited code.")
    elif audits == 0:
        steps.append("No audit links on the program page — check the repo "
                     "for audits before assuming the code is unaudited.")
    if program.get("tvl_usd") is None:
        steps.append("TVL unknown — verify live value before hunting.")
    if "no verifiable live price" in brief.get("reward_token_price_note", ""):
        steps.append("Reward token has no verifiable live price — verify "
                     "liquidity before valuing the reward.")
    if _is_fresh(program):
        steps.append("Fresh program (launched <30d ago) — move fast, "
                     "first-mover advantage.")
    reqs = " ".join(brief.get("requirements") or []).lower()
    if "fee" in reqs or "reputation" in reqs:
        steps.append("Note the submission fee / reputation bar before "
                     "investing in a PoC.")
    if not steps:
        steps.append("No blocking signal in this brief — run the full hand "
                     "Phase-0 before hunting.")
    return " ".join(steps[:2])


# -------------------------------------------------------------------- brief
def build_brief(program, feed_ctx=None):
    """Deep-dive one scored program. Returns a JSON-serialisable dict.

    feed_ctx may carry "price_lookup" (a cached CoinGecko lookup, as in
    scout.py). Without it the reward-token price is 'not checked'.
    """
    feed_ctx = feed_ctx or {}
    fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result = program.get("result") or {}
    url = program.get("url")
    brief = {
        "slug": program.get("slug"),
        "platform": program.get("platform"),
        "name": program.get("name"),
        "url": url,
        "brief_key": brief_key(program),
        "score": result.get("score"),
        "verdict": result.get("verdict"),
        "reason": result.get("reason"),
        "max_reward_usd": program.get("max_reward_usd"),
        "reward_asset": program.get("reward_asset"),
        "tvl_usd": program.get("tvl_usd"),
        "fetched_at": fetched_at,
        "sources": [url] if url else [],
        "disclaimer": DISCLAIMER,
        # Page-derived fields: defaults say "not established".
        "description": "not established (program page not fetched)",
        "reward_tiers": None,
        "reward_tiers_note": "not established (program page not fetched)",
        "reward_range": None,
        "scope_targets": [],
        "scope_note": "not established (program page not fetched)",
        "repos": [],
        "repos_note": "not established (program page not fetched)",
        "audit_links": [],
        "audit_count": 0,
        "audit_note": "not established (program page not fetched)",
        "dates": {"live_since": "not found", "published": "not found",
                  "last_updated": "not found"},
        "requirements": [],
        "requirements_note": "not established (program page not fetched)",
        "reward_token_price_usd": None,
        "reward_token_price_note": "not checked",
        "fetch_status": "ok",
        "fetch_detail": "",
    }

    page = None
    if url:
        try:
            page = _fetch(url)
        except Exception as exc:  # noqa: BLE001 — a dead page is a brief, not a crash
            brief["fetch_status"] = "error"
            brief["fetch_detail"] = f"{type(exc).__name__}: {exc}"
    # Reward-token price does not depend on the program page, so it is
    # resolved before the fetch-failure early return below.
    asset = (program.get("reward_asset") or "").upper().strip()
    lookup = feed_ctx.get("price_lookup")
    if not asset or asset in scoring.STABLE_ASSETS:
        brief["reward_token_price_note"] = (
            f"reward in {asset or 'USD'} — liquid by definition")
    elif lookup is None:
        brief["reward_token_price_note"] = "not checked (no price lookup in this run)"
    else:
        try:
            price = lookup(asset.lower())
        except Exception:  # noqa: BLE001 — price lookup never breaks a brief
            price = None
        if price:
            brief["reward_token_price_usd"] = price
            brief["reward_token_price_note"] = (
                f"reward token {asset} has a live price (${price})")
        else:
            brief["reward_token_price_note"] = (
                f"reward token {asset} has no verifiable live price")
    if page is None:
        for key in ("description", "reward_tiers_note", "scope_note",
                    "repos_note", "audit_note", "requirements_note"):
            brief[key] = ("not established "
                          f"(program page fetch failed: {brief['fetch_detail']})"
                          if key != "description" else
                          "not established (program page fetch failed)")
        brief["hunter_next_step"] = _next_step(program, brief)
        return brief

    from urllib.parse import urlparse
    page_host = urlparse(url).netloc.lower()
    lines = _visible_lines(page)
    if len(" ".join(lines)) < 300:
        brief["fetch_detail"] = ("program page returned almost no readable "
                                 "text — possibly a bot wall or JS-only "
                                 "page; nothing extracted")

    desc = _parse_description(lines)
    brief["description"] = desc or "not extractable from the program page"

    tiers, rng = _parse_tiers(lines)
    if tiers:
        brief["reward_tiers"] = tiers
        brief["reward_tiers_note"] = "extracted from the program page"
    else:
        brief["reward_tiers_note"] = "not extractable from the program page"
    brief["reward_range"] = rng

    targets, scope_note = _parse_scope(lines)
    brief["scope_targets"] = targets
    brief["scope_note"] = scope_note

    urls = _extract_urls(page, url)
    repos, seen_repos = [], set()
    for u in urls:
        m = _GH_REPO_RE.match(u)
        if m:
            root = f"https://github.com/{m.group(1)}/{m.group(2)}"
            if root.lower() not in seen_repos:
                seen_repos.add(root.lower())
                repos.append(root)
        if len(repos) >= 5:
            break
    brief["repos"] = repos
    brief["repos_note"] = (
        f"{len(repos)} GitHub repo link(s) found on the program page"
        if repos else "no GitHub repo links found on the program page")

    audits = [u for u in urls if _looks_like_audit_link(u, page_host)][:5]
    brief["audit_links"] = audits
    brief["audit_count"] = len(audits)
    brief["audit_note"] = (
        f"{len(audits)} link(s) mentioning 'audit' found on the program "
        "page — verify each by hand"
        if audits else "no links mentioning 'audit' found on the program page")

    brief["dates"] = _parse_dates(lines)

    reqs = _parse_requirements(lines)
    brief["requirements"] = reqs
    brief["requirements_note"] = (
        "quoted verbatim from the program page"
        if reqs else "no KYC / fee / stake / reputation note found on the "
                     "program page")

    brief["hunter_next_step"] = _next_step(program, brief)
    return brief


# ---------------------------------------------------------------------- CLI
def _test_main(slugs):
    """--test: build briefs for slugs from the live feed, print as JSON."""
    programs, feed_status = feeds.fetch_all()
    llama = feeds.fetch_defillama()
    feed_status.update(feeds.FEED_STATUS)
    # Enrichment, same matching as scout._enrich (duplicated here so this
    # module never imports the service entrypoint).
    for p in programs:
        name = (p.get("name") or "").lower()
        slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
        flat = re.sub(r"[^a-z0-9]+", "", name)
        hit = llama.get(slug) or llama.get(flat) or llama.get(name)
        if hit:
            p["tvl_usd"], p["listed_at"] = hit
    cache = {}

    def lookup(cid):
        if cid not in cache:
            cache[cid] = feeds.token_price_usd(cid)
        return cache[cid]

    by_slug = {p["slug"]: p for p in programs}
    missing = []
    for i, slug in enumerate(slugs):
        p = by_slug.get(slug)
        if p is None:
            missing.append(slug)
            print(json.dumps({"slug": slug, "error": "not in the live feed"},
                             indent=1))
            continue
        if i:
            time.sleep(1)  # pace program-page fetches; don't burst the host
        p["result"] = scoring.score(p, lookup)
        print(json.dumps(build_brief(p, {"price_lookup": lookup}),
                         indent=1, ensure_ascii=False))
    if missing:
        print(f"missing slugs: {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    _args = sys.argv[1:]
    if len(_args) >= 2 and _args[0] == "--test":
        sys.exit(_test_main(_args[1:]))
    print("usage: python3 phase0.py --test <slug> [<slug> ...]",
          file=sys.stderr)
    sys.exit(2)
