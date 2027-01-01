"""Exercise real subprocess discovery and mock every billable operation."""

import json
import re
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import goose_skill_server as server
from models import GpuProvisionResult, InstanceInfo, Provider

ROOT = Path(__file__).resolve().parents[1]
REQUEST = dict(provider="modal", hardware_slug="T4", model_repo_id="google/gemma-2-2b-it")


@pytest.mark.asyncio
async def test_documented_stdio_clients_discover_tools_outside_checkout(tmp_path):
    doc = (ROOT / "MCP_AGENTS.md").read_text()
    codex = tomllib.loads(re.search(r"```toml\n(.*?)```", doc, re.S).group(1))
    antigravity = json.loads(re.search(r"```json\n(.*?)```", doc, re.S).group(1))
    entry = codex["mcp_servers"]["gpu-skill-builder"]
    other = antigravity["mcpServers"]["gpu-skill-builder"]
    assert entry["command"] == other["command"]
    assert entry["args"] == other["args"]
    path = ROOT / Path(entry["args"][0]).name
    config = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["gpu-skill-builder"]
    assert config["args"] == [path.name]
    params = StdioServerParameters(command=sys.executable, args=[str(path)], cwd=tmp_path,
                                   env={"HOME": str(tmp_path), "HF_HUB_OFFLINE": "1"})
    async with stdio_client(params) as pipes, ClientSession(*pipes) as session:
        await session.initialize()
        assert {tool.name for tool in (await session.list_tools()).tools} == {
            "gpu_catalog", "gpu_quote", "gpu_leases", "gpu_provision", "gpu_status", "gpu_release",
        }
        quote = await session.call_tool("gpu_quote", REQUEST)
        assert not quote.isError and json.loads(quote.content[0].text)["estimate_usd"] == 1.18
        launch = await session.call_tool("gpu_provision", {**REQUEST, "confirm": True})
        assert not json.loads(launch.content[0].text)["success"]


@pytest.fixture
def backend(monkeypatch):
    lease = SimpleNamespace(provider=Provider.MODAL, instance_id="demo", generation="ap-test", expires=2_000_000_000)
    ledger = SimpleNamespace(worker_active=Mock(return_value=True), owned=Mock(return_value=lease),
                             release=AsyncMock(return_value=True), active=lambda: [lease])
    monkeypatch.setattr(server, "leases", ledger)
    monkeypatch.setattr(server, "allow_provisioning", True)
    instance = InstanceInfo(**REQUEST, id="demo", name="demo", status="running",
                            endpoint_url="https://demo.modal.run")
    result = GpuProvisionResult(success=True, instance=instance, readiness_state=server.READINESS_VERIFIED)
    monkeypatch.setattr(server, "run_skill", AsyncMock(return_value=result))
    monkeypatch.setattr(server, "ensure_active_endpoint", AsyncMock(return_value=result))
    monkeypatch.setattr(server.settings, "max_spend_per_instance_usd", 5)
    return ledger


@pytest.mark.asyncio
async def test_spend_consent_worker_and_price_are_required(backend):
    assert not (await server.gpu_provision(**REQUEST, approved_estimate_usd=1.18))["success"]
    assert not (await server.gpu_provision(**REQUEST, confirm=True, approved_estimate_usd=1))["success"]
    assert not (await server.gpu_quote(**REQUEST, max_deployment_hours=0))["success"]
    backend.worker_active.return_value = False
    assert not (await server.gpu_provision(**REQUEST, confirm=True, approved_estimate_usd=1.18))["success"]
    server.run_skill.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_handoff_preserves_receipt_on_warmup_and_rejects_fallback(backend):
    request = dict(**REQUEST, confirm=True, approved_estimate_usd=1.18)
    assert (await server.gpu_provision(**request))["endpoint_url"] == "https://demo.modal.run"
    result = server.ensure_active_endpoint.return_value
    result.instance.endpoint_url = ""
    warm = await server.gpu_provision(**request)
    assert warm["lease_id"] == "ap-test" and "endpoint_url" not in warm and not warm["success"]
    result.instance.endpoint_url = "https://fallback.invalid"
    result.fallback_activated = True
    assert not (await server.gpu_provision(**request))["success"]


@pytest.mark.asyncio
async def test_release_checks_approval_and_exact_current_receipt(backend):
    receipt = (await server.gpu_leases())["leases"][0]
    assert not (await server.gpu_release("modal", "demo", receipt["lease_id"]))["success"]
    assert not (await server.gpu_release("modal", "demo", "stale", True))["success"]
    backend.release.assert_not_awaited()
    assert (await server.gpu_release("modal", "demo", "ap-test", True))["success"]
    backend.release.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_error_is_not_returned_to_client(backend):
    server.run_skill.side_effect = RuntimeError("simulated-sensitive-value")
    result = await server.gpu_provision(**REQUEST, confirm=True, approved_estimate_usd=1.18)
    assert not result["success"] and "simulated-sensitive-value" not in str(result)
