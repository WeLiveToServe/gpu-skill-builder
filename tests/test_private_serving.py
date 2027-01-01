from unittest.mock import MagicMock

import pytest

import modal_bootstrap
import remote_vllm
from endpoint_probe import _headers_for_instance
from models import InstanceInfo, Provider


def test_generated_modal_app_uses_proxy_auth_and_named_secret(monkeypatch, tmp_path):
    monkeypatch.setattr(modal_bootstrap, "MODAL_APPS_DIR", tmp_path)
    monkeypatch.setenv("HF_TOKEN", "dummy-hub-credential")
    monkeypatch.setenv("GPU_MODAL_HF_SECRET", "model-download")
    generated = modal_bootstrap._generate_app_file("demo", "L4", "org/model").read_text()
    compile(generated, "modal_app", "exec")
    assert "dummy-hub-credential" not in generated
    assert "modal.Secret.from_name('model-download')" in generated
    assert "requires_proxy_auth=True" in generated


def test_modal_probe_confines_proxy_credentials(monkeypatch):
    instance = InstanceInfo(id="test", name="test", provider=Provider.MODAL, hardware_slug="L4",
                            model_repo_id="org/model", status="running", endpoint_url="https://demo.modal.run")
    monkeypatch.setenv("MODAL_PROXY_KEY", "key")
    monkeypatch.setenv("MODAL_PROXY_SECRET", "secret")
    headers, error = _headers_for_instance(instance)
    assert not error and headers == {"Modal-Key": "key", "Modal-Secret": "secret"}
    for url in ("http://demo.modal.run", "https://demo.modal.run.invalid"):
        instance.endpoint_url = url
        headers, error = _headers_for_instance(instance)
        assert error and not headers


def test_forward_reuses_a_live_tunnel_and_binds_loopback(monkeypatch):
    monkeypatch.setattr(remote_vllm, "_forwards", {})
    spawn = MagicMock()
    spawn.return_value.poll.return_value = None
    spawn.return_value.stdout.readline.return_value = b"ready\n"
    monkeypatch.setattr(remote_vllm.subprocess, "Popen", spawn)
    url = remote_vllm.forward_endpoint("192.0.2.1", 8000, "key")
    assert url.startswith("http://127.0.0.1:")
    assert remote_vllm.forward_endpoint("192.0.2.1", 8000, "key") == url
    spawn.assert_called_once()
    args = spawn.call_args.args[0]
    assert args[args.index("-L") + 1] == url.removeprefix("http://") + ":127.0.0.1:8000"
    assert "StrictHostKeyChecking=yes" in args
    remote_vllm._close_forwards()
    spawn.return_value.stdin.close.assert_called_once()


def test_forward_closes_input_after_failed_handshake(monkeypatch):
    monkeypatch.setattr(remote_vllm, "_forwards", {})
    spawn = MagicMock()
    spawn.return_value.stdout.readline.return_value = b""
    monkeypatch.setattr(remote_vllm.subprocess, "Popen", spawn)
    with pytest.raises(RuntimeError, match="not established"):
        remote_vllm.forward_endpoint("192.0.2.1", 8000, "key")
    spawn.return_value.stdin.close.assert_called_once()
    assert not remote_vllm._forwards


def test_rendered_service_uses_private_listener_and_credentials_file():
    profile = remote_vllm._default_model_profile("org/model")
    deployment = remote_vllm._default_deployment_profile(
        model_profile=profile, port=8000, gpu_memory_utilization=0.9, health_timeout_sec=60)
    unit = remote_vllm.render_vllm_service_unit(model_profile=profile, deployment_profile=deployment)
    assert "--host 127.0.0.1" in unit and "0.0.0.0" not in unit
    assert "EnvironmentFile=/etc/vllm-hub.env" in unit
    assert "HF_TOKEN=" not in unit
