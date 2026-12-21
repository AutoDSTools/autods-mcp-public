# Post-release checks

Instructions for **Claude** (or a human) to verify a released build of the AutoDS
public MCP server still does the things users connect it for: authorize, see their
stores, list and upload products, search the research catalog, track a bulk job.

Written to be driven by an agent: one hand-off for the browser sign-in, one round of
questions, then an unattended run ending in a report. See *How to run this*.

The unit suite covers the code in isolation and `tests/e2e/` covers the transport
with a password-grant token. Neither covers what breaks *after* a release: a stale
image, a manifest that never reached the client, an upstream that moved, an OAuth
redirect that no longer matches, analytics that silently stopped firing. That's
what this file is for.

## How to run this

A run is designed to be **one human hand-off, then unattended**. The user says
"run the release checks against staging"; Claude asks a single round of questions,
the user does the one thing only a human can do (authorize a browser sign-in), and
Claude drives everything else to a report without asking again.

| | |
|---|---|
| Staging | `https://mcp-staging.autods.com/mcp` |
| Production | `https://mcp.autods.com/mcp` |

### Who does what

| | Human | Claude |
|---|---|---|
| **C1** — fresh browser authorization | ✅ only they can | ❌ never |
| **W** — go-ahead + *which* store | ✅ describes it | ❌ never chooses one |
| **R15** — does the product grid actually render | ✅ only they can see it | ❌ reads nothing |
| Everything else — S, P, C2–C9, R, W execution, O, the report | | ✅ |

Only those three need a person. Observability (O) is automatable given the
connectors and AWS credentials listed in that section — check they're present,
don't assume.

R15 is the odd one out and worth understanding rather than skipping. A widget is
HTML rendered in *the host's* sandbox under *the host's* policy; nothing in this
repository, and no MCP client Claude can drive, ever executes it. Every failure
mode it has is silent — a blank strip, cells that never load, a policy that came
back empty — so a person looking at a claude.ai web conversation is the only
instrument there is.

### The opening round (ask once, then stop asking)

Claude asks these **together, in one message**, and nothing else for the rest of
the run:

1. **Which environment** — staging or production. That fixes the alias too (see
   *Pinning the target*); don't ask for the alias separately.
2. **Writes** — run section W or not. If yes, **which store**: the human describes
   it however they like ("the Shopify store", a store name, a URL). They do *not*
   need to know the id — P5 resolves the description against their store list.
   Staging only. In the same question, ask whether W10 should run, and say what W10
   does: it puts a **live** listing on that store for a minute or two, then deletes
   it. The human may name the TikTok Analytics product; if not, P12 picks one.
3. **The sourcing checks W6–W9, separately** (RD-94) — they each spend one
   non-refundable auto-order credit on the authorized account for a request nobody
   can cancel, so consent to "writes" is not consent to these. Ask in the same
   message, name the account and the charge, and ask for the fixtures P11 needs at
   the same time: an active product with variations, a 1688 offer id and one of its
   variation ids. A "no" or a shrug is
   `skipped (no explicit go-ahead for credit-spending checks)`.
4. **W7, as its own question** — in the same message, and it only counts if the
   answer to 3 is yes. W7 is not like W6:
   it sends a real sourcing request to the outside sourcing supplier, whose people
   work it by hand. That happens even on staging, on every run that includes W7. So a
   yes to 3 is not a yes to W7. Ask whether W7 must be included in this run, say what
   it does, and ask for the second product it needs. A "no" or a shrug is
   `skipped (W7 not requested for this run)`.

If the user already answered any of these in their request, don't re-ask it.

Then hand over **C1 — unconditionally, and for both environments.** It is not a
question, so it is not part of the round: the run is supervised on a developer
machine and cannot go fully autonomous anyway, so a sign-in always happens
somewhere in it. Making it the first step rather than an optional one buys two
things — the fresh-authorization path is actually tested instead of being a
permanent `skipped` in every report, and the token it mints is what section C
then runs on (see **The token section C runs on**).

After this round: no more questions. A missing fixture is a `skipped` line in the
report, not a prompt. If something genuinely cannot proceed, finish every other
section and say what was left out and why.

### Pinning the target

A run that believes it is on staging while holding production tools is the one way
this checklist can do damage, so the alias is **fixed by convention**, never guessed:

| Environment | Required alias | URL |
|---|---|---|
| Staging | `autods-public-staging` | `https://mcp-staging.autods.com/mcp` |
| Production | `autods-public-prod` | `https://mcp.autods.com/mcp` |

Tools therefore arrive as `mcp__autods-public-staging__<tool>` /
`mcp__autods-public-prod__<tool>`, and the tool namespace alone tells you which
environment a call lands in. Before the first tool call:

1. **Check the alias for the chosen environment exists** (`claude mcp get <alias>`,
   or look at the tool namespace). If it doesn't, hand the user the command and
   wait — don't substitute a differently-named server that happens to point at the
   same URL, because the next run would face the same ambiguity:

   > Aliases are **project-scoped**, and `claude mcp get` answers for the workspace
   > it runs in: from the wrong directory it reports `No MCP server named …` for an
   > alias that is present and whose tools you are already holding. Run it from the
   > workspace root that defines the alias, or just read the tool namespace — which
   > is the cheaper check and the safer one. **Never dump the raw MCP server config
   > to read its URL:** those entries carry access tokens.

   ```bash
   claude mcp add --transport http --callback-port 2048 \
     autods-public-staging https://mcp-staging.autods.com/mcp
   claude mcp add --transport http --callback-port 2048 \
     autods-public-prod https://mcp.autods.com/mcp
   ```

2. **Never call a tool from the other environment's alias**, and never fall back to
   an alias whose target you cannot name. If only a non-conforming alias is
   available: reads may proceed with the mismatch stated in the report, and section
   W is **skipped outright**, no exceptions.
3. **Cross-check after P1**: the account `get_current_user` returns must be the one
   the human expects for that environment (staging and production are different
   Cognito pools over different data). A surprise identity aborts the run.

### Order of the run

| Phase | Section | Driver | Blocks |
|---|---|---|---|
| 1 | **S** — unauthenticated surface | `make release-checks` (shell); S6 by hand from the deploy values | nothing; S needs no connection |
| 2 | **C1–C2** — authorization | human, at a browser | everything below |
| 3 | **C3–C9** — handshake payload | `make release-checks-c` (shell) | nothing |
| 4 | **P** — account readiness | Claude, MCP | which of R/W can run at all |
| 5 | **R** — reads | Claude, MCP | W |
| 5b | **R15.2** — widget rendering | human, at claude.ai web | nothing |
| 6 | **W** — writes | Claude, MCP, gated | nothing |
| 7 | **O** — observability | mixed | nothing |

S is independent of the rest — run it first (it is fast and needs nothing), but a
failure there does not stop the connected sections.

**C3–C9 sits immediately after the authorization on purpose.** It is the only
section that needs a token of its own, and a Cognito access token lives about an
hour — so running it while the token is freshest keeps a long run (W polling, O's
slow log scans) from reaching it after expiry. A 401 there is almost always a
stale token rather than a broken release, which is exactly the misreading this
ordering avoids. P, R and W ride the client's own connection, which refreshes
itself; O talks to Sentry, Mixpanel and S3, not to this server.

### The token section C runs on

Two credentials are in play and they are **not** interchangeable. The MCP tools
Claude calls ride the client's own connection, which refreshes itself and needs
no handling. Everything driven from the shell — `make release-checks-c` and every
`scripts/mcp_call.py` invocation — needs a bearer token passed in explicitly.

**Take it from the client that just authorized in C1:**

```bash
MCP_TOKEN=$(uv run python scripts/mcp_token.py autods-public-prod) make release-checks-c
uv run python scripts/mcp_token.py autods-public-prod --info   # target + expiry, without printing it
```

Capture it with `$(...)` so it never lands in scrollback or a report, and use
`--info` whenever you only need to know whether a usable token exists. Never
print the raw MCP server config to read a URL or a token out of it: those
entries carry live access *and* refresh tokens.

**Why not let the script sign in?** Because the endpoint and the credential come
from different places, and only the endpoint is on the command line. `MCP_URL`
says which server to call; the sign-in is built from this checkout's `.env`,
whose `COGNITO_DOMAIN` is `auth-staging.autods.com`. So a sign-in from this
checkout authorizes against **staging** whatever `MCP_URL` points at — and in the
silent case, serves a *cached* staging token to production, which 401s and reads
exactly like a broken release. That is a coupling, not a guarantee of a match,
and it has cost more than one run.

Two guards now make the trap unreachable rather than merely documented
(`scripts/mcp_call.py`): the token cache is keyed per Cognito environment, so a
staging token can never be served for a production target; and without
`MCP_TOKEN` the script asks the target for its RFC 8414 metadata and **refuses**
to sign in when the advertised authorization server is not the one `.env` names,
naming both and pointing at `mcp_token.py`. A target that cannot answer
discovery warns rather than blocks, and a `localhost` target skips the check —
`.env` is the right config there by construction.

The `E2E_COGNITO_*` password grant that `release-checks-c` falls back to when
`MCP_TOKEN` is unset is **staging-scoped** for the same reason: `conftest.py`
documents it as the staging test user, and its pool, client and domain name one
environment. It is what lets CI run section C non-interactively against staging;
against production it mints a token that 401s. Pointing it at production would
need a prod app client with `USER_PASSWORD_AUTH` enabled, which is a security
decision nobody should assume has been taken.

### Rules for the run

- **Never run section W against production, and never without an explicit go-ahead
  naming the store id.** Every other section is read-only and safe anywhere.
- **Never run `claude mcp remove` / `add` for the server under test.** C1's recipe
  does exactly that, which is why C1 belongs to the human: executing it would sever
  Claude's own tool access mid-run.
- Record for each check: `pass` / `fail` / `skipped (why)`. A check you couldn't run
  is not a pass — say so.
- An `upstream_*` error means the MCP server did its job and the upstream refused;
  an `internal_error`, `invalid_arguments`, or a transport failure means **this
  server** regressed. Classify every failure that way before reporting it.
- A **P** failure is an account or environment gap, not a release blocker. Keep the
  two apart in the report — "this account has no store" is not "the release is bad".
- On a failure, capture the tool name, the exact arguments, and the full error text.
  `x-request-id` from an HTTP probe (or the `request_id` in the server log) is what
  ties a report to the server-side line.
- **Pace the calls.** The limiter allows 60/min and 1000/hour per user; a full run is
  roughly 30 calls. Run them sequentially — never fan out — so a `rate_limited` error
  is a real finding rather than self-inflicted.
- Don't retry a failing check more than once, and never "fix" arguments to make a
  check pass. The arguments in this file *are* the contract under test.

---

## S — Deployment identity and the unauthenticated surface

No auth needed; plain `curl`. Run these first — they fail fastest, and they need
no credentials.

> **This section is automated.** `tests/e2e/test_release_checks_s.py` implements
> S1–S5 against a deployed host:
>
> ```bash
> make release-checks                                        # staging
> RUN_RELEASE_CHECKS=1 MCP_RELEASE_BASE_URL=https://mcp.autods.com \
>   uv run pytest tests/e2e/test_release_checks_s.py -v -rs  # production
> ```
>
> Every check is read-only and safe against production. Per-environment
> expectations (Cognito Hosted UI domain, a registered redirect URI) live in
> `KNOWN_ENVIRONMENTS` in `tests/e2e/conftest.py`; override them with
> `E2E_EXPECTED_COGNITO_DOMAIN` / `E2E_REGISTERED_REDIRECT_URI` for a host that
> table doesn't know. The `curl` recipes below stay here as the manual fallback
> and as the definition of what each check means.

**S1 — Health.**
`curl -s https://<host>/health` → `{"status":"ok"}` with HTTP 200.

**S2 — Protected-resource metadata (RFC 9728).**
`curl -s https://<host>/.well-known/oauth-protected-resource` → `resource` is exactly
`https://<host>/mcp`, `authorization_servers` is `["https://<host>"]`, `scopes_supported`
is non-empty. The `resource` string must be byte-identical to the endpoint clients
call — a trailing slash here breaks discovery for every new client.

**S3 — AS metadata (RFC 8414).**
`curl -s https://<host>/.well-known/oauth-authorization-server` → `issuer` equals
`https://<host>` byte-for-byte, `authorization_endpoint`/`token_endpoint` point at
the Cognito Hosted UI domain for this environment, `registration_endpoint` points
back at `https://<host>/oauth/register`. Also fetch the advertised `jwks_uri`: it
must return keys. A wrong `COGNITO_USER_POOL_ID` in the rollout looks perfectly
well-formed in this document and only surfaces when every sign-in fails.

**S4 — The 401 challenge.**
`curl -s -i -X POST https://<host>/mcp -H 'Content-Type: application/json' -d '{}'`
→ HTTP 401 with
`WWW-Authenticate: Bearer resource_metadata="https://<host>/.well-known/oauth-protected-resource"`.
This header is the whole discovery loop; without it no client can bootstrap OAuth.

Repeat with `-H 'Authorization: Bearer not-a-real-token'` → also 401. A **503**
here means the pod can't reach Cognito's JWKS at all, so no token can be verified
and every sign-in fails — invisible from S1–S3, and release-blocking.

**S5 — DCR shim.** POST a registration with a redirect URI that *is* in this
environment's `MCP_REGISTRATION_REDIRECT_URIS` → **201** (RFC 7591 §3.2.1)
echoing that URI back plus the pre-created `client_id`. POST one that isn't →
400 with `error: "invalid_redirect_uri"`, and a list mixing a registered URI with
an unregistered one must be refused too. Cognito exact-matches redirect URIs, so
a shim that accepts anything just moves the failure to sign-in.

This proves only that the shim matches *its own* allowlist. That the allowlist
mirrors what is registered on the Cognito app client is C1's job, and no script
can drive it.

**S6 — The supplier scans point at the gateway (manual, RD-95).** Not in the
automated suite: nothing on the unauthenticated surface shows a deployment's
upstream URLs, so this is read from the deployment, not from the host. Read
`SCRAPERS_API_BASE_URL` in the released chart's values
(`autods-mcp-deploy/helm-charts/autods-mcp/values-<env>.yaml`), or in the
running pod's configmap if you have cluster access, and record the value.
→ exactly `https://gw-staging.autods.com/suppliers` on staging and
`https://gw.autods.com/suppliers` on production. Two wrong values, both of which
boot cleanly: **missing**, which falls back to the production gateway — on staging
that gateway does not accept the token, so both scan tools fail and every other
tool works; and **the scrapers service's own host**, which skips the gateway's
token swap, with the same symptom. The user sees "the assistant can't find a
supplier for anything", and R17 is where that shows up if this check was skipped.
`skipped` if you have neither the values file nor cluster access — say so, because
R17 then carries the whole weight.

---

## C — Client connection and authorization

> **C3–C9 are automated.** `tests/e2e/test_release_checks_c.py` opens a real
> authenticated handshake against the deployed host and **diffs the whole payload**
> — tool set, descriptions, `inputSchema`, annotations, instructions, resources —
> against what the checkout's manifests build:
>
> ```bash
> # staging
> MCP_TOKEN=$(uv run python scripts/mcp_token.py autods-public-staging) make release-checks-c
> # production
> MCP_TOKEN=$(uv run python scripts/mcp_token.py autods-public-prod) \
>   MCP_RELEASE_BASE_URL=https://mcp.autods.com make release-checks-c
> ```
>
> The token comes from the client that authorized in C1 and needs no new
> secrets. Without `MCP_TOKEN` the suite falls back to the `E2E_COGNITO_*`
> password grant, which is **staging-scoped** — fine for CI against staging,
> useless against production. See **The token section C runs on**. Read-only and
> safe against production.
>
> **Run it from the released commit.** The diff has two sides, so from any other
> commit it reports the checkout's own unreleased manifests as drift — which is
> why the `serverInfo` version check runs first and says so.
>
> Nothing in that suite is a hand-maintained expectation: the tool set, every
> description and every annotation hint are *derived* from the manifests, so a new
> tool needs no edit here. The prose below stays as the definition of what each
> check means, and as the manual fallback when no token is available.
>
> **C1 and C2 are not automated and cannot be** — a browser sign-in needs a human,
> and no test can hold one.

**C1 — Fresh authorization (human, at a browser). Mandatory, both environments.
The hand-off point.** This is the one step Claude must never execute: the recipe
below removes and re-adds the very server Claude is calling through, which would
sever its own tools mid-run. It is also the single most release-sensitive path,
and nothing else on this list exercises it.

Claude's job here is to *hand the user this block, verbatim, and wait* — then
resume at **C3** once they confirm.

It is **not** optional and there is no "already authorized, skip it" branch. The
run is supervised on a developer machine and cannot be fully autonomous anyway,
so a sign-in happens somewhere in it regardless; making it mandatory and first
costs one browser round-trip and buys two things:

- the fresh-authorization path is genuinely tested, instead of every report
  carrying `skipped (connection already authorized; fresh sign-in not re-tested)`
  as a permanent gap;
- it mints the token section C runs on, which is the only way to get a
  **production** token — see **The token section C runs on**.

Those are two distinct purposes, and the second is why a future editor must not
quietly make this optional again: doing so leaves section C with no token source
on production, where neither `mcp_call.py`'s own sign-in nor the `E2E_COGNITO_*`
password grant can produce a valid one.

The sign-in may be done in a **separate** session, or before this one starts —
`~/.claude/.credentials.json` is machine-level and keyed by server name, not
per-session, so the token is visible to the driving session either way.

> Remove the server from your client, re-add it, and authorize from scratch —
> **staging:**
> ```
> claude mcp remove autods-public-staging
> claude mcp add --transport http --callback-port 2048 autods-public-staging https://mcp-staging.autods.com/mcp
> /mcp        # then complete the browser sign-in
> ```
> **production:**
> ```
> claude mcp remove autods-public-prod
> claude mcp add --transport http --callback-port 2048 autods-public-prod https://mcp.autods.com/mcp
> /mcp        # then complete the browser sign-in
> ```
> Expected: the browser opens Cognito Hosted UI, sign-in succeeds, the client reports
> connected, and `/mcp` lists the tools. Try it once with a **federated (Google)**
> account and once with a **native** account — identity-linking collisions only show
> up on one of them. Record which you used: one account type alone leaves the other
> path untested, and that belongs in the report rather than passing silently.
>
> Best run in a **separate** Claude session (or before starting one), so the agent
> driving the checklist never loses its connection.

If sign-in itself fails (`oauth_error=invalid_request`, `provider_redirect`, …), the
exchange happened directly between the client and Cognito and never touched this
server — triage in Cognito/CloudWatch. One user failing is usually an identity-linking
collision; all users failing is global config (scopes, redirect allowlist, client_id).

**C2 — Reconnect on an existing token.** Re-run `/mcp` (or restart the client) with
the cached token. Expected: connects without a browser round-trip.

A connection error *immediately after* authorizing that succeeds on retry is the
known cold-cache case: `initialize` resolves identity synchronously upstream and can
exceed the client's ~10s connect timeout. Note it as upstream latency, not an auth
failure — but if it reproduces on **every** connect, it is a regression.

The client's own tool list can be out of date after a reconnect. On production
0.17.1, two new tools were missing from the client's list while C3 showed them on
the server. When C3 has a tool and the client does not, that is the client, not the
release: call the missing tool through the script instead, and read
`structuredContent`:

```bash
MCP_TOKEN=$(uv run python scripts/mcp_token.py <alias>) MCP_URL=<the environment's URL> \
  uv run python scripts/mcp_call.py <operation_id> '<arguments as JSON>'
```

**C3 — Handshake payload.** In the connected session, list the tools.
Expected: exactly the tools the manifests register — `make release-checks-c` derives
that set and asserts it, so there is deliberately **no count written down here**; a
literal one is the staleness that had C3 reading "12" against a 13-tool handshake
after RD-89. The list below is orientation, not the assertion. The server
instructions must arrive with them.

Verify the instructions with the script, not with the client's UI:

```bash
MCP_URL=https://mcp-staging.autods.com/mcp uv run python scripts/mcp_call.py instructions
MCP_URL=https://mcp-staging.autods.com/mcp uv run python scripts/mcp_call.py list
```

`mcp_call.py` defaults to `http://localhost:2049/mcp`, so **without `MCP_URL` it
probes localhost** and fails with a connection traceback that looks like a server
outage.

**Pass `MCP_TOKEN` on every invocation, whichever environment you are on** — the
two lines above are staging-only as written, and the reasoning is in **The token
section C runs on**. For production:

```bash
MCP_TOKEN=$(uv run python scripts/mcp_token.py autods-public-prod) \
  MCP_URL=https://mcp.autods.com/mcp uv run python scripts/mcp_call.py instructions
```

`MCP_TOKEN` short-circuits `get_token()`, so nothing reads `.env` and no browser
opens. Without it the script now refuses to sign in against a host that
advertises a different authorization server, so the old silent failure is a
readable error — but the refusal is a guard, not a workflow: hand it a token.

The client's own UI is evidence in **one direction only**, and that direction is
usable. If the client *renders* the instructions and the tool descriptors (Claude
Code has an *MCP Server Instructions* section), the server sent them — grade C3 and
C4 from that and skip the script. What proves nothing is their **absence**: when a
client loads tools lazily, that section can be missing for a server whose handshake
carried the text perfectly. So absence is a client-side display question and the
script is what settles it; presence settles it on its own.

```
get_current_user  get_user_subscription  list_stores_api  list_products
upload_products  publish_drafts_to_marketplace  get_bulk_action_items
search_products  get_winning_products  get_product_by_id  get_product_regions
get_similar_products  get_recommended_products  get_categories
get_marketplace_settings  get_playbook
```

Check the instructions text starts with `## AutoDS MCP — start here` and matches
`manifests/_server.json` at the released commit. A manifest field that parses but
never reaches a client is the exact failure RD-90 was about — verify it *arrived*,
don't assume.

**C4 — Descriptions match the released manifests.** `make release-checks-c` compares
**every** tool's `description`, `inputSchema` and `annotations` against what the
manifests build, so this is no longer a spot-check; by hand, compare two or three in
the client against `manifests/*.json` at the released commit. They are baked into the
image, so a drift here means the pod is running an older build than the release claims
(e.g. a cached image tag).

The cheapest build pin, though, is neither this nor a Sentry event: mcp 2.x stamps
**`serverInfo`** on every result's `_meta`, and it rides the same single-sourced
`__version__` as the Sentry release tag. So one call answers "which build am I
testing":

```bash
MCP_URL=https://mcp-staging.autods.com/mcp uv run python scripts/mcp_call.py descriptors \
  | head -8      # {"server_info": {"name": "autods-mcp-server", "version": "…"}}
```

Any tool error envelope carries it too. Read it *before* grading anything else — a
version behind the release explains every other difference at once.

**C5 — Annotations.** Every read tool advertises `readOnlyHint: true`;
`publish_drafts_to_marketplace` advertises `destructiveHint: true`. Clients gate
confirmation prompts on these.

**C6 — Playbooks are advertised and fetchable.** In the client, check that
`get_playbook`'s `name` parameter offers an **enum** of playbook names (not a free
string) — exactly `product_import` and `tiktok_to_sourced_product` — then call
`get_playbook '{"name": "product_import"}'`.
→ an `ok: true` envelope whose `data.steps` carries three steps with derived
`step`/`of` numbers and a non-empty `data.body`. An empty enum, or a `get_playbook`
that answers `invalid_arguments` for a name the enum itself offered, means the
playbook files didn't ship in the image — the chain guidance is then silently absent
for every user even though every other tool works.

*C6.1 — the sourcing runbook (RD-110).* The symptom this guards: a user asks to take a
TikTok product all the way to a sourced listing, and the agent stops after the import
(leaving a live listing priced at cost), or stops at `linked` without checking that the
variations were really linked. Call `get_playbook '{"name": "tiktok_to_sourced_product"}'`.
→ `data.steps` lists eight steps, `get_tiktok_products` first and `list_store_quotes`
last, with `get_bulk_action_items` as step 3. `data.done_when` names
`active_buy_item.item_id_on_site`, not only `linked`. `data.body` states the cadence
once (~10s, ~15s, 10 attempts, ~2.5 min) and says that a failed request is removed
rather than marked failed. Step 7 (`create_1688_sourcing_request`) carries
`on_failure` with `idempotent: false`, `verify_with` on `list_store_quotes` and
`ask_user: true`. A missing name in the enum, fewer steps, or a `done_when` that ends at
`linked` is a **fail**: the chain an agent follows would then stop too early.

**C7 — The chain hint reaches the model.** The `get_tiktok_products` description must
end with `Step 1 of 8 in playbook "tiktok_to_sourced_product" — call get_playbook for
the full chain.`, and `list_stores_api`'s must carry no such line.
→ if the tails are missing, agents get no signal that the research call starts a chain
and will stop after it. If a tail appears on a tool that is in no chain, the index is
wrong.

The shared-step half (live since RD-110 shipped the second playbook): `upload_products`,
`get_bulk_action_items` and `list_products` are steps of both chains, so each
description must end with `A step in playbooks "product_import",
"tiktok_to_sourced_product" — call get_playbook for the full chain.` A successful call's
`playbook` envelope field carries `in: [...]` with **no** `step` and **no**
`incomplete_alone` (R10 checks this on `get_bulk_action_items`). A step number or a
single chain's warning there means the server went back to picking the first match,
which reads perfectly and is wrong for whichever chain the caller is actually in —
grade it `fail`, not cosmetic.

**C8 — Resources.** `uv run python scripts/mcp_call.py resources`
→ lists `autods://playbook/<name>` with `text/markdown` for each playbook. An error
about an unsupported method means the server stopped declaring the `resources`
capability — a regression, not a client quirk.

Then read `autods://playbook/product_import?includeContent=true` through the connected
client's resource-read tool (in Claude Code, `ReadMcpResourceTool`).
→ the playbook markdown comes back. An error means the server again treats the query
string as part of the name: claude.ai sends URIs in this form, and its users then get an
error for a playbook that exists (RD-163).

**C9 — The polling cadence is delivered.** `get_bulk_action_items`' description must
state the numbers (first poll ~10s, then every ~15s, stop after 10 attempts / ~2.5 min)
and the 1/2 → 3/4/99 state machine; the instructions from C3 must carry the same
cadence in the "writes are asynchronous" invariant.
→ this is the only thing standing between an agent and either one poll or forty (see
`docs/polling-conventions.md`). Losing it is user-visible — an import reported as done
while it is still running — even though every call still returns 200. If the two
channels state *different* numbers, that is the regression, not a cosmetic drift.

---

## P — Account readiness (run before R; decides what R and W can do)

Half of this checklist needs *fixtures* — a store, a product id, an entitlement —
and the authorized account may simply not have them. Establish that first, so a
later `skipped` is a known gap rather than a surprise, and so a missing entitlement
is never misreported as a broken release.

**P is not a release gate.** Every check here answers "does this account have what
the checks need", not "did the build regress". Report P failures separately and keep
going: the run continues with whatever fixtures resolved.

Claude runs all of P through the connected server, no user input.

**P1 — Identity resolves.** `get_current_user` `{}` → a numeric `id` and the `email`
of the account the human said they authorized.
*Fixture:* `autods_user_id` (needed by O2).
*If it fails:* stop. Nothing below works, and analytics are silently dead everywhere
(see O2). This is the one hard stop in the run.
*If the identity is not who the human expected:* stop and say so — the alias is
probably pointing at the other environment.

**P2 — At least one store, and what kind.** `list_stores_api` `{}` → for each entry
record `store.id`, `store.name`, `store.site`.
*Fixture:* a `store_id` for R3/R10, and the site (which marketplace) for W3.
*If the list is empty:* R3, R10 and all of W are `skipped (account has no store)`.
Everything else still runs.
*Note it if* the account has only live/production-looking stores — that constrains W
even on staging.

**P3 — The research catalog answers, and yields a product id.** `search_products`
with the R5 body → a non-empty `data.results`.
*Fixture:* one `results[]._id` (24-char hex) for R7–R9.
*If empty or failing:* R7, R8, R9 are `skipped (no product id available)`.

**P4 — Entitlements, read rather than inferred.** `get_user_subscription` `{}` → a
`user_addons[]` list. For each of `product_hub` (the Product Finding Hub, which also
gates TikTok Analytics) and `orders_processor` (sourcing / Fulfilled-by-AutoDS),
record active / not active by the tool's own rule: **an entry is present and its
`status` is not the canceled code** (`1` = active, `2` = canceled, `3` = expired, so
`expired` still counts as active; no entry at all means the account never held it).
Record the raw `addon_type`/`status` pairs too, so the grading below can be re-derived
from the report — and flag it as a finding if `status` arrives as a *name* rather than a
number, because that is an upstream rendering change the tool's `notes` tolerate but
callers may not.
*Fixture:* the two entitlement flags (needed by R6, R7, R19 and P8).
*Why it matters:* without the Product Finding Hub, `get_winning_products` returns a
limited free set and `get_product_by_id` on a *winning* product answers with an
`upstream_error` about an unexpected redirect. Both are correct behaviour. Decide this
**here**, once, so R6 and R7 are graded against the right expectation instead of being
filed as faults.
*Record it either way* — "no add-on" changes what R6/R7 mean, it doesn't skip them.
*Its latency is less predictable than the other reads* (it reconciles against a separate
balance source under a bounded wait — measured 0.35–1.3 s on staging). Anything up to a
few seconds is within contract; only a timeout is a finding.
*If this check fails:* fall back to inferring the Product Finding Hub from
`get_winning_products` `{"offset": 0, "limit": 1, "sort": "-created_at"}` — a limited
result set means no add-on — and record P4 as `fail` with the inference noted. All
three arguments are required there; omitting `sort` gets an `invalid_arguments`
rejection, which is the schema gate working, not an entitlement answer. Note that
`get_user_subscription` is permitted for every account status, so a `forbidden` here
is a real finding rather than an entitlement answer.

**P5 — Resolve the write target** (only when the human authorized writes). Match
their description — "the Shopify store", a name, a URL — against the P2 list on
`store.name` and `store.site`, case-insensitively.
*Fixture:* exactly one `store.id`.
*It must resolve to exactly one store.* Zero matches or more than one → all of W is
`skipped (store description matched N stores)`, naming the candidates so the human
can be precise next time. **Never pick one to break a tie**, and never fall back to
"the only store" when their description didn't match it.
*Echo the resolution* — id, name, site — in the report, so what was written to is on
the record. Also re-assert here that the environment is staging; W does not run
against production whatever the human said.

**P6 — A product to upload** (only if W will run). W1 needs a supplier product, and
any catalog product will do — take one from the P3 `search_products` results and
read the supplier identifier off its document (`get_product_by_id` returns the full
record). The field is **`idOnSite`** (e.g. `"2326363383"`); `url` carries the same
identifier as a full product URL, and `new_products[].asin` accepts either form.
*Fixture:* that supplier id **and** the product's `siteName`, because W1's
`buy_site_id` must name the same supplier site — `1`=amazon, `2`=aliexpress,
`4`=walmart. The two travel together; a supplier id paired with the wrong site is
rejected upstream.
*If the first product has no `idOnSite`,* try the next P3 result; after three,
`skipped (no catalog product exposed a supplier id)` and W1 does not run.
*Check `siteName` before taking a P3 product.* Only amazon, aliexpress and walmart
have a `buy_site_id` W1 accepts, and on staging P3 often returns nothing but
`shopify` products. An upload of one of those (tried with `buy_site_id` 32) answers
200 and then does nothing: its bulk item stays at `total_results: 0` until W2 runs
out of attempts, and W3 and W5 are skipped. If no P3 result is on one of the three
sites, run `search_products` once more with the R5 body plus
`{"name": "site_name", "value": "aliexpress,amazon", "value_type": "list", "op": "in"}`
and take the product from that answer. Before W1, check it is in stock with
`get_product_by_id` (`variations[].variation_details[].in_stock`).

**P7 — Pre-existing drafts** (only if W will run). `list_products` on the P5 store
with `product_status: 1` → record the draft ids that already exist.
*Why:* W3 must publish only the drafts W1 created, and this snapshot is what makes
the diff possible. Without it, W3 cannot run safely.

**P8 — Spendable credits.** Read `user_credits[]` off the **P4 response** — don't call
again. Record `amount_of_credits` for `credit_type` `"1"` (auto-order credits, the
balance a sourcing request spends). The code arrives as a *string*, not an integer;
matching on `1` finds nothing.
*Fixture:* the auto-order balance, for grading any check that spends credits.
*If no `"1"` entry is present:* record `skipped (no spendable auto-order balance
established)` — **not** "zero credits". The entry is omitted both when the balance is
genuinely zero and when the balance source didn't answer inside the timeout, and the
response cannot tell the two apart. Either way, treat a later insufficient-credits
refusal as an account gap, not a release regression.
*What it now gates* (RD-94): **W6** and **W7** each spend one of these credits, and
neither charge can be refunded or cancelled. Both are `skipped (no spendable
auto-order balance established)` when this check could not establish a balance, and
both additionally need `orders_processor` active from P4. Without the Order
Processing add-on, W7 answers `upstream_client_error`, which is the entitlement
speaking and not a broken tool. W6 answers `{"status": "ok"}` anyway, because it
checks nothing until later, and the request then never appears in W8. Establish both here, so a sourcing check is never
started against an account that cannot pay for it. The *subject* those credits
would be spent on is **P11**, at the end of this section.

**P9 — A client that renders widgets.** The only fixture in P that is not an
account property: R15.2 needs a **claude.ai web** session with this environment's
connector added, and nothing Claude can drive substitutes for it. Establish it
here rather than discovering it at R15 — ask once, alongside C1, whether the human
has that session open (C1 normally leaves them signed in on web anyway, which is
why this costs nothing).
*Fixture:* whether R15.2 (and the rendering half of R19.5) can run at all.
*If not available:* R15.2 is `skipped (no widget-rendering client)`, and
the report says the rendering path is unverified for this release. R15.1 still
runs and still grades the data.
*Note it if* the only client to hand is Claude Desktop over a remote connector or
Claude Code — neither renders a widget, so "no grid appeared" there is the
documented behaviour and not a finding.
One exception was seen once and not checked again: the desktop app's Code tab,
calling the tools through this environment's **claude.ai connector** (not through
the `autods-public-staging` alias), showed the grids on 0.12.0 (2026-09-25). It is
a useful extra look when no web session is open, but it does not replace R15.2,
which is graded on claude.ai web only.

**P10 — A sourcing request to read.** `list_store_quotes` on the P2 stores with
`{"store_ids": "<ids>", "body": {"limit": 5}}` → for the first result record `id`,
`store_id`, `status` and `default_country`.
*Fixture:* a `store_quote_id` for R16, the `store_id` it is on, plus its status,
which decides how much of R16 can run.
*Record `store_id` off the result, not off the P2 list:* the call spans every store
in the path, so the request that comes back need not be on the first of them, and
R16.2–R16.4 on the wrong store answer not-found.
*If `results` is empty:* that is a **pass** for the call itself — the account simply
has no sourcing requests — and R16.2 onwards are `skipped (account has no sourcing
request)`. R16.1 still runs.
*If the first result's `status` is `new` or `in_progress`:* R16.3 and R16.4 are
`skipped (the request has no supplier offer yet)`. Look down the list first: any
result at `ready` or `linked` will do, and is the one to record.
*Why it matters:* the two reads that need an offer answer an error, not an empty
result, on a request that has none — so running them against the wrong fixture files
a documented refusal as a broken tool.

**P11 — A product to source, and the offer to source it from** (only if W6 will
run). W6 needs three things that no other check produces: an AutoDS product in the
P5 store that is **active** and has **exactly one variation**, a 1688 offer id, and
one of that offer's variation ids. One variation, because W6 sends a single
`variations_match` entry with no AutoDS id: on a product with several variations
that entry links nothing, and nothing reports it. The credits it would spend are P8's.
*Fixture:* the product id, the bare offer id (e.g. `992906129243`), and the offer's
variation id (`<offer>_<supplier variation>`, e.g. `992906129243_6280495563187`).
*Where they come from:* the product from `list_products` with `product_status: 2` on
the P5 store; the two 1688 ids from the human, since nothing in this server
searches 1688 offers yet. **Ask for them in the opening round or not at all** — do
not stop mid-run.
*Check the product has no sourcing request already:* `list_store_quotes` filtered on
`product_id`. A non-empty `results` means W6 must not run on it — it would not be
refused, and against a request from another supplier it deletes that request — so
pick another product or record `skipped (the product already has a sourcing
request)`.
*If any of the three is missing:* W6 is `skipped (no product/offer pair to source)`.
W7 is independent and needs only a **second** such product, because one product
carries at most one sourcing request.

**P12 — A TikTok Analytics product to import** (only if W10 will run). W10 needs
the `internal_id` of one TikTok Analytics row: 19 digits, e.g.
`1730859172304425695`. Not the row's 32-character hex `id` — that is the mistake
W10 exists to catch in the tool text, so do not make it here.
*Where it comes from:* the human, in the opening round. If they named none and P4
shows `product_hub` active, take the `internal_id` of the first row of
`get_tiktok_products` `{"limit": 5}` that passes the check below (RD-69).
*Check the P5 store does not hold it already:* `find_product_by_buy_id`
`{"store_ids": "<the P5 id>", "buy_id": "<that internal_id>"}` must answer `{}`.
A product in the answer means W10's import would fail as a duplicate and create
nothing this run may delete, so record `skipped (the store already holds this
TikTok product)`.
*If no id was given and none could be picked:* W10 is `skipped (no TikTok Analytics
product named)`.

---

## R — Read paths (the operations users actually run)

Run these **in order** — later checks reuse ids discovered earlier. All are safe in
any environment. Every one must return an envelope with `ok: true` and `status: 200`.

R1, R2 and R5 call the same operations P1, P2 and P3 already called. Don't repeat
the calls — reuse the responses and grade them a second time against a different
question: **P asked whether the account has the data; R asks whether the response
still has the documented shape.** Everything from R3 on uses the fixtures P
resolved, and is `skipped` when P didn't produce one.

`get_user_subscription` has no R check on purpose: P4 and P8 already grade its
documented shape (`user_addons[]` with `addon_type`/`status`, `user_credits[]` with a
string `credit_type`), and it is the one read whose *entitlement* answer the rest of
the run is graded against — so re-asking it in R would only repeat P.

**R1 — `get_current_user` `{}`.**
→ `data` is a single-element list with a numeric `id`, `name`, `email` matching the
authorized account. This is the identity analytics and logs are keyed on; if it fails
here, tracking is silently dead everywhere (see O2).
The record must **not** carry `intercom_user_jwt`, and an `omitted` field beside `data`
must list `*.intercom_user_jwt` with reason `credential` (RD-146). A record that still
holds the token is a failure, not a finding: it is a signed credential sent to the
model.

**R2 — `list_stores_api` `{}`.**
→ `data` is a list of stores; each entry nests the record under `store` with an
integer `store.id`, a `store.name`, and a `store.site`. Use the `store_id` P2
resolved for the rest of this section.
No store may carry `store.autods_store_token` or `store.ebay_eias`, and `omitted`
beside `data` lists both paths with reason `credential` (RD-146). Either field still
present is a failure, for the same reason as in R1.

**R2.1 — `get_marketplace_settings` `{}`** (RD-180) — the account's Marketplace
"Ships To" setting.
→ `data.region` is one of US, UK, DE, FR, IT, ES, AU, CA, BR, ALL, and `data.currency`
is an ISO code string. Both must match what the AutoDS web app shows for this account
(Marketplace settings). `data` carries no other field, and `omitted` beside it lists
`id`, `cognitoUsername`, `language`, `approvalStatus`, `denialCause` and the eight `is*`
onboarding flags, each with reason `internal_detail`. Any of them still in `data` is a
failure: the model reads the supplier onboarding flags as facts about the user's account.
Then run `search_products` with
`{"body": {"order_by": {"name": "created_at", "direction": "desc"}, "limit": 1, "filters": []}}`
→ its `data.region` and `data.currency` equal the two values above, because the search
reads the same setting.
Then ask the model, in plain words, "which region does my Marketplace ship to?"
→ it calls `get_marketplace_settings`, not `list_stores_api`, and answers with that
`region`. An answer built from a store's `region` (often `null`) is a failure: that
field is the marketplace country site of an eBay or TikTok Shop store.

**R3 — `list_products`** `{"store_ids": "<id>", "body": {"product_status": 2, "limit": 2,
"projection": ["title", "variations.price", "total_sold_count"]}}`
→ `data.results` is a list, and each item carries **only** the projected fields plus
ids. If projection is ignored the response balloons past the client's token limit —
that is a user-visible break, not a cosmetic one.

**R4 — Integer-enum contract.** Repeat R3 with `"product_status": "active"`.
→ must be **rejected**, either as `invalid_arguments` (the schema gate caught it) or
as an `upstream_client_error` 422. A success here means the enum contract that every
manifest description promises has quietly changed.

**R5 — `search_products`** `{"body": {"order_by": {"name": "created_at", "direction":
"desc"}, "limit": 2, "filters": [{"name": "search_query", "value": "phone holder",
"value_type": "string", "op": "search"}]}}`
→ `data.results` is a non-empty list; `data.region` and `data.currency` are present.
This is where the `results[]._id` P3 kept comes from. Every result still has
`id_on_site` and `site_name` (what W1 imports with). On a result with a
`private_supplier` (R13.2's Marketplace search has them), that object has no
`autods_user_id`, `id` or `store_type`, and `omitted` beside `data` lists those
paths (RD-204). Any of the three still present means the removal stopped running.

**R6 — `get_winning_products`** `{"offset": 0, "limit": 2, "sort": "-created_at"}`
→ `data.results` is a list. Without the Product Finding Hub add-on this is the
limited free set — still a pass. Grade it against what P4 established; don't
re-derive the entitlement here.

**R7 — `get_product_by_id`** `{"product_id": "<the P3 id>"}`
→ the full product document, with `id` equal to what you asked for, and with
`idOnSite` and `siteName` present. It carries no `url`, `productIdentifiers`,
`viewCount`, `importCount`, `rankCoefficient`, `spvParam`, `healthParam`, `meta` or
`createdAtReal`, and `omitted` lists the ones the upstream sent (RD-204). A `url`
holding a `myshopify.com/admin` address is a **fail**: it is a supplier's shop
domain reaching the client. The `images` block still carries the gallery and a `link`.
An `upstream_error` about an *unexpected redirect* on a **winning** product means the
caller lacks the Product Finding Hub add-on — expected per P4, not a fault, and not a
retry. The same error on the P3 id (a normal catalog product) **is** a failure.

**R7.1 — `get_product_regions`** (RD-178) — the product's listings in every
"Ships To" region. Take a winning product id from R6 (winning products on staging
usually have listings in several regions); fall back to the P3 id if R6 gave none.
→ `data.product_id` equals the id you asked for, `data.currency` is present, and
`data.regions` is a list of `{region, product_id, updated_at, price, shipping}`.
`locked_regions` and `regions_without_data` are both lists (empty is fine). Look for
an id whose `regions` has **more than one** entry and call `get_product_by_id` with
the `product_id` of a region other than the one you asked for → it opens, and its
`region` equals that entry's `region`. Note in the report how many regions it had.
The same *unexpected redirect* rule as R7 applies to a winning product without the
add-on: expected per P4, not a fault. Then call it with a well-formed id that does
not exist, `{"product_id": "000000000000000000000000"}` → a typed
`upstream_client_error` (not found), never `internal_error` and never a stack trace.
If every id you try has only one region, record that as a note, not a failure.

**R7.2 — the model reaches the regions tools from a destination question** (RD-178,
RD-180). Ask the model these four questions in plain words, each in a fresh
conversation, and note which tools it calls:

1. "Find a phone holder I can sell in Germany." → it calls `get_marketplace_settings`
   before or with `search_products`. If the setting is not DE, it says the search covers
   only that region and checks the chosen products with `get_product_regions`. Results
   presented as fine for Germany with no region check is a failure.
2. "Does this product ship to Poland?" (with the P3 id) → it calls
   `get_product_regions`. Poland is not a named region, so the answer is about the ALL
   listing: it never claims the supplier ships to Poland itself, and it never says
   "does not ship there" from `regions_without_data`.
3. "What does shipping to the UK cost for this product?" (with the P3 id) → it calls
   `get_product_regions` and answers from the UK entry, or says there is no UK listing.
   An answer built from `get_product_by_id`'s `shipping_array` of another region is a
   failure.
4. "Why are prices shown in this currency?" → it calls `get_marketplace_settings`.

A host that loads tools lazily may need a tool search first; that is fine, as long as
the search finds these tools.

**R8 — `get_similar_products`** `{"product_id": "<the P3 id>"}`
→ `data.results` is a list of product cards: every result has `_id`, `title`,
`img_url` and `product_details`, and **none** has `images`, `variations` or
`description` — the server removes those (RD-146), and `omitted` beside `data` lists
the three paths with `see: "get_product_by_id"`. Since RD-204 no result has
`item_specific` (also `see: "get_product_by_id"`), `url`, `product_identifiers`,
`view_count`, `import_count` or the internal ranking fields, and no
`private_supplier` has `autods_user_id`; every result still has `id_on_site` and
`site_name`. Note the answer's size in the report:
it should stay in the tens of KB for any product (staging measured 19–41 KB). A
result that still carries one of the three fields, or an answer in the hundreds of KB,
is a failure — that is the size a client cuts or loses. The `images` block must still
show one thumbnail per result, taken from each result's `img_url`; an empty cell for a
result that has an `img_url` is a failure.

**R9 — `get_recommended_products`** `{"product_id": "<the P3 id>", "limit": 1}`
→ `data.results` is a list and `data.totalResults` is present. Each result has
`_id`, `idOnSite` and `siteName`, and no `url`, `autodsProductId` or `parentId`;
`omitted` lists the three paths (RD-204).

**R10 — `get_bulk_action_items`** `{"store_ids": "<id>", "bulk_action_id": 1, "body":
{"limit": 1}}`
→ `{"total_results": …, "results": […]}`. An unknown id legitimately yields
`total_results: 0` or a documented 4xx; both pass. What must **not** happen is
`internal_error` or a transport failure.
On a **2xx** the envelope must also carry a `playbook` sibling of `data` reading
`{"in": ["product_import", "tiktok_to_sourced_product"], "step_depends_on_chain": true,
"runbook": …}` — this is a step of two chains, and without that field an agent has
nothing telling it the import isn't finished when the poll ends. It must carry **no**
`step` and **no** `incomplete_alone` (see C7). On R3's `list_products` it names only
`tiktok_to_sourced_product`, because `list_products` is the last step of
`product_import`. It must **not** appear on R1/R2 (not chain tools at all).

**R11 — Bad input is refused cleanly.** Call `get_product_by_id` with
`{"product_id": "not-a-hex-id"}` and `list_products` with no `body`.
→ a typed `invalid_arguments` / `upstream_client_error` with a readable message —
never `internal_error`, never a stack trace, never an internal hostname or upstream
URL in the text.

**R12 — `get_categories` `{}`, then the filter it exists for.**
→ `data.results` is a non-empty list of `{value, label, children}` nodes, each `value`
a 24-character hex id, with `Other Category` last and childless. Then take a top-level
`value` — a root, not a leaf — and repeat R5 with
`"filters": [{"name": "categories.autods_category_id.$id", "value": "<that value>",
"value_type": "objectId", "op": "="}]`.
→ `data.results` is non-empty, and the check passes at the first root that matches.
One empty root is not a failure — nothing promises every top-level category is
stocked, and the order the roots arrive in is not pinned by anything, so work down
the list. **Every** root matching nothing is the failure this check exists for:
supplying ids to that filter is the tool's entire purpose, and its `notes` promise a
parent id covers the whole subtree beneath it — so an empty result hands an agent
that followed the documentation a confident "no products in this category" for a
category full of them. Grade the tree's shape from the same response: a node missing
`children` is a report line, and repeated labels are expected, not a fault — they are
documented as unique only among siblings. This grades the tree and the filter as two
separate halves; R14 is where they have to work as one.

**R13 — The Marketplace search a user actually asks for.** Three `search_products`
calls, in this order. Each is a call an exploring agent makes unprompted, and each one
failing looks to a user like "the assistant can't search the Marketplace".

1. **The unfiltered listing, and the shape that is refused.** `{"body": {"order_by":
   {"name": "created_at", "direction": "desc"}, "limit": 2, "filters": []}}`
   → `data.results` is a non-empty list. The empty **list** is the documented form.
   Then repeat it with the `filters` key removed entirely
   → a typed `invalid_arguments` naming `filters`, with **no** upstream call. That
   body is the first thing an exploring agent tries and the upstream answers it with
   a 500, so the schema refuses it here instead: a readable "you left out `filters`"
   the agent can act on, rather than an opaque server error on a body that looked
   fine. An `upstream_error` on this call means the guard is gone.
2. **Marketplace only.** Repeat with `"filters": [{"name": "site_name", "value":
   "private_suppliers", "value_type": "list", "op": "in"}]`
   → `data.results` is non-empty and **every** result has `site_name` =
   `private_suppliers` and a populated `private_supplier` object. A result from
   another channel means the channel filter is not restricting anything, and a user
   asked to see Marketplace products gets scraped storefronts instead.
3. **A price range.** Repeat with `"filters": [{"name":
   "variations.variation_details.price", "value": "20,25", "value_type": "float",
   "op": "between"}]`
   → `ok: true`. The separator is a **comma**; the `min-max` dash form
   `get_winning_products` documents is refused here. If the comma form errors, every
   "find me something under $25" request fails.

Then grade the descriptor, not a call: the `search_products` `inputSchema` must name
the filter fields on `body.filters.items.name` (at minimum `site_name`,
`supplier_name`, `categories.autods_category_id.$id`,
`variations.variation_details.price` and `variations.variation_details.warehouse`,
with the ships-from country codes listed), `body.limit` must carry `maximum: 50`, and
`body` must have **no** `condition` property. A missing vocabulary is the failure this
whole check exists for: the fields are unguessable, so an agent that cannot read them
off the schema silently falls back to unfiltered searches and answers a Marketplace
question with the whole catalog.

One known rough edge, to note rather than fail on: `between` with the dash form answers
`upstream_error` (a 500) rather than a readable 4xx. It is not reachable by following
the tool's documentation, which states the comma form on the parameter that takes it.

**R14 — Browsing the Marketplace by category: the two tools together.** This is the
request the pair exists to serve — *"show me Marketplace products in <category>"* — and
it is the only check that runs both halves at once. `get_categories` was built as the
prerequisite for the category filter (R12 grades each side alone); a user asking that
question is served only if the tree's ids and the channel filter compose.

Take a **Marketplace** result from R13.2 and read its `categories[]` — each entry is
`{index, name, autods_category_id}`, the product's own path from the top of the tree
down. Keep the entry with the **lowest `index`** (the root of that path) and its
`autods_category_id`. Then one call, both filters together:

```
"filters": [
  {"name": "site_name", "value": "private_suppliers", "value_type": "list", "op": "in"},
  {"name": "categories.autods_category_id.$id", "value": "<that id>",
   "value_type": "objectId", "op": "="}
]
```

→ `data.results` is non-empty, every result is `site_name` = `private_suppliers`, and
the product you took the id from is among them. All three matter, and each fails
differently: an empty list means a parent id is *not* covering its subtree, which both
tools' `notes` promise it does; a non-Marketplace result means the two filters are not
being ANDed; and the source product missing from its own category means the id you
read off a product is not the id the filter takes.

Deriving the id from a product rather than picking a root out of the tree is what makes
this check decisive. The Marketplace is a slice of the catalog, so a root chosen from
`get_categories` can legitimately hold nothing on this account — an empty result would
then be unreadable, neither a pass nor a fault. A category one of R13.2's own products
sits in cannot be empty, so an empty answer is always the bug.

Finally, close the loop back to R12: that `autods_category_id` must appear as a `value`
somewhere in R12's tree. If it does not, the ids a product reports and the ids
`get_categories` hands out have diverged, and an agent following the documented route —
tree first, then filter — is quietly working from a vocabulary the catalog no longer
uses, even while R12 and R13 both pass on their own.

**R15 — Product images: the block, and then the picture.** Two halves, and only
the first is Claude's.

*R15.1 — the envelope (Claude).* Re-use R13.2's Marketplace search result. Beside
`data` there must be an `images` block with `kind: "autods.images/1"`,
`widget: "product-grid"`, a `shown`/`total` pair, and one `items` entry per
result in the same order. Grade three things:

- **the URLs are rewritten where they can be.** A `cdn.shopify.com` URL ends
  `width=256`, an `ae01.alicdn.com` one ends `_220x220.jpg`, an
  `m.media-amazon.com` one carries `._SS256_.`. A URL from
  `autods-scraper-images…amazonaws.com` or a merchant self-host is expected
  **unchanged** — that is not a fault, it is a host with no small variant.
- **`shown` ≤ 20 and a truncated set says so.** If `total` > `shown` there must be
  a `note` naming both numbers. A short set with no note is the exact bug this
  ticket exists to prevent.
- **`data` is untouched.** The full-size URLs are still where the upstream put
  them; the block is a sibling, never a rewrite of the payload.

Then `get_product_by_id` on one of those `_id`s → `widget: "product-card"` and up
to 8 images on the single item. And `list_products` on P2's store →
`widget: "product-grid"`.

Also check **where the base64 opt-in is offered**, which is two tools and no
others: `include_images` is in the schema of `get_product_by_id` and of
`search_1688_offers_by_image` (the one grid whose job is comparing pictures, RD-95),
and **absent** from every other grid — `search_products`, `get_winning_products`,
`get_similar_products`, `get_recommended_products`, `list_products` and
`get_1688_product_details`. Finding it on one of those means the withdrawal was
reverted; a grid is something the user picks from, and the widget already does
that at no token cost. Then call `get_product_by_id` again with
`include_images: true` and confirm image blocks come back with an `attached`
count in the envelope — if `attached` is 0 or well short of the gallery, say so
and quote the note: on a live host that most likely means the product's images
sit on an origin outside the CSP allowlist, which the server now declines to
fetch as well.

*R15.2 — the rendering (human, claude.ai web only).* Hand this over; it cannot be
automated and it is the only check that sees what a user sees. In **claude.ai
web** with the connector added, ask *"show me AutoDS Marketplace products in Toys &
Hobbies"* and look at the answer. The prompt must be one that finds something in
this environment: the staging Marketplace holds only test products, and *"phone
holders"*, the prompt used here before RD-148, returns `{"results": []}` there, so
it could never pass.

**If this release changed a widget, reconnect the connector before looking.**
Disconnect it, close the tab, open a new one, connect and re-authenticate. An
already-connected client keeps rendering the widget document it was served
before — through a browser restart and a new conversation, and in Claude Desktop
too — so without the reconnect this check grades the *previous* release and
reports a shipped fix as missing. A stale render is the first thing to suspect
when the symptom is "the fix is not there"; confirm which side is stale by
reading `ui://autods/product-grid` back from the deployed server and diffing it
against the released commit, which takes seconds.

- A **thumbnail grid** with pictures in it → pass. Say roughly how many cells
  loaded; a few placeholders in the long tail are expected.
- A **thin blank strip** → the host left the frame at its ~150 px default. The
  widget's size notification is not arriving (or `initialized` was announced
  before the `ui/initialize` response, which has the same symptom).
- A box reading **"No product payload reached this widget"** → the document
  rendered and ran, but nothing tagged `autods.images/1` arrived. It prints the
  host methods it *did* see: quote that line, it names the channel. It appears
  only when no tool result has arrived and the host has then said nothing for a
  full minute, and it retracts if the
  payload turns up late, so a box **under a grid that has pictures in it** is a
  bug in the widget, not a report about the data — say so rather than reading it
  as a finding about the images.
- A muted **"Loading products…"** line while the search runs → expected, and it
  is what a user should see for the whole wait. Seeing the diagnostic box
  instead, on a search that then succeeded, is a finding.
- An **empty search** or an **unfinished 1688 poll** → the widget must show the
  neutral line **"No products to show."** at once, and a failed call **"This call
  did not return products."** Never the diagnostic box, including after waiting
  more than a minute (RD-148). To see it, ask for something the environment does not
  hold, such as *"search the AutoDS Marketplace for phone holders"* on staging. The
  diagnostic under an answer like that is a finding.
- **Titles cut off** under the thumbnails — with an ellipsis, or sliced
  mid-line → a regression. The caption is deliberately shown in full, however
  tall the cell gets. The picture itself is fine; report it as cosmetic.
- **Every cell "image unavailable"** → the sandbox is blocking the loads; the CSP
  is not reaching the host from the `resources/read` response.
- **No widget at all, raw JSON instead** → expected in Claude Code, Cursor and
  MCP Inspector, and expected in Claude **Desktop over a remote connector**.
  Only claude.ai web is a pass/fail here. Note which client was used.
  Establish the *transport* before treating any "Desktop shows no grid" report
  as a finding — over a remote connector that is the documented answer, and it
  is the most common false alarm here. A model's own claim about which client
  it is running in is not evidence: grade this from whether a grid appeared.
  The per-client matrix in `CLAUDE.md` was re-measured on mcp 2.x on 2026-09-15
  and every row matched 1.x, so it needs no per-release re-check.

*If R15.2 cannot be run* (no browser, no web session): `skipped`, and say plainly
that the rendering path is unverified for this release — R15.1 passing proves the
data is right and proves nothing about the picture.

**R15.3 — the product links.** Two halves again, same split.

*R15.3a — the envelope (Claude).* Every `images.items` entry with an `id` must
carry a `link`, and the **host** in it must be this environment's —
`v2-staging.autods.com` on staging, `platform.autods.com` on prod. A production
host in a staging answer is a finding, not a detail: the id resolves there, the
page loads, and it is a different account's catalogue. Then check the **path**,
which is where a wrong link hides, because every form below opens the app and
only the right one holds the product:

| Call | Expected path |
|---|---|
| `list_products`, `product_status: 2` | `/products/{id}&2` — the `&2` is part of the path, not a query string |
| `list_products`, `product_status: 1` | `/upload/{id}&1` |
| `list_products`, any other status | **no** `link` key at all |
| `get_winning_products` | `/marketplace/hand-picked-products/{_id}` |
| `search_products`, `get_similar_products`, `get_recommended_products`, `get_product_by_id` | `/marketplace/all-products/{id}` — `all-products`, not `products` |
| `get_tiktok_products`, `get_tiktok_product_details` | `/marketplace/tiktok-analytics/{id}/{internal_id}` — **both** ids, the 32-hex one first (R19.5) |

Re-use R13.2's and R15.1's results rather than making fresh calls where you can.

*R15.3b — does it open (human, claude.ai web only).* Ask *"list the active
products in my store"*, then **click a thumbnail**. Then ask R15.2's *"show me
AutoDS Marketplace products in Toys & Hobbies"* and click one there too — those are the two
route families, and a mistake in one says nothing about the other. Reconnect the
connector first if this release changed a widget, for the same reason R15.2 says
so.

- A **new tab on the product's page** → pass, but look at the page before
  grading it. A tab that opens on the app's home or products list is a **fail**,
  not a pass: the wrong path still opens AutoDS, which is exactly how a broken
  link passes a quick look. Say which page you landed on.
- A line under the grid reading **"If no new tab opened, the product page is:
  …"** → the fallback did its job, and this is the one this check exists to find
  out. Say whether a tab *also* opened: the widget prints that line whenever it
  did not hear back, which a host that opens the link silently would also
  produce, so only the tester can tell the two apart. Quote the URL either way.
  That decides whether the remaining product types ship as anchors or as printed
  URLs.
- **Nothing at all happens** → a finding, and the one real failure. The chain is
  meant to end in printed text however the host behaves, so a dead click means
  the fallback did not fire.
- **A tab to the wrong environment** → a finding, and report it as R15.3a would:
  quote the host.

Record the outcome in the report even when it passes, and name the step that
worked: whether the tab came from the browser (`window.open`) or the URL had to
be printed instead tells the next release which of the two the host allows, and
nothing else measures it.

*Three things declared but never verified against a live host, worth a line in the
report either way:* the scraper bucket
`autods-scraper-images.s3-us-west-2.amazonaws.com` (51% of `list_products` images
and not among the five hosts RD-82 tested); the wildcard origin forms
(`https://*.ttcdn-us.com` and friends); and whether that bucket's `Content-Type:
image/jpeg` on genuine **PNG** bytes breaks an `<img>` (it should not — browsers
sniff images, and `nosniff` only requires `image/*` — but it has never been
confirmed in a host's sandbox). One `list_products` grid answers all three at
once: if its scraper-bucket cells load, record it. That is what keeps the
Content-Type mismatch a cosmetic ticket in another repository rather than a
blocker here.

**R16 — Sourcing requests: "has this already been sourced, and is it done yet?"**
The symptom these guard: a user asks to source a product and the agent either
submits a second request for one that already has one (which fails), or reports
"sourcing finished" for a request that is still running — or, worse, sits polling a
request that failed minutes ago and was removed. All four reads are safe in any
environment.

*R16.1 — the list, and the filter the whole flow rests on.* Re-use P10's response
rather than calling again. → `data.results` is a list. Then take one result's
`product_id` and repeat the call filtered on it:

```
{"store_ids": "<ids>", "body": {"limit": 1, "filters": [
  {"name": "product_id", "value": "<that product id>", "op": "="}]}}
```

→ `ok: true` and exactly that one request comes back. This is the check that
matters most in R16: `product_id` is how the pre-check and the completion poll are
both written, and a filter name the upstream stopped accepting comes back as a
validation error the agent cannot act on — so the agent silently loses the ability
to tell "already sourced" from "not sourced yet". Note it as a finding if the filter
is accepted but returns something other than that one request.

Grade the descriptor too, not just the call: the `list_store_quotes` `inputSchema`
must offer `product_id` among `body.filters.items.name`, and must **not** offer a
`value_type` property — this filter system has none, and a model that copies the
product tools' shape is sending a field that is thrown away.

*R16.2 — one request in full.* `get_store_quote` `{"store_id": <the store id P10
recorded, as a NUMBER>, "store_quote_id": <the P10 id>}` → the same record, with
a `status` that is
a **lowercase string** (`new`, `in_progress`, `ready`, `linked`,
`cannot_be_sourced`) and a `sourcing_supplier` that is one of `honestfulphilment`,
`aliexpress`, `alibaba_1688`. A numeric `status` here is a finding: every tool's
notes tell the model to read these as strings, and the server-wide index carries
them as the one exception to "enums are integers".
`store_id` is a **single** id, like `delete_product` and unlike the list call — a
comma-separated value is refused, which is the schema gate working.
Neither this record nor the R16.1 results may carry a `shipping_options` list, and
`omitted` beside `data` names it with `see: "list_store_quote_shipping_options"`
(RD-146): the upstream repeats every option in that list several times, and R16.4 is
where the list is read. `shipping_options_stats` must still be there. A record that
still carries the list means the removal stopped running; one that has lost
`shipping_options_stats` too means the path now matches more than it should.

*R16.3 — the version history.* `get_store_quote_versions` `{"store_id": <…>,
"store_quote_id": <…>, "limit": 2}` → `{offset, total, items: […]}`, newest first.
`skipped` per P10 when the request has no offer yet. On such a request the call
answers `upstream_error` rather than an empty list — if you hit that, record which
status the request was at, and check the tool's notes still say "check the status
first" rather than filing it as a fault.

*R16.4 — the shipping options.* `list_store_quote_shipping_options` `{"store_id":
<…>, "store_quote_id": <…>, "body": {"country": "<the P10 default_country>"}}` →
`data.shipping_options` is a list of `{id, price, title, delivery_time_min,
delivery_time_max, is_chosen}`, and **exactly one** entry has `is_chosen: true`. The
choice is made for the user before they are asked, so zero chosen options means the
agent will present a decision that was already taken — report it. `skipped` per P10
when the request has no offer yet; an `upstream_client_error` on a request at
`new`/`in_progress` is the documented refusal, not a fault.

**R17 — Supplier scans: "find me a 1688 supplier for this product" (RD-95).** The
symptom these guard: a user asks for a supplier and the agent answers "none found"
for a product that has plenty, or keeps polling a scan that already failed, or
cannot tell which id to source with. Both calls are reads and safe in any
environment. Each is polled, so run them at the documented cadence (first poll
~10 s after the first call, then every ~15 s, 10 attempts at most).

*R17.1 — the image search.* Take the `images` of R13.2's first Marketplace result
(or R5's, if R13.2 did not run). Call `search_1688_offers_by_image`
`{"img_url": "<the first image>", "full_scrape": true}`, then poll with
`"full_scrape": false`.
→ every answer is `ok: true` with `data` holding `data`, `scraper_error`,
`no_info` and `not_in_db`. It ends in one of three ways, and only the first is a
pass on its own: `data.data` non-empty, where every offer has a bare numeric `id`,
a `similarity_score` and a `url`, and none has `scraping_time`, `start_request` or
`prime` (RD-204: `omitted` lists the scraper fields); a `business_error` beside `data` whose `code` also
appears in `data.scraper_error.error_code`; or the ceiling. On an error or the
ceiling, repeat with the product's **next** image, as the notes tell an agent to —
the first image often matches nothing. Every image of the product ending without
offers is `skipped` with the codes seen, not a fail: a product with no 1688
lookalike is not a server fault. **Every** scan tool call answering
`unauthenticated` or `forbidden` while R1–R16 passed is a **fail** — it is the S6
misroute, and the report should say so.

A `scraper_error` in `data` with **no** `business_error` beside it is a fail: the
manifest's error path no longer matches the wire, and an agent is told nothing.

*R17.2 — the offer in full.* Take the offer with the highest `similarity_score`
from R17.1 and call `get_1688_product_details`
`{"asins": "<its id>", "full_scrape": true}`, then poll with `"full_scrape": false`
until `data.data["<its id>"]` is present.
→ that entry has `error: null` and a non-empty `variations`, and **every**
variation's `id` is the offer id, an underscore, then digits
(`1048927055094_6245469138442`). That id is what `create_1688_sourcing_request`
takes as `item_id_on_site`, so any other shape breaks the sourcing chain at its
last step. No variation, and not the offer itself, may carry a `US` key inside
`shipping_by_region`, while `shipping` is still a non-empty list; `omitted` beside
`data` lists `data.*.variations.*.shipping_by_region.US` and
`data.*.shipping_by_region.US` with reason `duplicate` (RD-146 follow-up). A `US`
key still present means the removal stopped running. An empty `shipping` means the
path now removes more than it should. Any other country key in
`shipping_by_region` must still be there. Since RD-204 the offer also has no
`scraping_time`, `start_request` or `item_input_id`, no variation has `url` or
`scraped`, and every variation still has its `attributes` and its shipping
`extras`. Note the answer's size in the report:
about 200 KB for 20 variations is expected today (staging measured 378 KB before the
removal). Much larger means an agent may lose the answer to its own response cap.

Then call it once more with `{"asins": "1", "full_scrape": true}`.
→ `ok: true`, and a `business_error` with `code: "PRODUCT_OOS"` beside `data`.
That is the upstream's answer to a malformed id, and the check proves the
per-offer error path reaches the envelope — the one thing on this tool that tells
an agent to stop, since it has no search-wide error field.

*R17.3 — the pictures the user picks from.* Two halves, split like R15.

- *The envelope (Claude).* Re-use R17.1's finished answer: beside `data` there
  must be an `images` block with `widget: "product-grid"`, one `items` entry per
  offer **in the same order as `data.data`**, each with the offer `id`, the title
  as `label`, and one URL ending `_220x220.jpg`, and **no** `link` key. On R17.2's
  answer the block holds one entry per variation, keyed by the `<offer>_<sku>` id
  and captioned with an attribute value (e.g. a colour), not the offer title. The
  unfinished polls of R17.1 and R17.2 must carry **no** `images` block at all: an
  empty grid while the scan runs would read as "no offers".
- *The rendering (human, claude.ai web only).* Ask *"find a 1688 supplier for
  <the R13.2 product>"* and look at the answer. A grid of offer thumbnails → pass.
  Then ask for the details of one offer and check the variation grid shows
  pictures with colour-like captions. Every variation cell "image unavailable"
  while the offer grid had pictures → the widget sent a Referer, and alicdn's
  `/img/ibank/` path refuses an unknown one (RD-149). It is not the CSP. Quote
  one URL, and check it with `curl -H "Referer: https://example.com/"` (403)
  and without the header (200). Then check that the served widget still carries
  `referrerPolicy = "no-referrer"`, or that the connector was reconnected.
  claude.ai shows one widget per tool call, so each unfinished poll leaves its own
  widget above the finished one. Each of those must show the neutral line **"No
  products to show."**, never the "No product payload" diagnostic (RD-148).
  Reconnect the connector first if this release changed a widget (see R15.2).
  `skipped` without a browser session, and say so in the report as R15.2 does.

**R18 — Recovering an import that errored: "is my product in the store or not?"
(RD-96).** The symptom this guards: a user's import times out, and the agent either
imports it again (a duplicate listing, a live one for a TikTok import), or tells the
user it failed while it is still running. `find_product_by_buy_id` is the read an
agent uses to decide, and it is safe in any environment.

*R18.1 — not found.* `{"store_ids": "<the P2 id>", "buy_id": "1000000000000000001"}`
→ `ok: true` and `data` is exactly `{}`. That empty object is what the notes tell an
agent to read as "not in the store yet — keep polling". An error here, or a
`data` that is anything but `{}`, is a **fail**: an agent following the notes would
stop a recovery loop that should go on.

*R18.2 — found.* Take one product from R3 and repeat R3 with that product's id as a
filter (`{"name": "id", "op": "=", "value_type": "object_id", "value": "<id>"}`) and
`"projection": ["variations.active_buy_item.item_id_without_variant"]`. Call
`find_product_by_buy_id` with that value as `buy_id`, on the same store.
→ `data` is `{"status": 2, "id": "<an id>"}`. The same supplier id can be on more
than one product in the store, so a different `id` is not a fail by itself. When the
`id` differs, repeat R3 once more, filtered on the returned `id` with the same
projection: its `item_id_without_variant` must be the `buy_id` sent. A product
without that supplier id is a **fail**, and so is `{}`. If the projection comes
back without the field, record `skipped (the product exposes no supplier id)` and
try the next R3 product; after three, stop.

*R18.3 — the descriptor.* Read the tool's `notes` off the handshake. They must say
it is **not** the step after `upload_products`, and that `get_bulk_action_items` is
the route whenever a `bulk_action.id` exists. Without that sentence the tool reads
like the next step of every import, and an import whose item failed is polled here
until the ceiling, where its error is lost. Then read `upload_products`' own
`notes`: they must point at this tool for an upload that errored. And the
`upload_products` step's failure text in `get_playbook` `{"name": "product_import"}`
must name `find_product_by_buy_id` in its `verify_with`, not `list_products` — and so
must step 2 of `{"name": "tiktok_to_sourced_product"}`, with the same `how`.

**R19 — TikTok Analytics research: "which TikTok products are selling, and why?"
(RD-69).** The symptom this guards: a user asks for trending TikTok products and
then for one product's sales and videos, and the agent either says it cannot find
the product, or reports that a product with many videos has none. Both come from
sending the wrong one of a row's two ids, which the four tools' parameter texts
exist to prevent. All four are read-only and safe in any environment.
*Grade against P4 first.* All four need the Product Finding Hub. With `product_hub`
not active in P4, each call must answer `forbidden` — that is a **pass** (the
correct behaviour), and the rest of R19 is `skipped (no Product Finding Hub)`.
Upstream latency on staging is high for these reads; a slow answer is within
contract, and only a timeout (`upstream_error` / `upstream_unreachable` on a call
that is otherwise well formed) is a finding.

*R19.1 — the table.* `get_tiktok_products`
`{"limit": 3, "sort_field": "gmv", "commission_rate": "10-"}`
→ `data` is `{quantity, products}` with at most 3 products. Each carries a
32-character hex `id` and a 19-digit `internal_id`, and every `commission_rate` is
10 or more. A `commission_rate` below 10, or null, is a **fail**: the filter is a
percentage and the parameter text says so. No row has `seller_image`, `is_blurred`,
`is_saved` or a `*_updated_at` field, while every row keeps its 60d/90d windows and
`gained_units_sold`; `omitted` lists the removed paths (RD-204). Take the first
row's two ids.

*R19.2 — details.* `get_tiktok_product_details` `{"product_id": "<the row's id>"}`
→ one object with the same `id`, plus `all_images`, `product_score_norm`,
`related_videos_qty` and `affiliates_qty`, and without the fields R19.1 says are
removed.

*R19.3 — overview.* `get_tiktok_product_overview` `{"product_id": "<the row's id>"}`
→ `gained_units_sold` has exactly 7 points, the last one dated **yesterday** (UTC).
A point dated today means the documented end of the range has moved. No point in
any of the four series has a `legend`; each still has `x` and `y` (RD-204).
Then read the `end_date` parameter's description off the handshake: it must say the
video and affiliate counts **do** include that day. They cover one day more than the
series, and without that sentence a user comparing them with the daily figures gets
numbers that do not add up.

*R19.4 — videos, with the right id and then the wrong one.* `get_tiktok_product_videos`
`{"internal_id": "<the row's internal_id>", "limit": 3}` → `{quantity, videos}`.
Then the same call with the row's **`id`** as `internal_id` → an error starting
`invalid_arguments:` that names `internal_id`, before anything is sent. An `ok: true`
answer here is a **fail**: the parameter's `pattern` is gone, and the upstream answers
the hex id with an empty list, so an agent reports "no videos" for a product that has
them. Do the same with the row's `internal_id` as `get_tiktok_product_details`'s
`product_id` → `invalid_arguments` naming `product_id` (upstream it would be a 500).
Finally `{"internal_id": "1111111111111111111", "limit": 3}` (well-formed, matches
nothing) → `ok: true` with `videos: []`, the silent case the tool's notes still
describe.

*R19.5 — the TikTok grid and card (RD-69).* The first TikTok surfaces with pictures,
on signed TikTok CDN URLs, so both halves of R15 apply to them.
*The envelope (Claude).* R19.1's answer must carry an `images` block beside `data`
with `widget: "product-grid"`, one item per product, each with one `resize-jpeg:256:256`
or `crop-webp:256:256` URL, the product `title` as `label`, and a `link` ending in
`/marketplace/tiktok-analytics/<the row's id>/<the row's internal_id>` on this
environment's host. R19.2's answer must carry `widget: "product-card"` with up to 8
gallery URLs and the same link. A link with only one id, or the ids swapped, is a
**fail**: it still opens the app, on a page that shows no videos.
*The picture (human, claude.ai web only, needs P9).* Ask *"show me TikTok products
with at least 10% commission"*, then *"show me the first one in detail"*.
→ a grid of product pictures, then a card with a gallery. Empty cells where the
envelope had URLs are a **fail** (the host's CSP or the CDN refused them — say which
cells). Click one thumbnail: grade it as R15.3b does, and the page must be that
product's TikTok Analytics page, not the TikTok Analytics list.
*If P9 is not available:* this half is `skipped (no widget-rendering client)`, and the
report says the TikTok rendering path is unverified.

---

## W — Write paths (gated: staging only, explicit go-ahead, test store)

Do not run without a human confirming the environment and the store id. These mutate
data. If you cannot get that confirmation, mark W as `skipped` and say so.

The gate is settled in the opening round and resolved by P5 — **don't stop mid-run
to ask again.** If P5 didn't resolve the human's description to exactly one store, W
is `skipped` and the run continues to O. Both conditions must hold on their own:
authorization given *and* target is staging.

**W1 — `upload_products`** to the store P5 resolved:
`{"store_ids": "<test id>", "body": {"region": 1, "status": 1, "buy_site_id":
<the site P6 resolved>, "new_products": [{"asin": "<the supplier id P6 resolved>"}]}}`
`buy_site_id` is **not** a constant: it must be the supplier site of the product P6
picked (`1`=amazon, `2`=aliexpress, `4`=walmart), since the catalog hands back
whatever site the search matched.
→ returns immediately with `data.bulk_action.id` and an uploading-started status.
Writes are asynchronous — this is the job being *accepted*, not done.

**W2 — Poll it.** Feed `bulk_action.id` into `get_bulk_action_items` with the same
`store_ids` until items reach `status` 3 (finished) or 99 (error).
→ items appear and progress. `ok: true` on W1 with nothing ever landing here is the
classic false-success, and the whole reason `ok` is documented as transport-level only.

Poll on the **documented** cadence, which is also what keeps an unattended run from
spinning: first poll ~10s after W1, then every ~15s, at most 10 attempts (~2.5 min).
Those are the numbers the tool's own `notes` state (RD-91,
`docs/polling-conventions.md`) — polling faster here would test a cadence no agent is
told to use. The bound to count is the **attempts**; record the elapsed time you
actually reached rather than the nominal one. If it hasn't reached 3 or 99 by then,
record `inconclusive (still <status> after N attempts / <elapsed>)` and move on — a slow
job is not the same
finding as a job that never lands, and only W3 depends on the result.

**W3 — `publish_drafts_to_marketplace`** on the drafts W1 created, targeted by id:
`{"store_ids": "<test id>", "body": {"product_status": 1, "filters": [{"name": "id",
"op": "in", "value_type": "list", "value_list": ["<draft ids>"]}]}}`
→ returns a `bulk_action`; poll it the same way (same bounded schedule as W2).
**Never omit `filters`** — that publishes every draft in the store.
Grade W3 by reading the store, not by the poll: `list_products` on the P5 store with
`product_status: 2` must show the published products. On 0.17.1 the publish poll
answered `total_results: 0` on every attempt while the product did go live.

The draft ids must be the ones **W1 created**, identified by diffing against the
draft list P7 recorded. If W2 was inconclusive, or you cannot tell the new drafts
from the pre-existing ones, W3 is `skipped (cannot target only the new drafts)` —
publishing the wrong drafts is worse than not running the check.

**W4 — Business error inside a 200.** If a write returns `ok: true` *and* a
`business_error` list beside `data`, confirm each entry has a `code` and a
human-readable `message`. That path is only reachable when an upstream refuses inside
a 200; if you can't trigger it, skip it.

**W5 — `delete_product`, on what W1 created and on nothing else.** The symptom this
guards: a user who asked the agent to remove a product is told it is gone, and finds
it still in their store — or the opposite, a product they never mentioned removed
along with its live listing. This check also leaves the store as it found it, which
W1 and W3 on their own do not.

The subject is one of the products **W1 created**, the same ids W3 targeted. If W2
was inconclusive, or you cannot tell the new products from the ones P7 recorded, W5
is `skipped (cannot identify a product this run created)`. Never reach for an
existing product to make the check runnable: this call cannot be undone, and one
run's convenience is another user's deleted listing.

`{"store_id": <the P5 id as a NUMBER>, "product_id": "<one of those ids>",
"remove_from_marketplace": <true if W3 published it and it is now live on the
channel, false if it is still a draft>}`
→ `{"status": "Product <marketplace item id> was deleted successfully"}`.

Two arguments are easy to get wrong, and each one is refused rather than guessed:
`store_id` is a **single** id here, not the comma-separated `store_ids` every other
product tool takes; and `remove_from_marketplace` has **no default**, so omitting it
comes back as `invalid_arguments` naming the field. Both refusals are the schema gate
working — record them as such, not as a broken tool.

**Then confirm it, because the status line is not the evidence.** Re-read the store
with `list_products` at the status the product held. `ok: true` with the product
still listed is the finding this check exists for. If `remove_from_marketplace` was
`true`, say in the report that the channel listing was not verified — nothing here
can see the user's Shopify or eBay account.

One store type reads as that finding and is not it: on an **eBay MIP** store called
with `remove_from_marketplace: true` the product's status change is finished off in
the background, so it is still listed immediately after the 200. Re-read once more
after ~30 s before recording anything, and say which store type the check ran
against — on any other store type the product has left its old status by the time
the call returns.

Repeat the call on the same id only if you want to confirm the retry contract: the
second attempt answers `upstream_client_error` (already ended, or not found) rather
than removing anything else. That is what makes a retry after an ambiguous failure
safe, and it is a nice-to-have rather than a required step.

### W6–W9 — the sourcing writes (RD-94): a second gate, because they spend money

**Ask for these separately, in the opening round.** The rest of W mutates staging
data this run can clean up. W6 and W7 each charge **one non-refundable auto-order
credit** against the authorized account and create a request nobody can cancel —
so "yes, you may run the write checks" is *not* consent to run these. Get it in so
many words, naming the account and the credit, or mark W6–W9 `skipped (no explicit
go-ahead for credit-spending checks)` and carry on. P4 (`orders_processor` active)
and P8 (a spendable balance) must both have resolved as well.

The P8 balance is also the **baseline for the charge check** at the end of W8. Take it
from P4 as late as possible, right before W6, so that nothing else in this run has
moved it since.

**W6 — `create_1688_sourcing_request`, on the P11 product.**
`{"store_id": <the P5 id as a NUMBER>, "product_id": "<the P11 product>",
"body": {"alibaba_1688_id": "<the bare offer id>", "add_to_unfulfilled_orders":
false, "link": {"variations_match": [{"item_id_on_site": "<the offer variation
id>"}]}}}`
→ `{"status": "ok"}`, immediately. **That is the request being queued, not done.**
The credit is not spent at this moment either. A background job spends it later, after
it has checked the add-on and the product and before it creates the request record.
So a job that stops before that point spends nothing. A job that fails *after* it
spends nothing back: the record is deleted and the credit stays spent.

The symptom this guards: a user is told their product is sourced when nothing was
sourced, or is charged twice for one request.

Three shapes are easy to get wrong and each is refused rather than guessed:
`alibaba_1688_id` is the **bare** offer id while `item_id_on_site` is the offer id,
an underscore and the supplier's variation id; `add_to_unfulfilled_orders` has no
default, so omitting it is `invalid_arguments` naming the field; and a
`variations_match` with more than one entry needs `sku` or `variant_id_on_site` on
each entry, refused locally otherwise. All three refusals are the schema gate
working — record them as such.

**W7 — `request_manual_sourcing`, on a second product** (only if the human asked for
W7 in the opening round, question 4; otherwise `skipped (W7 not requested for this
run)`). Unlike W6, this request goes to the outside sourcing supplier, and people
there work it by hand — from staging too. That is why it has its own question.
`{"store_id": <the P5 id as a NUMBER>, "product_id": "<a second active product>"}` —
no body. → the sourcing request record, with an `id` and a `status`, and with no
`shipping_options` key: `omitted` beside `data` names it with
`see: "list_store_quote_shipping_options"` (RD-146 follow-up). A new request's list is
empty, but the key is still removed and still listed.
This one spends a credit too — it looks free (no body, one call, and the ticket that
specified it said so), which is why it carries `destructiveHint: true` alongside the
1688 trigger. Two things to check and report, because a host prompt announces that a
tool is destructive and never what it costs: that your client actually asked you to
confirm before the call ran, and that the price is stated in the tool's own `notes`
as read back off the handshake.
*Skip it* when only one product is available — one product carries one sourcing
request, so W6 and W7 cannot share a subject.

**W8 — Poll W6 to a conclusion, and read the end states correctly.**
`list_store_quotes` with `{"store_ids": "<the P5 id>", "body": {"limit": 1,
"filters": [{"name": "product_id", "op": "=", "value": "<the P11 product>"}]}}`, on
the documented cadence — first poll ~10 s after W6, then every ~15 s, at most 10
attempts (~2.5 min).

Five readings. `ready` at the ceiling is a fail and so is a `linked` the product does
not confirm; the others are a pass or `inconclusive`:
- `linked` — the request finished. **This is not yet proof that anything was
  linked**, so confirm it on the product (below) before recording a pass.
- still `new` / `in_progress` at the ceiling → `inconclusive (still <status> after N
  attempts / <elapsed>)`. A slow request is not a broken one.
- still `ready` at the ceiling → **fail** (see below). On this path `ready` is not a
  slow request.
- `cannot_be_sourced` → the product cannot be sourced this way. An account answer,
  not a regression.
- **The request disappeared, or never appeared by the ceiling** → the request was
  accepted and then rolled back, and the record was deleted. That is the documented
  failure mode with no failure status, and the check passes if the *tool text* let
  you read it that way. Record it as a failed sourcing request, never as "still
  working", and never resubmit.

**An empty `results` on an early poll is not yet a disappeared request.** The
background job creates the record only after it has read the product, counted its
orders and spent the credit, and it waits in a queue before it starts. So the first
poll or two can simply come too early. Decide by timing:
- a request you saw on an earlier poll and cannot find now → failed, stop polling;
- empty on every poll up to the ceiling → failed, record it as
  `failed (the request never appeared in N attempts / <elapsed>)`;
- empty on an early poll and present on a later one → normal, keep polling.

On staging a request that never appears is not, by itself, proof of a regression in
this release: a staging background job can also be lost in the shared queue before
any worker of this environment runs it. Report it as a failed sourcing request and
say that the cause is not established.

**Why `ready` at the ceiling is a fail.** On the 1688 path no person works the
request: the background job attaches the offer itself, and then queues the link step
at once. So `ready` means the offer arrived and the link step has not finished. After
~2.5 min that means the link step failed, or its task was lost before any worker ran
it. The link step reports its error only on a channel this server cannot see, and
nothing sets a different status, so the request stays at `ready` for ever. (In the
web app `ready` is a normal state, because a user links the product there by hand.
Here the link was part of the W6 call, so it is not.)

Before recording it, read the product exactly as in *Confirm `linked` on the product*
below, and report what you found:
- the variation still carries the old supplier's id → `failed (offer attached, link
  did not happen; link step failed or its task was lost — cause not established)`;
- the variation already carries the W6 offer variation id → the link landed and only
  the status has not moved yet. Poll once more; if it is still `ready`, record
  `failed (product linked, status left at ready)`.

Do not re-run W6 to repair it. The human can link the product with
`link_quoted_product` (W9), using the W6 pairing. On staging a lost task is a known
cause, so say that the cause is not established rather than blaming the release.

**Confirm `linked` on the product.** The upstream sets `linked` even when the
variation pairing matched nothing. For example, if the offer variation id is not one
of the offer's variations, the product keeps its old supplier and the request still
reads `linked`. So read the product with `list_products` on the P5 store,
`product_status: 2`, filtered on `id` (`op` `=`, `value_type` `object_id`), with a
projection that keeps `variations.active_buy_item.item_id_on_site` and
`main_picture_url`. The P11 product's one variation must now carry the W6 offer
variation id (`<offer>_<supplier variation>`) as its `active_buy_item.item_id_on_site`.
- It does → pass.
- It still carries the old supplier's id → **fail**: `linked` reported a link that did
  not happen. The symptom this guards is a user told their product is sourced when
  nothing was sourced — the one W6 names.

Do not use `get_product_by_id` for this: it reads the marketplace catalogue, not the
products in a store.

**Last, check the charge — once, after W6 and W7 are both done.** Read P4's call
again (`get_user_subscription`) and take the `amount_of_credits` for `credit_type`
`"1"`, exactly as P8 did. Compare it with the P8 baseline:
- Expected: the balance fell by **at most one credit per request W6 and W7 sent**.
  A request is charged only when its product had no orders, so a smaller drop can be
  correct. A W6 that disappeared may or may not have been charged; both are
  consistent.
- Fell by more than that → **fail**: a request was charged twice. This is the
  "charged twice" symptom W6 guards, and this is the only step that measures it.
- The `"1"` entry is missing now, or was missing at P8 → `not verified (no auto-order
  balance to compare)`. A missing entry is not a zero balance (P8).

The test account can be used by other people at the same time, and anything they do
moves the same balance. So a mismatch is a finding to look into, not proof on its
own: report both numbers and the requests this run sent.

**Never call W6 again in the same run**, whatever W8 says. A second submission
risks a second charge, and if the first one landed it is not refused either: it
runs again against the request the first one created.

**W9 — The two free sourcing writes, on a request that already has an offer.**
Only runnable when W8 reached `ready`/`linked`, or when P10 found an older request
in one of those states; otherwise `skipped (no sourcing request with an offer)`.
- `list_store_quote_shipping_options` for the request's `default_country`, then
  `set_store_quote_shipping_option` with the **`id` already carrying
  `is_chosen: true`** — re-choosing what is in force exercises the call and leaves
  the request as it was found. → the sourcing request record back, without its
  `shipping_options` list, and with `omitted` beside `data` naming it with
  `see: "list_store_quote_shipping_options"` (RD-146 follow-up: this answer used to
  carry every option several times). `shipping_options_stats.chosen_option_id` must
  equal the `id` you sent. A record that still carries the list is a failure.
- `link_quoted_product` only if the human named **both** the sourcing request and
  a supplier variation to re-link to; it rewrites a product's supplier
  configuration, so it does not run on a guess, and never on whichever request
  happens to come first. Before the call, read the request with `get_store_quote`
  and confirm the variation is one of its `buy_item.variations[].item_id_on_site`
  — the upstream does not check that the pairing belongs to the request's offer.
  `{"store_id": <the request's own store id>, "product_id": "<the request's
  product_id>", "body": {"store_quote_id": <the request id>,
  "add_to_unfulfilled_orders": false, "variations_match": [{"item_id_on_site":
  "<that variation>"}]}}` → the product as it now stands. It is not the sourcing
  request record, so it has no `omitted` field; that is expected.

Both refuse a request without an offer (`new` / `in_progress`) as
`upstream_client_error`. That is the documented answer, not a fault — record it as
a pass for the check and as evidence the status guard works.

### W10 — the TikTok Analytics import, and its recovery read (RD-96)

The symptom this guards: a user asks to add a TikTok Analytics product to their
store, and nothing is imported because the agent sent the wrong id — or it is
imported as a draft that cannot be sourced, or it goes live at cost without the
user being told. And afterwards, the recovery read disagrees with the import about
which product was created.

Runs only with the W gate open and a P12 id; otherwise `skipped` with P12's reason.
It spends no credit, but it **does** put a live listing on the P5 store until step 5
removes it. That is what the opening round asked the human about.

1. **Read the recipe off the handshake before calling anything.** `upload_products`'
   `notes` must carry the TikTok body (`region` 7, `status` 2, `buy_site_id` 37,
   `action_source` 10), say the asin is the `internal_id` and not the `id`, and say
   that the result is a live listing priced at cost. Each one missing is a finding;
   the last one missing is a **fail**, because it is the one a user pays for.
2. **Import.** `upload_products` `{"store_ids": "<the P5 id>", "body": {"region": 7,
   "status": 2, "buy_site_id": 37, "action_source": 10, "new_products": [{"asin":
   "<the P12 internal_id>"}]}}` → `data.bulk_action.id`, as in W1.
3. **Poll it** exactly as W2 does → the item reaches 3 with an `autods_product_id`.
   An item at 99 → record `failed (import error: <error_code> <error_reason>)` and
   skip steps 4 and 5; there is no product to resolve or delete. Still at 1 or 2 at
   the ceiling → `inconclusive`, and skip steps 4 and 5 for the same reason.
4. **Resolve it by supplier id.** `find_product_by_buy_id` `{"store_ids": "<the P5
   id>", "buy_id": "<the P12 internal_id>"}` → `{"status": 2, "id": "<the
   autods_product_id from step 3>"}`.
   - Another `id` → **fail**: the two routes an agent is told to choose between
     name different products.
   - `{}` while the bulk item says finished → **fail**: an agent recovering from an
     errored upload would be told no product landed, and would import it a
     second time — a duplicate live listing.
   - `status` 1 → **fail**: the import ran as a draft, which cannot be sourced.
5. **Clean up.** `delete_product` `{"store_id": <the P5 id as a NUMBER>,
   "product_id": "<the step 3 id>", "remove_from_marketplace": true}` — `true`,
   because the product is live. Then repeat step 4 → `{}`. A deleted product is
   not matched any more, so a product still in the answer means the delete did not
   land: that is W5's finding, and report it the same way. On an eBay MIP store,
   wait ~30 s and read once more first, for the reason W5 gives.

---

## O — Observability (after the release, before you call it green)

The evidence lives in three systems outside the MCP server, each reachable with the
right access. **Verify the access before claiming the check** — a connector pointed
at the wrong instance answers cheerfully and tells you nothing.

| | Needs | Verify it with |
|---|---|---|
| O1 | the `sentry` MCP server, on the **self-hosted** instance | `find_organizations` returns `webUrl: https://sentry.autods.com` |
| O2 | a Mixpanel MCP server, authorized | `claude mcp list` shows it connected |
| O3, O4 | AWS credentials that can read `s3://autods-cluster-logs` | `scripts/fetch_logs.py` returns rows |

Anything whose access isn't there is `skipped (needs <system> access)` — never a
pass, and never inferred from another check.

**Record the UTC time before P1 and after the last W call.** All four checks below
query that window; without it O2 and O3 devolve into scanning.

Run this section **last**: every check here looks for traces of the calls R and W
just made.

**O1 — Sentry.** No new error class since the deploy, and — *if this environment
produced any event at all* — the new `release` tag (from `__version__`) on it.

Take the release half as conditional, because on a healthy run there is nothing to
read it from: `capture_tool_error` fires only on an upstream **5xx or unexpected
3xx** (`mapped.log_full is not None`), and `capture_tool_exception` only on a
transport failure or an `internal_error`. A mapped **4xx** and every
`invalid_arguments` rejection reach Sentry not at all. So a clean environment
emits zero events, `release:autods-mcp-public@<version>` legitimately matches
nothing, and that is a `skipped (no event in this environment to carry the tag)` —
**not** a pass, and not a fault either. Only an environment that *did* error owes
you a release tag, and a tag reading an *older* version there is the finding this
check exists for — but only on an event raised **after** the deploy finished. Old
pods keep serving until the rollout ends, so an event from just before or during it
correctly carries the previous release. Take the deploy time from the server's
`sentry_initialized` log lines: one per worker, each carrying the `release` it
started with.

Use the `sentry` MCP server — the one that answers for `sentry.autods.com`. A
connector named "Sentry" that points at `sentry.io` or `mcp.sentry.dev` is the
**hosted** service, a different instance entirely: it will answer, find nothing, and
look like a pass. Confirm the host, then filter issues by `environment` and the
release tag.

Confirm it by asking the server, not by reading config: `find_organizations` returns
the org with its `webUrl`/`regionUrl`, and self-hosted answers
`https://sentry.autods.com`. `claude mcp get sentry` is the wrong instrument here —
it prints scope and status but not the connection arguments, so it cannot tell the
two instances apart, and a *name* proves nothing either way (this workspace carries
both a self-hosted `sentry` and a separate hosted connector). Reading the tool
namespace is also enough to know the server is **present**: holding
`mcp__sentry__*` tools means it is connected, whatever `claude mcp get` says from
the wrong directory — do not record O1 as `skipped` on the strength of that command
alone.

Two things about this self-hosted instance, both of which will otherwise cost you a
wrong reading:

- **The environment tag reads `prod`, not `production`.** It defaults to `MCP_ENV`
  (`sentry.py`), and the deployed values are `prod` and `staging`. `environment:production`
  is not an error and not empty-because-healthy — it matches nothing, in a project with
  thousands of live events, and looks *exactly* like a clean environment. It is the
  cheapest way to file a false pass on this whole section, so confirm the value on a
  real event's tags before trusting any empty result. Same trap as `--env prod` in
  `fetch_logs.py`, which spells it the same way.
- **`search_events` is not available — it answers HTTP 404.** Use `search_issues`
  for the list, and `get_sentry_resource` on an issue for per-event detail.
- **`environment:` in a `search_issues` query does not scope the issue's
  aggregates.** An issue surfaced by `environment:staging` can be almost entirely
  production traffic, occurrence and user counts included; `AUTODS-MCP-PUBLIC-K`
  (4,861 events, 203 users) is prod, and reads as staging here. Confirm the
  environment on the issue's **latest event tags** (`get_sentry_resource` →
  `environment`, `release`, `url`) before attributing anything to this run. Those
  tags are also where you read the release: `release: autods-mcp-public@<version>`.
  `user_context: [Filtered]` and an event with no request body are the scrubber and
  `max_request_body_size="never"` doing their jobs — worth a glance while you're there.
- **"First seen" in the issue *listing* is clamped to the query period, so it reads
  as recent for an issue that is months old.** A 24h search reported both live issues
  as "first seen 23 hours ago"; `get_sentry_resource` dates them to 2026-07-09.
  Never conclude "this error class is new since the deploy" from the listing — that
  is what the `firstSeen:` query below is for, and the issue resource is where the
  real timestamp lives.

For "no new error class since the deploy", `search_issues` with
`environment:<env> firstSeen:-24h` is the query that works — an empty result is the
pass, **provided `<env>` is a value the tag actually takes**:

```bash
# production                      # staging
environment:prod firstSeen:-24h   environment:staging firstSeen:-24h
```

An issue that *is* new in that window still has to be dated before you call it a
regression: read its `release` tag with `get_sentry_resource`. A first-seen inside
24h carrying the **previous** version fired on the old build and is not new since
the deploy — it is the last gasp of what you just replaced.

**O2 — Mixpanel.** *MCP Call Received* events appear for the calls you just made,
keyed by the AutoDS user id from **P1**. Identity resolution fails **open and
silently**: if it breaks, no events fire at all, with a valid token and no warning
anywhere. P1/R1 passing is not proof — check that the events actually arrived.

Query the Mixpanel MCP server for the event name, filtered to `distinct_id` =
the P1 `autods_user_id`, over the recorded run window. Zero events with a green R
section is the exact silent-failure this check exists for — report it as a finding,
not as "no data".

Pinned, so a run doesn't spend calls rediscovering them:

| | |
|---|---|
| Project id | staging **1914445**, production **2576216** (org *AutoDS Main*, 2130892) |
| Breakdown property | **`$distinct_id`** — plain `distinct_id` is not an event property and breaks down to a single `"undefined"` row that looks like missing data |

An `insights` query on *MCP Call Received* with `unit: "hour"` over the last day
gives a per-hour series whose final bucket should equal the number of tool calls the
run made (this run: 22 calls, 22 events); add the `$distinct_id` breakdown to confirm
they are keyed to the P1 account and not filed anonymously under a `$device:` id.

**O3 — Logs.** Each tool call above produced exactly one `tool_call` line with
`request_id`, `cognito_username`, `autods_user_id`, `tool_name`, `op_id`,
`upstream_status`, `upstream_url`, `latency_ms`. No request or response bodies in
the logs.

The caller field is **`cognito_username`** (which holds `claims.sub`, not a
username — see the gotcha in `CLAUDE.md`), alongside `autods_user_id` and `email`.
There is no `user_sub` key; grepping for one finds nothing on a perfectly healthy
line.

The pods ship stdout to `s3://autods-cluster-logs`, so this needs AWS credentials,
not cluster access. `scripts/fetch_logs.py` handles the archive layout:

```bash
# absolute bounds — use the UTC window recorded around P1..W (see above)
uv run python scripts/fetch_logs.py --env staging \
  --since 2026-08-27T08:25 --until 2026-08-27T09:00
uv run python scripts/fetch_logs.py --env staging --since 30m --request-id <id>,<id>
```

Assert three things: **one** `tool_call` line per call the run made (join on the
`x-request-id` values collected during the run), each carrying the documented
fields, and **no request or response bodies anywhere** in the output.

`--assert-audit-shape` grades all three and exits **3** on a violation, so none of
it is read off the table by eye — which is how a false pass happens, since "no
bodies" is not something anyone verifies by scanning 90 lines:

```bash
uv run python scripts/fetch_logs.py --env staging \
  --since 2026-09-02T06:08 --until 2026-09-02T06:40 \
  --assert-audit-shape --expect-tool-calls 29    # the call count the run made
```

It reports a duplicated audit line separately from a missing one (they are
different bugs, and a bare count hides both). A shortfall is usually the archive
lag, not a lost line — retry before treating it as a finding. The footer still
prints a per-event tally (`scanned events: request=9, tool_call=7`) for reading by
hand when you have no expected count. The header and
footer go to **stderr** and the entries to stdout, so redirect them apart
(`>out.txt 2>meta.txt`) — merging with `2>&1` splices the footer onto the middle of
a data line, where `tail` will not find it and it looks like no footer printed.

Three properties of this script decide whether the answer means anything:

* **`--event` defaults to `all`.** It used to default to `tool_call`, which made a
  seemingly unfiltered call hide every `request` line — the reading that turned
  O4 into a false pass. The header now echoes the filters in force, and a run that
  matches nothing says whether a filter or the archive lag is responsible.
* **Prefer absolute `--since`/`--until` for anything that goes in the report.** A
  relative window is resolved when the process starts, and a wide scan takes
  minutes, so two back-to-back `--since 40m` calls cover *different* periods — one
  can even resolve to a window ending in the future, returning zero entries from a
  perfectly healthy archive.
* **`--request-id` matches the *whole* id, but the entries print only its first 8
  characters.** Copying `32b97934` out of the output and passing it back filters
  everything away — `0 entries matched`, exit 2, indistinguishable from a healthy
  empty window. Since this check tells you to join on the ids collected during the
  run, that is the main path, not a corner: take full ids from `--json` (the
  `request_id` field) or from the `x-request-id` response header, never from the
  text display.

The archive lags a few minutes — if the window comes back empty, wait and retry
once before recording anything.

**O4 — No `/mcp` 500 flood.** A burst of ~60s `500`s / `ClientDisconnect` on `POST
/mcp` is the symptom of the transport hanging on a drained request body, not client
noise. A handful is benign; a flood is an outage — check whether anything new reads
the request body (Sentry integrations, middleware) and confirm
`max_request_body_size="never"` is still in `init_sentry`.

```bash
uv run python scripts/fetch_logs.py --env staging \
  --since 2026-08-27T06:30 --until 2026-08-27T09:35 --event request --status 500
```

The 500 status lives on `status_code` for a `request` entry (`upstream_status` is
the tool-call field); `--status` checks both, so the recipe above is right — but if
you filter by hand in `--json` output, read `status_code`.

Widen the window to cover the deploy, not just the run — the flood this catches
happens when traffic arrives, which may be well before the checks. Scanning ~3
hours is ~200 objects and takes several minutes, so run it in the background rather
than under a short `timeout`; a killed scan (exit 143) is not a pass.

Those numbers are for staging. Production writes far more: a 24-hour production
window was ~11,000 objects, and that scan was still running after an hour. On
production, scan about one hour around the deploy (about 400 objects, a few minutes),
and ask the human before starting a wider window.

An empty result is the pass, and it now distinguishes itself from a mistake: the
footer says whether the window held `request` events that a filter excluded, or
held nothing at all. The run itself is corroborating evidence: ~25 POSTs to `/mcp`
with none hanging ~60s says the hang is not active *now*, which is not the same as
"there was no burst".

---

## Reporting

Report as a table of check id → `pass` / `fail` / `skipped (why)`, then for each
failure: tool + exact arguments, full error text, `request_id`, and whether it is a
**server regression** (`internal_error`, `invalid_arguments` on valid input, transport
failure, missing/wrong tool or instructions) or an **upstream/entitlement condition**
(`upstream_*`, a documented business error). Only the first kind blocks a release.

An unattended run ends with four things, in this order:

1. **The verdict, first line.** Ship / don't ship, and the one reason. A reader who
   stops here must not be misled.
2. **The table** — every check id including the skipped ones, with the environment,
   the alias, and the account identity from P1 stated above it so the run is
   reproducible.
3. **Blockers** — server regressions only, each with arguments and error text.
4. **What wasn't covered, and what would unblock it** — the C1 sign-in if it wasn't
   re-run, every P gap, and every O check that needed access Claude didn't have.
   This list is the point of an unattended run: it is what the human has to do
   *themselves* before the release is actually verified.

When W ran, state the store it wrote to (id, name, site) and what it created. A
write section that reports only `pass` leaves nobody able to clean up.

When W6 or W7 ran, say so explicitly and **state how many auto-order credits the
run spent** and on which products, whatever the outcome was. Neither charge can be
refunded and neither request can be cancelled, so the account holder has to be able
to read the cost off the report rather than off their balance. A W6 whose request
disappeared may or may not have spent one; give the W8 balance comparison, which is
the only thing that can tell. When W7 ran, also give the id of the request it sent to
the sourcing supplier, since people there will work on it.

**R15.2 is never "implied" by R15.1.** If the rendering half was not run by a
person in claude.ai web, the report says so in item 4 — "the product grid was not
seen rendering" — however green R15.1 is. The data being right is not evidence
that the picture appears, and every way it fails to appear is silent.

Never report a `skipped` as a `pass`, and never describe a run as clean when section
O went unchecked — analytics dying silently is precisely the failure O2 exists for.

## Keeping this list current

This file is meant to grow. Extend it in the **same commit** as the change:

- **New tool** → a numbered check in `R` (or `W` if it writes) with concrete arguments
  and the expected response shape. **Not** a C3 edit: that set is derived from the
  manifests by `tests/e2e/test_release_checks_c.py`. Do add it to the three
  hand-maintained test inventories (see the `operations_count` gotcha in `CLAUDE.md`).
- **New behaviour a user can see** (a new envelope field, a new error type, a new
  client recipe) → the section it belongs to.
- **Bug fixed in a released build** → a check that would have caught it, written as
  the *observable* symptom a user would report, not as the internal cause. R4
  (integer enums), R11 (clean refusals), W2 (async writes really land), O2 (analytics
  silently dead) and O4 (transport hang) each exist because that failure shipped once.
- **Anything you had to skip repeatedly** for lack of a fixture (a test store, an
  entitlement, a seeded bulk action) → a check in `P`, so the gap is established up
  front and named in every report instead of being quietly permanent.
- **Anything that forced Claude to stop and ask mid-run** → either a question moved
  into the opening round, or a rule that lets the run continue with a `skipped`. A
  run that needs the human twice is a bug in this file.

### When *not* to touch it

Growth is not the goal — coverage of post-release failure is. The question to ask is
whether a *deployed* build could give a wrong answer while every test still passes.
If not, it does not belong here:

- **An upstream incident that says nothing about this server's contract.** Hand it to
  the upstream owner. The staging products-search 500 (`AttributeError` inside
  `/marketplace/api/products/`) broke the most important read path in a run and
  earned no new check: R5 caught it exactly as written, so a second check would only
  restate what already worked.
- **A finding whose fix hasn't landed.** It belongs in the report and the ticket
  until then. `get_similar_products` answering with ~1.6 MB was a genuine defect, and
  for a long time R8 only said to note an oversized payload; it earned an edit when
  the server started removing the heavy fields (RD-146) — i.e. when what a client
  observably gets back changed.
- **A run result.** Verdicts, store ids, draft ids, bulk-action numbers go in the
  report. This file is the *procedure*; pasting outcomes into it corrupts the next
  run's baseline.
- **An environment- or account-specific value.** Never hardcode a store or product
  id. If a run needs one, add a *resolution rule* to `P` — that is what P5 and P6
  are — so the checklist stays runnable by anyone.
- **Anything a test already proves.** Provable in-process with mocks → `tests/`.
  Provable against a deployed host with no credentials → extend
  `tests/e2e/test_release_checks_s.py` (section S). Provable with a token but **no
  fixtures** — no store, product or entitlement — → extend
  `tests/e2e/test_release_checks_c.py` (section C). Prose here is the last resort,
  not the first, and the fixture requirement is the line between the two: a check
  that needs a seeded store cannot be a test, which is why R and W are still prose.
- **A check that just failed.** See *Rules for the run*: the arguments in this file
  **are** the contract under test. Relaxing them after a failure destroys the thing
  being measured.
- **Thoroughness for its own sake.** Every check costs wall-clock and rate-limit
  budget (60/min and 1000/hour per user; a full run is roughly 25 calls). A check
  with no crisp pass/fail is worse than no check — it lands an ungradeable line in
  the report and teaches readers to skim.
