"""本地可逆执行器。只写 SQLite 模拟资源，不执行 shell 或操作集群。"""

import logging
import sqlite3
import time
from contextlib import contextmanager

import httpx
from agents.heal_policy import L2, REMEDIATION_PLAYBOOKS
from config.settings import settings
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)


class InvalidPlan(ValueError):
    pass


def desired(action, before):
    if action == "scale_up":
        if before >= 10:
            raise InvalidPlan("replica quota exceeded")
        return before + 1
    if action == "restart_pod":
        return before + 1
    if action in {"rollback", "rollback_config"}:
        if before <= 1:
            raise InvalidPlan("no earlier revision")
        return before - 1
    if action in {"rate_limit", "circuit_breaker"} and before == 0:
        return 100 if action == "rate_limit" else 1
    raise InvalidPlan("unsupported or already applied")


class ServiceHealth(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")
    service: str
    observed_at: float
    requests: int = Field(gt=0)
    error_rate: float = Field(ge=0, le=1)
    p99_ms: float = Field(ge=0)


class BusinessProbe:
    """Read one post-change sample from an explicitly configured health adapter."""

    def __init__(self, config, clock, transport=None):
        self.config = config
        self.clock = clock
        self.transport = transport

    def __call__(self, service, plan):
        started = self.clock()
        params = {"service": service, "since": started}
        with (
            httpx.Client(
                timeout=self.config.health_timeout, trust_env=False, transport=self.transport
            ) as client,
            client.stream("GET", str(self.config.health_probe_url), params=params) as response,
        ):
            response.raise_for_status()
            data = bytearray()
            for block in response.iter_bytes():
                if len(data) + len(block) > 8192 or self.clock() - started > self.config.health_timeout:
                    return False
                data.extend(block)
        sample = ServiceHealth.model_validate_json(data)
        return (
            sample.service == service
            and started <= sample.observed_at <= self.clock()
            and sample.error_rate <= self.config.health_max_error_rate
            and sample.p99_ms <= self.config.health_max_p99_ms
        )


class Sandbox:
    """单进程执行。BEGIN IMMEDIATE 串行化复核、试探、执行与结果写入。"""

    def __init__(self, path, config=settings, probe=None, clock=time.time):
        self.db = sqlite3.connect(path, timeout=15, check_same_thread=False)
        self.config = config
        self.probe = probe
        if probe is None and config.health_probe_url:
            self.probe = BusinessProbe(config, clock)
        self.clock = clock
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS resources (
                service TEXT, field TEXT, value INTEGER NOT NULL, version INTEGER NOT NULL,
                PRIMARY KEY(service,field));
            CREATE TABLE IF NOT EXISTS attempts (
                incident TEXT PRIMARY KEY, service TEXT, action TEXT, digest TEXT, result TEXT);
            CREATE INDEX IF NOT EXISTS attempt_history ON attempts(service,action);
            CREATE TABLE IF NOT EXISTS breakers (
                service TEXT, action TEXT, failures INTEGER, retry_at REAL,
                PRIMARY KEY(service,action));
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield self.db

    def failure_rate(self, service, action):
        row = self.db.execute(
            """
            SELECT avg(result != 'verified') FROM
            (SELECT result FROM attempts WHERE service=? AND action=? ORDER BY rowid DESC LIMIT 50)
        """,
            (service, action),
        ).fetchone()
        return row[0] if row[0] is not None else 0.1

    def snapshot(self, service, field):
        row = self.db.execute(
            "SELECT value,version FROM resources WHERE service=? AND field=?", (service, field)
        ).fetchone()
        return row or ({"replicas": 2, "config": 3, "release": 3}.get(field, 0), 0)

    def preview(self, service, action):
        book = REMEDIATION_PLAYBOOKS.get(action)
        if not service or not book or book.level == L2:
            raise InvalidPlan("manual action")
        before, version = self.snapshot(service, book.field)
        return {
            "field": book.field,
            "before": before,
            "after": desired(action, before),
            "version": version,
            "reversible": book.reversible,
        }

    def _readback(self, service, plan):
        # 仅验证实验资源的实际状态，外部业务指标探针可通过构造参数注入。
        return self.snapshot(service, plan["field"]) == (plan["after"], plan["version"] + 1)

    def execute(self, incident, heal):
        service, action, plan = heal.target_service, heal.action_type, heal.action_params
        key = (service, action)
        with self.transaction() as db:
            previous = db.execute(
                "SELECT digest,result FROM attempts WHERE incident=?", (incident,)
            ).fetchone()
            if previous:
                return previous[1] if previous[0] == heal.plan_digest else "stale"
            if heal.heal_level == L2:
                return "blocked"
            try:
                if self.preview(service, action) != plan:
                    return "stale"
            except InvalidPlan:
                return "stale"
            failures, retry = db.execute(
                "SELECT failures,retry_at FROM breakers WHERE service=? AND action=?", key
            ).fetchone() or (0, 0)
            if self.clock() < retry:
                return "circuit_open"
            # 冷却期后的第一笔操作在同一事务内独占半开试探。
            field = plan["field"]
            db.execute(
                "INSERT OR REPLACE INTO resources VALUES(?,?,?,?)",
                (service, field, plan["after"], plan["version"] + 1),
            )
            try:
                ok = self._readback(service, plan) and (self.probe is None or self.probe(service, plan))
            except Exception:  # noqa: BLE001 - injected probes must fail closed without logging raw data
                logger.warning("Probe failed for %s on %s", action, service)
                ok = False
            if ok:
                result, failures, retry = "verified", 0, 0
            else:
                failures += 1
                if failures >= self.config.circuit_breaker_threshold:
                    retry = self.clock() + self.config.circuit_breaker_timeout
                result = "verification_failed"
                if plan["reversible"]:
                    db.execute(
                        "UPDATE resources SET value=?,version=version+1 WHERE service=? AND field=?",
                        (plan["before"], service, field),
                    )
                    result = "rolled_back"
            db.execute("INSERT OR REPLACE INTO breakers VALUES(?,?,?,?)", (*key, failures, retry))
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)", (incident, *key, heal.plan_digest, result))
            return result
