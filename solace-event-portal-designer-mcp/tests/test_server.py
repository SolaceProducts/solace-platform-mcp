import json
import os

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from solace_event_portal_designer_mcp.server import create_server

SPEC_PATH = os.path.join(
    os.path.dirname(__file__), "..", "src", "solace_event_portal_designer_mcp", "data", "ep-designer.json"
)


def readonly_body_fields(operation_id):
    """Return the readOnly request-body properties the OpenAPI spec declares for an operation."""
    with open(SPEC_PATH) as f:
        spec = json.load(f)
    schemas = spec["components"]["schemas"]
    for path_item in spec["paths"].values():
        for operation in path_item.values():
            if not isinstance(operation, dict) or operation.get("operationId") != operation_id:
                continue
            fields = set()
            for media in operation.get("requestBody", {}).get("content", {}).values():
                schema = media.get("schema", {})
                if "$ref" in schema:
                    schema = schemas[schema["$ref"].split("/")[-1]]
                for key, value in schema.get("properties", {}).items():
                    if value.get("readOnly"):
                        fields.add(key)
            return fields
    raise KeyError(operation_id)


def make_server(requests):
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": {}})

    client = httpx.AsyncClient(base_url="https://api.example.com", transport=httpx.MockTransport(handler))
    return create_server(client)


@pytest.mark.anyio
async def test_create_and_update_tools_hide_readonly_fields():
    async with Client(make_server([])) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    checked = 0
    for name, tool in tools.items():
        if not name.startswith(("create", "update")):
            continue
        readonly = readonly_body_fields(name)
        assert readonly, f"{name} has no readOnly fields in the spec"
        leaked = readonly & set(tool.inputSchema["properties"])
        assert not leaked, f"{name} exposes readOnly fields {sorted(leaked)}"
        checked += 1
    assert checked > 0


@pytest.mark.anyio
async def test_path_parameter_cannot_escape_the_route():
    requests = []
    async with Client(make_server(requests)) as client:
        with pytest.raises(ToolError):
            await client.call_tool("getApplication", {"id": "../../../other/endpoint"})
    assert all(request.url.path.startswith("/api/v2/architecture/") for request in requests)
