"""Durable ownership receipts. Only a new allocation can issue one."""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from models import Provider

logger = logging.getLogger(__name__)
DATABASE = Path.home() / ".gpu-skill-builder" / "leases.sqlite3"


@dataclass(frozen=True)
class Lease:
    provider: Provider
    instance_id: str
    generation: str
    expires: float


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS leases (
            provider TEXT, instance TEXT, generation TEXT, expires REAL,
            retry_at REAL DEFAULT 0, released REAL,
            PRIMARY KEY (provider, instance, generation))""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_lease
                      ON leases(provider, instance) WHERE released IS NULL""")
        db.execute("CREATE TABLE IF NOT EXISTS worker (id INTEGER PRIMARY KEY, heartbeat REAL)")
        yield db


def register(provider: Provider, instance_id: str, generation: str, hours: int) -> Lease:
    if not instance_id or not generation or not 1 <= hours <= 72:
        raise ValueError("Missing allocation identity or invalid lifetime")
    lease = Lease(provider, instance_id, generation, time.time() + hours * 3600)
    with database() as db:
        db.execute("INSERT INTO leases(provider, instance, generation, expires) VALUES(?,?,?,?)",
                   (provider.value, instance_id, generation, lease.expires))
    return lease


def owned(provider: Provider, instance_id: str) -> Lease | None:
    with database() as db:
        row = db.execute("""SELECT generation, expires FROM leases
                            WHERE provider=? AND instance=? AND released IS NULL""",
                         (provider.value, instance_id)).fetchone()
    return Lease(provider, instance_id, *row) if row else None


def active() -> list[Lease]:
    with database() as db:
        rows = db.execute("""SELECT provider, instance, generation, expires
                             FROM leases WHERE released IS NULL ORDER BY expires""").fetchall()
    return [Lease(Provider(p), i, g, e) for p, i, g, e in rows]


def worker_active() -> bool:
    with database() as db:
        row = db.execute("SELECT heartbeat FROM worker WHERE id=1").fetchone()
    return bool(row and 0 <= time.time() - row[0] <= 150)


def record_heartbeat() -> None:
    with database() as db:
        db.execute("""INSERT INTO worker(id, heartbeat) VALUES (1, ?)
                      ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat""", (time.time(),))


def preflight(provider: Provider, instance_id: str) -> None:
    """Fail before creating a billable resource if receipts cannot be saved."""
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("""SELECT 1 FROM leases WHERE provider=? AND instance=?
                        AND released IS NULL""", (provider.value, instance_id)).fetchone():
            raise RuntimeError("A lease already exists. Check the prior allocation before retrying.")


async def release(lease: Lease, providers: dict) -> bool:
    """Claim one receipt, preserving the retry on error or interruption."""
    now = time.time()
    key = (lease.provider.value, lease.instance_id, lease.generation)
    with database() as db:
        claimed = db.execute("""UPDATE leases SET retry_at=?, expires=min(expires, ?)
            WHERE provider=? AND instance=? AND generation=? AND retry_at<=? AND released IS NULL""",
            (now + 120, now, *key, now))
        if not claimed.rowcount:
            return False

    try:
        provider = providers[lease.provider]()
        target = lease.instance_id
        if lease.provider == Provider.HUGGINGFACE:
            # Endpoint names are reusable. Never retire a replacement.
            current = await provider.get_instance(target)
            if not current.created_at or current.created_at != lease.generation:
                raise RuntimeError("Endpoint creation timestamp changed")
        elif lease.provider == Provider.MODAL:
            target = lease.generation  # immutable app ID, even after local state loss
        if not await provider.destroy_instance(target):
            raise RuntimeError("Provider refused cleanup")
    except Exception as exc:
        logger.error("Cleanup pending for %s/%s: %s", *key[:2], type(exc).__name__)
        return False

    with database() as db:
        db.execute("UPDATE leases SET released=? WHERE provider=? AND instance=? AND generation=?",
                   (time.time(), *key))
    logger.info("Released %s/%s", *key[:2])
    return True


async def sweep(providers: dict, only: Provider | None = None) -> int:
    now = time.time()
    with database() as db:
        due = db.execute("""SELECT provider, instance, generation, expires FROM leases
                            WHERE expires<=? AND retry_at<=? AND released IS NULL
                            ORDER BY expires""", (now, now)).fetchall()
    failures = 0
    for provider, instance, generation, expires in due:
        if only is None or only.value == provider:
            lease = Lease(Provider(provider), instance, generation, expires)
            if not await release(lease, providers):
                failures += 1
    return failures
