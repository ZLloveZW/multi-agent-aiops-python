"""AIOps 多 Agent 系统全局配置"""

from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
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
    prometheus_url: str = "http://localhost:9090"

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

    @field_validator("holmes_url", "health_probe_url")
    @classmethod
    def validate_url(cls, url):
        if url and (url.username or url.password or url.query or url.fragment):
            raise ValueError("use a service base URL without credentials, query or fragment")
        return url

    # Agent 配置
    monitor_check_interval: int = 30
    rca_max_depth: int = Field(5, ge=1, le=30)
    state_db: str = "aiops.sqlite"
    approval_token: SecretStr | None = None
    use_neo4j: bool = False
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

    model_config = {"env_prefix": "AIOPS_", "env_file": ".env"}


settings = Settings()
