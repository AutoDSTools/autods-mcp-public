"""RD-203 — the page size of the catalog list tools is capped at 50.

RD-182 found that the page size is the strongest lever against bulk copying of
the catalog: one ``get_tiktok_products`` call with ``limit: 1000`` returned
1000 rows (about 2.4 MB) on staging, and the per-user rate limit does nothing
against one call that large. ``search_products`` already had ``maximum: 50`` in
its ``body_schema``; the four tools here take ``limit`` as a query parameter,
which is what the parameter ``maximum`` exists for.
"""

from pathlib import Path

import httpx
import pytest

from autods_mcp_server.manifests import build_registry
from autods_mcp_server.manifests.schema import ManifestOperation
from autods_mcp_server.tools import ParameterConstraintError, build_tools
from tests.mcp_server.conftest import mcp_client_session

PAGE_CAP = 50

# The smallest arguments each tool accepts, without ``limit``.
CAPPED_TOOLS = {
    "get_tiktok_products": {},
    "get_tiktok_product_videos": {"internal_id": "1729893779001479400"},
    "get_winning_products": {"offset": 0, "sort": "-created_at"},
    "get_recommended_products": {"product_id": "0123456789abcdef01234567"},
}


@pytest.fixture
def registry(bundled_manifest_dir: Path):
    return build_registry(bundled_manifest_dir)


def _limit(registry, operation_id: str):
    return next(p for p in registry.get(operation_id).parameters if p.name == "limit")


@pytest.mark.parametrize("operation_id", CAPPED_TOOLS)
def test_the_cap_reaches_the_input_schema(registry, operation_id: str) -> None:
    """The cap is only a guard if the client-facing schema carries it: that same
    schema is what the argument validator is compiled from."""
    (tool,) = build_tools([registry.get(operation_id)])
    limit = tool.input_schema["properties"]["limit"]
    # An optional parameter is ``anyOf: [{integer, maximum}, {null}]``.
    branches = limit.get("anyOf", [limit])

    assert [b["maximum"] for b in branches if b.get("type") == "integer"] == [PAGE_CAP]


@pytest.mark.parametrize("operation_id", CAPPED_TOOLS)
def test_the_description_states_the_cap(registry, operation_id: str) -> None:
    description = _limit(registry, operation_id).description

    assert f"max {PAGE_CAP}" in description or f"1-{PAGE_CAP}" in description


def test_the_notes_state_no_larger_page(registry) -> None:
    assert "1-100" not in registry.get("get_winning_products").notes


async def _call(make_mcp_app, mcp_settings, bundled_manifest_dir, access_token, operation_id, limit):
    upstream_calls: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        upstream_calls.append(request)
        return httpx.Response(200, json={})

    app, runtime = make_mcp_app(mcp_settings(manifest_dir=bundled_manifest_dir), upstream_handler=upstream)
    async with mcp_client_session(app, runtime, token=access_token) as session:
        result = await session.call_tool(operation_id, {**CAPPED_TOOLS[operation_id], "limit": limit})
    return result, upstream_calls


@pytest.mark.parametrize("operation_id", CAPPED_TOOLS)
async def test_a_page_over_the_cap_is_refused_locally(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token, operation_id: str
) -> None:
    result, upstream_calls = await _call(
        make_mcp_app, mcp_settings, bundled_manifest_dir, access_token, operation_id, PAGE_CAP + 1
    )

    assert result.is_error is True
    assert result.content[0].text.startswith("invalid_arguments: ")
    assert "limit" in result.content[0].text
    assert upstream_calls == []


@pytest.mark.parametrize("operation_id", CAPPED_TOOLS)
async def test_a_page_at_the_cap_is_sent(
    mcp_settings, make_mcp_app, bundled_manifest_dir: Path, access_token, operation_id: str
) -> None:
    result, upstream_calls = await _call(
        make_mcp_app, mcp_settings, bundled_manifest_dir, access_token, operation_id, PAGE_CAP
    )

    assert not result.is_error
    (request,) = upstream_calls
    assert request.url.params["limit"] == str(PAGE_CAP)


def test_search_products_keeps_its_body_cap(registry) -> None:
    """The tool the four were aligned with: its ``limit`` is in the body."""
    limit = registry.get("search_products").body_schema["properties"]["limit"]

    assert limit["maximum"] == PAGE_CAP


@pytest.mark.parametrize("schema_type", ["str", "float"])
def test_a_maximum_on_a_non_int_parameter_is_refused(schema_type: str) -> None:
    operation = ManifestOperation.model_validate(
        {
            "operation_id": "probe",
            "method": "GET",
            "path": "/probe",
            "base_url_key": "products_research",
            "annotations": {"title": "Probe", "readOnlyHint": True},
            "parameters": [{"name": "limit", "in": "query", "schema_type": schema_type, "maximum": 50}],
        }
    )
    with pytest.raises(ParameterConstraintError, match=f"'maximum' on a '{schema_type}' parameter"):
        build_tools([operation])
