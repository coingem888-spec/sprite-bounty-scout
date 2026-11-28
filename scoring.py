"""Fresh reimplementation of the bug-bounty lane scoring gate.

Written 2026-11-28 for Hacksgiving 2026. Design input: the lane's target
gate (TVL / reward reality / audit count / recency / source / upgradeability,
GO only at >= 6/10, hard kills). This code is new; it reimplements the gate
from the design, it does not copy any file from the hunting lane.

Gate (10 points max):
  TVL > $10M ................. +2   ($500k-$10M: +1; <$500k: KILL)
  Max/Critical reward >= $50k . +2   ($10k-$50k: +1; <$10k: +0)
  No top-tier audit on current version ... +2
  Launched < 30 days ago ...... +1
  Source code available ........ +1
  Upgradeable proxies .......... +1

Hard kills (verdict NO-GO whatever the score):
  K1  TVL < $500k (kill line)
  K2  min(10% x TVL, max reward) < $10k (payout too small to be worth a round)
  K3  Reward is not real fixed money: token reward with no verifiable
      live price / liquidity, testnet, or points
  K4  Scope is web-only (no smart contracts in scope)

What this agent can and cannot know:
  - TVL comes from DefiLlama enrichment (None if the protocol is unlisted).
  - Reward reality: stables/ETH/BTC are liquid by definition; other token
    rewards are checked against CoinGecko (best effort, one call per token).
  - Audit count: feeds do not carry it. The agent CANNOT award the +2 audit
    points on its own — it records UNVERIFIED_AUDITS and scores without
    them (max 8). A GO here therefore means "worth a human Phase-0", not
    "hunt now". The audit index must still be built by hand before hunting.
  - Source / upgradeability: keyword heuristics on the program description
    only, labelled as such; unknown -> 0 points, flagged.
  - Recency: from started_at / listedAt; unknown -> 0 points.

Verdict:
  GO    score >= 6 and no kill and no hard flag other than UNVERIFIED_AUDITS
  NO-GO everything else, with a one-line reason (first failing rule).
"""

import time

STABLE_ASSETS = {"USDC", "USDT", "DAI", "USDS", "USD", "ETH", "WETH",
                  "BTC", "WBTC", "EURC", "PYUSD", "FDUSD", "TUSD"}
WEB_ONLY_WORDS = ("website", "web app", "web-only", "web only", "api only",
                  "mobile app only", "no smart contract")

GO_THRESHOLD = 6
NEW_WINDOW_DAYS = 14
RECENT_DAYS = 30
TVL_KILL = 500_000
TVL_HIGH = 10_000_000
PAYOUT_FLOOR = 10_000


def _age_days(ts):
    if not ts:
        return None
    return (int(time.time()) - int(ts)) / 86400.0


def _looks_web_only(program):
    text = " ".join([
        program.get("description") or "",
        program.get("scope_hint") or "",
    ]).lower()
    return any(w in text for w in WEB_ONLY_WORDS)


def _has_source_hint(program):
    text = " ".join([
        program.get("description") or "",
        program.get("scope_hint") or "",
        program.get("url") or "",
    ]).lower()
    return any(w in text for w in (
        "github.com", "source code", "smart contract", "solidity",
        "contracts/", "repo", "repository"))


def _has_proxy_hint(program):
    text = " ".join([
        program.get("description") or "",
        program.get("scope_hint") or "",
    ]).lower()
    return any(w in text for w in (
        "upgradeable", "proxy", "transparent proxy", "uups", "beacon"))


def reward_is_real(program, price_lookup):
    """Reward reality: stables/majors are liquid; other tokens need a live
    CoinGecko price. Returns (is_real: bool, note: str)."""
    asset = (program.get("reward_asset") or "").upper().strip()
    max_r = program.get("max_reward_usd")
    if max_r is None:
        return False, "max reward unknown (feed carries no reward figure)"
    if not asset or asset in STABLE_ASSETS:
        return True, f"reward in {asset or 'USD'} — liquid by definition"
    price = price_lookup(asset.lower())
    if price:
        return True, f"reward token {asset} has a live price (${price})"
    return False, f"reward token {asset} has no verifiable live price"


def score(program, price_lookup):
    """Score one program. Returns a dict with points, verdict, reason,
    flags, and the per-component breakdown."""
    pts = 0
    parts = {}
    flags = []
    kills = []

    tvl = program.get("tvl_usd")
    max_r = program.get("max_reward_usd")

    # --- TVL -------------------------------------------------------------
    if tvl is None:
        parts["tvl"] = (0, "TVL unknown (not on DefiLlama)")
        flags.append("TVL_UNKNOWN")
    elif tvl < TVL_KILL:
        parts["tvl"] = (0, f"TVL ${tvl:,.0f} below ${TVL_KILL:,} kill line")
        kills.append(f"TVL ${tvl:,.0f} < ${TVL_KILL:,} kill line")
    elif tvl >= TVL_HIGH:
        pts += 2
        parts["tvl"] = (2, f"TVL ${tvl:,.0f} > ${TVL_HIGH:,}")
    else:
        pts += 1
        parts["tvl"] = (1, f"TVL ${tvl:,.0f} in ${TVL_KILL:,}-${TVL_HIGH:,} band")

    # --- Reward size -----------------------------------------------------
    if max_r is None:
        parts["reward"] = (0, "max reward unknown")
        flags.append("REWARD_UNKNOWN")
    elif max_r >= 50_000:
        pts += 2
        parts["reward"] = (2, f"max reward ${max_r:,.0f} >= $50k")
    elif max_r >= 10_000:
        pts += 1
        parts["reward"] = (1, f"max reward ${max_r:,.0f} in $10k-$50k band")
    else:
        parts["reward"] = (0, f"max reward ${max_r:,.0f} < $10k")

    # --- Reward reality (kill K3) ----------------------------------------
    real, note = reward_is_real(program, price_lookup)
    parts["reward_real"] = (0, note)
    if not real:
        kills.append("reward is not real fixed money: " + note)

    # --- Payout floor (kill K2) ------------------------------------------
    if tvl is not None and max_r is not None:
        realistic = min(0.10 * tvl, max_r)
        if realistic < PAYOUT_FLOOR:
            kills.append(
                f"max realistic payout min(10% x TVL, cap) "
                f"= ${realistic:,.0f} < ${PAYOUT_FLOOR:,}")

    # --- Audit count: cannot be verified from feeds ----------------------
    parts["audit"] = (0, "audit index unverified — build by hand before hunting")
    flags.append("UNVERIFIED_AUDITS")

    # --- Recency ---------------------------------------------------------
    started = program.get("started_at") or program.get("listed_at")
    age = _age_days(started)
    if age is None:
        parts["recency"] = (0, "launch date unknown")
        flags.append("DATE_UNKNOWN")
    elif age < RECENT_DAYS:
        pts += 1
        parts["recency"] = (1, f"launched {age:.0f}d ago (< {RECENT_DAYS}d)")
    else:
        parts["recency"] = (0, f"launched {age:.0f}d ago")

    # --- Source availability (heuristic) ---------------------------------
    if _has_source_hint(program):
        pts += 1
        parts["source"] = (1, "source/contract hint present in program data")
    else:
        parts["source"] = (0, "no source hint in feed data")
        flags.append("SOURCE_UNVERIFIED")

    # --- Upgradeability (heuristic) --------------------------------------
    if _has_proxy_hint(program):
        pts += 1
        parts["proxy"] = (1, "upgradeable/proxy hint present")
    else:
        parts["proxy"] = (0, "no upgradeability hint in feed data")

    # --- Scope class (kill K4) -------------------------------------------
    if _looks_web_only(program):
        kills.append("scope looks web-only (no smart contracts)")

    # --- Verdict ---------------------------------------------------------
    if kills:
        verdict, reason = "NO-GO", kills[0]
    elif pts >= GO_THRESHOLD:
        verdict, reason = "GO", (
            f"{pts}/10 with audit index still to verify by hand — "
            "worth a human Phase-0")
    else:
        verdict, reason = "NO-GO", f"{pts}/10 below the {GO_THRESHOLD}/10 bar"

    return {
        "score": pts, "max_score": 10, "verdict": verdict, "reason": reason,
        "parts": {k: {"points": v[0], "note": v[1]} for k, v in parts.items()},
        "flags": flags, "kills": kills,
    }


def is_new(program_key, seen, now=None):
    """A program is 'new' if never seen, or first seen within the last
    14 days. `seen` maps key -> ISO first-seen timestamp."""
    now = now or time.time()
    first = seen.get(program_key)
    if first is None:
        return True
    try:
        first_ts = time.mktime(time.strptime(first, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, TypeError):
        return True
    return (now - first_ts) <= NEW_WINDOW_DAYS * 86400
