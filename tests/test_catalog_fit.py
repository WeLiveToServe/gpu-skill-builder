from unittest.mock import AsyncMock

import pytest

from catalog import get_compatible_models
from providers.modal_provider import MODAL_HARDWARE, ModalProvider
from skill import run_skill


@pytest.mark.parametrize("card", MODAL_HARDWARE, ids=lambda hw: hw.slug)
def test_catalog_fits_hardware(card):
    models = get_compatible_models(card.vram_gb)
    assert models
    assert len({m.repo_id for m in models}) == len(models)
    assert all(m.vram_required_gb <= card.vram_gb for m in models)


def test_catalog_boundaries():
    assert get_compatible_models(16)[0].repo_id == "meta-llama/Llama-3.2-1B-Instruct"
    assert not get_compatible_models(0)
    assert not get_compatible_models(3)
    assert len(get_compatible_models(4)) == 1
    assert "openai/gpt-oss-120b" in {m.repo_id for m in get_compatible_models(141)}
    assert "openai/gpt-oss-120b" in {m.repo_id for m in get_compatible_models(75)}


@pytest.mark.parametrize("profile", [None, "openai-gpt-oss-120b"])
async def test_profile_cannot_override_known_vram_requirement(monkeypatch, profile):
    create = AsyncMock()
    monkeypatch.setattr(ModalProvider, "create_instance", create)
    monkeypatch.setattr(ModalProvider, "list_instances", AsyncMock(return_value=[]))
    result = await run_skill(provider="modal", hardware_slug="L40S",
                             model_repo_id="openai/gpt-oss-120b",
                             model_profile_id=profile, max_deployment_hours=1)
    assert not result.success
    assert "75 GB VRAM" in result.message
    create.assert_not_called()
