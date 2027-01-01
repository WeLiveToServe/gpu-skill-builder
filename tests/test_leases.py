"""Offline checks for ownership, interruption and retries."""
import asyncio
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

import leases
import monitor
import providers
import scheduler
from models import GpuProvisionRequest, Provider
from providers import do_provider, hf_provider

DO = Provider.DIGITALOCEAN
HF = Provider.HUGGINGFACE
MODAL = Provider.MODAL


def test_heartbeat_expires_if_worker_stops(monkeypatch):
    clock = Mock(return_value=1000)
    monkeypatch.setattr(leases, "time", SimpleNamespace(time=clock))
    assert not leases.worker_active()
    leases.record_heartbeat()
    assert leases.worker_active()
    clock.return_value += 151
    assert not leases.worker_active()


def test_new_process_recovers_expired_receipt_only():
    leases.register(DO, "42", "42", 1)
    leases.register(DO, "43", "43", 3)
    code = """
import asyncio, sys, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import leases
from models import Provider
leases.DATABASE = Path(sys.argv[1])
now = time.time() + 3601
leases.time = SimpleNamespace(time=lambda: now)
provider = SimpleNamespace(destroy_instance=AsyncMock(return_value=True))
assert asyncio.run(leases.sweep({Provider.DIGITALOCEAN: lambda: provider})) == 0
provider.destroy_instance.assert_awaited_once_with('42')
"""
    subprocess.run([sys.executable, "-c", code, str(leases.DATABASE)], check=True, timeout=10)
    assert leases.owned(DO, "42") is None
    assert [lease.instance_id for lease in leases.active()] == ["43"]


@pytest.mark.asyncio
async def test_retry_after_refusal_does_not_reset_deadline(monkeypatch):
    clock = Mock(return_value=1000)
    monkeypatch.setattr(leases, "time", SimpleNamespace(time=clock))
    receipt = leases.register(DO, "42", "42", 1)
    provider = SimpleNamespace(destroy_instance=AsyncMock(side_effect=[False, True]))
    mapping = {DO: lambda: provider}
    assert not await leases.release(receipt, mapping)
    assert leases.owned(DO, "42").expires == 1000
    assert await leases.sweep(mapping) == 0
    assert provider.destroy_instance.await_count == 1
    clock.return_value += 121
    assert await leases.sweep(mapping) == 0
    assert leases.owned(DO, "42") is None
    assert not await leases.release(receipt, mapping)
    assert provider.destroy_instance.await_count == 2


@pytest.mark.asyncio
async def test_unowned_inventory_is_never_adopted(monkeypatch):
    inst = SimpleNamespace(id="42", name="other", status="pending", created_at="2020-01-01T00:00:00Z")
    api = SimpleNamespace(list_instances=AsyncMock(return_value=[inst]), destroy_instance=AsyncMock())
    monkeypatch.setattr(providers, "PROVIDER_MAP", {DO: lambda: api})
    monkeypatch.setattr(monitor, "PROVIDER_MAP", providers.PROVIDER_MAP)
    await scheduler.reconcile_on_startup(DO)
    api.list_instances.assert_not_awaited()
    await scheduler._watchdog_stuck_pending(DO, 10)
    ok, _ = await monitor._destroy_instance(DO, inst.id)
    assert not ok
    api.destroy_instance.assert_not_awaited()


@pytest.mark.asyncio
async def test_hf_create_records_nested_status_even_before_url(monkeypatch):
    api = hf_provider.HuggingFaceProvider()
    api._namespace = "test"
    client = MagicMock()
    client.__aenter__.return_value = client
    reply = Mock()
    reply.json.return_value = {
        "name": "owned",
        "compute": {"instanceType": "nvidia-t4", "instanceSize": "x1"},
        "model": {"repository": "google/gemma-2-2b-it"},
        "status": {"createdAt": "2026-06-20T00:00:00Z", "state": "pending", "url": None},
    }
    client.post = AsyncMock(return_value=reply)
    monkeypatch.setattr(hf_provider.httpx, "AsyncClient", lambda: client)
    request = GpuProvisionRequest(provider=HF, instance_name="owned", hardware_slug="nvidia-t4-x1",
                                  model_repo_id="google/gemma-2-2b-it")
    instance = await api.create_instance(request)
    assert instance.endpoint_url == ""
    assert leases.owned(HF, "owned").generation == "2026-06-20T00:00:00Z"


@pytest.mark.asyncio
async def test_replacement_endpoint_is_never_stopped():
    api = SimpleNamespace(get_instance=AsyncMock(return_value=SimpleNamespace(created_at="later")),
                          destroy_instance=AsyncMock())
    receipt = leases.register(HF, "demo", "original", 1)
    assert not await leases.release(receipt, {HF: lambda: api})
    api.destroy_instance.assert_not_awaited()
    with pytest.raises(RuntimeError, match="already exists"):
        leases.preflight(HF, "demo")


@pytest.mark.asyncio
async def test_modal_alias_isolated_from_other_workspace_apps(monkeypatch, tmp_path):
    import modal
    import modal_bootstrap as bootstrap
    from modal.client import _Client

    monkeypatch.setenv("MODAL_PROXY_KEY", "test")
    monkeypatch.setenv("MODAL_PROXY_SECRET", "test")
    monkeypatch.setattr(bootstrap, "resolve_modal_env", lambda: {
        "MODAL_TOKEN_ID": "example", "MODAL_TOKEN_SECRET": "example",
    })
    monkeypatch.setattr(bootstrap, "_load_state", lambda: {})
    save = Mock()
    monkeypatch.setattr(bootstrap, "_save_state", save)
    generator = Mock(return_value=tmp_path / "demo.py")
    monkeypatch.setattr(bootstrap, "_generate_app_file", generator)
    client = SimpleNamespace(_close=AsyncMock())
    monkeypatch.setattr(_Client, "from_credentials", AsyncMock(return_value=client))
    lookup = AsyncMock(return_value=SimpleNamespace(app_id="ap-owned"))
    monkeypatch.setattr(modal.App, "lookup", SimpleNamespace(aio=lookup))
    proc = SimpleNamespace(returncode=0, communicate=AsyncMock(
        return_value=(b"ap-other https://demo.modal.run", b"")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    instance = await bootstrap.deploy_vllm_app(gpu="T4", model="org/model", app_name="demo", lease_hours=1)
    assert instance.app_name == "demo"
    assert instance.deployment_name.startswith("gpu-") and instance.deployment_name != "demo"
    lookup.assert_awaited_once_with(instance.deployment_name, client=client)
    assert leases.owned(MODAL, "demo").generation == "ap-owned"
    assert save.call_args.args[0]["apps"]["demo"]["app_id"] == "ap-owned"


@pytest.mark.asyncio
async def test_modal_cleanup_uses_app_id_and_ignores_stale_jobs():
    api = SimpleNamespace(destroy_instance=AsyncMock(return_value=True))
    receipt = leases.register(MODAL, "alias", "ap-original", 1)
    assert await leases.release(receipt, {MODAL: lambda: api})
    leases.register(MODAL, "alias", "ap-later", 1)
    assert not await leases.release(receipt, {MODAL: lambda: api})
    api.destroy_instance.assert_awaited_once_with("ap-original")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("boot"), asyncio.CancelledError()])
async def test_failed_droplet_boot_attempts_immediate_cleanup(monkeypatch, failure):
    async def allocate(**kwargs):
        kwargs["on_allocated"]("42")
        assert leases.owned(DO, "42") is not None
        raise failure

    monkeypatch.setattr(do_provider, "resolve_token", lambda: "test")
    create = AsyncMock(side_effect=allocate)
    monkeypatch.setattr(do_provider, "create_droplet", create)
    api = do_provider.DigitalOceanProvider()
    monkeypatch.setattr(api, "destroy_instance", AsyncMock(return_value=True))
    req = GpuProvisionRequest(provider=DO, instance_name="demo", hardware_slug="gpu-h100x1-80gb",
                              model_repo_id="google/gemma-2-2b-it")
    with pytest.raises(type(failure)):
        await api.create_instance(req)
    create.assert_awaited_once()
    api.destroy_instance.assert_awaited_once_with("42")
    assert leases.owned(DO, "42") is None
