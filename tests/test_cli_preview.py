from unittest.mock import AsyncMock

import pytest

import do_bootstrap
from main import main
from models import HardwareTier, Provider
from providers.hf_provider import HuggingFaceProvider
from skill import run_skill


@pytest.fixture
def isolated_provider(monkeypatch):
    provider = AsyncMock()
    provider.list_hardware.return_value = [
        HardwareTier(provider=Provider.HUGGINGFACE, slug="t4", display_name="T4",
                     vram_gb=16, price_per_hour=0.5)
    ]
    provider.list_instances.return_value = []
    for method in ("list_hardware", "list_instances", "create_instance", "destroy_instance"):
        monkeypatch.setattr(HuggingFaceProvider, method, getattr(provider, method))
    return provider


@pytest.mark.parametrize("flags,answer,exit_code", [
    ([], "", 1), ([], "no", 1), (["--dry-run"], None, 0),
])
async def test_preview_or_decline_has_no_lifecycle_calls(monkeypatch, isolated_provider, flags, answer, exit_code, capsys):
    answers = iter(["1", "1", "1"] + ([answer] if answer is not None else []))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert await main(flags) == exit_code
    assert "Estimate  : $1.00" in capsys.readouterr().out
    isolated_provider.list_instances.assert_not_called()
    isolated_provider.create_instance.assert_not_called()
    isolated_provider.destroy_instance.assert_not_called()


async def test_affirmative_answer_reaches_inventory(monkeypatch, isolated_provider):
    answers = iter(["1", "1", "1", "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    # Stop at a simulated capacity limit, after the confirmation prompt.
    monkeypatch.setattr("skill.settings.max_concurrent_instances", 0)
    assert await main([]) == 1
    isolated_provider.list_instances.assert_awaited_once()
    isolated_provider.create_instance.assert_not_called()


async def test_agent_preview_checks_cost_before_allocating(isolated_provider):
    result = await run_skill(provider="huggingface", hardware_slug="t4",
                             model_repo_id="google/gemma-2-2b-it", dry_run=True, max_deployment_hours=72)
    assert not result.success
    assert "cost" in result.message
    isolated_provider.create_instance.assert_not_called()


def test_reading_do_token_does_not_rewrite_credentials(tmp_path, monkeypatch):
    path = tmp_path / "credentials"
    path.write_text("unchanged")
    monkeypatch.setattr(do_bootstrap, "ENV_FILE", path)
    monkeypatch.setattr(do_bootstrap, "_token_from_doctl", lambda: "example")
    assert do_bootstrap.resolve_token() == "example"
    assert path.read_text() == "unchanged"
