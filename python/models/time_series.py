"""单指标时序检测与多数投票。异常点不参与训练由调用方保证。"""

import logging
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class AnomalyResult:
    """异常检测结果"""
    is_anomaly: bool
    score: float              # 异常分数（越高越异常）
    algorithm: str            # 检测算法名
    threshold: float          # 使用的阈值
    current_value: float      # 当前值
    expected_value: float     # 预期值
    detail: str = ""


class ThreeSigmaDetector:
    """3-Sigma 异常检测器"""

    def __init__(self, sigma_multiplier: float = 3.0):
        self._sigma = sigma_multiplier

    def detect(self, values: list[float], current: float) -> AnomalyResult:
        if len(values) < 10:
            return AnomalyResult(
                is_anomaly=False, score=0.0, algorithm="3-sigma",
                threshold=self._sigma, current_value=current, expected_value=current,
                detail="Insufficient data points",
            )

        arr = np.array(values)
        mean = float(arr.mean())
        std = float(arr.std())

        std = max(std, abs(mean) * 0.005, 1e-8)
        z_score = abs(current - mean) / std
        is_anomaly = z_score > self._sigma

        return AnomalyResult(
            is_anomaly=is_anomaly,
            score=round(z_score, 3),
            algorithm="3-sigma",
            threshold=self._sigma,
            current_value=current,
            expected_value=round(mean, 3),
            detail=f"Z-score={z_score:.3f}, mean={mean:.3f}, std={std:.3f}",
        )


class EWMADetector:
    """EWMA 指数加权移动平均异常检测器"""

    def __init__(self, alpha: float = 0.3, threshold: float = 3.0):
        self._alpha = alpha
        self._threshold = threshold

    def detect(self, values: list[float], current: float) -> AnomalyResult:
        if len(values) < 5:
            return AnomalyResult(
                is_anomaly=False, score=0.0, algorithm="ewma",
                threshold=self._threshold, current_value=current, expected_value=current,
                detail="Insufficient data points",
            )

        ewma = values[0]
        ewma_var = 0.0
        for v in values[1:]:
            diff = v - ewma
            ewma = self._alpha * v + (1 - self._alpha) * ewma
            ewma_var = self._alpha * diff ** 2 + (1 - self._alpha) * ewma_var

        ewma_std = float(np.sqrt(ewma_var))
        ewma_std = max(ewma_std, abs(ewma) * 0.005, 1e-8)
        deviation = abs(current - ewma) / ewma_std
        is_anomaly = deviation > self._threshold

        return AnomalyResult(
            is_anomaly=is_anomaly,
            score=round(deviation, 3),
            algorithm="ewma",
            threshold=self._threshold,
            current_value=current,
            expected_value=round(ewma, 3),
            detail=f"deviation={deviation:.3f}, ewma={ewma:.3f}, ewma_std={ewma_std:.3f}",
        )


class IsolationForestDetector:
    """Isolation Forest 异常检测器"""

    def __init__(self, contamination: float = 0.05):
        self._contamination = contamination

    def fit(self, values):
        from sklearn.ensemble import IsolationForest

        return IsolationForest(
            contamination=self._contamination, random_state=42, n_estimators=100,
        ).fit(np.asarray(values).reshape(-1, 1))

    def detect(self, values: list[float], current: float, model=None) -> AnomalyResult:
        if len(values) < 20:
            return AnomalyResult(
                is_anomaly=False, score=0.0, algorithm="isolation_forest",
                threshold=0.0, current_value=current, expected_value=current,
                detail="Insufficient data points (need >= 20)",
            )

        clf = self.fit(values) if model is None else model
        current_arr = np.array([[current]])
        score = float(-clf.decision_function(current_arr)[0])

        is_anomaly = score > 0

        return AnomalyResult(
            is_anomaly=is_anomaly,
            score=round(score, 3),
            algorithm="isolation_forest",
            threshold=self._contamination,
            current_value=current,
            expected_value=round(float(np.median(values)), 3),
            detail=f"anomaly_score={score:.3f}, prediction={-1 if is_anomaly else 1}",
        )


class MultiDimensionalIFDetector:
    """多维 Isolation Forest — 联合多个指标检测"""

    def __init__(self, contamination: float = 0.05):
        self._contamination = contamination

    def detect(self, feature_matrix: list[list[float]], current_features: list[float]) -> AnomalyResult:
        if len(feature_matrix) < 20:
            return AnomalyResult(
                is_anomaly=False, score=0.0, algorithm="multi_dim_if",
                threshold=0.0, current_value=0.0, expected_value=0.0,
                detail="Insufficient data",
            )

        from sklearn.ensemble import IsolationForest

        data = np.array(feature_matrix)
        current_arr = np.array([current_features])

        clf = IsolationForest(
            contamination=self._contamination,
            random_state=42,
        )
        clf.fit(data)

        score = float(-clf.decision_function(current_arr)[0])

        return AnomalyResult(
            is_anomaly=score > 0,
            score=round(score, 3),
            algorithm="multi_dim_if",
            threshold=self._contamination,
            current_value=current_features[0] if current_features else 0.0,
            expected_value=0.0,
            detail=f"multi-dim score={score:.3f}, dims={len(current_features)}",
        )


class EnsembleDetector:
    """两个轻量检测器逐点重算，调用方可以复用当前序列的森林。"""

    def __init__(self, min_votes: int = 2):
        self._detectors = [ThreeSigmaDetector(), EWMADetector()]
        self.forest = IsolationForestDetector()
        self._min_votes = min_votes

    def detect(self, values: list[float], current: float, forest=None) -> tuple[bool, float, list[AnomalyResult]]:
        results = [d.detect(values, current) for d in self._detectors]
        results.append(self.forest.detect(values, current, forest))
        votes = sum(1 for r in results if r.is_anomaly)
        max_score = max((r.score for r in results), default=0.0)

        is_anomaly = len(values) >= 20 and votes >= self._min_votes

        if is_anomaly:
            logger.info(
                f"[EnsembleDetector] ANOMALY: votes={votes}/{len(self._detectors)}, "
                f"score={max_score:.3f}, value={current}"
            )

        return is_anomaly, max_score, results


def generate_demo_metrics(n_points: int = 200, inject_anomaly: bool = True) -> tuple[list[float], list[float]]:
    """生成演示用的时序数据

    - 正弦波 + 线性趋势 + 随机噪声模拟真实指标
    - 可注入异常点用于测试
    """
    np.random.seed(42)
    t = np.arange(n_points)

    trend = 50 + 0.05 * t
    seasonal = 10 * np.sin(2 * np.pi * t / 24)
    noise = np.random.normal(0, 2, n_points)

    values = trend + seasonal + noise

    anomalies = []
    if inject_anomaly:
        anomaly_indices = [150, 170, 185]
        for idx in anomaly_indices:
            if idx < n_points:
                values[idx] += np.random.choice([-1, 1]) * 30
                anomalies.append(idx)

    return values.tolist(), [1.0 if i in anomalies else 0.0 for i in range(n_points)]
