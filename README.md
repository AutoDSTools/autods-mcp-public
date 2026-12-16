# autods-mcp-server

Public MCP (Model Context Protocol) server for AutoDS. Exposes selected
AutoDSApi and ProductsResearch tooling to MCP-compatible clients
(Claude, Cursor, etc.).

This repo is the foundation for the Public MCP epic
([RD-50](https://autods.atlassian.net/browse/RD-50)). Phase A
([RD-51](https://autods.atlassian.net/browse/RD-51)) set up the repo
skeleton, the FastAPI app, structured logging, the Origin-allowlist
middleware, HTTPS enforcement (a startup settings validator plus a
request-level `X-Forwarded-Proto` guard) and the local Docker workflow. Phase B
([RD-52](https://autods.atlassian.net/browse/RD-52)) adds the Cognito
JWT verification stack. Phase C
([RD-53](https://autods.atlassian.net/browse/RD-53)) adds the MCP-spec
OAuth discovery endpoints (PRM, AS metadata) and the Dynamic Client
Registration shim. Phase D
([RD-54](https://autods.atlassian.net/browse/RD-54)) mounts the MCP
Streamable HTTP transport at `/mcp`, loads tool manifests, converts them
to MCP tool descriptors, and dispatches each tool call to the right
upstream service. Phase E
([RD-55](https://autods.atlassian.net/browse/RD-55)) finalizes the
launch endpoint set — the AutoDSApi manifests plus the hand-authored
ProductsResearch read endpoints (`manifests/products_research.json`,
and later the TikTok Analytics reads in `manifests/tiktok_analytics.json`) —
and adds the opt-in staging end-to-end smoke suite. Phase F
([RD-56](https://autods.atlassian.net/browse/RD-56)) hardens the server
for production: a stateless transport, Redis-backed per-user rate
limiting, audit logging, upstream error mapping, and graceful shutdown.

## Requirements

- Python 3.12
- [uv](https://docs.astral.sh/uv/) (dependency / virtualenv manager)
- Docker + docker-compose (for the local container workflow)

## Local development

First, copy the env template and fill in real values:

```bash
cp .env.example .env
# edit .env with your Cognito pool/region/client IDs
```

Then either:

```bash
uv sync
uv run uvicorn --factory autods_mcp_server.app:create_app --reload
curl http://localhost:8000/health   # {"status":"ok"}
```

Once per clone, install the git pre-commit hook. It runs
[gitleaks](https://github.com/gitleaks/gitleaks) on the staged changes and
refuses a commit that adds a secret:

```bash
make hooks   # uv run pre-commit install
```

The rules are gitleaks' defaults plus one allowlist in `.gitleaks.toml`: the
`<number>=<name>` enum tables in manifest text, which the default
`generic-api-key` rule reads as a key and value. Keep any new exception that
narrow — limited to one rule, one path and one value shape.

### Via Docker

```bash
docker compose up
curl http://localhost:8000/health
```

`docker-compose.yml` reads `.env` via `env_file`, so the same values
used by `uv run` are picked up by the container. Source is bind-mounted
into the container, so edits hot-reload.

## Connecting a client

The three deployed environments each expose the MCP Streamable HTTP
transport at `/mcp`:

| Environment | MCP endpoint |
|---|---|
| Local | `http://localhost:8000/mcp` |
| Staging | `https://mcp-staging.autods.com/mcp` |
| Production | `https://mcp.autods.com/mcp` |

Every environment is an OAuth resource server (see *Authentication* /
*OAuth discovery + DCR* below), so the client drives a browser sign-in
against Cognito the first time it connects. Cognito **exact-matches**
redirect URIs — no random loopback ports, no path wildcards — so each
client must use a callback that is pre-registered on the Cognito app
client *and* listed in that environment's `MCP_REGISTRATION_REDIRECT_URIS`
(local: `.env`; staging/prod: the helm `values-*.yaml` in
`autods-mcp-deploy`). The recipes below use callbacks that are already
registered.

### Claude Code

Claude Code needs the fixed OAuth callback port `2048` (its
`http://localhost:2048/callback` redirect is pre-registered in all three
environments). Add the server, then run `/mcp` and complete the browser
sign-in:

```bash
# Local (server running via `make run`)
claude mcp add --transport http --callback-port 2048 autods-public-local http://localhost:8000/mcp

# Staging
claude mcp add --transport http --callback-port 2048 autods-public-staging https://mcp-staging.autods.com/mcp

# Production
claude mcp add --transport http --callback-port 2048 autods-public-prod https://mcp.autods.com/mcp
```

Use exactly these names. Tools are namespaced by alias
(`mcp__autods-public-staging__list_stores_api`), so a consistent name is what tells
you — and an agent — which environment a call lands in; `docs/release-checks.md`
relies on it before it will run anything that writes.

Add `-s user` to register the server for every project instead of just
the current one (the default scope is `local`).

### Claude (web & desktop)

The claude.ai web app and the Claude desktop app authenticate through the
hosted `https://claude.ai/api/mcp/auth_callback` /
`https://claude.com/api/mcp/auth_callback` redirects (both pre-registered),
so there's nothing to configure by hand — two custom connectors are
already published:

- **AutoDS** → staging
- **AutoDS Prod** → production

Enable them from **Settings → Customize → Connectors** (the *Connectors*
menu), then authorize when prompted.

Note these two do **not** follow the `autods-public-*` alias convention above, and
"AutoDS" pointing at *staging* while "AutoDS Prod" points at production is exactly
the ambiguity that convention exists to remove. For a `docs/release-checks.md` run,
add the CLI servers by their canonical names rather than relying on these.

### Codex

Codex's default OAuth callback uses a random port and path, which can
never match Cognito's exact-match allowlist. Each environment therefore
pre-registers a **static** callback on port `2048` with a fixed,
per-environment path. Point Codex at it in `~/.codex/config.toml`:

```toml
# Staging
[mcp_servers.autods-public-staging]
url = "https://mcp-staging.autods.com/mcp"
mcp_oauth_callback_port = 2048
mcp_oauth_callback_url = "http://localhost:2048/callback/j1OexN-34suD"

# Production
[mcp_servers.autods-public-prod]
url = "https://mcp.autods.com/mcp"
mcp_oauth_callback_port = 2048
mcp_oauth_callback_url = "http://localhost:2048/callback/sSA0buWJ4hMg"
```

The callback path differs per environment (`j1OexN-34suD` for staging,
`sSA0buWJ4hMg` for prod) — it must match the URI registered in that
environment's `MCP_REGISTRATION_REDIRECT_URIS` exactly. Loosening the
server-side allowlist does not help; Cognito still rejects a mismatch.

### Cursor

Cursor (desktop) needs no OAuth settings of its own. Add the server in
**Customize → MCPs** (it opens `~/.cursor/mcp.json`), or edit that file
directly:

```json
{
  "mcpServers": {
    "autods-public-staging": {
      "url": "https://mcp-staging.autods.com/mcp"
    },
    "autods-public-prod": {
      "url": "https://mcp.autods.com/mcp"
    }
  }
}
```

The server then appears in the same menu with a **Connect** button, which
opens the browser sign-in.

Cursor registers all three of its redirect URIs in one request, and then
uses one of them for sign-in. Which one it uses depends on Cursor's own
feature flags. So all three are allowlisted in staging and production, both in
`MCP_REGISTRATION_REDIRECT_URIS` and on the Cognito app client (RD-181):

- `cursor://anysphere.cursor-mcp/oauth/callback`
- `https://www.cursor.com/agents/mcp/oauth/callback`
- `http://localhost:8787/callback`

If even one of them is missing from `MCP_REGISTRATION_REDIRECT_URIS`,
registration fails with `invalid_redirect_uri: redirect_uris not in
allowlist`. They are not in `.env.example`, so add them to your `.env` to
connect Cursor to a local server.

If the server does not appear in the menu after you save, check that
`mcp.json` is valid JSON. Cursor ignores a file it cannot parse and shows no
error. OAuth errors are in **Output → MCP Logs**.

### MCP Inspector (local debugging)

The MCP Inspector at `http://localhost:6274` points at a local server
(`make run`) and completes the OAuth flow via its
`http://localhost:6274/oauth/callback` redirect (registered locally and in
staging), then lists the manifest-defined tools. See *Manual end-to-end
test (C6)* below.

## Configuration

All settings come from environment variables. See
`src/autods_mcp_server/settings.py` for the full schema. Key knobs:

| Variable | Required | Notes |
|---|---|---|
| `MCP_ENV` | yes | `local` / `staging` / `prod` |
| `COGNITO_USER_POOL_ID` | yes | Cognito user pool that mints tokens |
| `COGNITO_REGION` | no (default `us-west-2`) | Used to compute the JWKS URL and `iss` claim |
| `ALLOWED_COGNITO_CLIENT_IDS` | yes (JSON list) | Access tokens are accepted only if their `client_id` is in this list |
| `COGNITO_PUBLIC_CLIENT_ID` | yes | client_id the DCR shim hands back to MCP clients; must also be in `ALLOWED_COGNITO_CLIENT_IDS` |
| `COGNITO_DOMAIN` | yes | Cognito Hosted UI domain (bare hostname or full URL); used to build authorize / token endpoints |
| `MCP_OAUTH_SCOPES` | no (default `email openid phone profile`) | JSON list of scopes published in PRM + AS metadata |
| `MCP_REGISTRATION_REDIRECT_URIS` | yes for `/oauth/register` | JSON list of redirect URIs the DCR shim will echo back. Must mirror the URIs pre-registered on the Cognito client |
| `FORCE_HTTPS` | yes in non-local | Set to `true` to acknowledge ALB-terminated TLS |
| `PUBLIC_HOSTNAME` | yes in non-local | Pins the PRM URL host (defends against `Host` / `X-Forwarded-Host` injection) |
| `AUTODS_API_BASE_URL` | no (default `https://api.autods.com`) | AutoDSApi upstream (`base_url_key: autods_api`) |
| `PRODUCTS_RESEARCH_BASE_URL` | no (default `https://products-research.autods.com`) | ProductsResearch upstream (`base_url_key: products_research`); deployed as the gateway's `/marketplace/api` route |
| `SCRAPERS_API_BASE_URL` | no (default `https://gw.autods.com/suppliers`) | Supplier scan upstream (`base_url_key: scrapers_api`, RD-95). **Must be the API gateway's `/suppliers` route, never the scrapers service itself**: the gateway swaps the caller's token for one the service accepts. Staging is `https://gw-staging.autods.com/suppliers`; a staging deploy without it falls back to the production gateway |
| `MCP_MANIFEST_DIR` | no (default bundled `manifests/`) | Directory the MCP runtime loads tool manifests from. Point at an empty dir to serve zero tools |
| `LOG_LEVEL` | no (default `INFO`) | |
| `REDIS_URL` | yes in non-local | Shared Redis backing the per-user rate limiter (`redis://` / `rediss://`). Unset in local falls back to an in-process limiter |
| `REDIS_USER`, `REDIS_PASSWORD` | no | ACL user for `REDIS_URL` (ElastiCache); used only when the URL carries no credentials of its own |
| `RATE_LIMIT_PER_MINUTE` | no (default `60`) | Per-user token-bucket ceiling; `0` disables this bucket |
| `RATE_LIMIT_PER_HOUR` | no (default `1000`) | Per-user token-bucket ceiling; `0` disables this bucket |
| `IMAGE_FETCH_TIMEOUT_SECONDS` | no (default `5`) | Per-**operation** timeout on the opt-in base64 thumbnail path (`include_images: true`), passed to httpx. On a streamed body its read timeout restarts on every chunk, so this does **not** bound how long a download lasts — that is the deadline below |
| `IMAGE_FETCH_MAX_BYTES` | no (default `8000000`) | Per-image byte ceiling before decoding — refuses an absurd original rather than second-guessing a legitimate 900 KB PNG. The image cap itself (20 × 252 px) is **not** configurable |
| `IMAGE_FETCH_DEADLINE_SECONDS` | no (default `15`) | Wall-clock bound on the whole thumbnail pass, across every image in one call. The only limit on how long a caller waits; images still in flight when it passes are dropped, and the short-set note says so |
| `AUTODS_APP_BASE_URL` | no (derived from `MCP_ENV`) | Web app a rendered product links to: `https://platform.autods.com` in prod, `https://v2-staging.autods.com` everywhere else. An override for a one-off host, not something a deploy has to set — the derived value is what keeps a staging deploy from handing out production links |
| `MIXPANEL_TOKEN` | no | Mixpanel project token for the tool-call event. Unset → analytics disabled (the local default) |
| `SENTRY_URL` | no | Self-hosted Sentry DSN (`https://<key>@sentry.autods.com/<id>`). Unset (or `MCP_ENV=local`) makes Sentry init a no-op. Delivered via External Secrets in staging/prod |
| `SENTRY_ENVIRONMENT` | no (default `MCP_ENV`) | Sentry environment tag. The release is derived from `__version__` in code, not an env var |
| `COGNITO_ATTR_NEGATIVE_CACHE_TTL_SECONDS` | no (default `21600`) | TTL for *negative* identity-cache entries (6h) |
| `COGNITO_ATTR_POSITIVE_CACHE_TTL_SECONDS` | no (default `86400`) | TTL for *positive* identity-cache entries (24h); the id is immutable but the cached `email`/`name` can change, so positives expire and refresh |

Non-local environments enforce HTTPS via `X-Forwarded-Proto` and refuse
to boot without `FORCE_HTTPS=true`, `PUBLIC_HOSTNAME`, and `REDIS_URL` set.

Product analytics (RD-63): on each tool call the server emits a **MCP Call
Received** Mixpanel event, keyed by the stable `autods_user_id`. The identity is
resolved from AutoDSApi (the `get_current_user` lookup — see *Self-identity*
below) and cached in-process + Redis; no AWS/Cognito-admin credentials are
needed. Tracking is fire-and-forget and fails open, and the event is skipped
when the identity is unresolved (never keyed on the Cognito `sub`). Logs
(`request` access line + `tool_call` audit line) carry `autods_user_id` +
`email` alongside `cognito_username`.

Error / performance reporting (RD-66): when `SENTRY_URL` is set (staging/prod,
via External Secrets) the server reports to the self-hosted
`sentry.autods.com`. Init is a **no-op** locally or with `SENTRY_URL` unset, so
dev/test runs send no events. The handled upstream/internal failures the server
returns as `CallToolResult(isError=True)` envelopes (see *Hardening* below) are
captured explicitly, since Sentry's automatic exception capture never sees them.
The bearer token is never passed into a Sentry scope, `send_default_pii` stays
off, and a substring-matching event scrubber (`sentry.py`) over-redacts
compound secret keys (`access_token`, `api_secret`, `user_password`, …); the
user is still identified by stable id + email via `set_user`. Traces are sampled
at 1%.

## Authentication (Phase B)

The server is an OAuth resource server. Protected routes depend on
`autods_mcp_server.auth.get_current_user`, which:

1. Extracts `Authorization: Bearer <token>`.
2. Verifies the JWT against the JWKS document published by the
   configured Cognito user pool — signature (RS256), `iss`, `exp` are
   checked by PyJWT; `client_id` is checked manually against
   `ALLOWED_COGNITO_CLIENT_IDS` because Cognito access tokens carry
   `client_id` instead of `aud`.
3. Returns a `UserContext` with `sub`, `email`, `groups`, and the raw
   token wrapped in `pydantic.SecretStr`.

On failure, the response is HTTP 401 with an RFC 6750-compliant
`WWW-Authenticate: Bearer resource_metadata="<url>"` challenge that
points clients at the (future, Phase C/C2) protected-resource metadata
document.

If Cognito itself is unreachable or returns a malformed JWKS, the
response is HTTP 503 instead — clients should retry rather than
re-authenticate.

The `JWKSClient` caches keys for `ttl_seconds` (default 24h), refreshes
on unknown-`kid`, and rate-limits all refresh attempts (success or
failure) to one per `min_refresh_interval` (default 30s) to bound both
unknown-kid amplification and Cognito-outage amplification.

## OAuth discovery + DCR (Phase C)

The server exposes three unauthenticated routes that let MCP clients
auto-bootstrap the OAuth flow:

| Route | RFC | Returns |
|---|---|---|
| `GET /.well-known/oauth-protected-resource` | 9728 | `resource`, `authorization_servers`, supported scopes |
| `GET /.well-known/oauth-authorization-server` | 8414 | Proxy AS metadata — `authorization_endpoint` and `token_endpoint` point at Cognito Hosted UI; `registration_endpoint` points back at us |
| `POST /oauth/register` | 7591 | DCR shim — returns the pre-created `COGNITO_PUBLIC_CLIENT_ID` and echoes back validated `redirect_uris` |

The DCR shim is a thin proxy because Cognito itself doesn't speak DCR.
MCP clients (Claude, Cursor, MCP Inspector) refuse to start the OAuth
flow without a `registration_endpoint`, so we hand them back the fixed
Cognito public client they would have used anyway, after validating each
requested redirect URI against `MCP_REGISTRATION_REDIRECT_URIS` (exact
match — globs would mask Cognito-side rejections).

Token verification still happens against Cognito's issuer
(`COGNITO_USER_POOL_ID` / `COGNITO_REGION`); the `issuer` field in our
AS metadata document is our own resource URL (so clients discover this
proxy via `/.well-known/oauth-authorization-server`).

The 401 `WWW-Authenticate` challenge wired in Phase B advertises the
PRM URL, completing the discovery loop:

1. Client GETs a protected MCP route → 401 with `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource"`.
2. Client fetches PRM, then AS metadata, then `POST /oauth/register`.
3. Client redirects the user to Cognito's `authorization_endpoint` and
   exchanges the code at Cognito's `token_endpoint`.
4. Client sends the resulting access token in `Authorization: Bearer …`.

### Manual end-to-end test (C6)

The MCP Inspector at `http://localhost:6274` can be pointed at a local
server (`uv run uvicorn …`) with OAuth enabled. With the Phase D `/mcp`
transport live, the Inspector completes the OAuth flow and then lists the
manifest-defined tools.

## MCP runtime (Phase D)

The MCP Streamable HTTP transport is mounted at `/mcp` (both `POST` and
`GET` for the SSE stream, per the MCP spec) behind the Phase B auth
dependency — an unauthenticated request gets the same RFC 6750 `401 +
WWW-Authenticate` challenge, which is what MCP clients follow to discover
the OAuth flow. On success the verified `UserContext` is carried through
to each tool call, and the dispatcher forwards the caller's own bearer
token upstream (the server never holds privileged credentials).

### Manifests

Tools are defined by JSON manifests under `MCP_MANIFEST_DIR` (default: the
bundled `manifests/`). The format mirrors
`autods-mcp/generated/servers/<server>/operations.json`, extended with the
fields the public server needs — two of them per operation:

- `annotations` — `{ title, readOnlyHint, destructiveHint }` per operation.
  The server **refuses to boot** if any tool lacks a `title` or lacks both
  hint flags (D5).
- `base_url_key` — which upstream serves the operation (`autods_api` →
  `AUTODS_API_BASE_URL`, `products_research` → `PRODUCTS_RESEARCH_BASE_URL`,
  `scrapers_api` → `SCRAPERS_API_BASE_URL`).
  Set per-operation or once at the manifest level; one running server can
  route different tools to different upstreams. An operation served *by this
  server* declares `handler` instead — see **Playbooks** below.

One optional field is worth knowing about: `fixed_query` (RD-95), a map of
query values sent on every call and never offered to the model. It is for an
endpoint that serves several stores where the tool is only ever about one —
`store=offers_1688` on the image search. A value the model must fill with a
constant is a value it can fill wrong; and it cannot be written into `path`,
because httpx replaces a URL's query string when the call adds its own.

A `str` parameter may also carry a `pattern` (RD-69): a JSON Schema regex that
goes into the tool's `inputSchema`, so a call whose value does not match is
refused as `invalid_arguments` naming the parameter, before anything is sent.
It is for ids whose format is fixed by construction and that the upstream
answers badly when wrong — the TikTok Analytics `product_id` (32 lowercase hex
characters) and `internal_id` (digits), where the wrong one is a 500 on two
endpoints and an empty list on the third.

An `int` parameter may carry a `maximum` (RD-203). It goes into `inputSchema`
the same way, so a larger value is refused as `invalid_arguments` before
anything is sent. Unlike `pattern`, it narrows what the upstream would accept,
on purpose: it caps `limit` at 50 on the catalog list tools whose page size is
a query parameter (`get_winning_products`, `get_recommended_products`,
`get_tiktok_products`, `get_tiktok_product_videos`), so one call cannot copy a
large part of the catalog. `search_products` has the same cap in its
`body_schema`. The parameter `description` states the cap too.

Each operation's path/query/header parameters (plus a free-form JSON `body`
when present) are converted into a pydantic model whose JSON schema becomes
the tool's `inputSchema`.

The manifests under `manifests/` are maintained by hand: add a new operation
as a JSON entry with its `parameters`, `has_json_body`/`request_body_required`
flags, `annotations` (`title` + at least one hint), and `base_url_key`. The
server runs its startup lints and refuses to boot if any fails, so a
malformed manifest can't reach a client: (1) every operation must have an
`annotations.title` and at least one hint; (2) integer enum fields in a
`body_schema` (e.g. `product_status`, `status`, `region`, `site_id`,
`buy_site_id`, `inventory_status`, `action_source`) must be typed as integers, never strings;
(3) the concatenated `instructions` (below) must be at most 6000 characters;
(4) a `business_errors` block (below) must declare at least one path, and its
operation's `notes` must mention `ok`; (5) each operation declares exactly one
of `handler` / `base_url_key`; (6) the six playbook lints (below); (7) a
`fixed_query` key must not also be a declared parameter, and a locally-handled
operation carries no `fixed_query`; (8) every `omit` path (below) is well formed,
gives its reason, names a served tool in `see` when the data is available there,
and its operation's `notes` mention the `omitted` field; (9) a parameter
`pattern` is on a `str` parameter, compiles, and is anchored with `^…$`;
(10) a parameter `maximum` is on an `int` parameter.

#### Destructive tools

`annotations.destructiveHint` is what an MCP client reads to decide a tool needs
the user's confirmation before it runs, so it is set — together with an explicit
`readOnlyHint: false` — on every operation that changes something a user would
not want changed by accident. Four operations carry it:

- `publish_drafts_to_marketplace` — puts the store's drafts in front of buyers.
- `create_1688_sourcing_request` and `request_manual_sourcing` — each spends one
  auto-order credit the moment the request is accepted. The charge cannot be
  refunded and the request cannot be cancelled, which is what makes them
  destructive: the call creates rather than destroys, but the money is gone
  either way and the annotation exists to drive client behaviour, not to satisfy
  a taxonomy. The hint is not the whole warning, though — a client's prompt says
  a tool is destructive and never what it costs, so both tools state the price
  in the first paragraph of their own notes. See **Sourcing writes** below.
- `delete_product` — removes one product from one store, and with
  `remove_from_marketplace: true` deletes its live listing from the sell channel
  (Shopify, eBay, …) as well. It cannot be undone from here: re-listing means
  uploading the product again. `remove_from_marketplace` is **required and has
  no default**, so the caller has to choose between "also take it off the
  channel" and "untrack it and leave it selling"; a call that omits it is
  refused with `invalid_arguments` before anything is sent.

The hint is advice to the client, not an authorization mechanism — the upstream
still applies the caller's own permissions, and `delete_product` needs the
account's `Drafts` or `EndProducts` privilege group.

#### Server instructions

Each manifest may carry an `instructions` string. They are concatenated in
sorted-filename order and passed to the MCP `Server`, which puts them in
`InitializeResult.instructions` — the text a client surfaces in the model's
system prompt (Claude Code shows it under an "MCP Server Instructions"
heading). To see exactly what a live server advertises:

```bash
uv run python scripts/mcp_call.py instructions   # just the tier-4 block
uv run python scripts/mcp_call.py descriptors    # the whole handshake, as JSON
```

`descriptors` dumps what `list` omits — every tool's `description`,
`inputSchema` and annotation hints, plus the `serverInfo` version stamp that
pins which build answered. That is the payload release-check section C grades,
and the reason to read it from the wire rather than from the client's own UI: a
client that loads tools lazily can render nothing for a server whose handshake
carried the text perfectly.

Because that text rides in the system prompt on every model turn and sits in
the client's cached prefix, it is kept to an **index**: where to start, and the
handful of invariants that hold across every tool (enums are integers,
`store_ids` is a path parameter, `ok` is a transport-level signal only). It
lives in `manifests/_server.json`, a manifest with no operations. Anything
needed to form a specific call belongs in that tool's `inputSchema`, and
anything describing one tool's contract in its `description`/`notes` — both
arrive attached to the tool, which is cheaper and more reliable. An empty
`instructions` is normal for a domain that has nothing to add. The 6000-char
boot lint is what keeps the channel from growing back.

#### Polling conventions (RD-91)

Some upstream operations accept work and finish it later — `upload_products` returns a
`bulk_action` before anything is in the store. The web app watches those over
Pusher/SSE; this server has no push channel, so an MCP client polls instead, and the
cadence is part of the manifest text rather than something the server enforces (no
per-operation timeout, no blocking wait).

The documented cadence, stated numerically because vague guidance produces either one
poll or forty: **first poll ~10 s** after the write, **then every ~15 s**, stopping
after **10 attempts** (~2.5 min at that cadence) — then report what is still unfinished.
The attempt count is the ceiling; the duration follows from it. It replaces the
browser's 3 s / 120 s loop, which is right for a page and wrong for an agent (a tool
round-trip is already seconds, and each attempt costs a model turn).

It is delivered on three channels at once — the polling tool's `notes`, the playbook
runbook, and one clause of the server `instructions` — and
`tests/mcp_server/test_polling_conventions.py` asserts all three carry the same
numbers and that they arrive at a real client.
`docs/polling-conventions.md` holds the whole convention: the cadence, the completion
state machines, the scrapers' three-state read, and the rate-limit budget behind it.

#### Business errors inside a 200

Some upstreams answer a request they refused with HTTP 200 and an error code
inside the payload, which makes the envelope's `ok` misleading on its own. An
operation can declare where those codes live and what each one means:

```json
"business_errors": {
  "paths": ["data.*.error.error_code"],
  "codes": { "PRODUCT_OOS": "This offer is out of stock. Pick a different offer." }
}
```

`paths` are dotted paths into the upstream payload (`*` matches every element
of a list or value of a dict). Write them in the upstream's **wire** spelling,
checked against a live response: the scrapers send `error_code`, while the web
app's own request helper renames it `errorCode`, and a path in the wrong case
simply never matches — nothing reports it. On a match the envelope gains a
`business_error` list of `{code, message}` **next to** `data`; `data` itself is
always the upstream payload verbatim, and an operation without the block gets
an untouched envelope.

This applies to a rejection inside an HTTP 200 only. A refusal the upstream
reports with a non-2xx status is mapped to a generic typed error whose detail is
logged server-side and never echoed to the caller, so it can't be surfaced as a
recovery hint this way.

#### Removing fields from a response (RD-146)

`data` is the upstream payload as it was sent, with one exception: an operation
can name fields the server **removes** before answering. It is for three cases
only — an answer too big for a client to hold, a credential the model must
never see, and (RD-182) a field that helps someone copy our catalog while the
model and the user's next step do not need it — and only where no upstream
parameter can ask for less (`projection` on `list_products` is the preferred
tool when it exists).

```json
"omit": [
  {
    "path": "results.*.description",
    "reason": "available_from_tool",
    "see": "get_product_by_id",
    "detail": "Supplier HTML, 10-30 KB per page of results on staging."
  }
]
```

- `path` uses the `business_errors` notation, relative to `data`; its last
  segment is the key removed from every dict the rest addresses, so it cannot be
  `*`. There is deliberately no "keep only these fields" form: it would silently
  drop every field the upstream adds later.
- `reason` is one of `duplicate`, `internal_detail`, `available_from_tool`,
  `credential` or `protected`. `protected` (RD-182) is a field that has value
  outside AutoDS, to someone copying our catalog, and that the model does not
  need: our usage counts, UPC/EAN, the supplier's page URL. The user still sees
  it in the web app. `detail` is the evidence, for the reviewer. `see` names the tool
  that returns the removed data, and is required with `available_from_tool`.
- Removal runs **after** `business_errors` and `images` have read the full
  payload, so an error code or a picture can never be trimmed away first. The
  dispatcher itself still forwards verbatim, which is why self-identity
  (RD-68) is unaffected.
- The paths that matched are listed in an `omitted` field beside `data`, as
  `{path, reason, see?}`. An operation without the block — or an answer where no
  path matched — gets an untouched envelope.

These tools use it today:

| Tool | Removed | Why |
|---|---|---|
| `get_similar_products` | `results.*.images`, `.variations`, `.description`, `.item_specific` | each result is a full product document; one page measured 267 KB on staging, mostly image galleries. `get_product_by_id` returns them |
| `get_similar_products` | `results.*.url`, `.product_identifiers`, `.view_count`, `.import_count`, `.rank_coefficient`, `.spv_param`, `.health_param`, `.created_at_real`, `.private_supplier.autods_user_id` / `.id` / `.store_type` | the same fields as `get_product_by_id` below, in snake_case |
| `get_product_by_id` | `url`, `productIdentifiers`, `viewCount`, `importCount` | protected (RD-182): the supplier's page (for a Marketplace product, the supplier's Shopify admin URL), UPC/EAN, and our own usage counts. The import takes the bare supplier id, and the notes point the model to the AutoDS `link` in the `images` block |
| `get_product_by_id` | `rankCoefficient`, `spvParam`, `healthParam`, `meta`, `createdAtReal`, `privateSupplier.autods_user_id` / `.id` / `.store_type` | internal detail: ranking scores, and the Marketplace supplier's account ids |
| `search_products` | `results.*.private_supplier.autods_user_id`, `.id`, `.store_type` | internal detail: the Marketplace supplier's account ids. The policy fields stay |
| `get_recommended_products` | `results.*.url`, `.autodsProductId`, `.parentId` | `url` is protected; the other two repeat `_id` and the requested id |
| `get_tiktok_products`, `get_tiktok_product_details` | `seller_image`, `is_blurred`, `is_saved`, `origin_category_id`, `top_sales_in_origin_category`, the four `*_updated_at` (under `products.*` on the list) | internal detail of the data pipeline and the web app's table. Every sales window, `gained_units_sold` and both ids stay |
| `get_tiktok_product_overview` | `legend` on every point of the four series | chart label text that repeats `x` and `y`; about half the answer |
| `search_1688_offers_by_image` | `data.*.start_request`, `.response_received`, `.scraping_time`, `.same_response_counter`, `.same_response_since`, `.sold_by_seller_id`, `.prime`, `.prime_pantry` | scraper bookkeeping, and Amazon fields that are empty on 1688 |
| `get_store_quote`, `list_store_quotes`, `set_store_quote_shipping_option`, `request_manual_sourcing` | `shipping_options` (`results.*.shipping_options` on the list) | all four answer the same store-quote record; the upstream repeats every option in this list several times, and `list_store_quote_shipping_options` returns each once |
| `get_1688_product_details` | `data.*.variations.*.shipping_by_region.US`, `data.*.shipping_by_region.US` | a copy of `shipping`, which the upstream fills from exactly this key. Other countries stay. One 20-variation offer went from 378 KB to 199 KB on staging |
| `get_1688_product_details` | the five scraper bookkeeping fields as on the search, `data.*.variations.*.scraped`, `data.*.item_input_id`, `data.*.variations.*.url` | scraper bookkeeping, the offer id again, and the offer's `url` repeated per variation. Variation ids, attributes and shipping `extras` stay |
| `get_current_user` | `*.intercom_user_jwt` | credential |
| `get_marketplace_settings` | every field but `region` and `currency`: `id`, `cognitoUsername`, `language`, `approvalStatus`, `denialCause` and the eight `is*` onboarding flags | internal detail: ids, and the state of the Marketplace *supplier* program, which the model reads as facts about the user's account (`isOneStoreConnected: false` next to a list of stores) |
| `list_stores_api` | `*.store.autods_store_token`, `*.store.ebay_eias` | credentials |

Every shipped path is tested against a recorded upstream answer
(`tests/mcp_server/data/omit_payload_samples.json`), and the suite fails on a
path that matches nothing. At runtime, a `credential` path that removes nothing
from a non-empty answer means the upstream changed shape and the token went
out: the server logs an `omit_credential_unmatched` warning and sends a Sentry
event naming the paths (never the payload).

#### Playbooks (RD-100)

Some goals need several tools called in order, and nothing in a single tool
descriptor says so — an agent that stops after step 2 of 3 leaves work that
looks done and isn't. A **playbook** declares one such chain as data, in
`manifests/playbooks/*.json`:

```json
{
  "name": "product_import",
  "title": "Import products into a store and confirm they landed",
  "when_to_use": "The user wants supplier products added to one of their stores…",
  "entry_operation": "upload_products",
  "steps": [
    {
      "operation_id": "upload_products",
      "goal": "Submit the chosen supplier products to the store…",
      "requires": [{"param": "store_ids", "from_operation": "list_stores_api", "field": "id"}],
      "then": ["get_bulk_action_items"],
      "incomplete_alone": "Nothing is in the store until the bulk job finishes.",
      "on_failure": {
        "idempotent": false,
        "left_behind": "The bulk job may have started even though the call errored.",
        "verify_with": {"operation_id": "find_product_by_buy_id", "how": "buy_id = each asin sent, as a bare id"},
        "then": "A product back: continue from it. None at the ceiling: nothing landed; resubmit as is.",
        "ask_user": true
      }
    }
  ],
  "done_when": "list_products returns the submitted products…",
  "body": "…the markdown runbook…"
}
```

Step numbers, the default successor (the next step in the list) and the
`operation_id → steps` index are all **derived**, never authored, so renumbering
a chain or adding an operation to a second chain can't desynchronise them. Six
boot lints cover the rest: every referenced operation must be registered, every
`requires[].param` must be an input its own step accepts, names must be unique
and every step reachable from `entry_operation`, a non-final destructive step
must say what stopping costs (`incomplete_alone`), a non-idempotent destructive
step must name a **read-only** operation that establishes whether the write
landed (`verify_with`), and every rendered string must fit its channel.

A client meets a playbook on four channels, by when the text is needed:

- **`get_playbook`** — one tool, `name` an enum of the registered playbooks,
  returning the whole runbook. The runbook therefore costs nothing until an
  agent enters the flow, and the enum doubles as the index of what exists.
  It is answered by this server (no upstream call) and is otherwise an ordinary
  tool: rate-limited, audited, tracked, and returning the usual envelope.
- **the result envelope** — a successful call of a non-final chain step gains a
  `playbook` field *beside* `data` (`{name, step, next, incomplete_alone,
  runbook}`, at most 200 serialized characters), so the nudge is in context
  exactly when the agent has just finished that step.
- **the error text** — a failing chain step whose `on_failure` is declared gets
  the chain consequence appended to the `isError` message ("this step is not
  idempotent … verify with `find_product_by_buy_id` … before retrying"). An error result
  carries no `structuredContent`, so this is the only way to deliver it, and it
  is the half that prevents a duplicated write.
- **the tool `description` and `instructions`** — one bounded pointer each
  (`Step 1 of 8 in playbook "tiktok_to_sourced_product" — call get_playbook for
  the full chain.`) and one generated index line per chain. No step bodies in
  either.

One tool can be a step of several chains, and nothing in a request says which one
the caller is following (the transport is stateless, so there is no session that
could have remembered). Where that happens, both result-carried hints say less
rather than guessing: the envelope hint names the candidate chains and points at
`get_playbook` instead of stating a step number, and the error text keeps only the
clauses every candidate agrees on — resolving the disagreements towards caution,
so "not idempotent" wins over "idempotent". A confident wrong answer about what an
unfinished chain left behind is worse than one extra call.

Two playbooks ship:

| Playbook | Steps | What it is for |
|---|---|---|
| `product_import` | `upload_products` → `get_bulk_action_items` → `list_products` | import supplier products and confirm they are in the store |
| `tiktok_to_sourced_product` (RD-110) | `get_tiktok_products` → `upload_products` → `get_bulk_action_items` → `list_products` → `search_1688_offers_by_image` → `get_1688_product_details` → `create_1688_sourcing_request` → `list_store_quotes` | take a TikTok Analytics product to a live listing with a 1688 supplier and Auto-Order |

The sourcing chain is not done when its last step reads `linked`: that status is
set even when a pairing matched none of the offer's variations. Its `done_when`
and runbook require one more `list_products` read, checking each variation's
`active_buy_item.item_id_on_site`. That read is text, not a ninth step, because an
operation may appear only once in a chain and `list_products` is already step 4.

`upload_products`, `get_bulk_action_items` and `list_products` are steps of both
chains, so since RD-110 they get the shared-step hints described above: no step
number in the envelope hint, and a merged failure tail. `list_products` names only
the sourcing chain in its hint, because it is the last step of `product_import`.

Playbooks are also mirrored as `autods://playbook/<name>` resources with
`mimeType: text/markdown`, for hosts that let a user attach a resource:

```bash
uv run python scripts/mcp_call.py resources
uv run python scripts/mcp_call.py get_playbook '{"name":"product_import"}'
uv run python scripts/mcp_call.py get_playbook '{"name":"tiktok_to_sourced_product"}'
```

#### Product images (RD-92)

Product photos used to be plain CDN URLs buried in the JSON envelope: neither
the model nor the user ever saw a picture, which makes "pick the one that looks
right" impossible to do visually. Three things now ship together.

**1. An `images` block in the envelope.** An operation declares, as manifest
data, where the items are and where each item's images are:

```json
"images": {
  "item_path": "results",
  "image_paths": ["main_picture_url.url", "images.*.url", "variations.*.main_picture_url.url"],
  "per_item": 1, "max": 20,
  "label_path": "title", "id_path": "id",
  "widget": "product-grid", "base64": "off"
}
```

Paths are resolved by the shared `payload_paths` resolver — dotted, with `*`
fanning out over a list's elements or a dict's values, the same notation
`business_errors` uses — and are tried **in order per item, first match wins**,
because a product carries several plausible image fields and they are not
equally good. The result lands as an `images` field *beside* `data`, never
inside it, so `data` stays the upstream payload verbatim. Boot lints reject a
block with no paths, bracket-notation paths, `per_item × max > 20`, a widget
nothing serves, or an operation whose `notes` never mention thumbnails.

**2. `ui://autods/...` widgets** (MCP Apps). `product-grid` and `product-card`
are hand-written, self-contained HTML documents with no build step, served as
resources with `mimeType: text/html;profile=mcp-app` alongside the playbook
mirror. A tool opts in via `_meta.ui.resourceUri`, and `_meta.ui.csp` declares
the supplier CDN origins the host's sandbox must approve — on the list entry
*and* on the read response, because the host renders from the read. In a client
that renders MCP Apps this costs **zero vision tokens** for any number of
products: the browser fetches the images. The widgets are read-only by
construction — no `tools/call`, no `ui/message`, nothing that could mutate
state and duplicate a write.

**3. A CDN thumbnail-rewrite table** (`image_rewrites.py`), as config data per
host family: Amazon's `._SS256_.`, Shopify's `?width=256`, eBay's `s-l225`,
TikTok's `:256:256`, and the rest RD-82 measured against real bytes. Where a
host offers no small variant — about half of `list_products`, all of it in the
scraper bucket — the original URL is used unchanged, which in a 120 px grid cell
costs bandwidth rather than tokens.

Opt-in base64 is the fourth piece and exists for a different reader. When the
**model itself** has to judge a picture (a hero shot that is really a size
chart, a watermark, a collage of unrelated items), `include_images: true`
attaches `ImageContent` blocks — fetched, downscaled to 252 px by resampling and
re-encoded server-side, capped at 20, with a note whenever the set came back
short. It is priced in its own parameter description: 81 vision tokens per
image, ~1,620 for a full set, and again on every later turn, because the blocks
stay in the conversation once attached.

One tool offers it — `get_product_by_id` — and it defaults to off there. The
discovery grids withhold it: a result set is something the *user* picks from,
which the widget does at no token cost, so the flag would mostly buy a model
that sets it out of habit. `list_products` withholds it for its own reason (half
those images have no small variant to fetch).

This is the one path that does real work in the request process, so it is
bounded for the pod's sake rather than the picture's. Decoding drafts before it
loads (libjpeg decodes straight to a reduced size, so the full-resolution buffer
is never allocated), refuses a frame that would still decode to more than 25M
pixels before any buffer exists, aborts a download the moment it passes
`IMAGE_FETCH_MAX_BYTES` instead of measuring one that already finished, and runs
in a private four-thread pool so concurrent calls cannot multiply into the
container's memory limit. Downloads pass through a second, process-wide gate for
the same reason the decode pool is process-wide: a per-call limit is multiplied
by however many callers opt in at once, and each download in flight is holding
its bytes in memory while it waits for a decode slot.

The pass is also bounded on the clock, by `IMAGE_FETCH_DEADLINE_SECONDS`. That
is a separate knob from the per-image timeout and not a redundant one:
`IMAGE_FETCH_TIMEOUT_SECONDS` is httpx's per-operation bound, and because the
body is streamed its read timeout restarts on every chunk — a host sending a
little data at a time never trips it. The deadline is shared by every image in
the call and is absolute, so a slow host costs its own picture rather than the
answer.

It is also bounded in *where* it will connect. The server fetches only from the
origins the widget's CSP already declares, re-checked on every redirect hop, so
an in-cluster fetch driven by scraped supplier data can never be pointed
somewhere the sandboxed browser fetch could not go. Those fetches use their own
HTTP client, not the one the dispatcher forwards on — httpx keeps a cookie jar
per client and files every response's cookies into it, and supplier CDNs are not
somewhere to accumulate state on the client the AutoDS upstreams share.

A frame that trips any of these is dropped like any other failure, with its URL
still in the response and the short-set note saying so.

The text and `structuredContent` path stays correct on its own. Claude Code,
Cursor and MCP Inspector render no widget, and Claude Desktop over a *remote*
connector shows raw `structuredContent` — so the `images` block is also the
compact, ordered "here are the pictures" list those clients read.

### Self-identity (RD-68)

The caller's own AutoDS identity (`id`, `name`, `email`) is resolved by the
`get_current_user` tool (`manifests/users.json`, AutoDSApi `GET /users/list/` —
which returns just the authenticated user). `SelfIdentityResolver`
(`identity.py`) dispatches this operation with the caller's already-forwarded
bearer token — no privileged credentials — and is exposed on `app.state` for
downstream consumers (e.g. log/analytics enrichment). It **fails open**: any
dispatch error, non-2xx, or unparseable payload resolves to `None` and never
breaks auth or a tool call.

### Entitlements and credit balances (RD-89)

`get_current_user` deliberately exposes only `id`/`name`/`email`, so it cannot
answer "may this account do X". `get_user_subscription` (`manifests/users.json`,
AutoDSApi `GET /subscriptions/user-subscription/`) is the read that can: one
parameterless call returns `user_addons[]` (which add-ons the account holds),
`user_credits[]` (the balances it can spend) and `user_packages[]` (plan
context). It is the pre-flight call for an entitlement-gated flow, and the first
call to make when another tool answers `forbidden` — it is permitted for every
account status, so it still answers when the others refuse.

Three things about the response are documented in the tool's `notes` because a
caller gets them wrong otherwise:

- **Active means present and not canceled.** `expired` (`3`) still counts as
  active — this mirrors how the platform itself decides — and a missing entry
  means the account never held the add-on.
- **The enum renderings in one response are not uniform.** `addon_type` is a
  name (`"product_hub"`), add-on/package `status` is an integer (`1`/`2`/`3`),
  and `credit_type` is a numeric code delivered as a *string* (`"1"` =
  auto-order credits, `"2"` = product-finder, `"3"` = AI-rewrite) — the one
  place an AutoDS enum arrives neither as an integer nor as a name.
- **An absent credit entry is not a confirmed zero.** The auto-order entry is
  omitted both when the balance is zero and when the upstream balance source
  didn't answer inside its timeout, and the response can't distinguish them.

Answering the call reconciles the account against that separate balance source
under a bounded wait, so its latency is less predictable than a plain read
(0.35–1.3 s measured against staging, with a few seconds still in contract).
Call it once per task and keep the answer — it is not a polling tool.

### Category ids for product search (RD-108)

`search_products` can restrict a search to a product category, but the filter
takes a 24-character hex id — and until this tool there was no way to obtain
one through MCP, so the filter was documentation for something a client could
not do. `get_categories` (`manifests/products_research.json`, ProductsResearch
`GET /categories/`) is the lookup: one parameterless read returning the whole
tree as `{value, label, children}` nodes.

Its `notes` carry the three things a caller gets wrong, all of which fail
silently rather than erroring:

- **`value` is the only unique key.** It is exactly what the `search_products`
  category filter takes (`value_type: "objectId"`, `op: "="`).
- **`label` is unique only among siblings.** `Clothing`, `Pants`, `Shorts`,
  `Shoes` and `Accessories` each exist under `Women`, `Men`, `Girls` and
  `Boys`; `Mirrors` exists under two unrelated parents. Resolving a category by
  matching a label anywhere in the tree picks one of several unrelated
  subtrees and returns a confident wrong answer.
- **A parent id matches its whole subtree**, so the useful move is to filter by
  the broadest category that fits the intent rather than to collect leaf ids.

The tree arrives in a single response (there is no paging and no way to request
one branch) and changes a few times a year, so it is a call-once-per-task read.

### A product's "Ships To" regions (RD-178)

The Marketplace keeps one product as a separate listing per "Ships To" region
(US, UK, DE, FR, IT, ES, AU, CA, BR, and ALL = "All Other Regions"), and each
listing has its own product id. `get_product_by_id` returns shipping for its own
region only, so before this tool no MCP tool could say which regions a product
ships to. `get_product_regions` (`manifests/products_research.json`,
ProductsResearch `GET /products/{product_id}/regions`) takes the id of any of
those listings and returns price and shipping for every region that has one,
with each region's own `product_id`. The server forwards the answer unchanged.

Its `notes` carry the readings that otherwise reach the user as false claims:

- **`regions_without_data` is not "does not ship there".** It only means the
  catalog has no current listing of this product, of the same kind, in that
  region. Regular and winning-product listings are matched separately, and a
  deleted listing's own region is reported here too.
- **`locked_regions` and the "unexpected redirect" error mean the Product
  Finding Hub add-on is missing**, the same as on `get_product_by_id`. Not a
  fault, and not something to retry.
- **`updated_at` is per region.** Regions are refreshed separately, so one can
  be weeks or months older than another.
- **`shipping` belongs to the cheapest in-stock variation only.** `days` is a
  single number, `warehouse` is where it ships from, and `method` can be null.

### The account's "Ships To" setting (RD-180)

The Marketplace "Ships To" region and the currency are one setting per user,
not per store. `search_products` searches only in that region and returns
prices in that currency, so the model needs the setting to explain results.
`get_marketplace_settings` (`manifests/products_research.json`,
ProductsResearch `GET /user_settings/`) reads it. It takes no parameters. The
upstream answer also carries ids, the UI language, and the onboarding and
moderation state of the Marketplace supplier program; the tool's `omit` block
removes all of those (see **Removing fields from a response**), so the model
gets only `region` and `currency`. The setting can only be changed in the
AutoDS web app.

The setting is deliberately not added to `get_current_user`. That tool reads
AutoDSApi, and the server uses it for identity.

`list_stores_api` also has a `region` field, and users read it as this
setting. It is not: it is the marketplace country site the store is connected
through, set only for eBay and TikTok Shop stores, so it is `null` for
Shopify, WooCommerce, Etsy and the others. Its `notes` say so and point to the
new tool.

### Product search filters (RD-107)

`search_products` forwards each `filters[].name` upstream as a field name, so the
usable filter set is the whole indexed product document — and unguessable from
anything a client can see. The manifest documented three example names and none
of the ones the Marketplace UI itself ships, which left an agent unable to
reproduce even the basic Marketplace experience: no way to restrict a search to
Marketplace (private-supplier) products, or to filter by category, price,
shipping time, ships-from country, or supplier.

The vocabulary is therefore carried in the tool's `inputSchema` — the
`filters[]` item schema of its `body_schema`, emitted verbatim into the tool
descriptor — and not in the server `instructions`: it is what an agent needs to
form *this* call. It names each filterable field with the `value_type` and `op`
that field takes, the ships-from country codes (a fixed set with no lookup
endpoint of its own), and the comma separator `between` and `in` require.

Four things in the same schema exist because the alternative is a silent wrong
answer rather than an error:

- **An unfiltered listing is `filters: []`**, and `filters` is a *required*
  property. The previous text said to omit it, which is the one shape the
  upstream refuses — so rather than document our way around a 500 that another
  team owns, the schema gate refuses the body outright: the caller gets a typed
  `invalid_arguments` naming the missing field and no upstream call is made. The
  empty list still passes, which is the half a blanket "must be non-empty"
  would have broken.
- **`between` takes `"20,25"`.** The `min-max` dash form documented on
  `get_winning_products` is not accepted here — the two tools' range syntaxes
  are not interchangeable.
- **`order_by.name` lists the sortable fields.** Any string is accepted and a
  text field is then refused upstream, so `title` looked like a valid choice.
- **`limit` caps at 50 and `offset` at 9999, the last item inside the
  10,000-result window.** A result is roughly 2 KB, so an uncapped page could
  exhaust a client's context in one call; an `offset` past the window used to be
  refused upstream and is now refused by the schema. Crossing the ceiling
  *within* the window is not refused at all — `offset: 9999, limit: 2` returns
  one result — so the ceiling announces itself as a short page, not as an error.

The response-side contract stays in `notes`, where it is needed to *read* a
response rather than form the call: results are card-shaped (12 fields —
`get_product_by_id` for the full document), no total count is returned, and a
short page near the ceiling is not proof the catalog is exhausted. `condition`
was removed outright: the search path never applied it, so the `"or"` it
advertised silently returned nothing.

### Sourcing requests (RD-93)

A **sourcing request** — a "store quote" in the AutoDS API — asks a sourcing
supplier to quote one of a store's products, and attaches the supplier's offer
to that product once it arrives. Four read-only operations in
`manifests/store_quotes.json` cover it:

| Tool | Answers |
|---|---|
| `list_store_quotes` | the requests on one or more stores; filtered on `product_id` it is both the "already requested?" pre-check and the completion poll |
| `get_store_quote` | one request in full, by its own id |
| `get_store_quote_versions` | the supplier offers quoted for that request over time |
| `list_store_quote_shipping_options` | the shipping choices for one request and one destination country |

Four things about them differ from every other tool here, and each one is in the
tool's own `notes` because getting it wrong is silent:

- **The statuses are lowercase strings, not integers.** `new`, `in_progress`,
  `ready`, `linked`, `cannot_be_sourced` — the one exception to the "enums are
  integers" invariant in the server index, which now names it.
- **A failed request has no failure status: the record is removed.** So a
  request that was there on an earlier poll and is gone now has *failed*, and a
  loop waiting for a final status waits for ever. That also makes an empty
  `results` ambiguous on its own — before the write it means "no request yet",
  after the write it means "submitted, then failed".
- **`ready` is not the end.** The offer has arrived but is not attached to the
  product until `linked`.
- **The filter body has no `value_type`.** The product tools' filters carry one
  and this one does not; the field names are a closed set, listed as a JSON
  `enum` on `body.filters.items.name` because the upstream really does accept
  exactly those.

`list_store_quotes`, `get_store_quote`, `set_store_quote_shipping_option` and
`request_manual_sourcing` answer without the record's `shipping_options` list
(see **Removing fields from a response**): the upstream
repeats every option in it several times, and `list_store_quote_shipping_options`
is where the list is read.

`get_store_quote_versions` and `list_store_quote_shipping_options` need a
request that already has an offer (`ready` or `linked`). On one that does not,
they answer an error rather than an empty result, so both say "check the status
first". The cadence for the poll is the shared one — see **Polling conventions**
above and `docs/polling-conventions.md`.

### Sourcing writes (RD-94)

The other half: submitting a sourcing request, pairing the product's variations
with the supplier's, and choosing a carrier.

| Tool | Does | Spends |
|---|---|---|
| `create_1688_sourcing_request` | submits a request against one 1688 offer **and** links the variations, in one call | **1 auto-order credit** |
| `request_manual_sourcing` | submits a request to the `honestfulphilment` supplier, who work it by hand | **1 auto-order credit** |
| `link_quoted_product` | re-pairs a product's variations with the offer already attached to its request | nothing |
| `set_store_quote_shipping_option` | chooses which quoted shipping option the request ships by, per destination country | nothing |

Five things about them that are not visible from the endpoint names:

- **Two of them spend money, and both are annotated destructive.**
  `create_1688_sourcing_request` and `request_manual_sourcing` route into the
  same upstream path and charge the same non-refundable credit, so both carry
  `destructiveHint: true` and a host applies its own confirmation step before
  either runs. A host prompt does not say what a tool *costs*, so both also
  state the price in the first paragraph of their notes. The other two spend
  nothing, are re-runnable, and stay non-destructive on purpose — a hint on
  every write teaches a user to click through it.
- **The 1688 call is one step, not two.** It creates the request *and* links the
  variations; `link_quoted_product` is for re-linking afterwards, not for
  completing it.
- **The answer is not the outcome.** `create_1688_sourcing_request` returns
  `{"status": "ok"}` as soon as the request is accepted. Completion is only
  observable by polling `list_store_quotes` on `product_id` — and a request that
  fails is *deleted* rather than marked failed, so an empty result after the
  write means it failed.
- **Never retry it blind.** There is no idempotency key upstream, so a transport
  failure leaves the caller unable to tell an accepted request from a rejected
  one while the credit may already be spent. Read `list_store_quotes` filtered on
  `product_id` first; a request there means the first call landed.
- **The rest of a quote's life is not exposed.** Asking for a quote again,
  re-requesting it with a note, and switching to a different quoted version are
  all done in the AutoDS web app. `get_store_quote_versions` will show versions
  nothing here can act on.

Id shapes, which are the other easy mistake: `alibaba_1688_id` is the **bare**
offer id (`992906129243`), while `variations_match[].item_id_on_site` is the
supplier's *variation* id — the offer id, an underscore, then the supplier's own
variation id (`992906129243_6280495563187`). `sku` / `variant_id_on_site`
identify the AutoDS side, and one of the two is required on every entry once the
list has more than one entry; the `body_schema` refuses the ambiguous form
locally as `invalid_arguments` rather than letting a call that may be charged for
reach the upstream. The rule counts *entries*, not the product's variations,
because nothing in the request says how many variations the product has — so a
single entry with neither id passes the schema, and on a product with several
variations it links nothing, silently. The `notes` say so.

### Supplier scans (RD-95)

Finding a 1688 supplier for a product comes before the sourcing writes above: an
image-similarity search, then a full read of the chosen offer for its
variations. Both tools live in `manifests/suppliers.json` and are forwarded to
the ScrapersAPI service **through the API gateway** (`SCRAPERS_API_BASE_URL`),
which swaps the caller's token for the one that service accepts.

| Tool | Upstream | Answers |
|---|---|---|
| `search_1688_offers_by_image` | `GET /offers/scan` | 1688 offers whose pictures match one product image, each with a `similarity_score` (0–100) to rank by |
| `get_1688_product_details` | `GET /products/scan` | one offer in full, with `variations[]` whose `id` (`<offer>_<sku>`) is what `create_1688_sourcing_request` takes as `item_id_on_site` |

The store, region and warehouse are the same on every call, so they are sent as
`fixed_query` constants and the model never sees them. Prices come back in USD.

Four things that are easy to get wrong:

- **Both are polled.** Each call starts the scan or reads how far it has got.
  The cadence is the shared one (see **Polling conventions** above), with
  `full_scrape: true` on the first attempt only.
- **The two endpoints report their state differently.** The image search puts a
  freshly queued search in `not_in_db`; the details read puts a queued offer in
  `no_info` and leaves `not_in_db` empty. The details read also has no
  search-wide error field, so a read that failed without an entry looks like a
  slow one, and the poll ceiling is the only stop. `docs/polling-conventions.md`
  has both state machines.
- **An error is reported inside a 200.** Both tools carry a `business_errors`
  block on the snake_case `error_code`, with all ten codes mapped; every one ends
  the poll loop.
- **The details answer is large.** Every variation carries its own shipping
  list: an offer with 20 variations measured ~160 KB. The notes tell the agent
  to shortlist from the search and read only the offers the user is considering.

**Both draw a thumbnail grid**, because the user picks an offer by looking at it.
The image search shows one ~220 px thumbnail per offer, captioned with its title,
in the order of `data`. The details read shows the offer's variations, captioned
with their first attribute (usually the colour), so the user can match them to
their own. Neither grid is clickable — a 1688 offer has no page in the AutoDS web
app — and neither shows a price, so the agent lists the offers in text as well.
The image search also offers the `include_images` opt-in (base64 thumbnails the
*model* can look at), for when the model has to judge whether an offer is really
the same item; the user picking from the grid never needs it.

### Import recovery and the TikTok Analytics import (RD-96)

`find_product_by_buy_id` (`GET /products/{store_ids}/search-buy-id/`, read-only)
answers whether a store holds a product for one supplier product id. The answer is
`{status, id}` for a match, and an empty `{}` with a 200 when there is none. Only
products at status 1 (draft), 2 (active) or 5 (scheduled) are matched.

It is a **recovery** read, not a step of the normal import:

| Situation | Route |
|---|---|
| `upload_products` returned a `bulk_action.id` | poll `get_bulk_action_items`. It is the only route that reports a failed item; a failed item has no product, so the lookup would read "not found yet" until the ceiling and the error would be lost. |
| `upload_products` errored or timed out, so there is no `bulk_action.id` | poll `find_product_by_buy_id` with each submitted `asin` (the bare id, not a URL), at the shared cadence. A product means the import started (or the store already held that product); either way, do not upload again. Still `{}` at the ceiling means no product landed: the import did not start, or it failed. The upload may be repeated after asking the user. |

This is also the `verify_with` of `upload_products` in the `product_import`
playbook. It replaced a `list_products` filter on the submitted title, which could
match an unrelated product with the same title and depended on the status the
upload used.

`upload_products` also documents the **TikTok Analytics import**, the body the web
app sends to add a TikTok Analytics product to a store:
`{"region": 7, "status": 2, "buy_site_id": 37, "action_source": 10,
"new_products": [{"asin": "<the row's internal_id>"}]}`. Three points are easy to
get wrong, and the tool's notes state all three: the asin is the row's 19-digit
`internal_id`, not its hex `id`; the status is 2 (active), because a draft cannot
be sourced; and so the call puts a live listing in the user's store, priced at
cost by default. `action_source` now has its value table on the parameter itself.

The web app's request also carries `urls`, `upload_as_draft`, `is_sample_loading`
and `upload_type` (the frontend code calls them `uploadAsDraft`, `isSampleLoading`
and `uploadType`; the names above are what goes over the wire). They are **not** in the tool's schema on purpose: the upload endpoint
drops unknown fields before it does anything, so they have no effect.

### TikTok Analytics research (RD-69)

Four read-only tools in `manifests/tiktok_analytics.json`, forwarded to
ProductsResearch (`base_url_key: products_research`) under its
`/tiktok-analytics` route. All four need the Product Finding Hub add-on; without
it the upstream answers 403, which reaches the client as `forbidden`.

| Tool | Upstream | Answers |
|---|---|---|
| `get_tiktok_products` | `GET /tiktok-analytics/products` | one page of the TikTok Shop product table, filtered and sorted, as `{quantity, products}` |
| `get_tiktok_product_details` | `GET /tiktok-analytics/product` | one product in full: gallery, rating, stock, score, all-time video and affiliate counts |
| `get_tiktok_product_overview` | `GET /tiktok-analytics/overview` | one product's daily units sold and GMV over a date range, with totals and averages |
| `get_tiktok_product_videos` | `GET /tiktok-analytics/videos` | one page of the TikTok videos that promote the product |

Every filter, allowed value and date format is on the parameter itself (tier 1),
and the manifest's own `instructions` is empty. Five things are easy to get wrong,
and each was measured on staging:

- **Each row has two ids, and each tool takes one of them.** `id` (32-character
  hex) goes to the details and overview tools as `product_id`. `internal_id`
  (19 digits) goes to the videos tool, and it is also the `asin` of the TikTok
  Analytics import above. The wrong id fails differently per tool: the details and
  overview tools answer `upstream_error`, and the videos tool answers an empty
  list with no error at all.
- **`commission_rate` and `sold_growth_*` are percentages** (10 = 10%). The
  upstream's own parameter text shows a fraction (`"0.05-0.2"`) for
  `commission_rate`, which would match almost every product.
- **The `product_score` filter is on a raw score no answer carries.** It is not
  the 0–100 `product_score_norm`: `"50-"` matches nothing. Sorting by
  `product_score_norm` is the usable form.
- **The overview's `end_date` is exclusive**, although the upstream describes it
  as included: the series ends the day before it. The videos tool's `end_date`
  really is included.
- **Paging stops at 10,000 results.** Past `offset + limit = 10000` the upstream
  answers 500, so the tool answers `upstream_error`. A product row is about 2 KB,
  so the notes ask for pages of 20 or fewer. A `limit` above 50 is refused before
  the call as `invalid_arguments` (RD-203).

**The table draws a thumbnail grid and the details read a product card**, like the
catalogue tools. Each cell links to the product's TikTok Analytics page in the web
app, `/marketplace/tiktok-analytics/{id}/{internal_id}` — the one route that takes
two ids, so its link entry names the second one with `internal_id_path`. `base64` is
off on both: the user picks from the grid, which costs no vision tokens. The images
are signed TikTok CDN URLs that stop working after a while; an old conversation loses
its pictures, but the links keep working. The videos read has no grid, because the
video covers carry their own expiry, which had already passed on the staging rows.

### Manifest → upstream call flow

0. Client connects; the `initialize` response carries the concatenated
   manifest `instructions`.
1. Client lists tools via `tools/list`; each descriptor carries the
   manifest annotations.
2. Client calls a tool; the server validates the arguments against that tool's
   `inputSchema` (a jsonschema validator compiled at boot — since mcp 2.x the
   SDK performs no validation of its own) and rejects a bad body as a typed
   `invalid_arguments` error before any upstream call.
3. The dispatcher looks up the operation, resolves its upstream base URL
   from `base_url_key`, substitutes path params, attaches the operation's
   `fixed_query` constants, the query/header params and the JSON body, forwards `Authorization: Bearer …`, and
   returns a structured `{ operation_id, status, ok, data }` envelope — plus a
   `business_error` sibling when the operation declares one and the payload
   matches, and a `playbook` sibling when the tool is a non-final step of a
   chain. Before answering, the transport also removes the operation's `omit` paths from `data`
   and lists what it removed in an `omitted` sibling (RD-146). An operation that declares a `handler` instead of a `base_url_key`
   skips step 3 entirely: it is answered locally, after the same rate limiting,
   validation, analytics and audit, and returns the same envelope shape.

## Hardening (Phase F)

Production runs 2–10 replicas × 5 uvicorn workers, which shapes every
choice here:

- **Stateless transport.** The `StreamableHTTPSessionManager` runs
  `stateless=True`, so no MCP session is retained between requests. A
  stateful session is a live coroutine pinned to one worker; stateless
  lets any worker on any replica serve any request (no `Session not
  found` 404s) and removes unbounded per-worker session growth. The
  trade-off — the server→client GET SSE / resumability stream — is
  unused by this synchronous tool-forwarding server.
- **Per-user rate limiting.** Two token buckets keyed by `user.sub`
  (`60/min` and `1000/hour` by default) enforced in `on_call_tool`. State
  lives in Redis via an atomic Lua script so the limit holds
  cluster-wide; on a Redis outage the limiter *fails open*. Local dev
  with no `REDIS_URL` falls back to an in-process limiter. On exceed,
  the tool returns a `rate_limited` error with a retry-after hint. Both
  buckets cover every operation, reads included: at the documented
  polling cadence one flow costs ~12–14 calls and draws 4 polls/min, so
  the minute bucket binds at roughly ten concurrent flows and the hour
  bucket at seventy flows per hour (RD-91 review in
  `docs/polling-conventions.md`).
- **Audit logging.** Every tool call emits one structured `tool_call`
  line: `request_id`, `user_sub`, `tool_name`, `op_id`, `upstream_url`,
  `upstream_status`, `latency_ms`, and `error_type` on failure. Never a
  request/response body.
- **Upstream error mapping.** Upstream `401 → unauthenticated`,
  `403 → forbidden`, other `4xx → upstream_client_error` (sanitized
  detail), `5xx → upstream_error` (generic to the user, full detail
  logged server-side).
- **Graceful shutdown.** uvicorn runs with
  `--timeout-graceful-shutdown 30`; on `SIGTERM` it stops accepting new
  connections and drains in-flight tool calls within the window
  (≤ Kubernetes `terminationGracePeriodSeconds`). The app lifespan
  closes the upstream HTTP and Redis clients on exit.

## Troubleshooting

- **"A TikTok Analytics tool answers `upstream_unreachable`, and every other tool
  works."** On staging this is usually upstream latency, not a broken route: the
  TikTok Analytics endpoints answered in 15–40 s there, and the overview in up to
  53 s (RD-69). A call past the dispatcher's 30 s timeout ends as
  `upstream_unreachable`. Retry once, and for the
  overview ask for a shorter date range. A `forbidden` instead means the account has
  no Product Finding Hub add-on.

- **"Both supplier scan tools fail, and every other tool works."** Check
  `SCRAPERS_API_BASE_URL` on the deployment before anything else (release check
  S6). It must be this environment's gateway `/suppliers` route. Unset on
  staging, it falls back to the production gateway, which does not accept a
  staging token; pointed at the scrapers service directly, the call skips the
  gateway's token swap and the service rejects the caller's token.

- **"The sourcing request I submitted has vanished."** That is the failure
  signal, not a lost record. A request that fails is deleted rather than marked
  failed, and the error is reported on a channel this server cannot see — so a
  request that was there on an earlier poll and is gone now has failed, and one
  that never appears by the last poll (about 2.5 min) after a `{"status": "ok"}`
  write failed too. An empty answer on the first poll or two is only too early:
  the record is created after the request waits in a queue. The credit was
  still spent — unless the failure was a missing add-on or too few credits, which
  fail before the charge and look exactly the same. Do not resubmit without asking
  the user: the second attempt risks a second charge, and a submission against a
  request that already exists is not refused.
- **"The tool call failed — should I send it again?" on a sourcing request.**
  No. There is no idempotency key upstream, so a transport-level failure carries
  no answer at all and the request may have been accepted with the credit already
  charged. Read `list_store_quotes` filtered on `product_id` first; a request
  there means the first call landed.
- **A product grid renders as a thin blank strip, or as a box saying "No product
  payload reached this widget".** Two different failures with the same look.
  A blank strip means the host never received a `ui/notifications/size-changed`
  and left the frame at its ~150 px default — check that the widget asset still
  sends it, and that `ui/notifications/initialized` is sent only *after* the
  `ui/initialize` **response** (announced early, claude.ai ignores every later
  notification, sizing included). The explicit diagnostic instead means the
  document rendered and ran but no payload tagged `autods.images/1` arrived; it
  prints the host methods it did see, which names the channel to look at. The
  image URLs are in `structuredContent` in both cases.
- **The grid renders but every cell says "image unavailable".** The host's
  sandbox is blocking the loads. The approved policy comes from
  `_meta.ui.csp.resourceDomains`, which must be declared on the `resources/read`
  response and not only on the `resources/list` entry — declared only on the
  list, `hostCapabilities.sandbox` comes back empty and the default policy
  (`img-src 'self' data: blob: assets.claude.ai`) blocks every supplier CDN with
  no error anywhere. A *single* failing cell is different and expected: a
  merchant self-host outside the allowlist, an expired signed TikTok URL, or a
  WAF that refuses parameterised requests. Those degrade to the placeholder by
  design and never to a full-size retry.
- **Only the 1688 variation grid says "image unavailable"; the offer grid has
  pictures** (RD-149). This is not the CSP. The `get_1688_product_details` URLs
  use alicdn's `cbu01.alicdn.com/img/ibank/...` path, which answers 403 to a
  Referer it does not know, such as the host's sandbox domain. The widgets send
  no Referer for that reason. If a host shows this, reconnect the connector (the
  host may cache an older widget) and check the URL with
  `curl -H "Referer: https://example.com/"` (403) and without the header (200).
- **`include_images: true` came back with fewer pictures than results.** Read the
  `note` in the `images` block — it says how many of how many were attached.
  Each miss is one image that timed out, 404'd, or was not decodable (several
  supplier hosts answer 200 with an HTML body under an `image/*` content type).
  The tool call itself still succeeded; the URLs are in `data`.
- **Client shows a connection error right after authorizing (but retry works).** The first
  authenticated call (`initialize`) resolves the caller's identity synchronously via a
  blocking upstream call. On a cold cache with a slow upstream this can exceed the MCP
  client's connect timeout (~10s for Claude) even though the server returns 200 and warms
  the cache — the client's automatic retry then connects. Treat it as upstream latency, not
  an auth/config failure; watch upstream response times.
- **OAuth fails at the Cognito sign-in step** (`oauth_error=invalid_request`,
  `oauth_error_subtype=provider_redirect`, etc.). The authorize/token exchange happens
  directly between the MCP client and Cognito Hosted UI — it bypasses this server, so the
  real error is in Cognito / CloudWatch, not the MCP logs. Triage by scope: *one* user
  failing is usually a Cognito identity-linking collision (a native account and a federated
  `Google_<sub>` identity sharing one email that Cognito won't auto-merge); *all* users
  failing points at global config (scopes, redirect-URI allowlist, or `client_id`).
- **Connecting a new MCP client.** See *Connecting a client* above for the per-environment
  endpoints and the ready-made Claude Code / Claude web+desktop / Codex / Cursor recipes. The root
  cause any new client hits: Cognito exact-matches redirect URIs — no random loopback ports,
  no path wildcards — so the client must use a stable callback that is both pre-registered on
  the Cognito app client and listed in `MCP_REGISTRATION_REDIRECT_URIS`. Claude Code does this
  with `--callback-port 2048`; Codex needs `mcp_oauth_callback_port` / `mcp_oauth_callback_url`
  set (its default random port+path can never match). Cursor sends three fixed URIs in one
  registration request, and the request fails unless all three are allowlisted (see *Cursor*
  above). Loosening the server-side allowlist does not help — Cognito still rejects it.
- **`search_products` errors on a call that looks fine, and the error type says which
  kind of mistake it is.** Three groups, all documented on the parameters that take
  them — a client hitting one is following stale guidance, not a server fault:
  - `upstream_error` (an upstream **500**, no readable detail): a `between` operand in
    `min-max` dash form. It takes `"20,25"`; the dash form is `get_winning_products`'
    range-bucket syntax, not this tool's.
  - `upstream_client_error` (an upstream **400**, with detail): a sort on a text field
    such as `order_by.name: "title"`. Sortable is `created_at`,
    `product_details.min_price`, `product_details.min_shipping_time`, `spv_param`,
    `view_count`.
  - `invalid_arguments` — refused by the schema gate, so no upstream call is made at
    all: the `filters` key omitted altogether (send `filters: []` for an unfiltered
    listing), a `limit` above 50, or an `offset` above 9999. The last two were
    unbounded before 0.6.2 and are now capped in the schema — a `limit` of 150 used to
    return ~278KB in one tool result, and `offset` past the 10,000-result window was
    an opaque upstream rejection.
- **A burst of ~60s `500`s on `POST /mcp`.** These surface as `ClientDisconnect` and are
  usually benign client-side timeouts, but a *flood* means either the transport is hanging
  (see the Sentry request-body gotcha in `CLAUDE.md`) or genuine slow upstream tool calls —
  worth checking upstream latency, which the disconnect noise can otherwise mask.

## Lint / format / test

```bash
uv run ruff check .
uv run ruff format .
uv run pytest
```

Coverage (line + branch, with missing-line report):

```bash
uv run --with pytest-cov pytest --cov=src/autods_mcp_server --cov-report=term-missing --cov-branch
```

### Staging end-to-end smoke (E3)

`tests/e2e/` drives the real server (real Cognito JWT verification + real
upstream calls) against staging and asserts every registered tool returns
a 2xx or a documented business error. It is **opt-in** and skipped unless
`RUN_STAGING_E2E=1` and the staging env vars are set:

```bash
RUN_STAGING_E2E=1 \
  E2E_COGNITO_USERNAME=… E2E_COGNITO_PASSWORD=… \
  E2E_COGNITO_CLIENT_ID=… E2E_COGNITO_USER_POOL_ID=… E2E_COGNITO_DOMAIN=… \
  E2E_STORE_IDS=… \
  uv run pytest tests/e2e
```

The app client in `E2E_COGNITO_CLIENT_ID` must have `USER_PASSWORD_AUTH`
enabled. The write ops (`upload_products`, `publish_drafts_to_marketplace`,
`delete_product`) are skipped unless `E2E_INCLUDE_WRITES=1`, so a default run
never mutates staging data. See `tests/e2e/conftest.py` for the full env-var
contract.

`delete_product` may only remove a product **the run itself created**, so it is
reachable only through the bulk job `upload_products` started: the write block
polls that job and deletes what it reports. Without `E2E_UPLOAD_ASIN` the upload
sends a placeholder supplier id that creates nothing, and the delete is reported
as skipped rather than pointed at something pre-existing. Set
`E2E_UPLOAD_ASIN=<a real supplier product id>` to exercise the whole path.

`E2E_TIKTOK_INTERNAL_ID` (RD-96, also behind `E2E_INCLUDE_WRITES=1`) runs the
TikTok Analytics import on the first store of `E2E_STORE_IDS`, polls its bulk job,
and checks that `find_product_by_buy_id` names the same product the job reported
in `autods_product_id`. The import is active, so it is a live listing; the check
deletes it again, with the listing. It is skipped when the store already holds
that product, because then the import creates nothing this run may delete.
`find_product_by_buy_id` also runs in every read pass with an unknown id, and must
answer `{}`.

The **sourcing** writes have a gate of their own,
`E2E_INCLUDE_SOURCING_WRITES=1`, and not because there are more of them:
`create_1688_sourcing_request` and `request_manual_sourcing` each charge a real,
non-refundable auto-order credit on the account and create a request nothing can
cancel, so a run that only meant to exercise the upload path must not be able to
spend one by accident. The flag is permission rather than a target — each of
those two additionally needs its own product id
(`E2E_SOURCING_PRODUCT_ID` + `E2E_SOURCING_1688_OFFER_ID` +
`E2E_SOURCING_1688_VARIATION_ID`, and `E2E_MANUAL_SOURCING_PRODUCT_ID`; separate
products, because one product carries at most one sourcing request) and is
skipped without it. The two free writes run against a request that already has an
offer: `set_store_quote_shipping_option` re-chooses the option already in force,
and `link_quoted_product` needs `E2E_SOURCING_LINK_VARIATION_ID` because it
rewrites a product's supplier configuration.

The two **supplier scans** (RD-95) are reads and need no flag. The run takes the
images of a catalogue product it has already found, polls an image search until
offers arrive (trying a second image if the first finds nothing), then polls a
details read of the best-scoring offer. `SCRAPERS_API_BASE_URL` defaults to the
*staging* gateway's `/suppliers` route here, not to the production default in
`Settings`.

**"Every registered tool" is a hand-maintained list, not a discovered one.** The
op-name sets at the top of `tests/e2e/test_staging_smoke.py` are what
`test_tools_list_exposes_all_registered_ops` asserts `tools/list` equals exactly,
so **adding a manifest operation means editing that file too** — alongside the
tool-count assertions in `tests/mcp_server/test_loader.py` and
`test_transport.py`. Because this suite is opt-in, omitting it breaks nothing in
CI: the list simply goes stale and the next staging run fails on a tool that has
been shipping for months.

### Post-release checks

`docs/release-checks.md` is the checklist for a *deployed* build — the things the
automated suites can't see: the OAuth sign-in a real client drives, the manifest
text reaching a client, analytics still firing. Run it against staging (and the
read-only sections against production) after every release, and extend it in the
same commit as any new tool, user-visible behaviour, or shipped bug fix.

It is written to be **driven by an agent**: ask Claude to run the release checks
and it asks one round of questions, hands you the browser sign-in (the only step
it must not do itself), then runs sections S, P, C, R, W and O unattended and
reports. Two things need a person — the fresh browser authorization, and naming
the store W may write to (a description like "the Shopify store" is enough; the
agent resolves it against your store list).

The connected MCP servers must be named `autods-public-staging` and
`autods-public-prod` — the checklist keys the environment off the alias, so the
tool namespace itself says which environment a call lands in.

Observability (Sentry, Mixpanel, logs) is automated too, given access:
`scripts/fetch_logs.py` reads the deployed server's structured logs out of the
cluster log archive on S3, so verifying the audit trail needs AWS credentials
rather than cluster access.

```bash
uv run python scripts/fetch_logs.py --env staging --since 30m
uv run python scripts/fetch_logs.py --env staging --since 2h --event request --status 500
uv run python scripts/fetch_logs.py --env staging \
  --since 2026-08-27T08:25 --until 2026-08-27T09:00   # reproducible window
```

It prints every structured event by default (`--event all`) and echoes the filters
in force, because the earlier `tool_call` default silently hid `request` lines and
turned a 500-flood check into a false pass. A relative `--since` is resolved at
process start and a wide scan takes minutes, so pass absolute bounds whenever the
window has to be reproducible — for example when joining log lines to a recorded
run. When nothing matches, the footer says whether a filter excluded the events or
the window genuinely held none (the archive lags a few minutes).

Its section **S** (deployment identity + the unauthenticated surface) is
automated as `tests/e2e/test_release_checks_s.py`, which probes a *deployed*
host over the network rather than standing the app up in-process:

```bash
make release-checks                                        # staging

RUN_RELEASE_CHECKS=1 MCP_RELEASE_BASE_URL=https://mcp.autods.com \
  uv run pytest tests/e2e/test_release_checks_s.py -v -rs  # production
```

Every check is read-only and safe anywhere, and none needs credentials — section
S is the unauthenticated surface. Per-environment expectations (Cognito Hosted UI
domain, a registered redirect URI) live in `KNOWN_ENVIRONMENTS` in
`tests/e2e/conftest.py`.

Its section **C** (the handshake payload) is automated as
`tests/e2e/test_release_checks_c.py`. It opens a real authenticated handshake
against the deployed host and diffs the whole payload — tool set, descriptions,
`inputSchema`, annotations, instructions, resources — against what the checkout's
manifests build, so nothing in it is a hand-maintained expectation:

```bash
MCP_TOKEN=$(uv run python scripts/mcp_call.py token) make release-checks-c
```

It needs a token but no *fixtures* (no store, product or entitlement), which is
what keeps it a test. `MCP_TOKEN` is preferred and needs no new secrets; without
it the suite falls back to the `E2E_COGNITO_*` password grant so CI can run it.
Because the diff has two sides, **run it from the released commit** — from
another one it reports your own unreleased manifests as drift, which is why the
`serverInfo` version check runs first and says exactly that. Sections P, R, W and
O remain agent-driven.

For the audit trail, `fetch_logs.py --assert-audit-shape` grades O3's contract
instead of leaving it to be read off the table — one `tool_call` line per
`request_id`, every documented field present, and no bodies or bearer tokens
anywhere — and exits 3 on a violation:

```bash
uv run python scripts/fetch_logs.py --env staging \
  --since 2026-09-02T06:08 --until 2026-09-02T06:40 \
  --assert-audit-shape --expect-tool-calls 29
```
