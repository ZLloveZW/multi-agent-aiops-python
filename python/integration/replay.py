"""Synthetic offline HTTP fixture for demos and tests. Never used by the API."""

import json

import httpx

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


def replay(config):
    """Only synthetic input should use this transport. No network or model calls."""
    from pydantic import AnyHttpUrl

    local = config.model_copy(
        update={
            "holmes_url": AnyHttpUrl("http://fixture.invalid"),
            "holmes_api_key": None,
            "holmes_model": None,
        }
    )
    return HolmesClient(local, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=example())))
