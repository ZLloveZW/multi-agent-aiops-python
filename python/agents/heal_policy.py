"""修复动作白名单、风险模型与最低审批级别。"""

from dataclasses import dataclass
from typing import ClassVar

from models.events import HealLevel


@dataclass(frozen=True)
class Playbook:
    level: HealLevel
    risk: float
    field: str
    description: str
    reversible: bool = True


L0, L1, L2 = HealLevel.L0_AUTO, HealLevel.L1_SEMI, HealLevel.L2_MANUAL
# 排序仅在 RCA 明确推荐的动作中生效。
REMEDIATION_PLAYBOOKS = {
    "rate_limit": Playbook(L0, 0.1, "rate_limit", "启用限流"),
    "circuit_breaker": Playbook(L0, 0.1, "isolated", "隔离下游流量"),
    "scale_up": Playbook(L0, 0.15, "replicas", "增加一个副本"),
    "restart_pod": Playbook(L0, 0.2, "generation", "重启实例", False),
    "rollback_config": Playbook(L1, 0.5, "config", "恢复上一配置"),
    "rollback": Playbook(L1, 0.6, "release", "恢复上一版本"),
    "heap_dump": Playbook(L2, 0.05, "heap_dump", "人工堆转储", False),
}


def select_action(suggestions):
    return next((a for a in REMEDIATION_PLAYBOOKS if a in suggestions), None)


class RiskScorer:
    weights: ClassVar[dict[str, float]] = {
        "impact": 0.30,
        "operation": 0.25,
        "time": 0.20,
        "history": 0.15,
        "criticality": 0.10,
    }
    criticality: ClassVar[dict[str, float]] = {
        "payment-service": 1.0,
        "order-service": 0.9,
        "user-service": 0.8,
        "inventory-service": 0.7,
    }

    @classmethod
    def assess(cls, service, action, radius, hour, history, limit):
        playbook = REMEDIATION_PLAYBOOKS[action]
        if not (0 <= radius <= 1 and 0 <= history <= 1 and 0 <= hour < 24):
            raise ValueError("invalid risk inputs")
        factors = {
            "impact": radius,
            "operation": min(playbook.risk / 0.6, 1.0),
            "time": 0.0 if 8 <= hour <= 22 else 0.25,
            "history": history,
            "criticality": cls.criticality.get(service, 0.5),
        }
        score = round(sum(factors[k] * w for k, w in cls.weights.items()), 6)
        dynamic = L2 if radius > limit or score > 0.5 else L1 if score > 0.3 else L0
        level = max(playbook.level, dynamic, key=(L0, L1, L2).index)
        return level, score, factors
