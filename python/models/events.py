"""事件驱动架构的核心数据模型

Agent 共享事件模型，API 默认使用内存事件总线。
"""

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from core.clock import utcnow


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class AlertStatus(str, Enum):
    FIRING = "firing"
    RESOLVED = "resolved"
    SUPPRESSED = "suppressed"


class AgentType(str, Enum):
    MONITOR = "monitor"
    RCA = "rca"
    HEAL = "heal"
    ORCHESTRATOR = "orchestrator"


class EventType(str, Enum):
    ALERT_FIRED = "alert.fired"
    ALERT_RESOLVED = "alert.resolved"
    RCA_STARTED = "rca.started"
    RCA_COMPLETED = "rca.completed"
    HEAL_PROPOSED = "heal.proposed"
    HEAL_EXECUTING = "heal.executing"
    HEAL_COMPLETED = "heal.completed"
    HEAL_FAILED = "heal.failed"
    HEAL_ROLLED_BACK = "heal.rolled_back"
    CHANGE_REQUESTED = "change.requested"
    CHANGE_APPROVED = "change.approved"
    CHANGE_REJECTED = "change.rejected"


class HealLevel(str, Enum):
    """自愈分级策略"""

    L0_AUTO = "L0"  # 全自动，无需确认
    L1_SEMI = "L1"  # 半自动，需确认
    L2_MANUAL = "L2"  # 人工介入


class BaseEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: EventType
    timestamp: datetime = Field(default_factory=utcnow)
    source_agent: AgentType
    correlation_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    metadata: dict[str, Any] = Field(default_factory=dict)


class AlertEvent(BaseEvent):
    """监控告警 Agent 产生的告警事件"""

    event_type: EventType = EventType.ALERT_FIRED
    source_agent: AgentType = AgentType.MONITOR

    trace_id: str | None = None
    fingerprint: str = ""
    occurrences: int = 1
    votes: dict[str, bool] = Field(default_factory=dict)
    alert_name: str
    severity: Severity
    status: AlertStatus = AlertStatus.FIRING
    source: str  # 告警源（如 prometheus, loki）
    target_service: str  # 受影响服务
    metric_name: str | None = None
    metric_value: float | None = None
    threshold: float | None = None
    description: str = ""
    labels: dict[str, str] = Field(default_factory=dict)


class RCAEvent(BaseEvent):
    """根因分析 Agent 产生的分析结果事件"""

    event_type: EventType = EventType.RCA_COMPLETED
    source_agent: AgentType = AgentType.RCA

    alert_event_id: str  # 关联的原始告警
    target_service: str | None = None
    root_cause: str  # 根因描述
    confidence: float  # 置信度 0-1
    affected_services: list[str]  # 受影响的服务链路
    evidence: list[dict[str, Any]]  # 证据链
    suggested_actions: list[str]  # 建议修复动作


class HealEvent(BaseEvent):
    """故障自愈 Agent 产生的修复事件"""

    event_type: EventType = EventType.HEAL_PROPOSED
    source_agent: AgentType = AgentType.HEAL

    rca_event_id: str  # 关联的根因分析
    heal_level: HealLevel
    action_type: str  # 修复类型（restart_pod, scale_up, rollback...）
    action_params: dict[str, Any]  # 修复参数
    target_service: str
    estimated_impact: str  # 预估影响
    blast_radius: float  # 爆炸半径 (0-1)
    impacted_services: list[str] = Field(default_factory=list)
    risk_factors: dict[str, float] = Field(default_factory=dict)
    risk_score: float = 0
    plan_digest: str = ""
    dry_run_result: str | None = None
    execution_result: str | None = None


class ChangeEvent(BaseEvent):
    """自愈流程的审批记录，兼容原有 API"""

    event_type: EventType = EventType.CHANGE_REQUESTED
    source_agent: AgentType = AgentType.HEAL

    heal_event_id: str
    risk_score: float  # 风险评分 0-1
    approval_status: str = "pending"  # pending / approved / rejected
    approver: str = ""  # 审批人（auto 表示自动审批）
    reason: str = ""
    audit_log: list[dict[str, Any]] = Field(default_factory=list)


class IncidentState(BaseModel):
    """一次完整故障处理的全局状态（流经 Orchestrator）"""

    incident_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    status: str = "open"  # open / investigating / healing / resolved

    metadata: dict[str, Any] = Field(default_factory=dict)
    alerts: list[AlertEvent] = Field(default_factory=list)
    related_services: list[str] = Field(default_factory=list)
    audit: list[dict[str, Any]] = Field(default_factory=list)
    alert_event: AlertEvent | None = None
    rca_event: RCAEvent | None = None
    heal_event: HealEvent | None = None
    change_event: ChangeEvent | None = None

    current_agent: AgentType = AgentType.MONITOR
    retry_count: int = 0
    error_message: str | None = None

    def record(self, stage: str, **details: Any) -> None:
        self.audit.append({"stage": stage, "time": utcnow().isoformat(), **details})
