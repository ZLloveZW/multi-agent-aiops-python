"""AIOps 多 Agent 系统全局配置"""


from pydantic import Field, SecretStr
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

    # Agent 配置
    monitor_check_interval: int = 30
    rca_max_depth: int = 5
    state_db: str = "aiops.sqlite"
    approval_token: SecretStr | None = None
    use_neo4j: bool = False
    aggregation_seconds: int = Field(60, ge=1)
    dedup_seconds: int = Field(300, ge=1)
    history_points: int = Field(120, ge=20)
    circuit_breaker_threshold: int = Field(5, ge=1)
    circuit_breaker_timeout: int = Field(60, ge=1)
    blast_radius_max_percent: float = Field(0.2, ge=0, le=1)

    model_config = {"env_prefix": "AIOPS_", "env_file": ".env"}


settings = Settings()
