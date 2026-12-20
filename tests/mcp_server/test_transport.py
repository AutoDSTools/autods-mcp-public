"""D1 acceptance — MCP Streamable HTTP transport on FastAPI.

Covers the unauthenticated 401 challenge (reusing the Phase B discovery path),
``tools/list`` over the real in-process MCP client for both an empty manifest
dir (zero tools — the literal D1 milestone) and the products manifest, and an
end-to-end ``tools/call`` that forwards the caller's bearer token to a mocked
upstream — verifying the full middleware → auth → transport → dispatcher path.
"""

import json
from pathlib import Path

import anyio
import httpx
import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from autods_mcp_server.errors import map_upstream_error
from autods_mcp_server.sentry import init_sentry
from autods_mcp_server.settings import Settings
from tests.mcp_server.conftest import TEST_CLIENT_ID, TEST_POOL, mcp_client_session


def test_unauthenticated_mcp_request_gets_bearer_challenge(mcp_settings, make_mcp_app, empty_manifest_dir) -> None:
    settings = mcp_settings(manifest_dir=empty_manifest_dir)
    app, _runtime = make_mcp_app(settings)

    with TestClient(app) as client:
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"accept": "application/json, text/event-stream"},
        )

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert ".well-known/oauth-protected-resource" in challenge


async def test_empty_manifest_dir_lists_zero_tools(
    mcp_settings, make_mcp_app, empty_manifest_dir, access_token
) -> None:
    settings = mcp_settings(manifest_dir=empty_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    assert tools.tools == []


async def test_products_manifest_lists_annotated_tools(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_name = {tool.name: tool for tool in tools.tools}
    # 8 AutoDSApi ops + 7 store-quote ops + 8 ProductsResearch ops + 4 TikTok
    # Analytics ops (RD-69) + 2 users ops (get_current_user, get_user_subscription)
    # + 1 supplier scan op (RD-95; the offer image search was removed)
    # + 1 locally-served op (get_playbook).
    assert len(by_name) == 31
    tool = by_name["upload_products"]
    assert tool.annotations.title == "Upload Products"
    assert tool.annotations.read_only_hint is False
    # RD-96: the recovery read. Read-only is also what playbook lint 5 needs,
    # since product_import names it as upload_products' verify_with.
    assert by_name["find_product_by_buy_id"].annotations.title == "Find Product By Supplier Id"
    assert by_name["find_product_by_buy_id"].annotations.read_only_hint is True
    # RD-98: the single-product delete is advertised destructive, and the hint is
    # what makes a client apply its own confirmation step. Both hints are set
    # explicitly rather than leaning on the D5 minimum of one.
    assert by_name["delete_product"].annotations.title == "Delete Product"
    assert by_name["delete_product"].annotations.read_only_hint is False
    assert by_name["delete_product"].annotations.destructive_hint is True
    # RD-94: the sourcing write that spends a non-refundable auto-order credit
    # carries the same pair. The credit is what makes it destructive — the call
    # creates rather than destroys — and the hint is what buys both the host's
    # confirmation prompt and the playbook lints that require a verification
    # step.
    #
    # ``request_manual_sourcing`` carries it for the same reason and not for the
    # one RD-94 originally gave: the ticket called it "a free request", and both
    # it and the 1688 trigger route into the same upstream path, which charges
    # the same non-refundable credit. The annotation follows the charge, so the
    # two credit-spending writes are annotated alike. See CLAUDE.md, **Tools are
    # data → Destructive operations**.
    assert by_name["create_1688_sourcing_request"].annotations.title == "Create 1688 Sourcing Request"
    for credit_spender in ("create_1688_sourcing_request", "request_manual_sourcing"):
        assert by_name[credit_spender].annotations.read_only_hint is False
        assert by_name[credit_spender].annotations.destructive_hint is True
    # The two that spend nothing and can be re-run stay non-destructive; a hint
    # on every write would train a user to click through the prompt.
    for free_write in ("link_quoted_product", "set_store_quote_shipping_option"):
        assert by_name[free_write].annotations.read_only_hint is False
        assert by_name[free_write].annotations.destructive_hint is False
    # A ProductsResearch read endpoint is advertised read-only.
    assert by_name["get_winning_products"].annotations.read_only_hint is True
    # The RD-68 self-identity op is advertised read-only.
    assert by_name["get_current_user"].annotations.read_only_hint is True
    # The RD-89 entitlement/credit read is advertised read-only.
    assert by_name["get_user_subscription"].annotations.read_only_hint is True
    # The RD-108 category tree is advertised read-only, with its title.
    assert by_name["get_categories"].annotations.title == "Get Categories"
    assert by_name["get_categories"].annotations.read_only_hint is True


async def test_get_categories_notes_reach_the_client(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """RD-108: the three things a caller gets wrong arrive *at a client*.

    ``get_categories`` takes no parameters, so it has no tier-1 slot at all and
    every one of these lives in its tier-2 ``notes``. A manifest field nothing
    reads is invisible rather than harmless (RD-90), so this asserts against the
    descriptor a real session receives, not against the manifest file.
    """
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_description = {tool.name: tool.description for tool in tools.tools}
    description = by_description["get_categories"]
    # 1. The id is what the search_products category filter takes.
    assert "categories.autods_category_id.$id" in description
    # 2. A label is unique only among siblings, so matching one anywhere is wrong.
    assert "unique only among its immediate siblings" in description
    # 3. A parent id covers the whole subtree, so an agent can start broad.
    assert "subtree" in description
    # The pointer back is on search_products too, or the tree is a dead end.
    assert "get_categories" in by_description["search_products"]


async def test_get_product_regions_notes_reach_the_client(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """RD-178: the readings an agent gets wrong arrive *at a client*.

    The tool takes only a product id, so how to read the answer lives in its
    tier-2 ``notes``. The two wrong readings that reach a user as false claims:
    "no data for a region" read as "does not ship there", and the add-on redirect
    read as a fault.

    The test does not pin the wording of the notes. It checks that the notes
    arrive whole, and that they name the things an agent has to match against:
    the response fields, the error the client really receives, the add-on and
    the follow-up tool.
    """
    manifest = json.loads((bundled_manifest_dir / "products_research.json").read_text())
    notes = next(op["notes"] for op in manifest["operations"] if op["operation_id"] == "get_product_regions")

    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_name = {tool.name: tool for tool in tools.tools}
    tool = by_name["get_product_regions"]
    assert tool.annotations.read_only_hint is True
    description = tool.description
    # The notes reach the client whole, whatever they say.
    assert notes.strip() in description
    # Both response fields are explained, and the regions_without_data entry
    # is about shipping: that is where the "does not ship there" warning lives.
    without_data = [line for line in notes.splitlines() if line.startswith("- `regions_without_data`")]
    assert len(without_data) == 1
    assert "ship" in without_data[0].lower()
    assert "locked_regions" in description
    # The notes quote the error a client really gets for the add-on redirect.
    redirect_error = map_upstream_error(307, {"message": "add-on"}).result.content[0].text
    assert "unexpected redirect" in redirect_error
    assert "unexpected redirect" in description
    assert "Product Finding Hub" in description
    # Each region's own id opens with get_product_by_id, and the pointer goes back too.
    assert "get_product_by_id" in description
    assert "get_product_regions" in by_name["get_product_by_id"].description


async def test_get_marketplace_settings_notes_reach_the_client(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """RD-180: the "Ships To" setting has a tool, and the store field that looks like it says it is not.

    Users read ``list_stores_api``'s ``region: null`` on a Shopify store as their
    "Ships To" setting. That field is the marketplace country site of an eBay or
    TikTok Shop store. So both directions must reach a client: the new tool names
    the two fields to read and the tool it explains, and ``list_stores_api`` points
    away from its own ``region`` to the new tool.
    """
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_name = {tool.name: tool for tool in tools.tools}
    tool = by_name["get_marketplace_settings"]
    assert tool.annotations.read_only_hint is True
    assert tool.input_schema.get("properties", {}) == {}
    description = tool.description
    assert "`region`" in description
    assert "`currency`" in description
    assert "search_products" in description
    assert "list_stores_api" in description
    # The pointers back to it, from the store field users mistook for it and from
    # the search that uses it.
    assert "get_marketplace_settings" in by_name["list_stores_api"].description
    assert "Ships To" in by_name["list_stores_api"].description
    assert "get_marketplace_settings" in by_name["search_products"].description


async def test_every_product_tool_points_to_the_regions_tool(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """Each product tool answers one "Ships To" region, so each one says where the others are.

    A user asks for products "I can sell in Germany", and the search answers with
    the listings of the user's own region. Without a pointer the model presents
    those as fine for Germany and never calls ``get_product_regions``. The search
    must also send the model to ``get_marketplace_settings`` first, and the regions
    tool must say how to answer about a country that is not a named region (only
    ALL covers it), or the model skips the tool for every country question.
    """
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_name = {tool.name: tool for tool in tools.tools}
    for name in (
        "search_products",
        "get_winning_products",
        "get_similar_products",
        "get_recommended_products",
        "get_product_by_id",
        "get_marketplace_settings",
    ):
        assert "get_product_regions" in by_name[name].description, name
    regions = by_name["get_product_regions"].description
    assert "country" in regions.lower()
    assert "ALL" in regions


async def test_search_products_filter_vocabulary_reaches_the_client(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """RD-107: the filter vocabulary arrives in the advertised ``inputSchema``.

    This is tier-1 text: it is what an agent needs to form *this* call, so it
    lives in the ``filters[]`` item schema and nowhere else. A manifest field
    nothing reads is invisible rather than harmless (RD-90), so this asserts
    against the ``inputSchema`` a real session receives — ``body_schema`` is
    emitted into it verbatim, and a change to that plumbing would strand the
    whole vocabulary with the manifest still parsing fine.
    """
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        tools = await session.list_tools()

    by_name = {tool.name: tool for tool in tools.tools}
    body = by_name["search_products"].input_schema["properties"]["body"]
    filters = body["properties"]["filters"]
    item = filters["items"]["properties"]

    # Every filter the Marketplace UI itself ships is named, or an agent cannot
    # reproduce even the basic Marketplace experience.
    for field in (
        "site_name",
        "supplier_name",
        "private_supplier.product_condition",
        "private_supplier.is_logo_invoice_allowed",
        "private_supplier.store_type",
        "private_supplier.map_percent",
        "search_query",
        "variations.variation_details.price",
        "variations.variation_details.min_shipping_time",
        "variations.variation_details.warehouse",
        "categories.autods_category_id.$id",
        "_id",
    ):
        assert field in item["name"]["description"], field

    # `private_suppliers` vs `shopify` is the silent mistake, so the distinction
    # is stated rather than left to the field name.
    assert "private_suppliers" in item["name"]["description"]
    assert "NOT the same as `shopify`" in item["name"]["description"]
    # Ships-from is a fixed enum with no lookup endpoint: the values ship here.
    assert "ALL, US, CN, AU, CA, DE, ES, FR, IT, UK, PL, RU, BE, NL, CZ, TH, BR" in item["name"]["description"]
    # A parent category id covers its subtree, so an agent can start broad.
    assert "subtree" in item["name"]["description"]
    # The range separator is a comma; the dash form documented elsewhere 500s.
    assert '"20,25"' in item["value"]["description"]

    # An unfiltered listing sends an empty list — telling a caller to omit the
    # key documents precisely the call that fails, so the key is required and
    # the empty list is the documented form.
    assert "Omit" not in filters["description"]
    assert "`filters: []`" in filters["description"]
    assert body["required"] == ["order_by", "filters"]

    # `condition` advertised an OR that the search path never applies.
    assert "condition" not in body["properties"]

    # A page bounded on both ends: ~2KB per result, and a hard 10,000 ceiling.
    assert body["properties"]["limit"]["maximum"] == 50
    assert body["properties"]["offset"]["maximum"] == 9999

    # A text field must not look like a valid sort.
    sort_field = body["properties"]["order_by"]["properties"]["name"]["description"]
    assert "created_at" in sort_field
    assert "spv_param" in sort_field
    assert "`title`" in sort_field

    # Tier 2 carries what is needed to *read* the response, not to form the call.
    description = by_name["search_products"].description
    assert "get_product_by_id" in description
    assert "No total count" in description
    assert "10,000 results" in description


async def test_tool_call_forwards_bearer_to_upstream(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    captured: dict[str, str | None] = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = request.content.decode() or None
        return httpx.Response(200, json={"task_id": "abc"})

    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings, upstream_handler=upstream)

    body = {"region": 1, "status": 1, "buy_site_id": 1, "new_products": [{"asin": "B0X"}]}
    async with mcp_client_session(app, runtime, token=access_token) as session:
        result = await session.call_tool(
            "upload_products",
            {"store_ids": "store-1", "body": body},
        )

    assert result.is_error is False
    assert result.structured_content == {
        "operation_id": "upload_products",
        "status": 200,
        "ok": True,
        "data": {"task_id": "abc"},
        # RD-100: upload_products is a chain step, so the envelope carries the
        # nudge beside `data`.
        "playbook": {
            "name": "product_import",
            "step": "1/3",
            "next": ["get_bulk_action_items"],
            "incomplete_alone": "Nothing is in the store until the bulk job finishes.",
            "runbook": 'get_playbook("product_import")',
        },
    }
    assert captured["url"] == "https://autods-api.test/products/store-1/"
    assert captured["auth"] == f"Bearer {access_token}"
    # The validated body is forwarded verbatim to the upstream.
    assert captured["body"] == '{"region":1,"status":1,"buy_site_id":1,"new_products":[{"asin":"B0X"}]}'


async def test_success_result_shape_matches_the_1x_wire_format(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token
) -> None:
    """RD-99 golden output: the success path must serialize exactly as it did on mcp 1.x.

    Through 1.x the SDK's ``call_tool`` decorator wrapped a handler's plain dict
    into ``structuredContent`` plus one ``text`` block of
    ``json.dumps(payload, indent=2)``. 2.x dropped that wrapping and
    ``_success_result`` reproduces it by hand — the one change in the port that
    live clients could see with *nothing raising anywhere* if it drifted (a
    compact ``json.dumps``, a different block order, a missing
    ``structuredContent``). The literal below was captured from a 1.29.0 run of
    this call, so it pins the bytes rather than the intent.

    The call is ``publish_drafts_to_marketplace`` rather than the originally
    captured ``upload_products`` because that operation has since become step 1
    of a playbook, and a chain step's envelope carries a ``playbook`` sibling of
    ``data`` (RD-100). Only the ``operation_id`` differs from the capture — this
    is the *un-extended* envelope, which is what has to stay byte-stable, and
    the test below pins the extended one separately.
    """

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"task_id": "abc", "nested": {"n": 1}, "list": [1, 2]})

    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings, upstream_handler=upstream)

    body = {"product_status": 1}
    async with mcp_client_session(app, runtime, token=access_token) as session:
        result = await session.call_tool("publish_drafts_to_marketplace", {"store_ids": "store-1", "body": body})

    payload = {
        "operation_id": "publish_drafts_to_marketplace",
        "status": 200,
        "ok": True,
        "data": {"task_id": "abc", "nested": {"n": 1}, "list": [1, 2]},
    }
    assert result.is_error is False
    # AC: an operation in no playbook gets an envelope identical to pre-RD-100.
    assert result.structured_content == payload
    assert len(result.content) == 1
    block = result.content[0]
    assert block.type == "text"
    assert block.text == (
        '{\n  "operation_id": "publish_drafts_to_marketplace",\n  "status": 200,\n  "ok": true,\n'
        '  "data": {\n    "task_id": "abc",\n    "nested": {\n      "n": 1\n    },\n'
        '    "list": [\n      1,\n      2\n    ]\n  }\n}'
    )
    # …and the same shape on the wire, camelCase aliases included: mcp 2.x model
    # fields are snake_case, so a hand-rolled ``model_dump()`` without
    # ``by_alias=True`` would silently emit ``structured_content``.
    wire = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert wire["structuredContent"] == payload
    assert wire["isError"] is False


async def test_unanticipated_handler_error_becomes_a_typed_error_result(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token, monkeypatch
) -> None:
    """An exception the handler doesn't anticipate must still reach the model.

    mcp 1.x's ``call_tool`` decorator caught everything and returned
    ``isError=True``, so the LLM saw the message and could self-correct. 2.x
    lets a handler exception propagate as a top-level JSON-RPC error the model
    never sees, so ``on_call_tool`` carries its own catch-all. Simulated here by
    making the rate limiter — the first thing the handler awaits after auth —
    blow up in a way no ``except`` clause on the path names.
    """
    settings = mcp_settings(manifest_dir=bundled_manifest_dir)
    app, runtime = make_mcp_app(settings)

    async def boom(_sub: str) -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(runtime.rate_limiter, "acquire", boom)

    async with mcp_client_session(app, runtime, token=access_token) as session:
        result = await session.call_tool("get_current_user", {})

    assert result.is_error is True
    assert result.content[0].text.startswith("internal_error: ")
    # The exception text itself never reaches the client.
    assert "kaboom" not in result.content[0].text


async def test_tool_call_without_auth_context_is_error(mcp_settings, make_mcp_app, empty_manifest_dir) -> None:
    """A bad/expired token never reaches call_tool — the route rejects it first."""
    settings = mcp_settings(manifest_dir=empty_manifest_dir)
    app, runtime = make_mcp_app(settings)

    # No token → the transport route returns 401 before any MCP handshake.
    with pytest.raises(Exception):  # noqa: B017 - client surfaces the 401 as a connection error
        async with mcp_client_session(app, runtime, token=None) as session:
            await session.list_tools()


class _NoopTransport(Transport):
    """Sentry transport that discards everything, so the SDK never hits the network."""

    def capture_envelope(self, envelope: object) -> None:  # pragma: no cover - trivial
        return None


async def test_mcp_initialize_works_with_sentry_initialized(
    env, mcp_settings, make_mcp_app, empty_manifest_dir, access_token, monkeypatch
) -> None:
    """RD-71 regression: an ``initialize`` POST must succeed with the Starlette /
    FastAPI Sentry integrations active.

    This is the case that shipped broken and passed every existing test: those
    integrations' request-info extractor reads the request body *before* the
    route runs, draining the ASGI receive stream so the Streamable-HTTP
    transport's own ``request.body()`` blocks/aborts. The bug was invisible in
    tests because ``init_sentry`` is a no-op locally, so nothing exercised
    Sentry-initialized + the real transport together — exactly what this does.

    Routes through the real ``init_sentry`` (only the network transport is
    stubbed) so it guards the production config, not a hand-rolled copy: drop the
    ``max_request_body_size="never"`` fix and this test fails.
    """
    # Build settings that satisfy init_sentry's non-local guard (it reads only
    # is_local / sentry_url). Kept separate from the app's local settings below —
    # the Sentry client is process-global, so init is independent of the app.
    env(
        MCP_ENV="staging",
        COGNITO_USER_POOL_ID=TEST_POOL,
        COGNITO_REGION="us-west-2",
        ALLOWED_COGNITO_CLIENT_IDS=f'["{TEST_CLIENT_ID}"]',
        COGNITO_PUBLIC_CLIENT_ID=TEST_CLIENT_ID,
        COGNITO_DOMAIN="autods.auth.us-west-2.amazoncognito.com",
        FORCE_HTTPS="true",
        PUBLIC_HOSTNAME="mcp.test",
        REDIS_URL="redis://localhost:6379/0",
        SENTRY_URL="https://public@sentry.test/1",
    )
    sentry_settings = Settings()  # type: ignore[call-arg]

    # Route through the real init_sentry; only swap the network transport so no
    # event is ever sent, and capture the kwargs to assert the fix is in place.
    captured_init: dict[str, object] = {}
    real_init = sentry_sdk.init

    def _fake_init(*args: object, **kwargs: object) -> object:
        captured_init.update(kwargs)
        kwargs["transport"] = _NoopTransport()
        return real_init(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sentry_sdk, "init", _fake_init)

    try:
        init_sentry(sentry_settings)
        assert sentry_sdk.is_initialized()
        # The fix itself: the integration must be told never to read the body.
        assert captured_init["max_request_body_size"] == "never"

        # The behavioral guard: a real initialize handshake over the transport,
        # with Sentry active, must complete (mcp_client_session calls
        # session.initialize() before yielding).
        settings = mcp_settings(manifest_dir=empty_manifest_dir)
        app, runtime = make_mcp_app(settings)
        # Bound the drive: if the fix regresses so the body read blocks again,
        # fail loudly here instead of hanging CI (the fixed path finishes in <1s).
        with anyio.fail_after(30):
            async with mcp_client_session(app, runtime, token=access_token) as session:
                tools = await session.list_tools()
        assert tools.tools == []
    finally:
        client = sentry_sdk.get_client()
        client.close()
        sentry_sdk.get_global_scope().set_client(None)
