import asyncio
from unittest.mock import AsyncMock

import pytest

import skill
from models import InstanceInfo, Provider
from providers.hf_provider import HF_HARDWARE


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    monkeypatch.setattr(skill.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(skill.settings, "max_concurrent_instances", 1)
    monkeypatch.setattr(skill.settings, "max_spend_per_instance_usd", 10)
    provider = AsyncMock()
    provider.list_hardware.return_value = HF_HARDWARE
    provider.list_instances.return_value = []
    monkeypatch.setitem(skill.PROVIDER_MAP, Provider.HUGGINGFACE, lambda: provider)
    return provider


def launch(name="same"):
    return skill.run_skill(provider="huggingface", hardware_slug="nvidia-t4-x1", instance_name=name,
                           max_deployment_hours=1, model_repo_id="google/gemma-2-2b-it")


async def test_unknown_inventory_blocks_create_and_releases_lock(cloud):
    cloud.list_instances.side_effect = RuntimeError("sensitive provider detail")
    for _ in range(2):
        result = await launch()
        assert not result.success
        assert "inventory" in result.message and "sensitive" not in result.message
    assert cloud.list_instances.await_count == 2
    cloud.create_instance.assert_not_called()


@pytest.mark.parametrize("name,status", [("same", "running"), ("other", "degraded"), ("other", "creating")])
async def test_collision_and_unhealthy_capacity_are_not_free(cloud, name, status):
    cloud.list_instances.return_value = [InstanceInfo(
        id="one", name=name, provider=Provider.HUGGINGFACE, hardware_slug="nvidia-t4-x1",
        model_repo_id="other/model", status=status)]
    result = await launch()
    assert not result.success
    cloud.create_instance.assert_not_called()


@pytest.mark.parametrize("second_name", ["same", "other"])
async def test_concurrent_creations_cannot_race_inventory(cloud, second_name):
    creating, finish = asyncio.Event(), asyncio.Event()

    async def stalled(request):
        creating.set()
        await finish.wait()
        raise TimeoutError("provider result is unknown")

    cloud.create_instance.side_effect = stalled
    first = asyncio.create_task(launch())
    try:
        await asyncio.wait_for(creating.wait(), timeout=2)
        second = await launch(second_name)
        assert not second.success and "in progress" in second.message
    finally:
        finish.set()
        await first
    cloud.list_instances.assert_awaited_once()
    cloud.create_instance.assert_awaited_once()
