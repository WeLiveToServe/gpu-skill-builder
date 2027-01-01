"""
Programmatic scheduling for GPU instance lifecycle management.
All timing and destruction logic lives here — no LLM involvement.

Jobs:
  - TTL:      auto-destroy an instance after max_deployment_hours
  - Uptime:   log instance status on a fixed interval
  - Watchdog: destroy instances stuck in pending/initializing beyond a timeout
  - Reconcile: sweep due local creation receipts without adopting inventory
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import leases

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from models import InstanceInfo, Provider
from monitor import monitor_instance_once, run_monitor_once

logger = logging.getLogger(__name__)
_scheduler = AsyncIOScheduler()


def _ensure_started() -> None:
    global _scheduler
    loop = getattr(_scheduler, "_eventloop", None)
    if loop is not None and loop.is_closed():
        _scheduler = AsyncIOScheduler(event_loop=asyncio.get_running_loop())
    if not _scheduler.running:
        _scheduler.start()


# ── Async job functions ────────────────────────────────────────────────────────

async def _destroy_instance(lease: leases.Lease) -> None:
    from providers import PROVIDER_MAP

    await leases.release(lease, PROVIDER_MAP)


async def _report_uptime(instance: InstanceInfo) -> None:
    from providers import PROVIDER_MAP

    provider_cls = PROVIDER_MAP.get(instance.provider)
    if not provider_cls:
        return

    try:
        current = await provider_cls().get_instance(instance.id)
        url_part = f"  url={current.endpoint_url}" if current.endpoint_url else ""
        logger.info("[Uptime] '%s'  status=%s%s", current.name, current.status, url_part)
    except Exception as exc:
        logger.warning("[Uptime] Could not fetch '%s': %s", instance.name, exc)


# ── Public API ─────────────────────────────────────────────────────────────────

def schedule_ttl(instance: InstanceInfo, max_hours: int) -> None:
    """Schedule the original deadline, never a fresh lifetime on restart."""
    lease = leases.owned(instance.provider, instance.id)
    if lease is None:
        logger.warning("No ownership receipt for %s/%s. Skipping TTL.", instance.provider.value, instance.id)
        return
    _ensure_started()
    _scheduler.add_job(
        _destroy_instance,
        trigger=DateTrigger(run_date=datetime.fromtimestamp(lease.expires, tz=timezone.utc)),
        args=[lease],
        id=f"ttl_{instance.provider.value}_{instance.id}",
        replace_existing=True,
        misfire_grace_time=None,
    )


def schedule_uptime_report(instance: InstanceInfo, interval_minutes: int) -> None:
    """Schedule periodic status logging for an instance."""
    _ensure_started()
    _scheduler.add_job(
        _report_uptime,
        trigger=IntervalTrigger(minutes=interval_minutes),
        args=[instance],
        id=f"uptime_{instance.id}",
        replace_existing=True,
    )
    logger.info("[Scheduler] Uptime reporting every %dmin for '%s'", interval_minutes, instance.name)


def cancel_instance_jobs(instance_id: str, provider: Provider) -> None:
    """Cancel both TTL and uptime jobs for a given instance ID."""
    for job_id in (f"ttl_{provider.value}_{instance_id}", f"uptime_{instance_id}"):
        job = _scheduler.get_job(job_id)
        if job:
            job.remove()
            logger.info("[Scheduler] Cancelled job '%s'", job_id)


def schedule_stuck_watchdog(provider_key: Provider, timeout_minutes: int, check_interval_minutes: int) -> None:
    """
    Periodically destroy instances stuck in pending/initializing beyond timeout_minutes.
    Safe to call multiple times — only registers the job once per provider.
    """
    _ensure_started()
    job_id = f"watchdog_{provider_key.value}"
    if _scheduler.get_job(job_id):
        return
    _scheduler.add_job(
        _watchdog_stuck_pending,
        trigger=IntervalTrigger(minutes=check_interval_minutes),
        args=[provider_key, timeout_minutes],
        id=job_id,
    )
    logger.info(
        "[Scheduler] Stuck-pending watchdog active for %s (timeout=%dmin, checks every %dmin)",
        provider_key.value, timeout_minutes, check_interval_minutes,
    )


def schedule_fleet_monitoring(
    interval_minutes: int,
    runtime_alert_minutes: int,
    auto_stop_minutes: int,
    readiness_timeout_minutes: int,
    stale_after_minutes: int,
    unhealthy_auto_stop_minutes: int,
) -> None:
    """
    Register periodic cross-provider fleet monitoring with Telegram alerts.
    Safe to call repeatedly; only one monitor job is kept.
    """
    _ensure_started()
    job_id = "fleet_monitor"
    if _scheduler.get_job(job_id):
        return
    _scheduler.add_job(
        run_monitor_once,
        trigger=IntervalTrigger(minutes=interval_minutes),
        kwargs={
            "runtime_alert_minutes": runtime_alert_minutes,
            "auto_stop_minutes": auto_stop_minutes,
            "readiness_timeout_minutes": readiness_timeout_minutes,
            "stale_after_minutes": stale_after_minutes,
            "unhealthy_auto_stop_minutes": unhealthy_auto_stop_minutes,
        },
        id=job_id,
    )
    logger.info(
        "[Scheduler] Fleet monitor active (interval=%dmin runtime_alert=%dmin auto_stop=%dmin)",
        interval_minutes, runtime_alert_minutes, auto_stop_minutes,
    )


def cancel_readiness_watch(provider_key: Provider, instance_id: str) -> None:
    job = _scheduler.get_job(f"readiness_{provider_key.value}_{instance_id}")
    if job:
        job.remove()
        logger.info("[Scheduler] Cancelled readiness watch for %s/%s", provider_key.value, instance_id)


def schedule_readiness_watch(
    instance: InstanceInfo,
    *,
    poll_seconds: int,
    runtime_alert_minutes: int,
    auto_stop_minutes: int,
    readiness_timeout_minutes: int,
    stale_after_minutes: int,
    unhealthy_auto_stop_minutes: int,
) -> None:
    _ensure_started()
    job_id = f"readiness_{instance.provider.value}_{instance.id}"
    if _scheduler.get_job(job_id):
        return
    _scheduler.add_job(
        monitor_instance_once,
        trigger=IntervalTrigger(seconds=poll_seconds),
        kwargs={
            "provider": instance.provider,
            "instance_id": instance.id,
            "runtime_alert_minutes": runtime_alert_minutes,
            "auto_stop_minutes": auto_stop_minutes,
            "readiness_timeout_minutes": readiness_timeout_minutes,
            "stale_after_minutes": stale_after_minutes,
            "unhealthy_auto_stop_minutes": unhealthy_auto_stop_minutes,
        },
        id=job_id,
    )
    logger.info(
        "[Scheduler] Readiness watch active for %s/%s every %ds",
        instance.provider.value,
        instance.id,
        poll_seconds,
    )


async def reconcile_on_startup(provider_key: Provider) -> None:
    """Recover expired allocations without adopting resources returned by a list."""
    from providers import PROVIDER_MAP

    await leases.sweep(PROVIDER_MAP, only=provider_key)


# ── Internal watchdog job ──────────────────────────────────────────────────────

async def _watchdog_stuck_pending(provider_key: Provider, timeout_minutes: int) -> None:
    from providers import PROVIDER_MAP

    provider = PROVIDER_MAP[provider_key]()
    try:
        instances = await provider.list_instances()
    except Exception as exc:
        logger.warning("[Watchdog] Could not list instances for %s: %s", provider_key.value, exc)
        return

    now = datetime.now(tz=timezone.utc)
    for inst in instances:
        if inst.status not in ("pending", "initializing"):
            continue
        if not inst.created_at:
            logger.warning("[Watchdog] '%s' has no created_at timestamp — skipping.", inst.name)
            continue
        try:
            created = datetime.fromisoformat(inst.created_at.replace("Z", "+00:00"))
            age_minutes = (now - created).total_seconds() / 60
        except ValueError:
            logger.warning("[Watchdog] Could not parse created_at for '%s': %s", inst.name, inst.created_at)
            continue

        if age_minutes >= timeout_minutes:
            logger.warning(
                "[Watchdog] '%s' stuck in '%s' for %.0fmin (limit=%dmin), checking ownership.",
                inst.name, inst.status, age_minutes, timeout_minutes,
            )
            lease = leases.owned(provider_key, inst.id)
            if lease and await leases.release(lease, PROVIDER_MAP):
                cancel_instance_jobs(inst.id, provider_key)


def get_scheduler() -> AsyncIOScheduler:
    _ensure_started()
    return _scheduler
