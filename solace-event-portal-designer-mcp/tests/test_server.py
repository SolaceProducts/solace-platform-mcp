import json
import os

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from solace_event_portal_designer_mcp.server import TOOL_NAMES, create_server

SPEC_PATH = os.path.join(
    os.path.dirname(__file__), "..", "src", "solace_event_portal_designer_mcp", "data", "ep-designer.json"
)


SNAPSHOT_PATH = os.path.join(os.path.dirname(__file__), "data", "tool_surface.json")

with open(SPEC_PATH) as f:
    SPEC = json.load(f)


OPERATION_IDS = {tool: operation for operation, tool in TOOL_NAMES.items()}


def find_operation(name):
    """Return the spec operation behind a tool (tool name = operationId unless renamed in TOOL_NAMES)."""
    operation_id = OPERATION_IDS.get(name, name)
    for path_item in SPEC["paths"].values():
        for operation in path_item.values():
            if isinstance(operation, dict) and operation.get("operationId") == operation_id:
                return operation
    raise KeyError(operation_id)


def resolve(schema, definitions):
    while "$ref" in schema:
        schema = definitions[schema["$ref"].split("/")[-1]]
    return schema


def property_paths(schema, definitions, readonly_only=False, prefix="", depth=0):
    """Return the property paths ("name", "a.b", "items[].id") of a schema, following local $refs."""
    paths = set()
    schema = resolve(schema, definitions)
    if depth > 6:
        return paths
    if "items" in schema:
        paths |= property_paths(schema["items"], definitions, readonly_only, prefix + "[]", depth + 1)
    for key, value in schema.get("properties", {}).items():
        path = f"{prefix}.{key}" if prefix else key
        if not readonly_only or value.get("readOnly") or resolve(value, definitions).get("readOnly"):
            paths.add(path)
        paths |= property_paths(value, definitions, readonly_only, path, depth + 1)
    return paths


def readonly_body_fields(operation_id):
    """Return the readOnly request-body property paths the OpenAPI spec declares for an operation, at any depth."""
    fields = set()
    for media in find_operation(operation_id).get("requestBody", {}).get("content", {}).values():
        fields |= property_paths(media.get("schema", {}), SPEC["components"]["schemas"], readonly_only=True)
    return fields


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
        leaked = readonly & property_paths(tool.inputSchema, tool.inputSchema.get("$defs", {}))
        assert not leaked, f"{name} exposes readOnly fields {sorted(leaked)}"
        checked += 1
    assert checked > 0


@pytest.mark.anyio
async def test_tools_keep_their_path_parameters():
    async with Client(make_server([])) as client:
        tools = await client.list_tools()

    checked = 0
    for tool in tools:
        required = set(tool.inputSchema.get("required", [])) & set(tool.inputSchema["properties"])
        for param in find_operation(tool.name).get("parameters", []):
            if param["in"] != "path":
                continue
            # fastmcp renames a path parameter to "<name>__path" when the request body has a property of the same name
            assert {param["name"], f"{param['name']}__path"} & required, f"{tool.name} lost path parameter {param['name']}"
            checked += 1
    assert checked > 0


@pytest.mark.anyio
async def test_tool_surface_matches_snapshot():
    """Guard the generated tools against changes in fastmcp: same tools, parameters and required parameters."""
    async with Client(make_server([])) as client:
        tools = await client.list_tools()
    with open(SNAPSHOT_PATH) as f:
        expected = json.load(f)

    actual = {
        tool.name: {
            "properties": sorted(tool.inputSchema.get("properties", {})),
            "required": sorted(tool.inputSchema.get("required", [])),
        }
        for tool in tools
    }
    assert actual == expected


@pytest.mark.anyio
async def test_path_parameter_cannot_escape_the_route():
    requests = []
    async with Client(make_server(requests)) as client:
        with pytest.raises(ToolError):
            await client.call_tool("getApplication", {"id": "../../../other/endpoint"})
    assert all(request.url.path.startswith("/api/v2/architecture/") for request in requests)


@pytest.mark.anyio
async def test_asyncapi_tool_uses_the_exports_endpoint():
    """GET /applicationVersions/{id}/asyncApi was removed from the API; the tool keeps its name but calls /exports/asyncApi."""
    requests = []
    async with Client(make_server(requests)) as client:
        await client.call_tool("getAsyncApiForApplicationVersion", {"applicationVersionId": "abc123", "format": "json"})
    assert [request.url.path for request in requests] == ["/api/v2/architecture/applicationVersions/abc123/exports/asyncApi"]
