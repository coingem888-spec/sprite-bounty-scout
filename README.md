# Bounty Scout — a bug-bounty scout agent for Fly.io Sprites

**Hacksgiving 2026 entry.** Built 2026-11-28, during Hacksgiving week
(Nov 23–29). New code written for this event; the lane's scoring gate and
Phase-0 rules were used as *design input* only (reimplemented fresh in
`scoring.py`) — no code was copied from the hunting lane.

## What it does

Watches the public bounty-program feeds for **newly launched programs**,
scores each one with a rule-based gate, and serves a ranked digest page:

- **Feeds (public, no auth):** Sherlock (JSON API), HackenProof (HTML
  cards), Immunefi (partial — server-rendered top table only),
  DefiLlama (TVL + listing-date enrichment), CoinGecko (reward-token
  price check). Cantina and HackerOne are recorded as DEGRADED/BLOCKED —
  see "Feed status" below; nothing is faked.
- **New =** never seen before, or first seen within the last 14 days
  (local `seen.json`).
- **Score =** fresh reimplementation of the lane gate (TVL, reward size +
  reward reality, audit count, recency, source, upgradeability; GO at
  ≥ 6/10; hard kills for TVL < $500k, payout < $10k, unreal reward,
  web-only scope). **Audit points are never awarded by the agent** — feeds
  don't carry audit counts, so a GO means "worth a human Phase-0", and the
  audit index is always built by hand before any hunt.
- **LLM one-liner:** via the Sprites **managed OpenRouter connector**
  (`SPRITES_GATEWAY_URL` + `SPRITES_MODEL`, no key anywhere). Without a
  gateway configured the agent uses a rule-based one-liner, so it runs and
  is fully testable with zero credentials. The LLM never decides the score.
- **Auto Phase-0 briefs:** after each scoring pass the agent deep-dives
  every GO program plus the round's top 3 by score — it fetches the public
  program page and extracts reward tiers, scope targets, GitHub repos,
  audit links, dates and KYC/fee/reputation notes, then writes a
  rule-based "hunter next step" from the evidence only. Briefs are cached
  in `phase0_briefs.json` (max 20, newest first) and re-built only when
  the feed's `updated_at` moves. See "Auto Phase-0 briefs" below.
- **Scheduling:** no built-in cron on Sprites — the service re-checks on a
  sleep loop (default 6h, `CHECK_INTERVAL_SECONDS`) plus a manual
  `/recheck` endpoint.

## Run locally

```sh
./run.sh                  # listens on $PORT, default 8080
PORT=9000 ./run.sh
```

Endpoints: `/` digest page · `/health` JSON · `/recheck` run a check now.

## Run on a Sprite (needs Boss — see DEPLOY-CHECKLIST.md)

```sh
sprite login
sprite create bounty-scout
# get the code onto the Sprite, then:
sprite-env services create bounty-scout --cmd "python3 scout.py" --http-port 8080
sprite url update --auth public   # public *.sprites.app link for the demo
```

Environment on the Sprite (set in the service env, never in files):
`SPRITES_GATEWAY_URL=https://api.sprites.dev/v1/gateway/openrouter/<connection_id>`
`SPRITES_MODEL=openrouter/free` (or any cheap model id)

## Feed status (verified live 2026-11-28)

| Feed | Endpoint | Status |
|---|---|---|
| Sherlock | `GET https://audits.sherlock.xyz/api/contests?page=N` | OK — paginated JSON, 301 contests |
| HackenProof | `GET https://hackenproof.com/programs` | OK — server-rendered HTML cards |
| Immunefi | `GET https://immunefi.com/bug-bounty/` | DEGRADED — top-programs table only; no public JSON API found |
| Cantina | `GET https://cantina.xyz/bounties` | DEGRADED — list endpoint not discoverable; `/bounties` is marketing HTML, all `/api/*` candidates 404 |
| HackerOne | `GET https://hackerone.com/directory/programs` | BLOCKED — bot-challenge page |
| DefiLlama | `GET https://api.llama.fi/protocols` | OK — TVL + listedAt enrichment |
| CoinGecko | `GET https://api.coingecko.com/api/v3/simple/price` | OK — no key, best effort |

## Auto Phase-0 briefs (added 2026-11-28)

`phase0.py` turns the scout from a finder into a first-pass analyst. For
each picked program it fetches the public program page (urllib, 15s
timeout, two retries with backoff, no auth) and extracts, verbatim where
possible: reward tiers + range, scope targets (name / type / severity),
GitHub repo links, links mentioning "audit", live/published/updated dates,
and KYC / fee / stake / reputation notes. The reward-token price reuses
the CoinGecko helper in `feeds.py` (stables are liquid by definition).
`hunter_next_step` is rule-based from the evidence only.

**Limits, stated honestly:** a brief is an automated first pass, not a
hand Phase-0. Link-based audit counting can miss audits hosted elsewhere
(a PDF on another domain, an audit named without the word "audit"); the
scope-table parser recognises the HackenProof layout and records other
layouts as "not found" rather than guessing; the brief key is slug +
feed `updated_at`, so a page edit that does not move the feed date is not
re-briefed; and every field a fetch cannot establish says so explicitly —
a repo, audit, date, price or tier is never invented. A GO brief still
means "worth a human Phase-0", and the audit index is always built by
hand before any hunt.

## Test evidence (local, 2026-11-28, this VM)

- `python3 -m py_compile` on all 6 modules: OK, no warnings.
- `sprite --version` → `sprite version 2026-11-03 (4eb1509)`.
  `flyctl version` → `flyctl v0.3.219 linux/amd64` (installed from the
  release tarball with `tar --no-same-owner`; the stock install script's
  tar fails on this sandbox's ownership check).
- First end-to-end run 2026-11-28 08:43 UTC (`PORT=18080 ./run.sh`):
  check completed in 34.2s — 29 programs fetched (19 HackenProof + 10
  Immunefi top-table), Sherlock 0 live of 301 contests scanned, 29 new
  (first run seeds the seen-list), 0 GO. Feeds: 3 OK (Sherlock,
  HackenProof, DefiLlama) / 2 DEGRADED (Immunefi partial, Cantina) /
  1 BLOCKED (HackerOne).
- `GET /` → 200, 20,336 bytes, 29 cards, feed-health table renders
  (3 OK / 2 DEGRADED / 1 BLOCKED). `GET /health` → JSON with feed status,
  last summary, runs counter. `GET /recheck` → second run returns the
  same 29 (still inside the 14-day newness window, per spec), runs = 2.
- All 29 assessments used the rule-based fallback
  (`rule-based (no gateway configured)`) — no gateway configured locally,
  as designed. Example: "Coinstore (hackenproof) is a pass: 3/10 below
  the 6/10 bar."
- Phase-0 briefs, 2026-11-28 ~10:20 UTC:
  `python3 phase0.py --test redstone-settle-smart-contracts-api-webapp
  coinstore dexe-protocol-smart-contracts` → exit 0, 3 real briefs from
  live fetches. RedStone Settle: tiers Critical $10,000–$50,000 / High
  $5,000–$10,000 / Medium $500–$5,000 / Low $50–$500, 5 scope targets
  (SnapMidas + SnapOpenEden + shared base code, all Smart Contract /
  Critical; Webapp High; API Low), repo
  `redstone-finance/redstone-public-contracts`, 1 audit link (the
  `packages/redstone-oev/audits` tree), live 27 Nov 2026, "Reputation 150
  points required", "PoC Required", "Submission fee $10". Coinstore: tiers
  exact, 5 scope targets (Web/API/Android/iOS), 0 repos, 0 audit links —
  recorded as such, not invented. DeXe: tiers exact (Low $0), 1 scope
  target (the contracts tree), 1 repo, 1 audit link, "KYC Required",
  "Submission fee $5".
- Digest render with the 3 test briefs: 14/14 checks pass — "Phase-0
  briefs" section, all 3 brief cards, audit/repo/tier links, "Hunter next
  step", disclaimer; empty-briefs state shows "No deep dives yet — briefs
  appear when a program scores GO or lands in the top 3."
- Full service path (in a /tmp copy, so the real `seen.json` stays `{}`):
  `run_check()` → 29 programs, 0 GO, `phase0_briefs: 3` in the summary,
  3 briefs persisted to `phase0_briefs.json`; a second run rebuilt nothing
  (same brief keys); `/health` returns the briefs and the summary field;
  `GET /` renders the 3 brief cards. Live-server smoke test on
  :18081 confirmed the same over HTTP; test server stopped afterwards.
- Transient-fetch lesson (recorded in `phase0.py`): the first
  program-page fetch right after the heavy feed run timed out twice
  (15s each) while the same URL fetched in <1s standalone — the fetcher
  now retries twice (backoff 2s, 5s) and paces brief fetches 1s apart.
  After the fix, the 3-slug test completed in ~34–38s with 3/3 fetches OK.
- Bugs found and fixed during Phase-0 testing: (1) a scope target
  literally named "API" was swallowed because "API" is also a type word —
  the parser now treats a type word as the name when no name is set yet;
  (2) leaderboard lines ("@user KYC Verified") polluted the requirements
  list — filtered out; (3) the nav-tabs line leaked into descriptions —
  filtered out; (4) the reward-token price note wrongly read "not
  checked" when the page fetch failed — it is now resolved before the
  fetch-failure return, since it does not depend on the page.
- Bugs found and fixed during testing: (1) HackenProof has two card
  layouts (Hidden Gems slider + main list) — parser now reads visible
  text, 10 → 19 cards; (2) a module-level regex name collision
  (`_NAME_RE` defined twice) silently broke the HackenProof parser —
  patterns renamed to `_HP_*` / `_IMM_*`; (3) Sherlock's API sorts by
  prize pool, not recency — fetcher now paginates all 31 pages and
  filters by status/date.
- Test service stopped after verification (no process left running).

## Files

- `scout.py` — service entrypoint: 6h loop + HTTP server
- `feeds.py` — platform fetchers + enrichment (endpoint table in docstring)
- `scoring.py` — fresh gate reimplementation + newness rule
- `llm.py` — Sprites gateway call + rule-based fallback
- `phase0.py` — auto Phase-0 briefs for GO + top-3 programs
- `digest.py` — self-contained HTML digest (no external deps)
- `seen.json` — seen-list (key -> first-seen ISO)
- `phase0_briefs.json` — brief cache, written at runtime (max 20, newest first)
- `state.json` — written at runtime (last run, feed health, counts)
- `run.sh` — `exec python3 scout.py`
