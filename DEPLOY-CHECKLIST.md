# DEPLOY CHECKLIST — what still needs Boss (in order)

The agent is built and tested locally. Nothing below has been done yet.
Do these in order; stop at any step Boss does not approve.

## 1. Fly.io account creation — NEEDS BOSS
- Create a Fly.io account (email + password) at https://fly.io.
- The event page suggests "ask your coding agent to do it for you" — it is
  still Boss's account; the agent did NOT create it.

## 2. Card decision — NEEDS BOSS (read the trap first)
- **No-card path:** $1 one-time credit, expires in 7 days. May be enough
  for a demo, but a third-party live test (2026-11-25) reports the `sprite`
  CLI refused to issue a token without a card on file — treat card-as-
  required as plausible until proven otherwise on Boss's account.
- **Card path:** $5/mo usage + $30 Sprites credit for new card-backed orgs.
- **THE TRAP:** when the $5 is used up, the org auto-converts to Pay As You
  Go and the WHOLE month is billed from the first cent — the $5 is NOT a
  spending cap. Fly emails at $1 remaining. Our agent idles properly
  (6h loop, HTTP service wakes on request only), so expected usage is far
  under $5 — but a runaway loop would burn through it.
- Charter rule: no new spending without Boss's explicit word. Boss decides
  card vs no-card; do not add a card on silence.

## 3. Install CLIs (done locally — repeat on the deploy machine if needed)
- `sprite` CLI: `curl https://sprites.dev/install.sh | bash` — VERIFIED
  installed on this VM: `sprite version 2026-11-03 (4eb1509)`.
- `flyctl`: download the release tarball and extract with
  `tar --no-same-owner` (the stock install script's tar fails on this
  sandbox's ownership check) — VERIFIED installed on this VM:
  `flyctl v0.3.219 linux/amd64`.
- Neither install needs an account.

## 4. `sprite login` — NEEDS BOSS (browser OAuth)
- `sprite login` opens the browser to sign in to the Fly.io account.
  Boss does this in his own browser; the agent cannot log in for him.

## 5. Create the Sprite + push the code — after login
- `sprite create bounty-scout`
- Get the code onto it, e.g. `sprite exec -s bounty-scout -- git clone <repo>`
  (see step 6 — the repo does not exist yet) or `sprite exec -f` file copy.
- Set the service env on the Sprite (never in files):
  `SPRITES_GATEWAY_URL=https://api.sprites.dev/v1/gateway/openrouter/<connection_id>`
  `SPRITES_MODEL=openrouter/free`
- Run as a persistent service:
  `sprite-env services create bounty-scout --cmd "python3 scout.py" --http-port 8080`
- `sprite url update --auth public` for the public `*.sprites.app` demo link.

## 6. Repo-visibility decision — NEEDS BOSS (conflict, his call)
- The hackathon form requires a **link to your code** — judges must be able
  to see it. Boss's standing rule is repos must be PRIVATE.
- Options: (a) a PUBLIC repo for this entry only; (b) a private repo with
  judge access (form may not accept it); (c) don't submit. No repo of any
  kind has been created. Code stays local at
  `~/workspace/fly-hacksgiving/scout-agent/` until Boss decides.

## 7. Connectors — after the Sprite exists
- In the Fly.io dashboard, Org → Connectors → Add connection:
  **OpenRouter (managed)** — no key needed, satisfies the ≥1-connector rule.
  Optionally **GitHub (OAuth)** to publish the digest — needs Boss's GitHub
  OAuth consent in his browser. No BYOK keys unless Boss places them in the
  org connector store (never in the Sprite, chat, or files).

## 8. Demo recording — after deploy works
- Open the public `*.sprites.app` digest URL, screen-record a short walkthrough
  (page + a `/recheck` run). Video earns "bonus points" per the event page
  but "won't actually affect your score".

## 9. Public post tagging @flydotio — NEEDS BOSS
- Post the agent on X, Bluesky, LinkedIn, or Reddit with the demo, tagging
  @flydotio. Under Boss's name, his call — the agent does not post.

## 10. Google Form submission — NEEDS BOSS
- Form: name, email, Fly.io account email (if different), agent name,
  what it does (1–2 sentences), which connector(s), code link, demo link,
  social post link, optional note for judges.
- Deadline: **midnight PST Sun Nov 29 = 15:00 +07 Mon Nov 30, 2026.**
- The agent does not submit; Boss (or the agent on his explicit instruction
  at the time) fills the form with his details.

## Done already (no Boss action needed)
- [x] flyctl + sprite CLI installed + `--version` verified
- [x] Agent built fresh (scout.py, feeds.py, scoring.py, llm.py, digest.py)
- [x] Local end-to-end test (see README "Test evidence")
- [x] Feed endpoints verified live; Cantina/HackerOne limits documented
