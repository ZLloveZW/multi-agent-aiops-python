"""AIOps 多 Agent 系统全局配置"""

import re
from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "Multi-Agent AIOps"
    debug: bool = False

    # Kafka
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_group_id: str = "aiops-agents"
    kafka_topics_alerts: str = "aiops.alerts"
    kafka_topics_events: str = "aiops.events"
    kafka_topics_commands: str = "aiops.commands"
    kafka_topics_audit: str = "aiops.audit"

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "aiops_password"

    # LLM
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str | None = None

    # Prometheus
    prometheus_url: AnyHttpUrl = "http://localhost:9090"
    prometheus_token: SecretStr | None = None
    prometheus_metrics: list[str] = Field(default_factory=list, max_length=20)
    monitor_check_interval: int = Field(30, ge=1, le=300)

    @field_validator("prometheus_metrics")
    @classmethod
    def metric_names(cls, values):
        if len(set(values)) != len(values) or any(
            not re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]{0,127}", value) for value in values
        ):
            raise ValueError("Use distinct Prometheus metric names")
        return values

    # 本地进程通道由启动器临时分配。外部 HTTP 仅在独立部署时启用。
    rca_channel: str | None = None
    rca_channel_key: SecretStr | None = None
    holmes_url: AnyHttpUrl | None = None
    holmes_api_key: SecretStr | None = None
    auto_skills: bool = False
    skill_review_dir: Path | None = None
    holmes_model: str | None = None
    holmes_timeout: float = Field(90, gt=0, le=600)
    holmes_min_confidence: float = Field(0.7, ge=0.3, le=1)
    holmes_concurrency: int = Field(3, ge=1, le=16)

    health_probe_url: AnyHttpUrl | None = None
    health_max_error_rate: float = Field(0.01, ge=0, le=1)
    health_max_p99_ms: float = Field(500, gt=0)
    health_timeout: float = Field(2, gt=0, le=5)

    @property
    def rca_transport(self) -> str:
        if self.rca_channel is not None or self.rca_channel_key is not None:
            if self.rca_channel and self.rca_channel_key and self.rca_channel_key.get_secret_value():
                return "local"
            return "incomplete"
        return "http" if self.holmes_url else "unconfigured"

    @field_validator("holmes_url", "health_probe_url", "prometheus_url")
    @classmethod
    def validate_url(cls, url):
        if url and (url.username or url.password or url.query or url.fragment):
            raise ValueError("use a service base URL without credentials, query or fragment")
        return url

    # Agent 配置
    rca_max_depth: int = Field(5, ge=1, le=30)
    state_db: str = "aiops.sqlite"
    approval_token: SecretStr | None = None
    seed_demo: bool = False
    use_neo4j: bool = False
    neo4j_publish: bool = False
    neo4j_scope: str = Field("sandbox", pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    topology_dir: Path | None = None
    topology_poll_seconds: int = Field(60, ge=1, le=3600)
    trace_ttl_hours: int = Field(24, ge=1, le=8760)
    aggregation_seconds: int = Field(60, ge=1)
    dedup_seconds: int = Field(300, ge=1)
    recovery_points: int = Field(3, ge=1, le=100)
    forest_refresh_points: int = Field(20, ge=1, le=1000)
    forest_cache_size: int = Field(128, ge=1, le=1024)
    history_points: int = Field(120, ge=20)
    circuit_breaker_threshold: int = Field(5, ge=1)
    circuit_breaker_timeout: int = Field(60, ge=1)
    blast_radius_max_percent: float = Field(0.2, ge=0, le=1)

    @model_validator(mode="after")
    def check_sources(self):
        if self.neo4j_publish and self.topology_dir is None:
            raise ValueError("Publishing requires a topology directory with cmdb.json")
        if self.seed_demo and (
            self.prometheus_metrics or self.topology_dir or self.use_neo4j
            or self.rca_transport != "unconfigured" or self.health_probe_url
        ):
            raise ValueError("Disable AIOPS_SEED_DEMO before enabling external integrations")
        return self

    model_config = {"env_prefix": "AIOPS_", "env_file": ".env"}


settings = Settings()
