"""Synthetic offline response fixture for demos and tests. Never used by the API."""

import json

from core.holmes import HolmesClient

OBSERVATION = "order-service release v3 increased CPU from 41 to 95, v2 canary stayed at 41"


def example():
    answer = {
        "status": "confirmed",
        "target_service": "order-service",
        "confidence": 0.93,
        "root_cause": "订单服务 v3 发布后 CPU 升高，v2 对照实例保持正常",
        "evidence": [{"tool_call_id": "call_release", "quote": OBSERVATION}],
        "action": "rollback",
    }
    return {
        "analysis": json.dumps(answer, ensure_ascii=False),
        "tool_calls": [
            {
                "tool_call_id": "call_release",
                "tool_name": "read_release_comparison",
                "result": {"status": "success", "data": OBSERVATION},
            }
        ],
    }


class ReplayClient(HolmesClient):
    async def _exchange(self, payload):
        return example()


def replay(config):
    """Reuse the same output validation without a network or model call."""
    return ReplayClient(config)
