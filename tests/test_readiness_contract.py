from unittest.mock import AsyncMock

import httpx
import pytest

import endpoint_probe
import skill
from models import GpuProvisionResult, InstanceInfo, Provider


@pytest.fixture
def original():
    instance = InstanceInfo(id="gpu", name="gpu", provider=Provider.MODAL, hardware_slug="L4",
                            model_repo_id="org/original", status="running", endpoint_url="https://test.invalid")
    return GpuProvisionResult(success=True, instance=instance, message="Created")


@pytest.mark.parametrize("change", [
    {"endpoint_url": "", "status": "pending"}, {"endpoint_url": " "},
    {"status": "terminated"}, {"model_repo_id": "org/other"}, {"served_model_name": "other"},
    {"id": "different"},
])
async def test_unverified_refresh_has_no_usable_handoff(monkeypatch, original, change):
    provider = AsyncMock()
    provider.get_instance.return_value = original.instance.model_copy(update=change)
    monkeypatch.setitem(skill.PROVIDER_MAP, Provider.MODAL, lambda: provider)
    probe = AsyncMock()
    monkeypatch.setattr(skill, "probe_openai_compatible_endpoint", probe)
    checked = await skill.ensure_active_endpoint(original)
    assert not checked.success
    assert checked.readiness_state == "provisioned-unverified"
    assert checked.harness_handoff is None
    probe.assert_not_called()


@pytest.mark.parametrize("payload", [
    {"model": "org/other", "choices": [{"message": {"content": "ok"}}]},
    [], {"choices": [{}]}, {"choices": "bad"}, {"choices": [{"message": {"content": " "}}]},
])
async def test_smoke_response_requires_content(monkeypatch, original, payload):
    def reply(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "org/original"}]})
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    instance = original.instance.model_copy(update={"provider": Provider.DIGITALOCEAN})
    result = await endpoint_probe.probe_openai_compatible_endpoint(instance)
    expected = "WRONG_MODEL" if isinstance(payload, dict) and "model" in payload else "UNHEALTHY"
    assert result.classification == endpoint_probe.ProbeClassification[expected]
    assert not result.smoke_ok
