"""Local MCP tools for quoting, provisioning and releasing inference endpoints."""

import argparse
import logging
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from catalog import get_compatible_models
from config import settings
from models import GpuProvisionRequest, GpuProvisionResult, Provider
from providers import PROVIDER_MAP
from skill import READINESS_VERIFIED, ensure_active_endpoint, run_skill

# Quote and catalog discovery work in checkouts without durable cleanup.
if Path(__file__).with_name("leases.py").is_file():
    import leases
else:
    leases = None

mcp = FastMCP("gpu-skill-builder", host="127.0.0.1", port=3333)
allow_provisioning = False
local_stdio = True
logger = logging.getLogger(__name__)


def _provider(value: str) -> Provider:
    key = Provider(value)
    if key not in (Provider.HUGGINGFACE, Provider.DIGITALOCEAN, Provider.MODAL):
        raise ValueError("Choose huggingface, digitalocean or modal")
    return key


def _error(message: str) -> dict:
    return {"success": False, "message": message}


def _receipt(lease) -> dict:
    return {
        "provider": lease.provider.value,
        "instance_id": lease.instance_id,
        "lease_id": lease.generation,
        "expires_utc": datetime.fromtimestamp(lease.expires, timezone.utc).isoformat(),
    }


@mcp.tool()
async def gpu_catalog(provider: str) -> dict:
    """List hardware, hourly estimates and fitting catalog models. DigitalOcean queries sizes."""
    try:
        tiers = await PROVIDER_MAP[_provider(provider)]().list_hardware()
        return {"success": True, "hardware": [
            {**hw.model_dump(mode="json"), "models": [
                m.repo_id for m in get_compatible_models(hw.vram_gb) if m.vram_required_gb <= hw.vram_gb
            ]} for hw in tiers
        ]}
    except Exception:
        return _error("Hardware unavailable. Check the provider name and local credentials.")


@mcp.tool()
async def gpu_quote(provider: str, hardware_slug: str, model_repo_id: str,
                    max_deployment_hours: int = 2) -> dict:
    """Estimate a catalog deployment without creating, probing or stopping instances."""
    if not 1 <= max_deployment_hours <= 72:
        return _error("Choose a lifetime from 1 to 72 hours.")
    catalog = await gpu_catalog(provider)
    if not catalog["success"]:
        return catalog
    hw = next((h for h in catalog["hardware"] if h["slug"] == hardware_slug), None)
    if not hw or model_repo_id not in hw["models"] or hw["price_per_hour"] <= 0:
        return _error("Choose a listed hardware and model pair with a known positive rate.")
    estimate = round(hw["price_per_hour"] * max_deployment_hours, 6)
    return {
        "success": True, "provider": provider, "hardware": hardware_slug, "model": model_repo_id,
        "hours": max_deployment_hours, "hourly_usd": hw["price_per_hour"], "estimate_usd": estimate,
        "within_spend_limit": estimate <= settings.max_spend_per_instance_usd,
    }


@mcp.tool()
async def gpu_leases() -> dict:
    """Recover local allocation IDs and original deadlines after a session ends."""
    if not local_stdio or leases is None:
        return _error("Local durable cleanup is unavailable.")
    return {"success": True, "worker_active": leases.worker_active(),
            "launch_enabled": allow_provisioning, "leases": [_receipt(x) for x in leases.active()]}


async def _verified(result: GpuProvisionResult, lease, model: str) -> dict:
    waiting = {**_error("Endpoint unverified. Check gpu_status before use. Billing may continue."),
               **_receipt(lease)}
    current = result.instance
    if not current or current.model_repo_id != model or current.id != lease.instance_id:
        return waiting
    try:
        checked = await ensure_active_endpoint(result)
    except Exception:
        return waiting
    inst = checked.instance
    if (not checked.success or checked.readiness_state != READINESS_VERIFIED or not inst
            or checked.fallback_activated or inst.provider != lease.provider or inst.id != lease.instance_id
            or inst.model_repo_id != model or not inst.endpoint_url.strip()):
        return waiting
    return {
        "success": True, **_receipt(lease), "endpoint_url": inst.endpoint_url,
        "hardware": inst.hardware_slug, "model": inst.model_repo_id,
        "served_model_name": inst.served_model_name, "status": inst.status,
        "readiness_state": checked.readiness_state,
        "handoff_manifest": checked.harness_handoff.model_dump() if checked.harness_handoff else None,
    }


@mcp.tool()
async def gpu_status(provider: str, instance_id: str, model_repo_id: str) -> dict:
    """Probe an owned endpoint for the requested model. A probe may wake a scaled deployment."""
    if not allow_provisioning or leases is None:
        return _error("Probing is disabled.")
    try:
        key = _provider(provider)
        lease = leases.owned(key, instance_id)
        if not lease:
            return _error("Unknown local allocation.")
        instance = await PROVIDER_MAP[key]().get_instance(instance_id)
        if key == Provider.HUGGINGFACE and instance.created_at != lease.generation:
            return _error("Endpoint identity changed.")
        return await _verified(GpuProvisionResult(success=True, instance=instance), lease, model_repo_id)
    except Exception:
        return _error("Status unavailable. Check provider inventory before retrying.")


@mcp.tool()
async def gpu_provision(
    provider: str, hardware_slug: str, model_repo_id: str,
    instance_name: str = "gpu-skill-instance", max_deployment_hours: int = 2,
    region: str = "us-east-1", confirm: bool = False, approved_estimate_usd: float = 0,
) -> dict:
    """Launch only after explicit approval of the exact gpu_quote estimate and cleanup deadline."""
    if not allow_provisioning or not confirm or leases is None:
        return _error("Launch requires local opt-in, durable cleanup and explicit confirmation.")
    quote = await gpu_quote(provider, hardware_slug, model_repo_id, max_deployment_hours)
    if not quote["success"]:
        return quote
    if not quote["within_spend_limit"] or approved_estimate_usd != quote["estimate_usd"]:
        return _error("Estimate exceeds policy or differs from approval. Refresh gpu_quote.")
    try:
        request = GpuProvisionRequest(
            provider=_provider(provider), hardware_slug=hardware_slug, model_repo_id=model_repo_id,
            instance_name=instance_name, max_deployment_hours=max_deployment_hours, region=region,
        )
        if not leases.worker_active():
            return _error("No recent cleanup worker heartbeat. Launch refused.")
        result = await run_skill(**request.model_dump(mode="json"))
        inst = result.instance
        if not result.success or not inst or inst.provider != request.provider or result.fallback_activated:
            return _error("No confirmed GPU allocation. Check gpu_leases and provider inventory before retrying.")
        lease = leases.owned(inst.provider, inst.id)
        if not lease or inst.hardware_slug != hardware_slug:
            return _error("Allocation mismatch. Check gpu_leases and provider inventory before retrying.")
        return await _verified(result, lease, model_repo_id)
    except Exception as exc:
        logger.warning("Provisioning interrupted (%s)", type(exc).__name__)
        return _error("Launch unconfirmed. Check gpu_leases and provider inventory before retrying.")


@mcp.tool()
async def gpu_release(provider: str, instance_id: str, lease_id: str, confirm: bool = False) -> dict:
    """Stop only the exact locally owned allocation after explicit release approval."""
    if not allow_provisioning or not confirm or leases is None:
        return _error("Release requires local opt-in, ownership and explicit confirmation.")
    try:
        lease = leases.owned(_provider(provider), instance_id)
        if not lease or lease.generation != lease_id:
            return _error("Ownership receipt missing or changed.")
        if await leases.release(lease, PROVIDER_MAP):
            return {"success": True, **_receipt(lease)}
    except Exception:
        pass
    return _error("Release unconfirmed. Check gpu_leases and the provider. Billing may continue.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    parser.add_argument("--host", choices=["127.0.0.1", "::1", "localhost"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3333)
    parser.add_argument("--allow-provisioning", action="store_true")
    args = parser.parse_args()
    local_stdio = args.transport == "stdio"
    if not local_stdio:
        if args.allow_provisioning:
            parser.error("Paid operations require local stdio.")
        mcp.settings.host = args.host
        mcp.settings.port = args.port
    allow_provisioning = args.allow_provisioning
    mcp.run(transport=args.transport)
