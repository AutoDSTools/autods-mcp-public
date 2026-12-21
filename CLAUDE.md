# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Public MCP (Model Context Protocol) server for AutoDS. It exposes curated AutoDSApi /
ProductsResearch operations to MCP clients (Claude, Cursor, MCP Inspector) over a
Streamable HTTP transport at `/mcp`, acting as an OAuth resource server in front of
Cognito. The server holds no privileged credentials — it forwards each caller's own
bearer token upstream.

## Commands

Python **3.12 only** (`>=3.12,<3.13`). Dependencies are managed with **`uv`** — never use
bare `pip`/`venv`/`python` — and not `uvx` either (see the mcp gotcha).

```bash
make install           # uv sync (installs dev + test groups)
make hooks             # uv run pre-commit install — the gitleaks hook, once per clone
make run               # uv run uvicorn --factory autods_mcp_server.app:create_app --reload
make test              # uv run pytest
make lint              # ruff check . && ruff format --check .
make fmt               # ruff format . && ruff check --fix .
make release-checks    # docs/release-checks.md section S against a deployed host (no credentials)
make release-checks-c  # section C: the handshake payload, diffed against this checkout's manifests
```

The `Dockerfile` installs with `uv sync --no-default-groups`, not `--no-dev`
(RD-205): `default-groups` lists both `dev` and `test`, and `--no-dev` drops only
`dev`, so pytest, fakeredis and lupa used to ship in the production image.
`uv export --frozen --no-default-groups` shows what the image gets.

`release-checks-c` needs a token (`MCP_TOKEN`, or the `E2E_COGNITO_*` password
grant) and must be run **from the released commit** — the diff has two sides, so
from any other commit it reports the checkout's own manifests as drift.

Getting that token, per environment — `scripts/mcp_token.py` reads the one the
Claude client already cached, which is the **only** way to get a production
token (see the sign-in-target gotcha below):

```bash
MCP_TOKEN=$(uv run python scripts/mcp_token.py autods-public-prod) \
  MCP_RELEASE_BASE_URL=https://mcp.autods.com make release-checks-c
uv run python scripts/mcp_token.py autods-public-prod --info   # target + expiry, no token printed
```

Run a single test:

```bash
uv run pytest tests/mcp_server/test_dispatch.py::test_name
```

Coverage (line + branch):

```bash
uv run --with pytest-cov pytest --cov=src/autods_mcp_server --cov-report=term-missing --cov-branch
```

Health check: `curl http://localhost:8000/health` → `{"status":"ok"}`.

## Architecture

`create_app()` in `src/autods_mcp_server/app.py` is the FastAPI factory. At boot it loads
settings, builds the MCP runtime (so the manifest lint runs early), wires middlewares
(`RequestContextMiddleware` outermost, then `OriginAllowlistMiddleware`), and mounts
`/health`, the OAuth routes, and the MCP transport. App lifespan closes the upstream HTTP
client and Redis client on exit.

Module map (`src/autods_mcp_server/`):

- `settings.py` — all config via env vars (pydantic-settings); validators enforce
  startup invariants. Non-local refuses to boot without `FORCE_HTTPS=true`,
  `PUBLIC_HOSTNAME`, and `REDIS_URL`.
- `auth/` — Cognito JWT verification. `dependency.get_current_user` guards protected
  routes and returns a `UserContext`. Cognito access tokens carry `client_id` (not
  `aud`), so `client_id` is checked manually against `ALLOWED_COGNITO_CLIENT_IDS`.
  Auth failure → 401 + RFC 6750 `WWW-Authenticate` challenge; Cognito unreachable → 503.
- `oauth/` — three unauthenticated discovery routes (PRM RFC 9728, AS metadata RFC 8414,
  and a DCR shim `POST /oauth/register` RFC 7591 that hands back the pre-created
  `COGNITO_PUBLIC_CLIENT_ID` because Cognito doesn't speak DCR).
- `manifests/` — `schema.py` Pydantic models, `loader.py` (`load_manifests`,
  `ManifestRegistry`), `instructions.py` (concatenates the per-manifest
  `instructions` and enforces the size cap), and `playbooks.py` (RD-100: the
  multi-tool chains from `manifests/playbooks/`, their registry, their boot
  lints, and every string rendered from them).
- `tools.py` — converts manifest operations to MCP `Tool` descriptors and runs the boot
  lint (D5).
- `dispatch.py` — `OperationDispatcher` resolves the upstream base URL, substitutes path
  params, attaches the operation's `fixed_query` constants, query/header params + JSON body, forwards the caller's bearer token,
  and returns a `{ operation_id, status, ok, data }` envelope.
- `mcp_transport.py` — builds the runtime and mounts the **stateless** Streamable HTTP
  transport behind the auth dependency; the `call_tool` handler applies rate limiting,
  emits the audit log, branches to the local-handler seam (RD-100), attaches the
  playbook hints and the RD-92 `images` block, and removes the RD-146 `omit` paths. Also serves both kinds of resource
  (`resources/list`+`read`): the playbook mirror and the `ui://` widgets.
- `errors.py` — MCP tool error construction + upstream error mapping.
- `business_errors.py` — detects a business rejection reported *inside* an HTTP
  200 payload (per-operation config is manifest data) and renders it as the
  `business_error` envelope field.
- `payload_paths.py` — the shared dotted-path-with-`*`-wildcard resolver used to
  address a place inside an upstream payload from manifest data.
- `images.py` — RD-92: reads product-image URLs out of a response through
  `payload_paths` (per-operation config is the manifest `images` block), runs
  its boot lint, and renders the `images` envelope field + the honest-truncation
  note.
- `omit.py` — RD-146: removes the manifest `omit` paths from a response (after
  `business_errors` and `images` have read it), renders the `omitted` envelope field,
  and runs the block's boot lint.
- `image_rewrites.py` — the CDN thumbnail-URL rewrite table as config data, one
  row per host family (rewrite rules + the CSP origins the widget sandbox
  needs). Measured in RD-82; pinned by `tests/mcp_server/test_image_rewrites.py`.
- `image_fetch.py` — the opt-in base64 path: fetch, downscale to 252 px with
  Pillow, re-encode. Best-effort per image, and never fails the tool call. Owns
  its own HTTP client (`create_image_client`), separate from the dispatcher's.
- `product_links.py` — RD-92: the closed route table behind the per-item
  `link` (which AutoDS web-app page a rendered product opens), and the gate
  that reads the *request* body when the response cannot tell one product
  type from another. The host per environment lives in `settings.app_base_url`.
- `widgets/` — RD-92's MCP Apps. `__init__.py` is the registry (`ui://autods/…`
  URIs, the `text/html;profile=mcp-app` mime type, the `_meta.ui` blocks);
  `product_grid.html` / `product_card.html` are hand-written, self-contained
  assets with **no build step**.
- `analytics.py` — Mixpanel "MCP Call Received" event per tool call, keyed by the
  stable `autods_user_id`; fire-and-forget, fails open, no-op without `MIXPANEL_TOKEN`.
- `identity.py` — `SelfIdentityResolver` resolves the caller's AutoDS identity via the
  `get_current_user` operation with the caller's forwarded token; fails open to `None`.
- `sentry.py` — self-hosted Sentry init + context/capture helpers (see the Sentry
  convention below); no-op without `SENTRY_URL`.
- `logging.py` — structured logging setup + `get_logger`.
- `ratelimit.py` (+ `ratelimit.lua`) — per-user token buckets; `redis_client.py`,
  `middleware.py`, `urls.py`.

## Tools are data, not code

Tools are defined by JSON manifests under `manifests/` (`MCP_MANIFEST_DIR`), maintained by
hand. To add a tool, add a JSON operation entry — do **not** write a Python function.
Each operation needs `operation_id`, `method`, `path`, `parameters`,
`has_json_body`/`request_body_required`, `base_url_key` (`autods_api`,
`products_research` or `scrapers_api`), and `annotations`. Query values that never
change and must not be the model's choice go in `fixed_query` (RD-95), not in
`parameters` and not in `path` — see the gotcha under **Manifests, the registry and
the upstream contract**. The exception is a **locally-handled**
operation (RD-100), which declares `handler` instead of `base_url_key` and carries no
`method`/`path` at all — see **Playbooks** below.

Boot-time lints refuse to start the server, so a malformed manifest can't reach a
client:

- Every operation must have an `annotations.title` **and** at least one hint
  (`readOnlyHint` or `destructiveHint`) — D5.
- Integer enum fields in `body_schema` (e.g. `product_status`, `status`, `region`,
  `site_id`, `buy_site_id`, `inventory_status`, `action_source`) **must** be typed as
  integers, never strings — D5.
- The **concatenated** `instructions` across all manifests must be ≤ 6000 chars
  (RD-90). See the tiers below.
- A `business_errors` block must carry at least one `paths` entry, and the operation's
  `notes` must mention `ok` (RD-90). Both failures are otherwise silent: a block with no
  paths can never match, and a block nobody documented populates a field the model was
  never told to read.
- Exactly one of `handler` / `base_url_key` per operation; a forwarding operation needs
  `method` + `path`; `handler` must name a handler the closed local registry serves
  (RD-100).
- An `images` block must declare at least one `image_paths` entry, use `*` and not
  bracket notation, keep `per_item × max ≤ 20`, name a widget the registry serves, and
  its operation's `notes` must mention thumbnails (RD-92). Every one of those fails
  silently otherwise — see **Product images** below.
- Every entry of `images.links` must name a route `product_links` serves, set both
  halves of its body gate or neither, gate on a field the operation's own
  `body_schema` declares **and on a value that field's `enum` accepts**, carry an
  `id_path` when its route needs an id, carry an `internal_id_path` exactly when its
  route also needs the item's internal id (RD-69, the TikTok Analytics page), and —
  for a route whose path holds a product status — be gated on that same status. An
  ungated entry must be last (RD-92). Each of those otherwise ships as a link that is never built, one built
  wrong, or one that hides every entry after it.
- The six playbook lints (RD-100), below.
- A `fixed_query` key must not also be a declared parameter, and a locally-handled
  operation carries no `fixed_query` (RD-95). The first would let one value quietly
  override the other and hand the model back a choice the constant exists to take
  away; the second is config nothing ever sends.
- Every `omit` entry (RD-146) must have a well-formed path (dotted, `*` wildcard, no
  empty segment, not ending in `*`, declared once), a non-empty `detail`, and a `see`
  naming another served operation exactly when its `reason` is `available_from_tool`;
  a locally-handled operation carries no `omit`; and the operation's `notes` must
  mention `omitted`. A malformed path matches nothing and removes nothing, and a
  block the notes never mention hides data the model was never told is missing.
- A parameter `pattern` (RD-69) must be on a `str` parameter, compile, and be
  anchored with `^…$`. A JSON Schema pattern is a *search*, so an unanchored
  `[0-9a-f]{32}` accepts any value that merely contains 32 hex characters — it
  looks like a guard and checks nothing. The pattern goes into `inputSchema`,
  which is also what the argument validator is compiled from, so a value that
  does not match is `invalid_arguments` before anything is sent. It is the
  RD-107 lever (see **A 500 the upstream owns is still ours to keep an agent
  away from**) applied to a query parameter: use it only for a format fixed by
  construction, never to narrow a value the upstream would accept.
- A parameter `maximum` (RD-203) must be on an `int` parameter. It goes into
  `inputSchema` like `pattern`, so a larger value is `invalid_arguments`
  before anything is sent. This one *does* narrow what the upstream accepts,
  on purpose: it caps `limit` at 50 on the catalog list tools whose page size
  is a query parameter, so one call cannot copy a large part of the catalog
  (RD-182). A `limit` inside `body_schema` gets the same cap there
  (`search_products`). State the cap in the parameter `description` too
  ("default N, max 50").

### Destructive operations

Four operations carry `destructiveHint: true`: `publish_drafts_to_marketplace`, which has
carried it since the initial endpoint set (RD-54/RD-55) and is the destructive step
RD-100's lint discussion is written around, `delete_product` (RD-98), and
`create_1688_sourcing_request` + `request_manual_sourcing` (RD-94). None is "the first"
one — don't write that claim into a manifest, a commit message or this file.

The two sourcing requests are what widened the annotation here, and the reasoning is
recorded so it is not re-litigated. The call **creates** rather than destroys, which is the
counter-argument, and it loses: submitting the request charges one
auto-order credit immediately, the charge cannot be refunded and the request cannot be
cancelled, so it is irreversible in the way that matters to the user. The annotation is
also what *buys* two things nothing else provides — the host's own confirmation prompt,
which RD-100's `ask_user` discipline leans on rather than reinventing, and playbook lints
4 and 5, which fire **only** on `destructiveHint: true` and are what force a non-final
destructive step to declare `incomplete_alone` and a non-idempotent one to name a
`verify_with`. Left at `false`, neither would protect the one call in the sourcing chain
that spends non-refundable money — the exact step where a missing `verify_with` produces a
double charge.

The consequence: a `create_1688_sourcing_request` step **must** carry
`incomplete_alone` and an `on_failure` block naming `list_store_quotes` as `verify_with`,
or the server will not boot — step 7 of `tiktok_to_sourced_product` (RD-110) does — and
the same holds for any playbook step calling `request_manual_sourcing`.

**`request_manual_sourcing` is annotated the same way, and RD-94's text says the
opposite.** The ticket called it "a free request" and set `destructiveHint: false` on
that basis. The upstream disagrees: `POST /store_quotes/{store_id}/product/{id}/request`
and the 1688 async trigger both route into `quote_manager.create_and_request_store_quote`,
whose own docstring reads "User is charged for 1 AO credit", and the charge is applied
whenever the product has no existing quote and no orders. So the ticket's `false` rested
on a fact that does not hold, and the reasoning above applies to this tool word for word —
it ships `true`. **Don't "restore" it to match the ticket text; the ticket is what was
corrected.**

The annotation is not the whole guard either, because a host prompt says "this tool is
destructive" and never what it costs. The *price* is in the first paragraph of both tools'
`notes`, and `test_both_credit_spending_writes_state_the_price` pins it there.

Two consequences to keep in view. Whether a credit is charged depends on the *product*
(no existing quote, no orders), so a tool that sometimes charges is annotated as though it
always does — the alternative is an annotation that is right on average and wrong when it
matters. And `link_quoted_product` / `set_store_quote_shipping_option` deliberately stay
`false`: they spend nothing and are re-runnable, and a hint on every write teaches a user
to click through the prompt, which costs the hint its meaning on the two calls that need
it.

Three rules for the next one:

- **Set both hints explicitly** — `readOnlyHint: false` *and* `destructiveHint: true`. D5
  only requires a `title` plus *one* hint, so the minimum passes with the hint that
  matters missing, and `destructiveHint` is what makes an MCP client apply its own
  confirmation step before the call.
- **`notes` say what cannot be undone, in the user's own terms** — not "this is
  destructive", which tells the model nothing it cannot read off the hint.
  `delete_product` spells out both meanings of `remove_from_marketplace`, because one of
  them deletes a live listing from the user's storefront and nothing here puts it back.
- **`notes` also say the agent must not call it unasked.** The host's prompt protects the
  *user*; that sentence is what keeps an agent from reaching for the tool as a tidy-up
  step the user never asked for.

`ask_user` on a playbook step is a different lever and is *not* the way to add caution
here — it marks a step whose **retry** is the risk, and hosts already gate a
`destructiveHint` tool. See **Playbooks** below.

### Where text goes: the four tiers

Manifest text reaches the model through four channels with very different cost and
reliability, so text is placed by how reliably it must arrive — not by which field is
convenient to edit:

| Tier | Where | What belongs there |
|---|---|---|
| 1 | `inputSchema` (parameter `description`, `enum`) | anything needed to form *this* call — enum values, `min-max` syntax, id formats |
| 2 | tool `description` / `notes` | this tool's observable contract: async-then-poll, response shape, the enums needed to *read* a response |
| 3 | playbook `body` (lazy — fetched by `get_playbook`) | multi-tool chains, state machines, polling cadence, recovery matrices |
| 4 | `instructions` | **index only**: where to start, and the two or three server-wide invariants |

Tiers 1–2 arrive attached to the tool. Tier 4 is the expensive one: `instructions` rides in
the client's system prompt on **every** model turn for the life of the conversation and
sits in the cached prefix, so editing it invalidates prompt caching downstream — and it is
also the *least* reliable, since surfacing it at all is client discretion. Hence the size
cap, and hence the rule that a long enum table belongs on the parameter that takes it, not
here.

When an operation takes **no parameters at all** there is no tier-1 slot, and the tier-2
`notes` is where its enum tables go — not tier 4. `get_user_subscription` (RD-89) is the
reference: the add-on-type and credit-type tables it documents are needed to *read* its
response, not to form the call, so `notes` was always their home; the absence of a
parameter just removes the alternative. `get_categories` (RD-108) is the same shape — the
tree's contract (ids are the unique key, labels are not, a parent covers its subtree) is
all about reading the response and feeding it to *another* tool's filter.

The mirror image is `search_products` (RD-107). Its filter `name` forwards straight
upstream as a field name, so the set of usable filters is unguessable and *nothing but*
tier 1 will do: the whole vocabulary — the field list, the `value_type`/`op` each field
takes, the ships-from country codes, the comma separator for `between`/`in` — lives in
the `filters[]` item schema of its `body_schema`, which `tools.py` emits into
`inputSchema` verbatim. It is deliberately **not** an "Agent Reference" block in
`instructions`, and not a playbook either: a filter vocabulary is what an agent needs to
form *this* call, which is the definition of tier 1. Only the response-side contract
(card-shaped results, no total count, the paging ceiling) is tier 2.

Two conventions that section is written against, both load-bearing. **An enum goes in
the `description` unless the wire contract is genuinely closed** — `value_type` and `op`
carry a JSON `enum` because the upstream accepts exactly those tokens, while sortable
fields and filterable field names are listed in prose, because an `enum` narrower than
the API silently rejects valid calls. And **a filter field is only documentable once it
is confirmed against the upstream mapping**, per the phantom-filter gotcha below.

The server-wide index lives in `manifests/_server.json` — a manifest with no operations,
carrying only the tier-4 block. **It lists no tools.** Until RD-110 it had one line per
tool group, and every line repeated what `tools/list` already delivers with the tool's
own description. Removing the list made room for the second playbook's index line under
the 4000-character target. What stays is what no single tool can say: start with
`list_stores_api`, check `get_user_subscription` first, and the invariants. A client
that loads tools lazily sees only tool names until it searches. The names are
self-describing and the search matches descriptions, so the list was not needed there
either. A new tool goes into this text only when it adds a cross-tool rule, like the
four irreversible writes. Everything else is per-domain, and an **empty**
`instructions` is the normal case for a domain whose whole contract is tier 1/2
(`users.json`, `stores.json`, `store_quotes.json`). There is deliberately no non-empty
lint: requiring text per manifest would push filler into the most expensive channel.

### Business errors inside a 200

Some upstreams report a business rejection as HTTP 200 with an error code in the payload —
`ok` is `true`, `map_upstream_error` never fires, and an agent that branches on `ok`
reports success for a call that did nothing. An operation declares where to look and what
each code means, as data:

```json
"business_errors": {
  "paths": ["data.*.error.error_code"],
  "codes": { "PRODUCT_OOS": "This offer is out of stock. Pick a different offer." }
}
```

`paths` are dotted paths **into the upstream payload** (i.e. relative to the envelope's
`data`), where `*` fans out over a list's elements or a dict's values. They use the
upstream's **wire** spelling, confirmed against a live response — see the snake_case
gotcha below; `manifests/suppliers.json` (RD-95) is the reference, and its paths are
tested against recorded staging answers in `tests/mcp_server/data/scrapers_payload_samples.json`. A match publishes a
`business_error` list of `{code, message}` **beside** `data` — never inside it, so the
upstream payload stays verbatim and `dispatch.py` stays a pure forwarder. An operation
carrying this block must also say in its `notes` that `ok` is transport-level only — the
boot lint above enforces that, and that `paths` is non-empty.

This covers a rejection inside a **2xx** only. A business rejection that arrives as a
non-2xx is not deliverable to the model at all (see the Gotcha below), so don't describe
one in `notes` as something the caller will be able to read.

### Removing fields from a response: the `omit` block (RD-146)

**The policy.** `data` is the upstream payload as it was sent, **minus the fields an
operation's `omit` block names — and nothing else changes inside it.** Everything else
the server adds still goes *beside* `data` (`business_error`, `images`, `playbook`, and
now `omitted`). The dispatcher is still a pure forwarder: `dispatch.py` returns the
upstream JSON verbatim, and the removal is a transport step. That split is deliberate —
`identity.py` resolves the caller through the dispatcher and must see the whole record.

Until RD-146 there was no exception at all, and two kinds of answer made that untenable:
answers too big for a client to hold (`get_similar_products` returns a full product
document per result — 267 KB for one page on staging, mostly scraped image galleries),
and answers that carry credentials the model never needs (`intercom_user_jwt` on
`get_current_user`, the store tokens on `list_stores_api`). Neither upstream has a
parameter that asks for less, and waiting for one left the failure in place.

```json
"omit": [
  {
    "path": "results.*.description",
    "reason": "available_from_tool",
    "see": "get_product_by_id",
    "detail": "Supplier HTML, 10-30 KB per page of results on staging (RD-146)."
  }
]
```

The limits are the rule, not decoration — each one closes a way this turns into
per-operation response logic:

- **Remove named fields only; never "keep only these".** A keep-list silently drops
  every field the upstream adds later. A remove-list can drop only what someone chose.
- **Only these five reasons:** `duplicate`, `internal_detail`, `available_from_tool`
  (with `see` naming the tool that returns it), `credential`, and `protected` (RD-182):
  a field that has value outside AutoDS, to someone copying our catalog, and that the
  model does not need — our usage counts (`viewCount`), catalog-matching keys
  (UPC/EAN), the supplier's page URL. The user still sees it in the web app.
  "The answer is big" is not a reason on its own, and neither is "a scraper would like
  it": say which of the five the field is. `detail` carries the evidence — which
  answers showed it — for the reviewer.
- **A field the user needs to decide stays in a list tool, even if another tool also
  returns it** (RD-182). Removing it costs the agent one extra call per product. So
  `protected` is for fields neither the user nor the next tool in a chain needs: the
  supplier ids (`id_on_site` + `site_name`, TikTok `internal_id`, 1688 offer and
  variation ids) always stay, because `upload_products` and the sourcing tools take
  them. A tool whose `url` is removed tells the model to give the user the AutoDS
  `link` from the `images` block instead.
- **Remove after reading.** `apply_omit` runs after `detect_business_errors` and
  `extract_images`, so an error code or a picture is always detected on the full
  payload. No shipped tool depends on the order today (`get_similar_products` draws
  its grid from `img_url`, which it keeps), so
  `test_the_removal_runs_after_images_have_read_the_full_payload` pins it on a probe
  tool whose `images` block reads the field its `omit` block removes.
- **Say so.** The paths that matched go in `omitted` beside `data`, as
  `{path, reason, see?}`, and the tool's `notes` must say what is removed and where to
  get it (the boot lint checks for the word `omitted`). An operation without the
  block, and an answer where no path matched, keep a byte-identical envelope.
- **Prove each path on a recorded answer.** `tests/mcp_server/test_omit.py` runs every
  shipped block against `tests/mcp_server/data/omit_payload_samples.json` and fails on
  a path that matches nothing; for a `credential` it also checks the value appears
  nowhere in the result. A path taken from one answer is a guess — RD-146 asks for
  several real answers before a path is relied on. Credential values in the samples
  are fake, and must stay fake.
- **A credential path that removes nothing is reported at runtime.** The samples only
  prove the shape seen when they were recorded. If the upstream changes shape later
  (a list wrapped in `{results: [...]}`, a renamed key), a `credential` path matches
  nothing and the token reaches the client. So on a non-empty answer the transport
  writes an `omit_credential_unmatched` warning line and sends a Sentry event, both
  naming only the paths — never the payload, which is what holds the token. The
  answer still goes out. A size path that matches nothing is not reported: the
  answer is only bigger.
- **An upstream parameter still comes first.** Where one can do the job
  (`projection` on `list_products`), use it and do not add `omit`.

What the shipped blocks remove, and why, is in the `README.md` table under
**Removing fields from a response**. A tool that answers the **same upstream record** as
a tool that already has a block needs the same block: the RD-146 release check found
`set_store_quote_shipping_option` still sending the repeated `shipping_options` list
that `get_store_quote` had stopped sending. So before adding a block, find every
operation whose upstream answers with the same response model (in AutoDSApi, the
`response=` of each route's `api_schema`), not only the reads. `link_quoted_product`
looks like one and is not: it answers the product, not the store quote.

### Product images: the `images` block, the widgets, the base64 opt-in (RD-92)

Product photos arrive as CDN URLs buried in a response, so nobody ever sees a
picture. An operation declares where they are, as data, and the transport
publishes what it finds as an `images` field **beside** `data` — never inside it,
same rule and same reason as `business_error` and `playbook`:

```json
"images": {
  "item_path": "results",
  "image_paths": ["main_picture_url.url", "images.*.url", "variations.*.main_picture_url.url"],
  "per_item": 1, "max": 20,
  "label_path": "title", "id_path": "id",
  "widget": "product-grid", "base64": "off"
}
```

**Three decisions RD-92 left open, and how they landed.**

1. **Notation: `*`, not `[]`.** The ticket sketched `images[].url`; the landed
   paths speak the `*` wildcard `payload_paths` already implements, and
   `assert_images_usable` **rejects** a bracketed path so the decision cannot rot
   back into a second synonym. One notation across every manifest block was
   worth more than matching the sketch, and extending a module `business_errors`
   depends on is the larger blast radius.
2. **Ordered paths, first match wins per item** — not a union. A product carries
   several plausible image fields and they are not equally good; the manifest
   lists the best first and the fallbacks after it, and stopping at the first
   path that yields anything is what makes that ordering mean something.
   `original_image_url` is deliberately never listed: it is the un-edited
   original and would misrepresent what is actually listed.

   The paths are only as good as the payload they were written against, and the
   grids do **not** share one shape — `get_recommended_products` returns a
   singular `imgUrl` where the others return an `images` list. So a new or
   edited block needs a recorded sample of its own upstream response in
   `tests/mcp_server/data/images_payload_samples.json`; see the gotcha on a
   block that passes every lint and still addresses nothing.
3. **`base64` is three-valued, because the surfaces need three.** `"opt_in"`
   offers `include_images` defaulting off; `"off"` withholds the parameter
   entirely; `"default_on"` is reserved for the one shape where the *model* must
   judge the picture rather than the user choosing from a set.

**Two tools offer the base64 opt-in: `get_product_by_id` and
`search_1688_offers_by_image`.** The four discovery grids shipped with `"opt_in"` and were changed to `"off"`, which is a
decision worth not quietly reverting. Every one of them returns a *set the user
picks from* — the case the widget serves at zero vision tokens — so the flag
there mostly buys a model that sets it out of habit and pays ~1,620 vision
tokens, on that turn and on every turn after it, since the blocks stay in the
conversation. Judging a picture is a per-product act, so it lives on the
per-product read. `list_products` is `"off"` for a different reason (~51% of its
images are scraper-bucket originals with no small variant). The offer image search (RD-95) is the one grid that has it, and it is
`"opt_in"`, not `"default_on"`: its whole job is comparing pictures, so it is the
one set where the *model* may need to judge "is this really the same item?" — but
the common case is still the user picking an offer from the grid, which never
needs it, and a default-on flag would charge the vision tokens on every finished
search. `test_include_images_is_advertised_only_where_there_is_an_image_surface`
asserts the set, so a change here fails loudly rather than drifting.

**The two supplier grids (RD-95) are a picker, and neither links anywhere.** The
offer search draws one thumbnail per offer captioned with its title; the details
read draws the offer's **variations**, captioned with `attributes.*` — the first
attribute value, usually the colour — because that is what the user matches
against their own variations, and keyed by the `<offer>_<sku>` id the sourcing
request takes. A 1688 offer has no page in the AutoDS web app, so no route in
`product_links` fits and the cells are not clickable; the offer's `url` is in
`data`. The grid shows no price or score, which is why the search's `notes` tell
the agent to list the offers in text in the same order. 1688 images come from
`cbu01.alicdn.com`, inside the existing `alicdn` family: its `_220x220.jpg`
variant was measured working (~17 KB against ~110 KB), and the host is covered by
the `*.alicdn.com` CSP entry. The details read's `/img/ibank/` URLs also need the
widgets to send no Referer (RD-149, see the image-pipeline gotchas); release check
R17.3 is where both are confirmed rendering in a real host.

Whenever a tool's `base64` changes, its `notes` change with it: the sentence
telling the model to set `include_images` is a *phantom parameter* the moment
the schema stops offering it, which is the same class of bug as the phantom
filter fields above.

**`include_images` is synthetic and has to be in exactly two places.** It is
ours, not the upstream's. It is injected into the tool `inputSchema` — which is
also what `_build_validators` compiles from, and since mcp 2.x that validator is
the **only** schema gate on the call path, so injecting it into the client-facing
descriptor alone would get the call rejected before the dispatcher ran. And it
must never reach upstream, which `dispatch._build_request` already guarantees by
reading only declared parameters and `body`; that guarantee is passive, so
`test_image_base64.py` pins both halves.

**Decoding is bounded for the pod's sake, not the picture's.** The base64 path
is the only place this server does real CPU and memory work in the request
process — one uvicorn worker (no `--workers`), 1300m CPU, 3150Mi memory — so the
guards are about not evicting the process that serves everyone else. Six of
them, all load-bearing, all invisible when removed:

- **`draft()` before `load()`.** libjpeg decodes straight to a reduced size in
  the DCT domain, so the full-resolution buffer never exists. Measured, batch of
  20 6000×6000 JPEGs: 1452 ms / +1497 MB RSS before, 303 ms / no measurable
  growth after, byte-identical output. The ordering is the whole trick — convert
  or `load()` first and `thumbnail()`'s own internal draft has nothing left to
  save. Pinned by `test_a_batch_of_large_jpegs_never_materialises_a_full_size_buffer`,
  which runs a batch in a subprocess and reads its peak RSS, because nothing else
  can see the difference.
- **`MAX_DECODE_PIXELS` (25M), read *after* the draft.** `max_bytes` bounds the
  wire and RSS scales with *pixels*: a measured 6.17 MB JPEG was 10000×10000 and
  cost 383 MB to decode alone. Reading it after the draft is what keeps the cheap
  case cheap — a 6000×6000 JPEG reports the ~750 px frame it will decode to and
  passes, while a PNG of the same dimensions is refused, because that one really
  does allocate. Checking the published dimensions rejects both. A constant
  rather than a setting, same reasoning as the 20 × 252 cap — raising it by
  config is a way to OOM the pod, not to tune it.
- **A private `_DECODE_WORKERS` pool.** `_CONCURRENCY` bounds one *call*; nothing
  bounds how many calls opt in at once, so a per-call limit multiplies. It also
  keeps image work out of `asyncio.to_thread`'s default executor, which sizes
  itself from `os.cpu_count()` (the *node's* CPUs inside a container — measured
  32 against a 1300m quota) and is shared with the Mixpanel sends.
- **Streamed download.** Reading `.content` and then checking its length is a
  report, not a limit: the body is already resident. `max_bytes` now stops the
  transfer.
- **`_MAX_CONCURRENT_FETCHES`, a process-wide gate in front of the per-call
  `_CONCURRENCY`.** The decode pool's argument, applied to the bytes a download
  holds rather than the pixels a decode allocates: `_CONCURRENCY` bounds one
  call, and calls are what multiply. The decode pool makes it *worse* rather
  than better — with four decodes running, a finished download waits for a slot
  with its whole body resident, so buffers accumulate instead of turning over.
  Twelve × the 8 MB default is ~96 MB, sitting beside the decode footprint.
- **`deadline_seconds` (`IMAGE_FETCH_DEADLINE_SECONDS`), the only bound on
  elapsed time.** `image_fetch_timeout_seconds` is httpx's *per-operation*
  timeout and on a streamed body its read timeout restarts on every chunk, so a
  host trickling bytes never trips it and holds the tool call open until
  `max_bytes` — see the gotcha. The deadline is one *absolute* moment shared by
  every image in the call, not a per-image bound (twenty images each finishing
  just inside their own timeout is still twenty timeouts long), and it is
  applied per task so the images that did land are kept.

Pillow releases the GIL, so none of this blocks the event loop (measured p50
0.1 ms scheduling lag on one core) — the risk was always CPU quota and RSS, not
the loop.

**The 20 × 252 px cap is a correctness bound, not a tuning knob**, which is why
it is a constant and not a setting. RD-82 watched Claude Desktop keep 16 of 20
images, report "19 of 20", and describe a half-decoded JPEG as a different
product. Past the ceiling the client truncates *silently and wrongly*, so the cap
is ours to enforce — by resampling in `image_fetch`, never by trusting a CDN
rewrite to have produced a small variant (coverage is ~46% on `list_products`
and eBay's ladder tops out at 400 px).

**The `images` block duplicates URLs that are already in `data`, deliberately.**
Roughly 2 KB of text on a 20-item page. It buys one resolver and one rewrite
table instead of a second pair in JavaScript that would drift silently; a
self-describing payload the widget can find *by shape* (see the gotcha about the
unmeasured data channel); and, in the clients that render no widget at all, a
compact ordered list instead of the same URLs scattered through 40 KB of product
documents. It costs *text* tokens, is bounded by `max` however large the page is,
and does not touch the zero-vision-token claim the widget path rests on.

**Text placement, by tier.** `include_images` and its price are tier 1, on the
parameter. The rendering behaviour ("thumbnails where the client supports it;
the URLs are in the response either way") is tier 2, in each carrying
operation's `notes` — and the boot lint above requires the mention, in the same
spirit as the `ok` mention `business_errors` requires. `instructions` (tier 4)
gets **one** line in `manifests/_server.json` and nothing more.

**Each rendered product links to its page in the web app, and only the route
*name* is manifest data.** `product_links._ROUTES` is closed, and every row is
copied from `AutoDSTools/ui-platform-commons`'s `src/routePaths.ts`, which is
the app's single source for these:

| Route | Path | Tool |
|---|---|---|
| `store_draft` | `/upload/{id}&1` | `list_products`, `product_status: 1` |
| `store_product` | `/products/{id}&2` | `list_products`, `product_status: 2` |
| `hand_picked_product` | `/marketplace/hand-picked-products/{id}` | `get_winning_products` |
| `marketplace_product` | `/marketplace/all-products/{id}` | `search_products`, `get_similar_products`, `get_recommended_products`, `get_product_by_id` |
| `tiktok_analytics_product` | `/marketplace/tiktok-analytics/{id}/{internal_id}` | `get_tiktok_products`, `get_tiktok_product_details` |

The TikTok Analytics page (RD-69) is the one route that takes **two** ids: the row's
32-hex `id`, then its 19-digit `internal_id`, which is how the app's own table opens
it. The second id comes from the link entry's `internal_id_path`, and a missing one
means no link — the page reads its videos by the internal id, so half a path opens a
page that says the product has no videos.

Two of those are not what they look like, and both are in the Gotchas below: a
store product's page takes the status *in the path*, and the catalogue page is
`all-products`. Trending products (`/marketplace/trending-products/{id}`) are
deliberately absent — they come from ads-spy and no tool returns them, so a row
would be config nothing can reach. The host comes from
`settings.app_base_url`, keyed on `MCP_ENV` (prod → `platform.autods.com`,
everything else → `v2-staging.autods.com`) with `AUTODS_APP_BASE_URL` as an
override — a deploy that says nothing about links must still link to its own
environment, because a staging widget pointing into production resolves, loads,
and shows someone else's catalogue.

Four rules that each exist to prevent a link that *looks* like it works:

- **The gate reads the request, not the response.** `list_products` answers for
  drafts or active products according to `product_status` in the body, and the
  payload carries nothing that distinguishes them — which is why
  `extract_images` takes `arguments` at all. Only 1 and 2 are linked; ended,
  untracked, scheduled and pre-draft carry no link, since the app has no page
  that lists one product of theirs.
- **Links are ordered and the first matching gate wins**, same as
  `image_paths`. An ungated entry therefore has to be last, and a lint enforces
  it — otherwise every entry after it is unreachable while looking configured.
- **A store route's path carries its own status, and the gate must agree with
  it.** `/upload/{id}&1` is the draft page whatever selects it, so pairing
  `store_draft` with `product_status: 2` sends every active product to a page
  holding a different one — and leaving such a route ungated sends every status
  to one page. Both still open the app. `_Route.status` names the number already
  written in the path so `assert_images_usable` can compare the two; it is not a
  second place to configure anything, and a research route leaves it unset
  because those pages take any product.
- **Anything missing means no link**: no id, no host, a gate that does not
  match, a route the table does not serve. Never a URL with a hole in it. A
  half-built link still opens, lands somewhere plausible, and tells the user
  their product is gone.
- **The link is built once, in Python, and published per item** — not as a
  template the widget or the model fills in. The clients that render no widget
  get an openable URL, and no route is ever assembled in JavaScript.

`test_every_shipped_link_builds_a_url_against_its_own_payload` runs each shipped
link against that operation's recorded payload sample, for the same reason the
`images` block has one: a link whose `id_path` addresses a field the payload
does not carry produces a grid that renders perfectly and is simply not
clickable, which reads as "not implemented here" rather than as a bug.

**Opening that link is a chain, because nothing has measured whether a host
allows it.** RD-82 captured `openLinks` in `hostCapabilities` and never called
it; RD-97 called tools and messages and never a link. So `product_grid.html`
tries `window.open` (which returns null, silently, when the sandbox omits
`allow-popups`), then the host's `ui/open-link` if `openLinks` was advertised
— treating an error *or no answer at all* as a fall-through, since the method
name is a reading of the spec and RD-97 watched two advertised capabilities
behave differently from their declaration — and finally prints the URL as
selectable text. Keep all three: the first two are the ones that might not
exist, and the third is what stops a blocked link from being a dead click.

**The widgets are read-only by construction.** No `tools/call`, no `ui/message`,
no `ui/update-model-context` — `test_widgets.py` asserts their absence from the
served assets. RD-97 measured the direct `tools/call` path as *invisible to the
model*: six calls executed, and afterwards the model insisted none had run and
would not invent a marker. For a write that means the user retries and
duplicates. If an action is ever added, it goes through `ui/message` (a composer
prefill the user sends, which the model then owns) and the arguments are staged
server-side rather than relayed — see the argument-relay gotcha.

### Polling conventions for async operations (RD-91)

Several upstream operations accept work and finish it later; the web app watches them
over Pusher/SSE and this server has **no push channel**, so each becomes a polling
loop the agent drives — one tool call per attempt, one model turn per call. The
decision is **thin tools plus documented agent-side polling**: no per-operation
dispatcher timeout, no server-side blocking wait, nothing in `dispatch.py`. The
documentation *is* the feature, which makes an undelivered number the whole bug.

The cadence is stated as numbers, never as "poll periodically" (which produces either
one poll or forty): **first poll ~10s** after the write, **then every ~15s**, ceiling
**10 attempts (~2.5 min)**, then report what is unfinished rather than polling on. The
ceiling is the *attempt count* and the duration is derived from it (10 s + 9 × 15 s), so
the two move together — a second, independent time bound is either wrong or redundant,
and `test_no_channel_ships_a_superseded_ceiling` keeps the retired one out. For
the scraper tools, `full_scrape=true` on the **first attempt only** — which is exactly
what the frontend hook does. The browser's own 3 s / 120 s cadence is retired in
documentation: a tool round-trip is already seconds, so a 3 s loop spends the
conversation re-reading the same unfinished job.

By tier: the numbers belong in the polling tool's `notes` (tier 2) and the playbook
`body` (tier 3), with **one** clause in `instructions` (tier 4) and nothing in tier 1.
`get_bulk_action_items` + `product_import` are the reference implementation;
`list_store_quotes` (RD-93) is the second polling tool and was written against them;
the two supplier scans (RD-95) are the third and fourth, and they differ in one way worth
knowing: the poll is the *same* call repeated, with `full_scrape: true` on the first
attempt only — which is why that rule sits on the `full_scrape` parameter (tier 1) as
well as in `notes`. A new polling tool should read like them, and
`tests/mcp_server/test_polling_conventions.py` asserts the numbers arrive at a client
on all three channels (and that no channel disagrees).

`docs/polling-conventions.md` is the single source for the cadence, the two completion
state machines (bulk action; store quote `new → in_progress → ready → linked` /
`cannot_be_sourced`), the scrapers' three-state read, and the rate-limit arithmetic
behind them. Write against that file rather than re-deriving the numbers.

### Playbooks: multi-tool chains (RD-100)

Some goals need several tools in order, and the chain is invisible from any single tool
descriptor — an agent that stops after step 2 of 3 leaves work that looks done. A
**playbook** is one such chain, declared as data in `manifests/playbooks/*.json` and
loaded by its own loader (`manifests/playbooks.py`). `load_manifests` globs `*.json`
**non-recursively**, so the subdirectory is skipped for free; a sibling
`manifests/playbooks.json` would instead be parsed as a manifest and rejected on the
missing `server_name`.

"Playbook", not "workflow": *workflow* implies the server executes something, and it
collides with MCP's experimental tasks primitive.

**Four things are derived, never authored** — each of them would otherwise drift the
moment a chain is renumbered or an operation joins a second chain:

- `step`/`of` come from list position (the models have no such fields);
- the default successor is the next step — author `then` only at a branch;
- the `operation_id → [step]` index is built by the registry, so one operation can
  participate in several playbooks;
- every string a client sees is rendered from the same file.

**`on_failure` is chain consequence, not an error catalogue.** Transport errors
(`errors.py`), in-payload business errors (`business_errors`) and async end-states
(`notes`) are each already delivered at the moment they happen by machinery that owns
them; restating any of it in a playbook creates a second source that drifts and arrives
at the wrong time. What nothing else owns is "did the write land, and is retrying safe?"
— which is why the fields are only ones that hold regardless of *which* error arrived
(`idempotent`, `left_behind`, `verify_with`, `then`, `ask_user`). Don't add a per-step
list of possible errors. `ask_user` is a rare flag, not a default: hosts already gate a
`destructiveHint` tool behind their own prompt, so reserve it for steps where the *retry*
is the risk.

Six boot lints, all fatal, all with a rejection test in `tests/mcp_server/test_playbooks.py`:

1. every `operation_id` / `entry_operation` / `requires[].from_operation` / `then[]` /
   `on_failure.verify_with.operation_id` resolves to a registered operation;
2. `requires[].param` resolves to a declared parameter or `body_schema` property of its
   own step's operation (which is why `requires` is structured, not prose — prose can't
   be linted);
3. the chain's own graph: playbook names unique; no operation twice within one playbook
   (steps are addressed by `operation_id`, so a repeat has no identity to point at — it
   belongs in a second playbook or behind a schema change, not in the same list);
   **`entry_operation` and every `then[]` entry name a step of this playbook**; every
   step reachable from the entry;
4. a non-final step whose operation is `destructiveHint: true` must carry
   `incomplete_alone`;
5. a `destructiveHint` step with `on_failure.idempotent: false` must declare
   `verify_with`, and that operation must be `readOnlyHint: true`. Note the *obvious*
   verification tool is often the wrong one: polling a bulk job needs an id a failed
   write never returned, so verification goes through a list/read operation;
6. every rendered string fits its channel — `body` ≤ 6000, envelope hint ≤ 200
   (serialized, compact), failure tail ≤ 320, description tail ≤ 120. The specific
   rendering is checked per file; the description tail and the merged failure tail are
   checked over the *merged index*, since an operation joining a second chain changes
   them without either file mentioning the other. There is deliberately no merged
   envelope-hint check: the tail carries the same names under a tighter cap, so it always
   overruns first (pinned by `test_the_tail_cap_subsumes_the_merged_hint_cap`).

Two playbooks ship. `product_import` is the RD-100 pilot. `tiktok_to_sourced_product`
(RD-110) is the chain RD-88 exists for: `get_tiktok_products` → `upload_products` →
`get_bulk_action_items` → `list_products` → `search_1688_offers_by_image` →
`get_1688_product_details` → `create_1688_sourcing_request` → `list_store_quotes`. Four
things about it a later edit must keep:

- **Step 3 is the bulk poll, not `find_product_by_buy_id`.** The lookup cannot see an
  import that ended at 99, so it would read "not yet" to the ceiling and lose the
  failure reason. It appears only as step 2's `verify_with`, for the case where
  `upload_products` returned no `bulk_action.id`.
- **`linked` is not the end.** The last check is a `list_products` read of each
  variation's `active_buy_item.item_id_on_site` (RD-94: `linked` is set even when a
  pairing matched nothing). It lives in `done_when` and the body, not as a ninth step:
  lint 3 forbids `list_products` twice, and step 4 is where the images and the
  variation ids come from. Don't drop step 4 to make room.
- **`ask_user` is set on exactly two steps**: 2 (a blind retry duplicates a live
  listing) and 7 (a blind retry may charge a second credit).
  `test_the_sourcing_chain_declares_its_two_risky_writes` pins that.
- **`incomplete_alone` has about 40 characters here, not 200.** The envelope hint cap is
  measured over the whole serialized hint, and this chain's long name appears in it
  twice, so most of the 200 is already used. The lint names the step that overruns.

`then[]` appears in both lint 1 and lint 3 on purpose, because the references a playbook
makes do not share one domain. `requires[].from_operation` and `on_failure.verify_with`
point *outside* the chain by design — the pilot's step 1 takes `store_ids` from
`list_stores_api`, which everything uses and which is deliberately not a step — so all
that can be asked of them is that the operation is registered (lint 1). `entry_operation`
and `then[]` must resolve *within* the playbook, and lint 3 is where that is enforced.
A `then` naming a registered non-step used to pass everything: the step stopped counting
as final, so the client got a hint whose `next` recommended a tool the chain never
contains (a destructive publish, in the case that surfaced it) and which read "step 3 of
3, next: …". Only one shape was caught, by accident — a dangling successor that *replaces*
a valid one orphans the chain and trips reachability, while one added *beside* a valid one
was invisible.

### An operation in several chains gets a vaguer hint, never a guessed one

One operation can be a step of several playbooks — `upload_products` is step 1 of the
plain import and a middle step of the sourcing chain. Nothing in a request says which
chain the caller is following, and the transport is stateless, so there is no session
that could have remembered. Both result-carried hints therefore give the specific step
**only** when the operation belongs to exactly one chain:

- **success hint** — with several candidates it drops to `{in: [names],
  step_depends_on_chain: true, runbook: …}` and asserts nothing else. Only chains with
  work left are named.
- **failure tail** — merged rather than dropped, because it is the half that prevents a
  duplicated write. Every clause that holds in *all* candidates survives (and the
  cautious reading wins: "not idempotent" if any chain says so, `ask_user` if any chain
  sets it); `then` is chain-scoped and becomes a `get_playbook` pointer. A candidate that
  declares no `on_failure` contributes nothing — a missing declaration is not evidence
  that retrying is safe — but is still named.

Since RD-110 this runs on the committed files: `upload_products`, `get_bulk_action_items`
and `list_products` are steps of both chains. `list_products` is the last step of
`product_import`, so its hint names only the sourcing chain. **The two files word
`upload_products`' `verify_with` the same on purpose.** The merged tail keeps a
`verify_with` only when every chain states the identical `(operation_id, how)` pair, so
if one file rewords `how`, the merged tail silently loses the clause that stops a
duplicated upload. `test_the_shared_committed_steps_merge_their_failure_tails` pins the
clause. The merged tail is capped at 320 characters and also carries both chain names,
so a longer shared `left_behind` or `how` may not boot; shorten the text rather than
raising the cap.

Taking `steps_for(op)[0]` and stating its step number and `incomplete_alone` as fact is
the tempting alternative and it is a confident lie: an agent in the sourcing chain would
be told "nothing is in the store yet" when the truth for its chain is "listed at cost
with no supplier attached" — the exact outcome playbooks exist to prevent. A pointer
costs one extra call.

**Delivery is split across three channels by when the text is needed**, and that split
is the design, not an optimisation:

| Channel | When it arrives | What it carries |
|---|---|---|
| `get_playbook` tool | on request | the whole runbook — zero tokens until an agent enters the flow |
| result envelope / `isError` text | per call | the per-step nudge, in context right after step N |
| tool `description` tail | every turn | one bounded pointer, ≤ 120 chars, no step bodies |
| `instructions` | every turn | one generated index line per chain |

`get_playbook` is a **tool**, not only a resource: tools are the one primitive every host
exposes to the model, and its `name` **enum is the index** — `inputSchema` is the most
reliably delivered channel there is, so the list of chains reaches the model even in a
client that drops `instructions` entirely. Playbooks are *also* mirrored as
`autods://playbook/<name>` resources (`text/markdown`); that mirror is what declares the
`resources` capability, so RD-92 registers more URIs rather than declaring it again.

### The local-handler seam

`get_playbook` is the first operation this server answers itself. An operation declares
`handler: "playbook"` instead of `base_url_key`; `call_tool` branches to a small **closed**
handler registry *after* the rate limiter, the analytics event and argument validation, and
*before* `dispatch` — so a local operation is metered, tracked, validated and audited
exactly like a forwarded one, and returns the same `{operation_id, status, ok, data}`
envelope. Keep it that way: moving the branch earlier would create an unmetered path, and a
bare markdown `TextContent` instead of the envelope would make a local tool observably
different from every other tool for no gain (a model reads `\n`-escaped markdown fine).

### Keep descriptions implementation-agnostic

`instructions`, `notes`, `summary`, and `description` strings ship to MCP clients as the
text the model reads — so they are public. Describe the **observable contract** (sync vs
async, what to poll, input format, output shape), never **how AutoDS is built**.

Do not name internal frameworks, datastores, services, or symbols. In particular:

- ❌ "fires a Celery task" / the task function name → ✅ "starts an asynchronous bulk job"
- ❌ "queries MongoDB" / "ProductsResearch service (Elasticsearch + MongoDB)" → ✅ "queries
  products by filter" / "the product-research catalog"
- ❌ "MongoDB ObjectId" / "`id` maps to `_id` upstream and casts to ObjectId" → ✅ "24-character
  hex id string" / "filter by `id` with value_type `object_id`"

Keep the parts the caller genuinely needs (id format, how to filter, async-then-poll
semantics); drop only the implementation framing. The `value_type: "objectId"` enum value
in a `body_schema` is part of the wire contract — that stays. See `users.json` for the same
instinct applied to a response payload (internal fields told to clients as "do not surface").

## Python conventions

- Do **not** use `from __future__ import annotations`.
- Keep imports at module level. Function-level (local) imports are tolerated
  only when required by code logic (e.g. breaking a circular import, or an
  optional/heavy dependency that must be lazily loaded).

## Versioning

The `__version__` lives in `src/autods_mcp_server/__init__.py` and is the only
place it is edited: `pyproject.toml` declares `dynamic = ["version"]` and
hatchling reads that literal (`[tool.hatch.version]`), so the package metadata,
the FastAPI `version=`, and the Sentry release tag all move together. Don't add
a `version =` back to `pyproject.toml` — that's what drifted before.

Bump it on every commit:

- **Patch** (`x.y.Z`) — fixes, logging, analytics, and other technical changes.
- **Minor** (`x.Y.0`) — new business logic, or new endpoints added in manifests.

Bringing back a tool or a feature that was removed before (for example, a revert
of its removal commit) is a **patch** bump, not a minor one. The tool existed
before, so nothing new is added.

Amending a commit that already bumped the version does **not** require a
further bump.

## Keeping docs in sync

`CLAUDE.md` (this file) and `README.md` are hand-maintained and drift silently —
nothing lints them. Treat them as part of the change, not an afterthought: a
feature isn't done until the docs describe it. Before finishing a change, run
this checklist and update whatever it touches **in the same commit**:

| If the change… | Update |
|---|---|
| adds/renames/removes a top-level module in `src/autods_mcp_server/` | the **Architecture → Module map** in this file |
| adds a new env var (new `validation_alias` in `settings.py`) | the **Configuration** table *and* narrative in `README.md`, and `.env.example` |
| adds or changes a user-facing feature (analytics, Sentry, a new transport behavior, …) | the relevant `README.md` section (narrative) *and* a **Conventions** bullet here, under the matching subheading, if it carries an invariant a future editor must not break |
| adds/changes a manifest tool, `base_url_key`, or a boot-time lint (D5) | the **Tools are data** section here *and* the **Manifests** section in `README.md` |
| adds or removes a manifest **operation** | all three hand-maintained tool inventories — `tests/mcp_server/test_loader.py`, `tests/mcp_server/test_transport.py`, and `tests/e2e/test_staging_smoke.py` (opt-in, so nothing fails if you skip it) — see the `operations_count` gotcha. **C3** of `docs/release-checks.md` needs no edit: `tests/e2e/test_release_checks_c.py` derives that set from the manifests |
| changes a command, workflow, or convention (lint/test/run, commit format, Python rules) | the corresponding section here |
| fixes a bug or incident whose root cause was non-obvious, or adds a guard/workaround that looks removable but isn't | a **Gotchas & hard-won lessons** bullet here, under the matching subheading (and a **Troubleshooting** entry in `README.md` if an operator/client would hit the symptom) |
| adds a tool, changes what a client observably gets back, or fixes a bug that reached a released build | a check in `docs/release-checks.md` (the post-release agent-driven checklist) phrased as the symptom a *user* would see |
| adds a tool that has to be polled, or changes the cadence / a completion state machine | `docs/polling-conventions.md` (the numbers live there **once**), plus the `notes` and playbook `body` that state them, plus the delivery test |
| adds a fixture the checklist needs (a store, an entitlement, a supplier id) or a step that makes an agent stop and ask mid-run | a check in section `P` of `docs/release-checks.md`, or a rule that lets the run continue with a `skipped` |
| adds a `ui://` widget, an `images` block, or a CDN host family | the **Product images** section here; a widget also needs a fixture row in `tests/mcp_server/data/cdn_rewrite_sample.tsv` if it brought a host family, and a check in `docs/release-checks.md` — a widget is the one surface whose failure is *invisible* to every test we can run in CI (nothing here renders HTML in a host's sandbox) |
| adds or changes an `omit` block | a recorded answer in `tests/mcp_server/data/omit_payload_samples.json` (fake values for a credential), the tool's `notes`, the table under **Removing fields from a response** in `README.md`, and the tool's check in `docs/release-checks.md` |
| adds an upstream, a stateful dependency, a deployed process or an exposed API surface — or changes deployment / ownership metadata | `catalog-info.yaml`, per the trigger list in **Service Descriptor** below (most changes are *not* triggers — read the list, don't guess) |

Rule of thumb: if you added an invariant a reviewer would flag if broken (a
secret that must not leak, a fail-open path, a stateless-transport assumption),
it belongs in **Conventions** here so it survives the next edit. If you added
something an *operator* or *client* needs to know (an env var, a feature, an
endpoint), it belongs in `README.md`. Most features touch both. When one file
points at the other (e.g. "see `README.md` for the env-var reference"), keep
that pointer honest — don't let it promise information the target doesn't hold.

Expand **Gotchas & hard-won lessons** whenever a change cost real debugging time
or came from an incident — a fix whose root cause was surprising, or a guard that
a future editor would plausibly "clean up" and thereby reintroduce the bug (the
Sentry `max_request_body_size="never"` line is the canonical example). Conventions
states the rule to follow; a Gotcha explains the *failure mode* and why the guard
exists, so the two complement each other — a load-bearing guard often deserves
both. Write the bullet so it names the symptom, the root cause, and the
consequence of undoing the guard.

Both sections are grouped under `###` subheadings, purely so they can be read a
part at a time. Put a new bullet under the subheading that already covers its
surface rather than at the end of the section, and add a subheading only for a
surface that has no home yet — a heading per bullet defeats the point. When the
same lesson belongs in both sections, state the rule in **Conventions** and the
failure mode in **Gotchas**, and have each point at the other; don't tell the
whole story twice.

## Service Descriptor (`catalog-info.yaml`)

Backstage is the org's software catalog and developer portal, at
[backstage.autods.com](https://backstage.autods.com). It builds this service's entity —
[`component:autods-mcp-public`](https://backstage.autods.com/catalog/default/component/autods-mcp-public):
its owner, its links, its Kubernetes tab, and every edge to the services and
infrastructure it reaches — from `catalog-info.yaml` at this repo root, and from nothing
else. That file is the whole of the descriptor; discovery addresses only that path.
Nothing breaks at runtime when it drifts. The graph just quietly starts lying.

- The conventions it follows are org-wide and live in
  [`AutoDSTools/backstage` → `CONVENTIONS.md`](https://github.com/AutoDSTools/backstage/blob/main/CONVENTIONS.md);
  the `§` numbers in the descriptor's comments point there. Read the rule at the source
  rather than paraphrasing it into this repo — a local copy drifts from the original and
  doubles the work of changing it.
- The file's header comments carry the current model and the reasoning behind each
  boundary, **including what is deliberately absent** — no System, no API entity for the
  MCP surface, no `kind: Resource` of our own. Read them before editing: they say *what*
  to edit, the triggers below say *when*.
- Update the descriptor as part of the same change that invalidates it, never left to a
  follow-up.
- Declare only what this repository owns. Other AutoDS services and shared infrastructure
  — Cognito, the Redis cluster, every upstream this server forwards to — are declared
  once, centrally, in
  [`catalog/shared-infrastructure.yaml`](https://github.com/AutoDSTools/backstage/blob/main/catalog/shared-infrastructure.yaml)
  and
  [`catalog/pending-services.yaml`](https://github.com/AutoDSTools/backstage/blob/main/catalog/pending-services.yaml),
  or in the owning repository's own descriptor. Entity names are globally unique, so a
  second declaration produces a `conflicting entityRef` and one copy is silently ignored.
  Third-party APIs are the one exception, namespaced per caller (§ 2).
- The descriptor describes the service, not its deployment (§ 5). Hostnames and ports,
  env-var and helm-values names, URL paths, replica counts, cron schedules, logical
  database numbers, and anything that differs between staging and prod stay out of it —
  out of the descriptions *and* out of the comments. Each of those is owned by a file that
  changes on its own schedule, so a copy in the descriptor rots and nothing reports it.
  That detail belongs here, in `README.md`, or in the values files that own it.
- **Two branch facts, both counter-intuitive here.** Backstage reads `main` or `master`
  and never a development trunk (§ 10), while this repository's default branch is
  `develop`. So (a) `backstage.io/source-location` names `master` — do not "correct" it to
  the default branch; and (b) a descriptor edit reaches the catalog only once a release
  carries it to `master`, so the entity page keeps showing the old model until then. That
  lag is not a broken descriptor.

### When an update is required

- **A new upstream service.** A new `base_url_key` in `settings.py`, with the manifests
  that forward to it — a second AutoDS service this server calls. It gets a `consumesApis`
  entry for that service's API entity and a `dependsOn` entry for its Component. A new
  *operation* against an upstream already declared is **not** a trigger, however many you
  add and however new the manifest file holding them is: the edge already exists, and the
  graph models services, not tools. The boundary both ways — the upstream is the trigger,
  the operation on it is not.
- **A new stateful dependency.** A store, cache, broker or identity provider this server
  opens a connection to. Resolve which kind it is before declaring anything: *shared* goes
  in the central file under devops and is referenced from `dependsOn`; *owned outright by
  this service* is a `kind: Resource` here. A hostname in the deploy repo's values proves
  nothing until you resolve it and grep the other repos' `values-prod.yaml` for the same
  address — every store this server reaches turned out to be shared, and descriptors
  across the org got this wrong in the same direction. The boundary both ways: the Redis
  *cluster* is a dependency; the logical database, key prefix or bucket path this server
  holds on it is not, and never appears in the file at all (§ 3, § 5). A `pyproject.toml`
  package is not a dependency either.
- **A new deployed process.** A second entrypoint with its own Deployment, CronJob or helm
  release in `AutoDSTools/autods-mcp-deploy`. The test is failure isolation: can it fail,
  scale or roll back on its own? Then it earns a Component of its own — and a second
  Component means the descriptor also needs the System that § 4 has so far said no to. The
  nginx sidecar does not qualify: it is a second container in the same pod. Neither does
  new code inside the process that already runs — a route, a middleware, a background task.
- **A new API surface exposed.** A second protocol or server process that others call.
  That gets a `kind: API` in `providesApis`, and it reopens the "no API entity" decision
  recorded in the descriptor's header. Adding a tool, a playbook, a resource URI or an
  OAuth discovery route does not: all of them are the same surface the header already
  reasons about.
- **A direct call to a third-party vendor** — code here that calls a vendor's own HTTP API,
  as distinct from forwarding a caller's token to an AutoDS upstream. That gets its own
  `kind: API` entity named `autods-mcp-public-<vendor>-api` plus a `consumesApis` entry
  (§ 2: the prefix is per calling repository, and another repo's unprefixed vendor entity
  is theirs, never something to reference). `autods-mcp-public-mixpanel-api` is the worked
  example in the descriptor — copy its shape, including the stub `spec.definition`.
  Self-hosted Sentry does *not* qualify: it is our own infrastructure, not a vendor API,
  and the descriptor says why.
- **Deployment or ownership metadata changes.** A changed namespace, a chart renamed in
  `autods-mcp-deploy`, a different Sentry project, a change of owning squad → the
  `backstage.io/*` and `sentry.io/*` annotations and `spec.owner`. Note
  `backstage.io/kubernetes-id` is the *chart* name (`autods-mcp`), not the entity name.
- **Not triggers, and churn is as harmful as drift** — editing the descriptor for a change
  that does not alter the graph teaches reviewers to skim it: a new manifest operation,
  manifest file or playbook against an upstream already declared; tool `description` /
  `notes` / `instructions` text; a new env var or setting; a `pyproject.toml` / `uv.lock`
  bump; replica counts, HPA bounds or resource limits; a Redis key prefix or logical
  database change; a new test; the version bump every commit carries. The descriptor models
  none of them.

### Easy to get wrong

- **Nothing in this repository validates the descriptor — not even its syntax.** ruff is
  Python-only, pytest never opens the file, and the manifest boot lints do not know it
  exists. So resolve every entity name in it against its source, as a step rather than a
  caution: the catalog files in `AutoDSTools/backstage`, or the live instance through the
  Backstage MCP server — never from memory. Report the result on the pull request (§ 9).
  That same lookup answers § 3's owned-vs-shared question before a Resource is declared
  twice under two names.
- **Dangling references never fail.** Ingestion succeeds, the entity materialises, and the
  edge draws to nothing behind a soft warning, so a typo or a name nobody declares survives
  indefinitely. This is exactly how the descriptor went the whole life of the entity with
  the ProductsResearch edge missing and a comment promising to add it, with nothing
  anywhere reporting either (RD-111).
- **A kind outside the allow-list is discarded in silence** (§ 10) — no error in the pull
  request, in the file or on the entity page. Check the instance's `catalog.rules` before
  introducing a kind this catalog does not already use.
- **The entity name is not the chart name and must not be "fixed" to match.** The entity is
  `autods-mcp-public`; the chart, the image and every workload it renders are `autods-mcp`.
  Renaming the entity breaks every consumer's edge silently.
- **The org code-review checklist reads `AGENTS.md` § "Service Descriptor".** This
  repository has no `AGENTS.md` and carries that section here instead — point a reviewer at
  this section when the checklist comes up empty, rather than concluding no rule applies.
- A broken descriptor surfaces on Backstage's next refresh, under **Settings → Locations**.
  Discovery runs roughly every half hour, so it is neither immediate nor precisely
  predictable — and for this repository it only runs against `master` at all.

## Commit message format

Commits are multiline: a subject line, a blank line, then a body.

**Subject line:**

```
<JIRA-KEY> :: <Short description> :: [Task URL](https://autods.atlassian.net/browse/<JIRA-KEY>)
```

- `<JIRA-KEY>` is the ticket, e.g. `RD-55`. Segments are separated by ` :: `
  (space-colon-colon-space), and the line ends with ` ::` or the Task URL.
- The `[Task URL](...)` may sit on the subject line, or be moved to the first
  line of the body instead (in which case the subject just ends with ` ::`).

**Body:**

- Explains *what* changed and *why*. A short commit gets a sentence; otherwise
  use a plain bullet-point list of the changes.
- End with the `Co-Authored-By:` trailer when an agent contributed.

Example:

```
RD-50 :: Logging cleanup ::

[Task URL](https://autods.atlassian.net/browse/RD-50)
* Including cognito username into log entries.
* Excluding log entries from third-party libraries.
* Suppressing "/health" log calls.
```

> Note: some early commits group the body into labelled sections (e.g.
> `F0 — ...`, `E2 — ...`). That was specific to the initial phased
> implementation tickets; for a normal ticket, just use a bullet-point list.

## Conventions

The rules a change must not break. The *failure mode* behind a rule — what went wrong
and why the guard exists — is in **Gotchas & hard-won lessons** below; a load-bearing
guard often has an entry in both. The subheadings are for navigation only; nothing
reads them.

### Errors, audit log and rate limits

- **Error mapping** (`errors.py`): upstream `401 → unauthenticated`, `403 → forbidden`,
  other `4xx → upstream_client_error` (detail sanitized for leak markers), `5xx →
  upstream_error` (generic message to the client; full detail logged server-side only).
- **Audit logging**: each tool call emits exactly one structured `tool_call` line
  (`request_id`, `user_sub`, `tool_name`, `op_id`, `upstream_url`, `upstream_status`,
  `latency_ms`, `error_type`). Never log request/response bodies.
- **Rate limiting**: two per-`user.sub` token buckets (60/min, 1000/hour by default) in
  `call_tool`; Redis-backed via an atomic Lua script that mirrors `evaluate_buckets()`,
  fails open on Redis outage, falls back to in-process locally. **The buckets stay
  shared across all operations** (RD-91): a `readOnlyHint` exemption was considered and
  rejected, because polls are precisely the calls a runaway loop makes, so exempting
  them removes the only limit that would ever notice. Reviewed against the documented
  cadence — one flow draws 4 polls/min, ~12–14 calls end to end, so 60/min binds at
  ~10 concurrent flows and 1000/hour at ~70 flows — see `docs/polling-conventions.md`.
  Revisit only on a real `error_type=rate_limited` for a legitimate session.
### Manifest text and the transport

- **Manifest text is tiered by required reliability, not by convenience** (RD-90): tier 1
  `inputSchema` → tier 2 `description`/`notes` → tier 3 playbook → tier 4 `instructions`
  (see **Tools are data**). `instructions` is an index with a hard 6000-char boot lint
  because it rides the client's system prompt on every turn and sits in the cached prefix;
  moving a long enum table back into it is a regression even though nothing about the call
  breaks. Empty per-manifest `instructions` is legitimate — don't add a non-empty lint.
- **"Enums are integers" has exactly two exceptions, and the index names both** (RD-93,
  RD-69). The store-quote statuses (`new`, `in_progress`, `ready`, `linked`,
  `cannot_be_sourced`), the `QuoteStatus` on a version, and `sourcing_supplier` are
  lowercase **strings** on the wire — they are SQL enums, not the integer enums every
  other AutoDS surface uses. The TikTok Analytics tools are the second: their
  `sort_field`, `sort_order` and `product_status` are string enums of the
  ProductsResearch controller (`available`, `desc`, `gmv_7d`, …).
  A server-wide invariant with an unmarked exception is worse than no invariant, so
  `_server.json` carries the exception clause and each tool lists the values.
  A new tool with string enums joins that clause; don't let it ship unmarked.
  The integer-enum boot lint is unaffected: it matches on *property name* in a
  `body_schema`, and these values are filter operands, not a property called `status`.
  Keep it that way — a body property literally named `status` in a store-quote manifest
  would fail the lint for the wrong reason.
- **A destructive operation sets both hints and says in `notes` what cannot be undone**
  (RD-98). D5 accepts one hint, so the lint cannot catch a `destructiveHint` that was
  simply left out — and without it no client asks the user anything. The rules, and the
  four operations this applies to, are in **Tools are data → Destructive operations**;
  there is no "first destructive tool" here to claim.
- **A tool that spends money says the price on its own descriptor, and the hint does not
  say it for you** (RD-94). `create_1688_sourcing_request` and `request_manual_sourcing`
  each charge a non-refundable auto-order credit, and both carry `destructiveHint: true`
  — but a host prompt says "this tool is destructive" and never what it costs, so the
  `notes` are still the only place the user can learn the price before agreeing. The
  price, the non-refundability and the fact that the request cannot be cancelled are in
  the first paragraph of both, and `test_both_credit_spending_writes_state_the_price`
  keeps them there. Don't move that sentence down the notes to make room: a model reads
  the opening of a description far more reliably than its middle, and this is the one
  sentence whose absence costs the user money.
- **Set the hint from what the call does, not from what the ticket says it does**
  (RD-94). RD-94 specified `destructiveHint: false` on `request_manual_sourcing` because
  it believed the request was free; the upstream charges the same credit as the 1688
  trigger through the same manager method. The annotation follows the charge. Two
  readings worth keeping: an acceptance criterion resting on a fact the implementation
  disproves is a finding, not a constraint — correct the ticket rather than the code;
  and a tool that charges only *sometimes* (here, only when the product has no existing
  quote and no orders) is annotated as though it always does, because an annotation that
  is right on average is wrong exactly when it matters.
- **A write with no idempotency key documents the read that establishes whether it
  landed** (RD-94). "Retry on failure" is the reflex, and on `create_1688_sourcing_request`
  it is how a user gets charged twice — a transport failure carries no response body at
  all, so nothing in the error says whether the request was accepted. The rule the notes
  carry, and which the `tiktok_to_sourced_product` playbook (RD-110) repeats as step 7's
  `on_failure` data: read `list_store_quotes`
  filtered on `product_id` first, and treat a returned request as proof the write landed.
  Keep both copies — tier 2 is the contract and tier 3 arrives at the moment of the
  decision, which prose in `notes` cannot guarantee.
- **An upstream behind the API gateway is configured as its gateway route, never as the
  service** (RD-95). `SCRAPERS_API_BASE_URL` must be `…/suppliers` on the gateway, like
  `PRODUCTS_RESEARCH_BASE_URL` is `…/marketplace/api`: the gateway is where the
  caller's token is exchanged for one the service accepts. A direct URL boots and fails
  every call — the failure mode is in the Gotchas under **Specific upstream endpoints**.
- **Transport is stateless** (`stateless=True`) by design — production runs many
  replicas × workers, so no MCP session is pinned to a worker. Don't reintroduce
  session state. This is also why the playbook hint has no "show it once" dedup: there
  is no session to remember in. A Redis "once per user per hour" gate is possible and
  is deliberately not worth it — if a hint needs deduping, it is too long.
### Playbook hints (RD-100)

- **A playbook hint rides beside `data`, never inside it** (RD-100) — the same rule as
  `business_error`, for the same reason: `data` is the upstream payload verbatim and
  `dispatch.py` stays a pure forwarder. The hint is emitted only on a successful call of
  a non-final chain step, so a non-playbook envelope is byte-identical to pre-RD-100
  (`test_success_result_shape_matches_the_1x_wire_format` pins that).
- **Both hint renderers take *every* candidate step, and never the first one** — they are
  handed `playbooks.steps_for(name)` whole, and decide what is honest to say for the set
  (see **An operation in several chains…** above). `steps_for(name)[0]` looks equivalent
  while there is one playbook and starts lying the day a second one shares an operation,
  which is the day it matters. Don't narrow the call site back to a single ref.
- **The success path and the failure path are different code paths, and the failure one
  is the half that pays off** (RD-100). `error_result` returns a flat `TextContent` with
  no `data` and no `structuredContent`, so `on_failure` guidance can only be *appended to
  the error text* — it cannot ride on the dict. It is attached on the two ambiguous
  failures (upstream unreachable, mapped upstream error) and nowhere else: a rate-limit or
  `invalid_arguments` rejection sent nothing upstream, so there is no chain consequence to
  report. A step with no `on_failure` produces an error byte-identical to today's.
- **The failure tail's budget (320) is larger than the envelope hint's (200) on purpose**
  (RD-100). The envelope hint is serialized twice per call and repeats on *every* poll of
  a polling step; the failure tail fires once per failure, rides in `content` only, and is
  what prevents a duplicated write — so it can afford to name the verification tool and
  how to use it. Both are boot lints, not runtime truncation: half a sentence about a
  duplicated write is worse than a deploy that refuses to start.
### Images, widgets and the base64 path (RD-92)

- **An `images` block rides beside `data` too** (RD-92) — third member of the family
  after `business_error` and `playbook`, same rule for the same reason: `data` is the
  upstream payload verbatim (minus any `omit` paths, RD-146, which are removed *after*
  the block is built) and `dispatch.py` stays a pure forwarder. An operation with
  no `images` block gets an envelope byte-identical to pre-RD-92, which
  `test_widgets.py` pins alongside `test_success_result_shape_matches_the_1x_wire_format`.
- **The widget CSP is declared twice, on the `resources/list` entry *and* on the
  `resources/read` response** (RD-92). It looks like duplication and is not: the host
  renders from the read, so a policy declared only on the list leaves
  `hostCapabilities.sandbox` empty and the default `img-src 'self' data: blob:
  assets.claude.ai` blocks every supplier image — with no error in the widget, in the
  host, or in our logs. Removing either declaration is invisible until someone looks at
  a rendered grid.
- **Widget images are requested with no Referer, and the policy is set twice** (RD-149).
  Each asset has `<meta name="referrer" content="no-referrer">` as the document default,
  and every `<img>` it creates also sets `referrerPolicy = "no-referrer"`, which still
  holds if a host wraps the document and drops our `<head>`. Build images in JS only, and
  give each new one the attribute: `test_widget_images_are_requested_without_a_referer`
  checks every `createElement("img")`. The failure it prevents is in the image-pipeline
  gotchas below.
- **The base64 image path fails to *fewer* pictures, never to a failed call** (RD-92).
  `_attach_thumbnails` swallows everything, per image and in bulk. The tool call already
  succeeded; the URLs, the text envelope and the widget are the contract and the base64
  blocks are an enhancement, so letting a slow CDN turn a good answer into
  `internal_error` (which the catch-all in `on_call_tool` would happily do) is strictly
  worse. A short set always carries the note saying how many of how many landed —
  **including the bulk `except`**, which builds an empty `ThumbnailBatch` and falls
  through to the same `attached` count and note rather than returning early. Returning
  early is the tempting shape and it reintroduces the silent short set in the one branch
  still able to reach it: a caller that asked for pictures, holding none, with nothing in
  the payload saying why.
- **The base64 path's decode guards protect the pod, not the image** (RD-92). `draft()`
  before `load()`, the 25M-pixel header ceiling, the private decode pool and the streamed
  download each look like an optimisation and each is a memory bound — see **Product
  images** above for the measurements. The one that will get "cleaned up" is the draft
  ordering, because reordering `_encode` leaves the output byte-identical; that is what
  the subprocess peak-RSS test exists to catch.
- **`_encode` opens only JPEG, PNG, WEBP and GIF** (RD-205). Without `formats=` in
  `Image.open`, any supplier CDN can send bytes that reach every Pillow decoder — TIFF,
  FPX, DCX, JPEG 2000 — which is where most Pillow security fixes land. Any other
  format is dropped like an undecodable image. Add a format to `_ALLOWED_FORMATS` only
  after seeing it in a real product answer;
  `test_a_format_outside_the_allow_list_is_dropped_like_an_undecodable_image` fails if
  the list is removed. MPO is the exception: the JPEG factory turns a multi-picture
  JPEG into an `MpoImageFile` whatever `formats` says. That is harmless (its frames
  use the same libjpeg decoder), but do not list MPO as blocked;
  `test_an_mpo_still_opens_through_the_jpeg_entry` fails if Pillow changes this.
- **The base64 fetch is allowed exactly what the widget's CSP is allowed, and the check
  runs per redirect hop** (RD-92). `is_allowed_origin` is built from
  `resource_domains()` — the same list `_meta.ui.csp.resourceDomains` declares — so the
  in-cluster fetch is never looser than the sandboxed browser one, and there is one list
  rather than two that drift. It is deliberately **not** `family_of`, which is the
  obvious reuse and is unsafe here: its host tests are substring matches (`"alicdn" in
  host`), so `alicdn.attacker.example` matches. That is fine for picking a rewrite rule
  and wrong for deciding what a pod may open a connection to. Matching follows CSP
  semantics — exact host, or `*.` against subdomains **only, never the apex** — with the
  scheme compared too. And `follow_redirects` is `False` on this path with the hops
  walked by hand, because an allowlist applied once to the URL we were handed is undone
  by the first `Location:` header; a supplier CDN is entitled to redirect, not to choose
  what this process connects to. A miss is the long tail (~59 host families in RD-82's
  store-quote sample) and degrades to no thumbnail, exactly as the CSP already does.
- **The image fetch has its own HTTP client, and both are closed by `mcp_lifespan`;
  don't merge them back** (RD-92). Sharing the dispatcher's client looked free — the
  image request is built from scratch with no `Authorization` header — and it leaks the
  other way: httpx files every response's cookies into the *client's* jar, so a shared
  client would collect one from every supplier CDN the server ever fetches (see the
  cookie-jar gotcha below for the full account). `create_image_client` also sets
  `follow_redirects=False` at the client level, because this path walks hops by hand to
  re-check each origin and a client-level `True` would make forgetting the per-request
  override silently unsafe.

### What the audit line carries about a call

- **`include_images` is on the audit line, and that is the only way to see it** (RD-92).
  The Mixpanel event carries the endpoint and nothing else, so without the `tool_call`
  field there is no way to answer "do models set this because they must judge a picture,
  or out of habit?" — which is the question the whole opt-in rests on. It is logged only
  for tools that offer the flag, so **absent ≠ declined** — and that reading only holds
  if the field appears on *every* exit from the handler, not just the successful one:
  a failed call on a tool that does offer it would otherwise read exactly like a tool
  that does not. So `emit` computes it from `operation` + `arguments` itself rather than
  taking it as an argument, which is also why `operation` is resolved at the top of
  `on_call_tool` instead of beside the dispatch. `thumbnails_attached` is a separate
  line rather than more fields on `tool_call`, because the audit line is emitted before
  the fetch happens and "exactly one `tool_call` line per call" is worth keeping — and
  it carries `elapsed_ms`, which is the *only* record of how long the thumbnail pass
  took, since `tool_call`'s `latency_ms` stops at the upstream response.
- **Which client called is on every audit line, and a widget read gets its own line.**
  The handshake used to be discarded: `clientInfo` reached the session and nothing read
  it, so the logs could not tell a claude.ai connector from the *same URL* registered by
  hand in a client config file. That is not a detail — it is the difference between a user
  who sees the product grid and a user who does not (see the registration matrix below),
  and it meant every "I get no images" report had to be reproduced on someone's screen
  before it could even be classified. `_client_fields` now puts `client_name`,
  `client_version`, `protocol_version` and `client_capabilities` on `tool_call` and on the
  new `resource_read`. Three things about it are deliberate. It is on **every line** rather
  than logged once per connection, because no session id reaches the logs and a "who
  connected" line nothing can be joined to answers nothing. `client_capabilities` holds
  **names only**, plus the keys of `experimental` and `extensions` — those two open maps
  are the only place a widget-capable client could announce itself, while the values are
  the client's business and would put an unbounded, unreviewed object on every line.
  And `user_agent` is bound by `RequestContextMiddleware`, not read from the handshake,
  because it is the only client signal on **every** request — see the null-`client_name`
  gotcha for why the MCP identity is not.
  `resource_read` is the **only** server-side evidence that a widget was ever rendered — a
  host that never reads `ui://autods/<name>` never showed the grid — so it is emitted for
  every read with a `kind` of `widget` / `playbook` / `unknown`, including the unknown-URI
  refusal. Emitting it only for widgets would make "no widget line" mean both "this client
  ignores our widgets" and "this client never touched `resources/` at all".

### Sentry and tracing

- **OpenTelemetry stays inert** (RD-99): mcp 2.x hard-depends on `opentelemetry-api`
  and instruments its request path, but with no `opentelemetry-sdk` installed the API
  hands back non-recording spans — nothing is collected or exported, and Sentry remains
  the only tracing surface. That was a deliberate choice, not an oversight: adding the
  SDK is a real decision (exporter, endpoint, sampling) and carries the same
  never-let-the-bearer-token-out rule as the Sentry scopes. Don't install
  `opentelemetry-sdk` casually — installing it alone silently turns tracing on.
- **Sentry** (`sentry.py`, self-hosted `sentry.autods.com`): no-op unless `SENTRY_URL`
  is set (so local/test send nothing); the release comes from `__version__`, the
  environment tag defaults to `MCP_ENV`. Handled failures are returned as
  `CallToolResult(is_error=True)` envelopes, so they're captured **explicitly** —
  automatic exception capture never sees them. **The bearer token must never reach
  Sentry:** never pass `raw_token` / the `Authorization` header into a scope, keep
  `send_default_pii` off, and preserve the substring `_SensitiveDataScrubber` (it
  over-redacts compound secret keys on purpose, and is shared as both the SDK
  `event_scrubber` and the scrubber for the custom `contexts` we attach — the base
  `EventScrubber` never walks custom contexts). Identify users via `set_user` only.
  `init_sentry` also passes **`max_request_body_size="never"`** — this is load-bearing,
  see the transport-hang gotcha below.

## Gotchas & hard-won lessons

Non-obvious failure modes learned the hard way. Each cost real debugging time or a
production incident; don't undo the guard without understanding why it's there. A few
entries are measurements rather than failures — they are here because they are what
settles a false alarm. The subheadings are for navigation only; nothing reads them.

### Sentry and the transport

- **Sentry integrations will hang the whole transport if they read the request body**
  (RD-71). The Starlette/FastAPI integrations' request-body extractor runs *before* the
  route and drains the ASGI receive stream, so the stateless transport's own
  `request.body()` blocks until the client gives up (~60s) — a total `/mcp` outage
  (once observed as 1157/1157 POSTs failing over 6h). `max_request_body_size="never"` in
  `init_sentry` is the fix; never remove it or add config/middleware that reads the body.
  A flood of `ClientDisconnect` 500s on `/mcp` is the *symptom* of this hang, not client
  noise — an earlier `before_send` filter that suppressed those disconnects only masked
  the outage and was removed once the root cause was fixed. Don't reintroduce it.
- **`init_sentry` is a no-op locally, so nothing exercises Sentry + the real transport
  together unless a test forces it** — which is exactly why the hang above shipped
  unseen. Keep the regression test that inits Sentry against the real transport and
  bounds the drive with `anyio.fail_after(...)`, so a reintroduced hang fails CI loudly
  instead of just stalling it.
### Auth, identity and analytics

- **Cognito *access* tokens carry neither `email` nor custom attributes — only ID tokens
  do — and this server verifies the access token.** Resolve any extra identity by calling
  upstream with the caller's forwarded token (`get_current_user` / `/users/list/`), never
  from a token claim, and never via boto3 `AdminGetUser` (that would hand the server
  privileged AWS credentials, breaking the no-privileged-credentials posture — it was
  deliberately rejected). Note the log/`request.state` field named `cognito_username` is
  actually `claims.sub` (the immutable UUID); key caches on `sub`, which is always present.
- **`GET /users/list/` returns only the authenticated caller** (it's effectively
  `/users/me/`, despite the name). Keep the response parsing tolerant — a single-element
  list *or* a bare object, with `id == 0` valid — and don't "fix" the resolver to paginate.
- **Identity resolution is synchronous on the auth path and runs on the first call
  (`initialize`).** A cold cache + slow upstream can push `initialize` past the MCP
  client's connect timeout (~10s for Claude) even though the server returns 200 and warms
  the cache — the client's retry then connects, leaving a confusing "authorized but the
  connection errored" state. It's upstream latency, not an auth/config bug.
- **The fail-open resolver fails *silently and completely*:** if identity can't resolve
  (missing permission, upstream error, unset token) every lookup degrades to `None` and,
  because analytics keys off the resolved identity, *no events fire at all* — with a valid
  token and no startup warning. Verify analytics actually emit after a deploy.
- **Never `@lru_cache` an async lookup** — it caches the coroutine object, not the awaited
  value. The identity cache uses a plain dict for this reason.
- **The Mixpanel SDK's default `Consumer` has no HTTP timeout and 4 in-thread retries**, so
  a hung Mixpanel would pin the `asyncio.to_thread` worker and stall shutdown. Keep the
  bounded `Consumer(request_timeout=3s, retry_limit=1)`, the `_MAX_PENDING=256`
  drop-on-overflow, and the time-bounded drain. Analytics is best-effort — shed events,
  never block a request. `distinct_id` must be a *truthy* AutoDS user id: a blank/falsy id
  makes Mixpanel file the event anonymously under a throwaway `$device:` id, so skip the
  event on any falsy id (and never key on the Cognito `sub`).
### Manifests, the registry and the upstream contract

- **`omit` runs in the transport, after the readers, and moving it breaks things that
  still pass review** (RD-146). Three ways it goes wrong, each silent:
  - Move `apply_omit` above `extract_images`, and any tool whose `images` block reads a
    field its `omit` block removes renders a grid of empty cells. No shipped tool does
    that today — `get_similar_products` used to read the `results.*.images` gallery and
    now reads `img_url` — so nothing in the bundled manifests would notice.
    `test_the_removal_runs_after_images_have_read_the_full_payload` pins the order on a
    probe tool for that reason.
  - Move the removal into `dispatch.py`, and every caller of the dispatcher gets
    trimmed data too — including `identity.py` (RD-68), which reads the caller's id,
    name and email from `get_current_user` through the dispatcher, not through a tool
    call. Today's `omit` paths do not touch those fields, so nothing fails until one
    does.
  - Remove a `credential` path's sample, or paste a real token into it to "make the
    test realistic", and the one test that proves the value never reaches a client
    either proves nothing or commits a live secret. The samples hold fake values.
  The rule itself is in **Tools are data → Removing fields from a response**.
- **The integer-enum boot lint only inspects `body_schema`.** Enum-valued *query* params
  (e.g. `product_status`) are not type-checked, so a string-vs-int contract mismatch on a
  query enum ships silently with no test catching it — verify query-param enums against the
  upstream controller by hand. Boot *does* fail on duplicate `operation_id`s across
  manifests and on tool names over 128 chars (`_MAX_TOOL_NAME_LENGTH`).
- **Two upstream red herrings when verifying a filter enum against AutoDSApi.** (a) The
  `value_type` in `api/resource/products/schema.py:products_schema_fields` is **not** the
  contract — that tuple only feeds the `OneOf` allowlist for a filter's `name`. The cast
  comes from the `value_type` *the caller sends* (`helper/convert_queries.py:convert_value`),
  so what a filter value must be is decided by the **stored field type** in
  `dal/model/item.py`. `variations.active_buy_item.region` is annotated `string` there and
  is an `IntEnumField` in Mongo — it takes the integer. (b) `EnumField(Region,
  use_name=True, …)` does **not** mean "send the name": `use_name` is popped into
  `metadata` for the API docs, and the deserializer stays value-based unless
  `serialize_with_name=True` is passed (`helper/custom_webargs_fields.py`). `region`,
  `status` and `buy_site_id` on the upload body really are integers, which is what the
  integer-enum boot lint asserts. Check the model field, not the schema annotation.
- **Filter *fields* go phantom the same way tools do** (RD-90). `products.json` documented
  a top-level `region` filter; `products_schema_fields` has no such entry — the item's
  region is only `variations.active_buy_item.region`. Nothing catches this: the phantom-tool
  test can only see tool-shaped tokens, and a bad filter `name` fails upstream with a
  validation error the model can't act on. When you add a filterable field to manifest
  text, confirm it against that tuple.
- **A parsed manifest field that nothing reads is invisible, not harmless** (RD-90).
  `Manifest.instructions` was parsed from day one and never passed to
  `Server(instructions=…)`, so for the whole life of the server every hand-written enum
  table, filter rule and "see the … table in server instructions" pointer reached exactly
  nobody — and drifted freely, ending up documenting an `update_product` PUT workflow for
  a tool that was never registered. Nothing failed, no test noticed, and the text looked
  authoritative in review. When you add a manifest field, add the test that asserts it
  arrives at a *client*, not just that it parses; `uv run python scripts/mcp_call.py
  instructions` prints what a real handshake actually carried.
- **A business rejection that arrives as a non-2xx cannot reach the model, however the
  manifest describes it** (RD-90). `map_upstream_error` deliberately hands the client a
  generic typed error and keeps the upstream detail server-side (`log_full`) — and for a
  3xx the message is only "unexpected redirect", because `follow_redirects=False` means a
  3xx signals a misconfigured upstream far more often than a business answer. So
  `get_product_by_id`'s `notes` calling its 307 "a documented business response" promised
  the model text it never receives: the caller sees an opaque `upstream_error` and reports
  a fault instead of a missing add-on. `business_errors` closes this only for a 200. When
  an upstream signals entitlement or policy through a status code, the *observable*
  behaviour (which typed error arrives, and what it actually means) is what the `notes`
  must describe — not the upstream's intent. Don't widen the error mapping to echo 3xx/4xx
  bodies instead: those carry internal hostnames and are sanitized for that reason.
- **The scrapers' error path is snake_case on the wire, and a mis-cased
  `business_errors` path never matches** (RD-91, confirmed live in RD-95). `ScraperErrorAPI`
  is `error_code` / `error_msg` / `retries`; `errorCode` is the *frontend's* camelised
  view — its request helper renames the keys — and it was the spelling of the
  illustrative block in this file and `README.md` until RD-95 corrected both. A path that
  doesn't match produces no error anywhere: the boot lint only checks that `paths` is
  non-empty, so the operation ships looking protected and the `business_error` field
  simply never appears. That is why `tests/mcp_server/test_suppliers.py` runs the shipped
  blocks against answers recorded from staging rather than against a payload written in
  the test; don't replace the samples with hand-written ones. Same class of trap in the
  two scan endpoints: `/offers/scan` reports a freshly queued id in `not_in_db`,
  `/products/scan` files it under `no_info` and leaves `not_in_db` empty (the recorded
  `queued` sample shows it) — documenting one shape for both makes "queued" unobservable
  for products. Details in `docs/polling-conventions.md`.
- **A failed async sourcing request has no error status — the record disappears**
  (RD-91). `alibaba_1688_request` rolls back by *deleting* the store quote and reports
  the error only over SSE, which this server cannot see. So a poller must treat "the
  quote that was there is gone" (or never appeared by the poll's ceiling — an empty
  *early* poll only means the task has not created the record yet) as failure; waiting for
  `cannot_be_sourced` waits forever. Any tool that documents that chain has to say so —
  and note `{"status": "ok"}` from the trigger is the task being *queued*, nothing more.
  RD-93 landed the read side: `list_store_quotes` is where that reading lives, and its
  `notes` also carry the consequence nobody expects — an empty `results` is **ambiguous**
  on its own, meaning "never submitted" before the write and "submitted and rolled back"
  after it. `tests/mcp_server/test_polling_conventions.py` pins both halves.
- **The async 1688 trigger checks nothing, and its rollback can delete a quote it did not
  create** (RD-94, found in review). `alibaba-1688-request-async` only queues the task
  and answers `{"status": "ok"}`. The add-on check, the variations check, the credit
  check and the one-quote-per-product check all run inside the task, so none of them
  can reach the caller as an error — each looks like a request that never appeared.
  Worse, the task's `except` block rolls back `get_store_quote_by_item(product_id)`,
  which is *whatever* quote the product has. So submitting against a product that
  already has a quote from another supplier fails with "Quote for this product already
  exists" and then **deletes that existing, paid-for quote**. Against an existing 1688
  quote it is not refused either: it runs again without a charge and re-links. The
  notes say both, and must keep saying them until AutoDSApi rolls back only a quote the
  task created. Don't "restore" the notes to "a second submission is refused" — that
  was the first version, and it was wrong. `request_manual_sourcing` is synchronous and
  does not share this failure.
- **One call creates the sourcing request *and* links the variations, and the endpoint
  name says nothing about the second half** (RD-94). `alibaba-1688-request-async` queues
  a task that calls `create_and_request_store_quote` and then queues
  `link_quoted_product` with the `variations_match` the *request* body carried — so
  `link_quoted_product` is a re-link tool, never the second step of the submission. An
  agent told otherwise pairs the variations twice, and the second attempt lands on a
  request whose status has moved. The notes on both tools say which is which, and it is
  the least obvious thing about the whole flow.
- **A variation left out of `variations_match` is not an error, it is a mixed-supplier
  product** (RD-94). `item_id_by_sku` / `item_id_by_variant_id` are built from the entries
  that are present and nothing complains about the rest; the variations with no entry keep
  their old supplier, so the product ends up half automated and half not, answering 200
  the whole way. The schema can only catch the *ambiguous* form — more than one entry with
  neither `sku` nor `variant_id_on_site`, which `VariationsMatchModel`'s root validator
  rejects upstream and the `body_schema`'s `if`/`then` rejects here first. It is `if`/`then`
  and not an `anyOf` over the whole object on purpose: both accept the same bodies, but only
  `if`/`then` makes the error name the entry (`variations_match/<index>`) instead of echoing
  the whole `link` object back. Completeness is not
  expressible as a schema rule at all, because nothing in the request says how many
  variations the product has, so it lives in the `notes`.
- **`linked` is set whatever the pairing matched, so it is not proof of a link.**
  `link_product` sets `LINKED` unconditionally, and `_set_buy_items` skips a variation
  whose `item_id_on_site` is not in the offer, leaving an active product on its old
  supplier. A mistyped offer variation id therefore ends at `linked` with nothing
  linked, 200 the whole way. The only evidence is the product itself: its variations'
  `active_buy_item.item_id_on_site`, read with `list_products`. The 1688 tool's `notes`
  and release check W8 both say so; don't let either grade `linked` alone as success.
- **Two of the store-quote reads answer an error, not an empty result, before the offer
  arrives** (RD-93). `get_store_quote_versions` reads `store_quote.quote.item_id_on_site`
  and `quote_id` is null until an offer is attached, so on `new` / `in_progress` it
  raises and the caller gets an opaque `upstream_error`; `list_store_quote_shipping_options`
  refuses anything outside `READY` / `LINKED` with a 400. Neither is expressible as a
  schema guard — it depends on the record's state, not on the arguments — so both tools'
  `notes` say "check the status first", and the staging e2e skips them unless the store's
  first quote is already at `ready` or `linked`. `get_store_quote_versions` also filters
  its results to `QuoteStatus.QUOTED`, so `quoting` and `cannot_be_quoted` never appear
  in its answer however the enum is documented; don't promise a version history that
  shows a failed quote attempt.
- **The store-quote filter body has no `value_type`, and `exists` is a 500** (RD-93).
  `AbstractFilterModel` (`helper/filtering/model.py`) is `{name, op, value, value_list}` —
  the `value_type` every product-tool filter carries simply does not exist here, and is
  dropped on arrival, so documenting it would be a phantom field in the other direction.
  And `FilterOp.exists` has no SQL implementation: `_get_filter` raises
  `NotImplementedError` for it, which reaches the caller as `upstream_error`. The `op`
  enum in `store_quotes.json` deliberately lists the twelve that work and leaves `exists`
  out — don't "complete" it from the upstream enum. The filter *names* are a genuinely
  closed set (a pydantic enum upstream rejects anything else), which is why they ship as
  a JSON `enum` rather than as prose.
- **Registering `on_list_resources` is what declares the `resources` capability** —
  `Server.get_capabilities` derives the whole capability block from which handlers exist,
  so adding a resource handler changes the handshake for every client, not just the ones
  that ask for a resource. That is fine and intended here (RD-100 landed the capability;
  RD-92 adds URIs), but it means you cannot add a resource handler "just to try it" on a
  branch that ships. Relatedly, `ReadResourceResult` contents need an explicit
  `mime_type` — see MCP Apps bug 3 under **The MCP Apps protocol** below for what a bare
  string costs.
- **A client may read a resource with a query string we never advertised** (RD-163, seen
  on prod). claude.ai read `autods://playbook/tiktok_to_sourced_product?includeContent=true`.
  `on_read_resource` used to take everything after the scheme as the playbook name, so the
  lookup missed and the user got `Unknown resource` for a playbook that exists — a Sentry
  `ValueError`, and nothing else. The widget lookup is an exact match on the URI and had the
  same weakness. Both lookups now drop the query string and fragment first; the URI as sent
  is kept for the response and the `resource_read` line. Don't go back to matching the raw
  URI. If a resource ever needs a real parameter, parse it on purpose instead.
- **A locally-handled operation must not inherit the manifest-level `base_url_key`**
  (RD-100). The registry resolves the manifest default onto every operation that doesn't
  set one; left unguarded, a `handler` operation would silently acquire an upstream and
  the "exactly one of the two" lint could never fire. The `if operation.handler is None`
  guard in `loader.py` is what keeps that lint meaningful — it looks removable and isn't.
- **`operations_count` in a manifest is cosmetic** — the model uses `extra="ignore"` and
  drops it; it's never validated and silently drifts. The real count guarantee is the
  hand-maintained tool inventories, and there are **three** of them —
  adding or removing an operation means editing all three in the same commit:
  `tests/mcp_server/test_loader.py` (operation count), `tests/mcp_server/test_transport.py`
  (advertised-tool count), and `tests/e2e/test_staging_smoke.py` (`AUTODS_OPS` /
  `PRODUCTS_RESEARCH_OPS` / `LOCAL_OPS`, which `test_tools_list_exposes_all_registered_ops`
  asserts `tools/list` equals **exactly**). Only the first two run in CI. The e2e file is
  opt-in (`RUN_STAGING_E2E=1`), so forgetting it fails nothing locally and the staleness
  only surfaces the next time someone runs the staging smoke — which is how it silently
  missed both `get_current_user` (RD-68) and `get_playbook` (RD-100) and sat broken until
  RD-89. Grep for the previous tool count before assuming you've found every site.
  There used to be a **fourth**, and it was the worst: the tool count + list written out
  in **C3** of `docs/release-checks.md`, which nothing executed at all, so a stale count
  surfaced only when a human or an agent ran the checklist and then had to work out which
  side was wrong. RD-89 updated all three test inventories and still left C3 reading
  "exactly the **12** tools" against a 13-tool handshake — which is how a run gets told a
  healthy release is broken. `tests/e2e/test_release_checks_c.py` now *derives* that set
  from the manifests and diffs it against the live handshake, so C3 has no list to keep in
  step and this class of staleness cannot come back. Don't reintroduce a literal count
  there.
- **New read tools must mirror `products_research.json` conventions**, which are
  load-bearing, not stylistic: enum-valued query params list allowed values in the
  `description` (not a JSON `enum`), `"min-max"` range filters are typed `str`, and
  `product_id`/`internal_id` stay distinct params. Verify enum value sets and example
  ranges against *live* upstream data — an enum narrower than the API silently rejects
  valid calls (e.g. a percentage field mistakenly documented as a 0–1 fraction).
- **A constant query value cannot be written into `path`, because httpx throws it away**
  (RD-95). `/offers/scan?store=offers_1688` looks like the no-code way to pin a
  value, and the store would silently disappear: `build_request(url, params=…)`
  *replaces* the URL's query string rather than merging into it, so any call that sends
  one parameter of its own loses every value written into the path — measured, not
  assumed. The upstream then answers a request with no `store` at all. That is why
  `fixed_query` exists as a field, and why the dispatcher seeds the query dict from it
  before adding the tool's own parameters. The other obvious shortcut, a required
  parameter documented as "always pass `offers_1688`", hands the model a value it can
  get wrong on every call.
- **A boolean argument goes upstream as `true` / `false`, never through `str()`**
  (RD-95). `str(True)` is `"True"`, so a `bool` parameter used to reach the upstream
  in Python's spelling while `fixed_query` sent the JSON one. Both current upstreams
  accept either — marshmallow `fields.Bool` and pydantic ignore case — which is why
  nothing failed. A stricter parser reads `"True"` as a non-boolean or as false, and
  on `delete_product` that is the difference between removing a live listing and
  leaving it selling. `dispatch._to_wire` renders every path, query and header value;
  don't go back to a bare `str(value)` there.
- **The dispatcher is a pure forwarder; the only change to `data` is an `omit` block**
  (RD-146). `dispatch._parse_response` returns `response.json()` verbatim, and the
  transport's one edit inside `data` is removing the paths a manifest names, after
  `business_errors` and `images` have read the full payload. Nothing reshapes, renames,
  reorders or filters items — that still needs an upstream change. Don't add
  per-operation response logic, and don't grow `omit` into it: no keep-list form, no
  per-value conditions, no reasons outside the five. The rules and the reasons they
  exist are in **Removing fields from a response** under **Tools are data**.

### Specific upstream endpoints

- **The web app's upload body carries four fields the upload endpoint throws away, and
  they are left out of `body_schema` on purpose** (RD-96). The TikTok Analytics hook
  sends `urls`, `upload_as_draft`, `is_sample_loading` and `upload_type` beside the
  real fields (wire names; in the frontend code they are `uploadAsDraft`,
  `isSampleLoading`, `uploadType`), and RD-96 asked for all four to be documented. They were not:
  `ProductUploadSchema` inherits `unknown = EXCLUDE` from AutoDSApi's `BaseSchema`, the
  POST handler reads only the declared fields, and the background job receives only
  those. The raw request is stored on the bulk action record, and nothing reads the four
  back from it. So documenting them would teach an agent to send fields that do nothing,
  and would suggest that `upload_as_draft` decides the status, when `status` does. Add one
  only after finding code that reads it. `action_source` looks like the same case and is
  not: it *is* declared and stored on the product (`dal/model/item.py`), so its value
  table went on the parameter. Nothing upstream branches on it; it labels the product
  and its analytics event.
- **`find_product_by_buy_id` answers `{}` for "not found", and for several cases that
  are not "never imported"** (RD-96). `get_product_by_buy_id` matches
  `variations.active_buy_item.item_id_without_variant` exactly, and only on products
  at draft, active or scheduled. So a product URL as `buy_id` never matches (only the
  bare id does), a product still in an earlier import state reads as `{}`, and so does
  one that was deleted or ended. It returns the first match, so several stores in the
  path give one answer. The schema dumps a missing product as an empty object with a 200,
  which is why the notes say "keep polling" and not "failed". Two decisions follow, and
  both are pinned by tests. It is a **recovery** read, the `verify_with` of
  `upload_products`, and never a chain step: a bulk item at 99 created no product, so a
  loop on this lookup would end at the ceiling and lose the error, which only the bulk
  item carries (`test_the_recovery_lookup_sends_a_normal_import_to_the_bulk_poll`). And
  its `{}` has to reach the client as `ok: true` with `data == {}`
  (`test_find_product_by_buy_id_sends_the_id_as_a_query_parameter_and_passes_not_found_through`).
  It replaced a `list_products` filter on the submitted title, which matched by title
  and assumed the upload was a draft. The TikTok import is active, so that route never
  worked for it.
- **`search_products` answers four different malformed calls badly, each in its own way —
  two 500s, a 400 and an empty 200 — and one of them is the call our own text used to ask
  for** (RD-107). Omitting `filters` entirely **500s** (`filters: []` is fine) — and the
  manifest said "Omit for an unfiltered listing", so the first call an exploring agent
  makes was the one that failed. `between` with the `min-max` dash form that
  `get_winning_products` documents **500s** too (the range operand is unpacked from a bare
  comma split upstream), so the two tools' range syntaxes are *not* interchangeable.
  `order_by.name` accepts any string and then rejects a text field with a **400** — which
  reaches the client as `upstream_client_error`, not `upstream_error`, so the two shapes
  are diagnosed differently; sortable is `created_at`, `product_details.min_price`,
  `product_details.min_shipping_time`, `spv_param`, `view_count`. And `condition` was
  advertised for years while the search path never read it: every filter is ANDed, so
  `"or"` came back **200 with zero results** for two mutually exclusive terms — no error at
  all, which is why it is gone from the `body_schema` rather than documented.
- **A 500 the upstream owns is still ours to keep an agent away from, and the schema is
  the lever** (RD-107). The upstream status codes belong to another repository and another
  team's release, so waiting for them leaves the bad shape reachable in the meantime.
  Where a malformed body is *statically* recognisable, make the `body_schema` refuse it:
  `filters` is `required` on `search_products`, so the omitted form is a typed
  `invalid_arguments` naming the field, from the boot-compiled validator, before anything
  is sent — which is strictly better for the agent than an opaque `upstream_error` it
  cannot act on. The `maximum` on `offset` (9999) is the same lever on a 400 rather than a
  500, and it changes what the tool can answer: an `offset` past the 10,000-result window
  is now `invalid_arguments`, so the only ceiling behaviour still reachable through this
  tool is the *silent short page* below. Say that in one place — a description that
  promises an upstream refusal the schema now intercepts is worse than no description.
  Two boundaries on this. It only works for what a schema can express: a
  wrong-shaped *value* like the dash-form `between` operand is documented on the
  parameter, not linted. And the guard must not be widened past the failure — a
  `minItems: 1` on `filters` would also refuse `filters: []`, which is the documented
  unfiltered listing and works perfectly well; `test_search_products_without_filters_is_refused_locally`
  pins both halves for that reason.
- **Filtering and reading are different field sets on `search_products`** (RD-107). The
  response is card-shaped — 12 fields — while the filterable surface is the whole indexed
  document, so `rating`, `description`, `brand`, `url` and the per-variation details can
  be filtered on and are never returned; `get_product_by_id` is the follow-up (for all
  but `url`, which it no longer returns either — see the next bullet). Two
  consequences that look like bugs and aren't: `rating`/`rating_count` are unset on every
  Marketplace product, so the UI's "best sellers" combination plus `site_name =
  private_suppliers` matches nothing at all; and paging ends at 10,000 results, where the
  boundary page comes back **silently short** rather than empty — a short page is exactly
  how an agent infers "end of results", so it concludes the catalog is exhausted instead
  of reporting the ceiling. `projection` is not a way out: the frontend sends it, no
  request schema accepts it, and it is dropped at parse time — don't add it to the
  manifest.
- **A Marketplace product's `url` is the supplier's Shopify admin page, so the product
  tools remove it** (RD-182, RD-204). For a `private_suppliers` product ProductsResearch
  sends `https://<shop>.myshopify.com/admin/products/<id>` in `url`, plus
  `private_supplier.autods_user_id` (another AutoDS user's account id). The admin page is
  no use to a buyer, but the shop domain lets anyone buy from the supplier directly,
  without the Marketplace. It looks like an upstream bug, and the web app gets it from
  the same API. The `omit` blocks on `get_product_by_id` and `get_similar_products`
  remove both; `search_products` has no `url` and removes the account fields. Don't
  "restore" `url` because an agent wants a link to open: `upload_products` takes the
  bare `idOnSite` + `siteName`, and the link to show the user is the AutoDS `link` in
  the `images` block, which the notes point to.
- **The category tree hides two traps, and neither produces an error** (RD-108). (1) Its
  **labels repeat** — `Clothing`, `Pants`, `Shorts`, `Shoes` and `Accessories` each exist
  under `Women`, `Men`, `Girls` *and* `Boys`, and `Mirrors` under two unrelated parents —
  so a caller resolving a category by label match picks one of several unrelated subtrees
  and gets a confident wrong answer. Only `value` is unique; position in the tree is what
  disambiguates a label. That is why the `notes` say so twice, and why the phrasing is
  asserted by a test rather than left to review. (2) Upstream fetches the tree in **one
  page of 1000 documents with no scroll**, and rebuilds it from `parent_id is None`
  downwards — so past that cap a node whose parent fell outside it vanishes *with its
  whole subtree*, silently, with a 200 and a well-formed response. The measured tree is
  **270 nodes**, and that margin is the only reason this tool is trustworthy; if it ever
  approaches 1000, the upstream fetch has to be fixed **before** anything here changes.
- **`/subscriptions/user-subscription/` renders three enums three different ways, and
  only a live call tells you which** (RD-89). In one response body: `addon_type` is a
  name (`"product_hub"`), add-on and package `status` is an **integer** (`1` active, `2`
  canceled, `3` expired), and `credit_type` is a numeric code delivered as a **string**
  (`"1"`/`"2"`/`"3"`). The string is explicable from the source — the repo builds the
  entry with `CreditType.<x>.value` (an int) into a field declared `fields.String`, so
  marshmallow stringifies it — and it breaks the server-wide "enums are integers"
  invariant, so an agent matching on `1` finds nothing. `status` is the one that caught
  us out: with the versions AutoDSApi currently pins, `marshmallow_sqlalchemy` maps a
  `Column(Enum(IntEnum))` to `fields.Enum`, which dumps **by name** — so reading the
  schema predicts `"canceled"` while staging actually returns `2`. Deployed AutoDSApi is
  evidently on an older mapping, which also means the rendering can flip on an
  AutoDSApi dependency bump with nothing here failing. Hence the tool's `notes` document
  the numeric codes *and* tell the caller to accept the name form, and release-check P4
  asks for the raw pairs and flags a name as a finding. Verify a response-side enum
  against a live call, never against the schema — same lesson as the `EnumField(...,
  use_name=True)` red herring above.
- **An absent credit entry is not a zero balance** (RD-89). The auto-order entry is
  appended only under `if autods_user.auto_order_credits:` — falsy — and the attribute
  defaults to `None` and is *left* at `None` when the balance source raises inside its
  5 s timeout. So a **zero** balance and an **unavailable** balance both render as a
  missing entry, indistinguishably; the staging account that verified RD-89 has
  `orders_processor` active and no `"1"` entry at all, so this is the common case, not
  the edge. Reading "no entry" as "0 credits" reports a confirmed empty wallet for what
  may be a timed-out upstream — the `notes` and release-check P8 both say "no spendable
  balance established" instead. Same class of trap as the mis-cased `business_errors`
  path: nothing fails, the field is just quietly absent.
- **The single-product delete is synchronous except on one store type, and there the
  product is still listed after the 200** (RD-98). `DELETE /products/{store_id}/product/
  {product_id}/` starts no bulk job, so "call it and re-read the store" is the right
  reading almost everywhere. But `product_manager._remove_product` skips
  `mark_product_ended` — the call that actually moves the product to `ended` — when the
  store is an **async** store *and* `remove_from_marketplace` is true, leaving the status
  change to the Celery mutation `async_store_pipeline` queues. Async means
  `StoreType.ebay_mip` (`dal/model/store.py`), plus three legacy types
  (`ebay_non_api`, `facebook_shop`, `etsy_non_api`) that `StoreManager.is_async_store`
  adds. So on an eBay MIP store the delete answers 200 with the product still in
  `list_products` for a few seconds, which looks exactly like a delete that silently did
  nothing — the failure this tool's release check exists to catch. Both the tool's `notes`
  and W5 carry the exception; don't "simplify" either back to a flat "synchronous", and
  don't read the delay as a bug. Note the two halves are separate: the *channel* listing
  is removed synchronously via the sell account, it is the AutoDS-side status that lags.
- **The supplier scans must go through the gateway, and nothing fails at boot if they
  don't** (RD-95). `SCRAPERS_API_BASE_URL` is the gateway's `/suppliers` route
  (`gw[-staging].autods.com/suppliers`; Kong strips the prefix), because the
  `scrapers-api-auth` plugin on that route swaps the caller's Cognito token for the
  scrapers' own OAuth token — the service itself does not accept ours. So a URL pointed
  straight at the service, or a staging deploy that leaves the variable unset and falls
  back to the production gateway, boots cleanly and fails both scan tools while every
  other tool works. Release check S6 reads the deployed value for exactly this reason.
- **`/products/scan` answers a malformed offer id as a real out-of-stock offer**
  (RD-95, measured on staging). An id that fails the 1688 id format never reaches a
  scrape: the view builds a placeholder entry — title "Out of stock", price `133.133` —
  with `error.error_code: PRODUCT_OOS`, and answers at once. So `PRODUCT_OOS` on this
  tool can mean "you sent the wrong id" as well as "sold out", and the tool's notes and
  its `codes` entry both say to check the id first. The same placeholder shape (a fake
  price beside an `error`) is on every failed entry, which is why the notes say not to
  read the other fields of an entry that has an `error`.
- **`get_1688_product_details` answers hundreds of KB for one ordinary offer, and
  its `omit` removes only `shipping_by_region.US`** (RD-95, RD-146 follow-up). On
  staging an offer with 20 variations answered 378 KB and one with 33 answered 562 KB,
  about half of it in per-variation `shipping_by_region`. Both were too large for
  Claude Code's tool-response limit, so an agent lost the whole answer.
  `full_json=false` would cut it to ~5 KB but drops `variations` entirely, which are
  the whole point of the call, and no query parameter trims the shipping lists.
  - Why only the `US` key, and not the whole `shipping_by_region`: the Scrapers-API
    1688 parser builds `shipping` as `shipping_by_region.get("US", [])`, so that key
    is a copy by construction. Other keys are not. AutoDSApi asks Scrapers-API for
    another country's shipping (`/products/shipping_by_region/all`) when a store
    ships outside the US, and the answer lands on the same offer. That country's list
    is nowhere else in this answer. Removing the whole field would drop it in silence
    for exactly the stores that need it.
  - After the removal the 20-variation offer is 199 KB — still large. The notes keep
    telling the agent to shortlist from the search and read one offer at a time. The
    real fix is still an upstream option to leave the per-variation shipping out.
- **The TikTok Analytics endpoints' own parameter texts are wrong in three places, and
  each mistake fails with no error** (RD-69, measured on staging). (1) `commission_rate`
  is documented upstream as a fraction (`"0.05-0.2"`); stored values are percentages
  (5, 10, 30), so a fraction filter matches almost everything. (2) The `product_score`
  filter's example is `"83.3-90.8"`, but it filters a raw score that no answer carries
  and that is far below 1 for most products — `"50-"` matches nothing, `"0.5-"` a
  handful. The 0–100 `product_score_norm` is only a sort field. (3) The overview's
  `end_date` says "included", and the code builds the series up to the day *before*
  it; the videos endpoint's `end_date` really is included. Inside the overview the two
  halves also differ: its `related_videos_qty` / `affiliates_qty` filter with
  `end_date + 1 day`, so they *do* include `end_date` and cover one day more than the
  series. `manifests/tiktok_analytics.json` documents what the upstream does, and
  `tests/mcp_server/test_tiktok_analytics.py` pins it. Don't "restore" the upstream
  wording.
- **A TikTok Analytics row has two ids, and the wrong one fails three different ways**
  (RD-69). `id` (32-character lowercase hex — not 24, which RD-96's text said until
  RD-69) is what `/product` and `/overview` take as `product_id`; `internal_id` (19
  digits today) is what `/videos` takes, and it is also the `asin` of the TikTok
  import. Sent the wrong id, `/product` and `/overview` answer a 500 — the lookup
  finds nothing and the next line dereferences `None` — and `/videos` answers
  `{quantity: 0, videos: []}` with a 200, so an agent reports "no videos" for a
  product that has many. Both formats are fixed by construction (`id` is an md5
  hexdigest, `internal_id` is TikTok's numeric id), so each parameter carries a
  `pattern` (`^[0-9a-f]{32}$` / `^[0-9]+$`) and the swapped id is refused locally as
  `invalid_arguments`. Three things to keep. Don't pin `internal_id` to 19 digits:
  that is what the ids look like, not a rule. Don't convert one id into the other:
  `id` is md5 of the product URL, and of `internal_id` only when there is no URL.
  And a **well-formed** id that matches nothing still gets the upstream's answer, so
  the descriptions still name the other id and the videos notes still tell the agent
  to compare with `related_videos_qty`.
- **The TikTok Analytics reads are slow on staging, and the overview is slower than the
  dispatcher's 30 s timeout** (RD-69, measured 2026-09-28 direct against the gateway).
  The table, details and videos reads took 15–40 s. The overview took 22 s once and then
  37–53 s on every later try, even for a 3-day range, and a 27-day range took 60 s and
  answered 500. So through this server the overview ended as `upstream_unreachable`
  (a transport timeout, not `upstream_error`) on every staging call after the first,
  and the staging smoke records it as a failure — correctly. That is an upstream latency problem, not a manifest bug, and not a
  reason to raise `_DEFAULT_TIMEOUT_SECONDS` for every tool. Measure prod before
  treating it as a finding there.

### Scripts and log noise

- **`uvicorn.access`, `httpx`, and `mcp` INFO lines duplicate our structured
  `request`/`tool_call` logs**, so `configure_logging` raises them to WARNING — guarded so
  `LOG_LEVEL=debug` still gets the firehose. Don't undo it; emit the audit line, not the
  library's.
- **`scripts/mcp_call.py` signs in against `.env`, not against `MCP_URL` — and the
  silent version of that mistake reached production more than once.** The endpoint
  is on the command line; the credential is not. `MCP_URL` picks the server, while
  the OAuth flow is built from `Settings`, so a sign-in from this checkout always
  authorizes against whatever `COGNITO_DOMAIN` names (staging, normally) whatever
  the target is. Three things made it bite rather than merely confuse, all now
  fixed and all worth not undoing: (a) `main()` acquired the token *before* looking
  at argv, so `--help` or any typo opened a browser sign-in — and, with a token to
  hand, sent the typo upstream as an `operation_id`, which is what filled Sentry
  with `UnknownOperationError` (`AUTODS-MCP-PUBLIC-M`); (b) the token cache was a
  single unkeyed file, so a cached *staging* token was served for a production
  `MCP_URL` with no browser and no warning, and the resulting 401 reads exactly
  like a broken release — it is now keyed on the authorization endpoint + client
  id; (c) the docstring called the coupling "so this matches what the app client
  accepts", i.e. stated a hazard as a guarantee. `_refuse_on_environment_mismatch`
  now asks the target for its RFC 8414 metadata and refuses to sign in when the
  advertised authorization server is not the one `.env` names — it runs *before*
  the cache read, which is the whole point, since the expensive case never opens a
  browser at all. It warns rather than blocks when discovery cannot answer, and
  skips `localhost` entirely. `tests/test_mcp_call_script.py` pins all of it.
  The way to reach another environment is `MCP_TOKEN=$(uv run python
  scripts/mcp_token.py <alias>)`, never overriding the Cognito settings.
### The mcp 2.x SDK port (RD-99)

- **The server runs on mcp 2.x, and `uvx` ignores the pin entirely.** `uvx --with mcp
  python …` resolves whatever is newest regardless of `uv.lock` (and picks Python 3.13
  for a 3.12-only project) — always `uv run`. The 1.x → 2.x port landed in RD-99; the
  three v2 behaviours that bite silently, with nothing raising anywhere, are below.
- **v2 `model_dump()` emits snake_case, so serializing an MCP type ourselves needs
  `by_alias=True`.** In 1.x the model fields *were* the wire names (`inputSchema`,
  `isError`), so `model_dump()` happened to produce wire format. In 2.x the fields are
  snake_case with camelCase aliases, so the same call yields `input_schema` — a
  silently wrong shape, not an error. The SDK's own outbound path dumps `by_alias=True,
  mode="json"`; anywhere we dump an MCP model by hand (`scripts/mcp_call.py`, tests)
  must do the same. Constructor kwargs still accept either spelling, so
  `types.Tool(inputSchema=…)` keeps working and hides the switch.
- **The success-path `CallToolResult` is now built by hand, and its shape is a
  contract.** Through 1.x the `call_tool` decorator wrapped a returned dict into
  `structuredContent` + one `text` block of `json.dumps(payload, indent=2)`; v2 removed
  that wrapping. `_success_result` in `mcp_transport.py` reproduces it exactly, and
  `test_success_result_shape_matches_the_1x_wire_format` pins the bytes (the literal
  was captured from a 1.29.0 run). A "cleanup" here — a compact `json.dumps`, a dropped
  `structuredContent` — changes every successful response with no test-free signal.
- **v2 does not turn handler exceptions into `isError` results.** 1.x's decorator
  caught everything and returned `CallToolResult(isError=True)`, so the model saw the
  error and could self-correct; v2 lets it escape as a top-level JSON-RPC error the LLM
  never sees. `on_call_tool` therefore ends in a deliberate catch-all that returns the
  typed `internal_error` envelope (and emits the audit line if nothing else did). Don't
  remove it as dead code — it only fires on paths no `except` clause names. Relatedly,
  v2 does no argument validation at all (`validate_input` is gone), so
  `_build_validators` / `_validate_arguments` are the only schema gate left.
- **`httpx` and `httpx2` are not interchangeable, and mixing them fails quietly.** The
  SDK's *client* transports run on httpx2 since 2.x: passing an `httpx.AsyncClient` as
  `streamable_http_client(http_client=…)` degrades silently rather than raising, and an
  `except httpx.ConnectError:` around an SDK call still imports fine while never
  matching again. Only the MCP client moved (tests, `scripts/mcp_call.py`); the
  upstream dispatcher and its `pytest-httpx` mocks stay on `httpx`. Note httpx2 uses the
  OS trust store via `truststore`, not certifi — irrelevant in prod (the server never
  uses the SDK's HTTP client) but it can bite in a minimal container image;
  `SSL_CERT_FILE` / `SSL_CERT_DIR` are honoured first.
- **Extra keys on an MCP model are dropped without a word (and `_meta` is the field
  that used to be the trap).** Under 1.x the models were `extra="allow"` without
  `populate_by_name`, so `types.Tool(meta={...})` silently created a junk extra field
  serialised as `"meta"` and the client never saw the metadata; the fix was
  `types.Tool(**{"_meta": {...}})`. mcp 2.x sets `populate_by_name=True`, so `meta=` now
  populates the real field — but `extra="allow"` is gone, so any *other* non-schema key
  you stuff into an MCP model is accepted at construction and then discarded. Same
  failure shape as before (no error, no data), different cause: relevant to the RD-82 /
  RD-97 widget probes, which rode extra fields.
### The MCP Apps protocol

- **Ten MCP Apps protocol bugs, every one of which failed with no error and no log
  line** (RD-82 bugs 1–6, RD-97 bugs 7–10). This list cost most of two spikes, and bug 1
  alone nearly produced the wrong recommendation. The first six live in the widget
  assets and the resource handler, so they are the ones a change here can reintroduce;
  `test_widgets.py` checks the assets for each construct rather than trusting review.
  1. **`_meta.ui.csp` must be on the `resources/read` response, not only the
     `resources/list` entry.** Declared only on the list, `hostCapabilities.sandbox`
     returns `{}` and the default policy blocks every external image. Stated as a rule,
     with what it costs to undo it, in **Conventions → Images, widgets and the base64
     path**; it is the one most likely to be "cleaned up".
  2. **A non-schema key stuffed into an MCP model evaporates** — and which key, and why,
     flipped between 1.x and 2.x. Anything attached to a descriptor must go through a
     real field, and the test must assert it **arrived at a client**. Full account under
     **The mcp 2.x SDK port** above ("Extra keys on an MCP model are dropped without a
     word").
  3. **`read_resource` returning a bare `str` defaults the mime type to `text/plain`**
     and the host stops treating the document as an MCP App. Set `mime_type`
     explicitly — `text/html;profile=mcp-app` for a widget, `text/markdown` for a
     playbook. Both kinds share one handler, so this bites in two directions.
  4. **A widget must send `ui/notifications/size-changed`**, repeatedly, or the host
     leaves the frame at a ~150 px default and it reads as a blank region rather than as
     a failure.
  5. **`ui/notifications/initialized` must follow the `ui/initialize` *response*.** Sent
     early, claude.ai ignores every later notification, sizing included — so bug 5
     presents as bug 4.
  6. **The approved CSP is at `result.hostCapabilities.sandbox`, not `result.sandbox`.**
     Reading the top level leaves a widget reporting "no policy" while the approval is
     right there in the payload.
  7. **`ui/message`'s `params.content` must be an array.** The published spec example
     shows a bare `{type, text}` object and claude.ai rejects it with `-32603 … expected
     array, received object`. Trust the host over the example.
  8. **`tools/list` is not available to an app** — `-32601 Method not found`, even
     though `hostCapabilities.serverTools` is advertised. `serverTools` means the app may
     *call* tools, not enumerate them, so **a widget must know its tool names at build
     time**. That couples widget and tool schema, and version skew is a real failure
     mode.
  9. **`ui/update-model-context` returns success and does nothing.** Empty result in
     23–32 ms, twice, with unambiguous wording carrying a server-minted marker; the model
     still denied the call. Never treat its success as evidence the model was informed.
  10. **`ui/message` is a composer prefill, not an autonomous send.** An app can propose
      a turn, never force one. Don't design a flow that assumes the message was sent.
- **A widget can call a tool, and for a write that is worse than useless** (RD-97). Six
  direct `tools/call`s executed, 673 ms–3.4 s, each recorded server-side with a resolved
  `user_sub` — and **nothing rendered**: no consent prompt, no turn, no collapsed tool
  block, on either side. Afterwards the model insisted `probe_action` "has not been
  invoked … by me or by the widget" and, asked to name the markers, answered "There are
  no markers — not one, and not two." That is a confident **false negative**, not a
  fabrication, and for a write it means the user retries and duplicates. Hence: direct
  `tools/call` for reads only; a write goes through `ui/message` so the model makes the
  call and holds the result. And **nothing a write depends on may be an optional
  argument** — RD-97 watched the model drop them (`nonce: null` twice, `note` dropped
  entirely), so the arguments get staged server-side (Redis, explicit TTL — the transport
  is stateless, so "persist" can never mean process memory) and `ui/message` proposes a
  write taking only the staging id. That is the recorded decision; it lands with RD-95
  and the extra RD-94 operation, since there is no sourcing tool to picker yet.
- **`visibility: ["app"]` is a host courtesy, not an authorization mechanism** (RD-97).
  It works on claude.ai web — `probe_action_app_only` appeared in neither the model's
  tool list nor its tool search, yet the app called it successfully — but **the server
  offers it unconditionally** and Claude Code both listed *and* called it. The filtering
  is entirely the host's. Enforce write authorization server-side regardless.
- **How a host hands a tool result to a widget is the one link in this chain nobody has
  measured** (RD-92). RD-82 and RD-97 both proved the widget renders, sizes itself and
  can postMessage — and both rendered *hard-coded* URLs, so neither ever read
  `structuredContent` from inside the frame. The assets therefore find their payload
  **by shape**: they walk every inbound message for an object tagged
  `kind: "autods.images/1"`, which `images.py` mints. If that marker changes, change both
  HTML files. And if a host uses a channel the search does not reach, the widget prints
  which methods it *did* see instead of rendering an empty box — which turns the silent
  blank this whole ticket is about into a one-line bug report.
### The image pipeline and empty grids

- **`PIL.Image.DecompressionBombError` subclasses `Exception` directly, so the obvious
  except tuple misses it — and one 68-byte response then wipes out a whole batch**
  (RD-92). Not `OSError`, not `ValueError`. `_encode`'s handler originally listed
  `(UnidentifiedImageError, OSError, ValueError)` with a comment claiming it covered the
  bomb guard; it did not. Uncaught, it escaped `_encode`, propagated through the
  `asyncio.gather` in `fetch_thumbnails` (which had no `return_exceptions`) and was
  swallowed by the bulk `except Exception` in `_attach_thumbnails` — so a single hostile
  image dropped **every** thumbnail in the call, left `images["attached"]` unset, and
  emitted no note, which is precisely the silent-short-set failure RD-82 caught the
  *client* committing. Pillow decides how much to allocate from the image header, so the
  attacker's payload is 68 bytes of PNG with big numbers in the IHDR. Both halves of the
  fix are load-bearing: name the exception, and keep `return_exceptions=True` so one bad
  frame costs one thumbnail.
- **An httpx timeout does not bound a streamed download, and on this path nothing else
  did either** (RD-92). `timeout=5` looks like "five seconds for this request" and is
  actually "five seconds for the next I/O operation": with `aiter_bytes()` the read
  timeout restarts on *every chunk*, so a host that sends a little data every few
  seconds never trips it and keeps the tool call open until `max_bytes` — which at that
  rate is effectively never. Everything else on this path bounds a *quantity* (bytes,
  pixels, decode workers, redirect hops) and none of them bounds elapsed time, so a
  single slow supplier could hold up the answer indefinitely with no error anywhere.
  `IMAGE_FETCH_DEADLINE_SECONDS` is the bound; it is one absolute moment shared by the
  whole batch and applied per task, so a slow image costs its own picture and the ones
  that landed are kept. Don't "simplify" it into a per-image timeout — that is what
  `IMAGE_FETCH_TIMEOUT_SECONDS` already is, and per-image bounds do not add up to a
  batch bound.
- **httpx files response cookies into the *client's* jar, so a shared client accumulates
  state from everywhere it has ever been** (RD-92). `Client.send` calls
  `self.cookies.extract_cookies(response)` unconditionally — there is no per-request way
  off it. The base64 path originally reused the dispatcher's client on the reasoning that
  it never *sends* anything sensitive to a CDN, which was true and was only half the
  question: every supplier CDN's `Set-Cookie` was landing in the jar of the client the
  AutoDS upstreams forward on, growing for the life of the process. The jar is
  domain-scoped so nothing crossed over, which is exactly why nothing would ever have
  reported it. Two clients now, `create_image_client` for images; don't merge them.
- **`resourceDomains` is an allowlist and the long tail is irreducible** (RD-92). RD-82's
  store-quote sample had 59 host families across 70 images, most of them merchant
  self-hosts; `list_products` is ~97% covered by the declared origins and marketplace
  research is 100%, but the remainder is blocked by the host's CSP and falls back to the
  placeholder. That is the intended degradation, and widening the declaration to a bare
  wildcard was considered and rejected — it would hand the frame permission to fetch from
  anywhere for a few percent of rows that already degrade gracefully. Two things are
  declared but **not yet verified against a live host**: the scraper bucket
  (`autods-scraper-images.s3-us-west-2.amazonaws.com`, 51% of `list_products` rows and
  not among RD-82's five tested hosts) and the wildcard forms. Both are release checks,
  not assumptions.
- **An `images` block can pass every boot lint and still address nothing** (RD-92, found
  by a release check against staging 0.7.3, fixed in 0.7.6). `get_recommended_products`
  declared `image_paths: ["images.*"]`, but that operation is the one grid whose results
  carry a singular **`imgUrl`** and no `images` list at all — so every item resolved an
  empty URL list. Nothing reported it: the block had a non-empty `image_paths`, no bracket
  notation, `per_item × max ≤ 20`, a registered widget and `notes` mentioning thumbnails,
  so `assert_images_usable` passed; the tool answered 200; and the envelope still
  advertised `shown: 20 / total: 20` while the widget rendered twenty empty cells. The
  lints check a block's *shape* and cannot check that its paths hit anything, because that
  needs the upstream payload. So every shipped block is now run against a recorded sample
  of its own upstream shape in `tests/mcp_server/data/images_payload_samples.json`
  (`test_every_shipped_images_block_resolves_a_url_against_its_own_payload`). **Adding an
  `images` block means adding its sample** — a block with no sample fails the suite rather
  than shipping blind. Don't "simplify" that file away: it is the only thing standing
  between a mistyped path and a grid of empty cells, and empty cells are worse than no
  widget, because the client renders them as confidently as real ones.
- **The second way a grid comes up empty: the *request* narrowed the payload** (RD-92,
  fixed in 0.7.7). `list_products` told the model "for listing/summary use cases ALWAYS
  pass `projection`" and gave an example listing neither `main_picture_url` nor `images` —
  so an agent that followed the instruction got a rendered grid in which every cell read
  "no image". The warning to project `main_picture_url` was in the same `notes`, two
  paragraphs below the example that contradicted it, and the example is the half that gets
  copied. Nothing could report this: the manifest block is correct, the paths are right,
  the upstream answered 200, and the widget did its job on the data it was given. Note the
  two failure modes are opposites and both look identical to a user — the block addressing
  a field the payload never had (`get_recommended_products`) and the payload not carrying
  a field the block correctly addresses (this one). `test_a_projection_example_keeps_the_
  field_its_own_images_block_reads` now checks every projection example against its own
  operation's `image_paths`, with prefix matching, so `variations.price` does not count as
  covering `variations.*.main_picture_url.url`. If you add a projection example to a tool
  that carries an images block, it must keep the pictures.
- **The third way: a CDN refuses the widget's Referer** (RD-149, found on staging with
  `get_1688_product_details`). Every 1688 variation cell read "image unavailable", while
  the `images` block carried valid `_220x220.jpg` URLs and `*.alicdn.com` was in the CSP.
  The widget frame sits on the host's sandbox domain, so the browser sent that domain as
  the Referer. Alibaba's CDN keeps a Referer allowlist for the
  `cbu01.alicdn.com/img/ibank/...` path. For a Referer it does not know it answers `403`
  with `x-tengine-error: denied by Referer ACL`. With no Referer, or with claude.ai,
  google.com or autods.com, it answers 200. That is why the AutoDS web app shows the same
  pictures. Only that URL form has the check: `search_1688_offers_by_image` returns the
  bare `cbu01.alicdn.com/O1CN...` form, so the offer grid showed pictures and the details
  grid did not. That split is what made it look like a CSP problem, and it is not one.
  Every other family in `cdn_rewrite_sample.tsv` loads the same with and without a
  foreign Referer, and the base64 path fetches server-side and sends none. The fix is the
  `no-referrer` policy in both widgets (see **Conventions → Images, widgets**). The
  attribute looks like clutter. Removing it brings the placeholders back with no error in
  the widget, the host or our logs. To check a URL without a browser, `curl` it with
  `-H "Referer: https://example.com/"` (403) and without (200).
### Which client is calling, and which ones render a widget

The fields these three entries read are put on the audit line by the convention **What
the audit line carries about a call** above.

- **A null `client_name` is a statement about the protocol version, not about the client**
  (found on the first day of prod traffic, 2026-09-18). Six `tool_call` lines came back
  with `client_name: null` and `protocol_version: "2025-03-26"`, which reads as an old
  client sending no `clientInfo`. It is neither. `StreamableHTTPSessionManager` runs
  `stateless=True`, and its router (`_handle_request`) sends a request whose
  `mcp-protocol-version` header is absent or names a **2025-era handshake version**
  (`2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25`) down the legacy path, which
  builds the connection as `Connection.from_envelope(version, None, None)` — client params
  hard-coded to `None` regardless of what the client sent at `initialize`, because a
  stateless server kept no session to remember it from. Only **2026-07-28** repeats the
  client identity on every request, in `_meta`, which is why exactly those lines are
  populated. And the `2025-03-26` is `DEFAULT_NEGOTIATED_VERSION`, the value used when the
  header is **absent** — a fallback, not a negotiation, so it does not even mean the client
  speaks that version. Hence `user_agent` on the context: it is the one client signal
  present on every request whatever the protocol era. Two consequences worth keeping:
  a null row can never be attributed to a client from the MCP fields alone, and — since
  the `extensions` capability that declares `io.modelcontextprotocol/ui` is itself a
  2026-07-28 feature — a null row is *probably* a client that predates MCP Apps entirely
  and was never going to render a widget. Probably: that is an inference from the version,
  not something the logs say.
- **What the first day of prod traffic showed: four client identities, and claude.ai uses
  two of them** (2026-09-18, 40 lines carrying the fields):

  | `client_name` | version | protocol | capabilities | what it does |
  |---|---|---|---|---|
  | `Anthropic/ClaudeAI` | 1.0.0 | 2026-07-28 | `extensions`, `extensions:io.modelcontextprotocol/ui` | tool calls |
  | `claude-ai` | 0.1.0 | 2026-07-28 | `extensions`, `extensions:io.modelcontextprotocol/ui` | widget reads, nothing else |
  | `claude-code` | 2.1.276 | 2026-07-28 | `elicitation`, `roots` | tool calls |
  | `null` | — | 2025-03-26 | — | tool calls (see the entry above) |

  **claude.ai fetches the widget under a different identity than it calls tools with**, so
  `client_name` never matches across the two line types and is the wrong key to join on —
  one user in that window made 16 tool calls as `Anthropic/ClaudeAI` and then read the grid
  and the card as `claude-ai`. Join on the user instead: `resource_read` carries no
  identity of its own, but it shares `request_id` with the access-log line, which has
  `cognito_username` and `autods_user_id`.

  `extensions:io.modelcontextprotocol/ui` is the field that separates a client that renders
  the grid from one that does not — present on both claude.ai identities, absent on
  `claude-code`. That is what the capability-keys decision in **Conventions** was for, and
  it is the first thing to read on any new "no images" report.
- **The widget matrix: client × registration path** (rows 1–2 re-measured on mcp 2.x
  2026-09-15 against staging 0.7.3 and matching their 1.x reading, so the 2.x handshake
  changed nothing there; rows 3–4 measured 2026-09-18 against prod. Client versions were
  not recorded, so read every row as "this client, that date"):

  | Client | How the server was registered | Renders the widget? |
  |---|---|---|
  | claude.ai web | claude.ai connector | **yes**, and honours `visibility` |
  | Claude Desktop (chat) | claude.ai connector | **no** — shows raw `structuredContent` |
  | Claude Code | claude.ai connector | **yes** |
  | Claude Code | `mcpServers` entry in a client config file | **no** |

  **The second column was missing from the first version of this table, and its absence
  cost a day.** Read as a per-client matrix it says Claude Code does not render, which is
  false: the same client renders or does not depending on how the *same URL* was
  registered. Confirmed 2026-09-18 by an A/B inside one session that had both — the
  account connector `AutoDS Prod` and a hand-added `{"type": "http", "url":
  "https://mcp.autods.com/mcp"}` in `~/.claude.json` — where identical arguments drew a
  grid through the first and no grid through the second. The payload was byte-equivalent
  both times: a correct `images` block with `widget: "product-grid"`. So a report of "no
  images" is not evidence about the server, the deploy, or the payload until the
  registration path is known, and `client_name` on the audit line is what tells you.

  The Desktop *chat* app over a connector showing no grid is likewise the expected answer,
  not a fault. Both rows that read **no** are the false alarms this matrix exists to
  settle, because each looks exactly like a broken widget to whoever reports it — so
  establish client *and* registration path before believing any "shows no grid" report,
  and never grade either from what the assistant says about which client it is running in.
  Hence also the hard requirement that the text/`structuredContent` path stays correct on
  its own.

  **Local stdio is deliberately not a row.** This server has no stdio transport — it is
  HTTP-only — so reaching it that way needs a hand-written `mcp-remote` bridge, which no
  user has. That configuration is worth keeping as a *development* technique, for trying a
  widget change against a locally launched server before it goes to staging; it is not a
  client to compare against, and a result measured through a bridge cannot tell a client
  problem from a bridge problem. The three rows above are how the server is actually
  reached.
### The rendered widget: sizing, caches, captions, links

- **The widget's own "nothing arrived" diagnostic was armed on a fixed timer, and
  fired on healthy calls** (RD-92, found on the first staging release). The box read
  "No product payload reached this widget" while sitting under a grid full of
  pictures, and it went away on its own if the same search happened to be quicker —
  which reads as a flaky widget rather than as a message about timing. Two causes,
  both needing a fix. The timer ran 3 s from document load, but claude.ai loads the
  frame while the tool *input* is still streaming (`ui/notifications/tool-input-partial`
  is the first method the widget sees) and delivers the result only after the tool has
  run, so on any call slower than three seconds the deadline passed before the payload
  could exist. And the box could not be taken back: `render()` never touched it. So the
  timer is now an *idle* one — restarted by every inbound host message, on the reading
  that a host still talking has not finished sending — and `render()` clears the box if
  it printed anyway. Keep both halves: the idle timer alone still misfires on a long
  silent tool call, and the retraction alone leaves a box that flashes up on every slow
  search. The idle wait is a **minute**, and the empty wait is covered by a muted
  "Loading products…" line instead: at twenty seconds the box still flashed up on
  ordinary searches, and a user must never meet a technical diagnostic on a healthy
  call — it is there for a *broken* channel, where a minute costs nothing. Verified by
  driving the asset in headless chromium against a fake host;
  `test_the_diagnostic_is_idle_armed_and_retractable` greps the served asset, because
  nothing in CI renders HTML.
- **A tool result with no payload is an answer, not silence, and the widget must say so
  at once** (RD-148, found on the 2026-09-30 staging release check). The symptom: under
  an empty Marketplace search, the grid said "Loading products…" for a minute and then
  printed the "No product payload" box. The box itself listed
  `ui/notifications/tool-result` among the host methods seen, so the result did arrive.
  The cause is a mismatch between host and server. The host opens the widget for
  **every** call of a tool that declares it. The server adds an `images` block only when
  the answer has items (`extract_images` returns `None` otherwise, on purpose, and tests
  pin that). Three ordinary cases fall into that gap: an empty search, an unfinished
  1688 poll (no `images` until the scan is done, so an empty grid is not read as "no
  offers"; claude.ai shows one widget per poll), and an `isError` result, which has no
  `structuredContent` at all. The widget used to treat `tool-result` like any other
  message and only restarted the idle timer. Now a `tool-result` with no
  `autods.images/1` payload settles the widget: the timer stops for good and the wait
  line becomes "No products to show." (or "This call did not return products." for
  `isError`). Do not "clean this up" back into the idle timer. The idle timer cannot tell
  "the answer came and was empty" from "nothing came", and that is what showed users a
  technical box under a correct "nothing found" answer. The diagnostic is now only for a
  host that never sends a tool result. `render()` still runs if a payload turns up after
  settling. Verified in headless chromium against a fake host;
  `test_a_tool_result_without_a_payload_settles_the_widget` greps the served asset.
- **A widget change is invisible to an already-connected client until it reconnects, so a
  screenshot is evidence about the host's cache, not about the deploy** (RD-92). After a
  release, claude.ai kept rendering the *previously* served `ui://autods/product-grid`
  document — through a browser restart and a brand-new conversation — so a fix that was
  live on every replica looked like it had simply not shipped. What picked up the new
  document was disconnecting the connector, closing the tab, reconnecting and
  re-authenticating. Claude Desktop behaved the same way, so "I also checked the other
  client" does not rule the cache out. The trap is that the obvious readings — a failed
  deploy, a half-finished rollout, a CSS rule that does not work on the host — all fit the
  evidence, and chasing any of them is wasted. So **check the server side first**: read the
  resource back from the deployed host (the `ReadMcpResourceTool` against the connected
  server, or `scripts/mcp_call.py`) and compare it to the checkout. It takes seconds and it
  says which layer to look at; `scripts/mcp_token.py autods-public-staging` plus a handful
  of fresh sessions also tells a rolling deploy apart from a cache, since each connection
  reports `serverInfo.version` alongside the asset it serves. If this ever has to be fixed
  rather than worked around, the lever is putting the build version in the widget's URI, so
  every deploy is a URI no cache can answer with a stale copy.
- **The grid caption is shown in full, and truncating it is a product decision, not a
  styling one** (RD-92). Supplier titles are keyword-stuffed and the words that tell two
  near-identical listings apart sit at the *end*, so an ellipsis removes exactly what the
  user is choosing on; cells stretching to the tallest title is the accepted cost.
  A two-line `-webkit-line-clamp` shipped first and was wrong twice over — rejected on
  the product question, and broken on its own terms: the clamp bounds the CONTENT box
  and lets the next line paint into the element's own bottom padding, so it rendered two
  ellipsised lines *plus* a sliced third one, which reads as a rendering fault rather
  than as truncation. `test_the_grid_caption_is_not_truncated` keeps both clamping and
  `text-overflow` out of the asset.
- **Two of the web app's product routes are not the paths anyone would guess, and
  a wrong one still opens the app** (RD-92). A store product's page is
  `SINGLE_PRODUCT_PATH = '/products/:productId&:productStatus'` — the status is
  part of the path, in the same segment, after a literal `&` — so
  `/products/4242` matches **no** route and lands wherever the app's fallback
  goes. A draft is the same shape at `/upload/{id}&1`. And the Marketplace
  catalogue page is `/marketplace/all-products/:id`, not
  `/marketplace/products/:id`. Both wrong forms look like a working link from the
  outside: a tab opens, the app loads, and the person who clicked assumes the
  product is gone. Read the literal out of
  [`ui-platform-commons/src/routePaths.ts`](https://github.com/AutoDSTools/ui-platform-commons/blob/master/src/routePaths.ts)
  before adding a row to `_ROUTES`, never from a route *name* in `v2-frontend`'s
  `routesConfig.jsx` — that file imports the constants and shows none of their
  values. Note also that `v2-frontend`'s own `QuotesTable` builds a draft URL as
  `/drafts/{id}&1` via `getProductsListByProductStatus`, which matches no route
  in that file either; do not take another component's URL as confirmation.
- **Signed CDN URLs expire, and a widget refetches on scroll** (RD-92). TikTok
  marketplace URLs carry `t`/`ps`/`shp`/`shcp`; the rewrite deliberately leaves the query
  untouched (it authorises the object, not the size), but a persisted conversation
  reopened later shows broken images regardless. RD-69 shipped the first TikTok
  surfaces (the TikTok Analytics grid and card) on **accept-decay**: a grid is for
  choosing now, the full URLs are in `data` either way, and each cell's `link` to the
  app does not expire, so an old conversation loses its pictures but not its way back
  to the product. The rewritten sizes were fetched live from the TikTok CDN:
  `resize-jpeg:800:800` → `:256:256` and a non-square `crop-webp:1350:1800` →
  `:256:256` both load (~14 KB against 80–140 KB), so the signature does not cover the
  size. A proxy is still the fix if decay turns out to matter. Video covers are the
  exception, and why `get_tiktok_product_videos` has no grid: they carry their own
  `x-expires`, and on the staging rows RD-69 read it had already passed.
### OAuth discovery metadata

- **OAuth metadata URL fields are typed `str`, not `AnyUrl`/`HttpUrl`** — `AnyUrl` appends a
  trailing slash and breaks the byte-identity RFC 8414/9728 require between `issuer`/
  `resource` and the discovery URL. Don't "clean up" the types. Relatedly, the advertised
  host must come from `PUBLIC_HOSTNAME` (non-local), never `Host`/`X-Forwarded-Host`, and
  `"` is stripped from host- and claim-derived strings so nothing smuggles a quoted-string
  header injection into `WWW-Authenticate`/metadata.

## Local dev & debugging

- **PyCharm's "Debug" crashes the server** (while "Run" works): `pydevd` monkeypatches
  `asyncio.run` with a pre-3.12 signature, so uvicorn ≥0.30's `Server.run()` — which passes
  `loop_factory=...` — raises `TypeError`. Use `debug_server.py` (it `await`s
  `server.serve()` inside a plain `asyncio.run`), or upgrade to PyCharm 2025.1+.
- **Debug on the host as a single process with `--reload` OFF.** Reload runs the app in a
  child process the debugger never attaches to; the working directory must be the repo root
  so pydantic-settings loads `.env` and the default `manifests/` path resolves. No Redis is
  needed locally — the rate limiter falls back to an in-process bucket when `REDIS_URL` is
  unset.

## Testing

pytest + pytest-asyncio in auto mode (`asyncio_mode = "auto"`); tests live under `tests/`,
mirroring the source tree. Operations are defined inline in fixtures (see
`tests/mcp_server/conftest.py` `mcp_registry`/`mcp_settings`), and upstream calls are
mocked with `httpx.MockTransport`. `tests/conftest.py` snapshots/restores env vars and
resets the settings + JWKS caches around every test.

See `README.md` for the env-var reference (key knobs) and phase/RFC background, and
`settings.py` for the full schema.
