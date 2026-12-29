"""Bounded deterministic rule-parameter balance sweeps (RuleSmith, arXiv:2602.06232v2).

Strictly scoped to fast, isolated numeric rule loops (e.g., ModuleScript combat
or economy formulas) with adaptive replicate sampling and held-out seed checks.
Explicitly does NOT claim end-to-end balancing of real-time 3D Studio physics.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCOPE_NOTICE = (
    "Bounded deterministic rule sweep (RuleSmith arXiv:2602.06232v2 scope): results reflect the "
    "simulated rule policy/harness and do not validate real-time 3D Studio physics or controls."
)


@dataclass
class BalanceParam:
    name: str
    low: float
    high: float
    kind: str = "float"  # float | int
    step: float | None = None

    def clamp_and_snap(self, value: float) -> float | int:
        clamped = max(self.low, min(self.high, value))
        if self.step and self.step > 0:
            steps = round((clamped - self.low) / self.step)
            clamped = max(self.low, min(self.high, self.low + steps * self.step))
        if self.kind == "int":
            return int(round(clamped))
        return round(float(clamped), 6)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BalanceParam:
        return cls(
            name=str(data["name"]),
            low=float(data["low"]),
            high=float(data["high"]),
            kind=str(data.get("kind") or "float"),
            step=float(data["step"]) if data.get("step") is not None else None,
        )


@dataclass
class CandidateEval:
    params: dict[str, float | int]
    scores: list[float] = field(default_factory=list)
    metrics_history: list[dict[str, float]] = field(default_factory=list)

    @property
    def replicates(self) -> int:
        return len(self.scores)

    @property
    def mean_score(self) -> float:
        return sum(self.scores) / len(self.scores) if self.scores else float("-inf")

    @property
    def std_error(self) -> float:
        if len(self.scores) < 2:
            return 0.0
        mean = self.mean_score
        var = sum((s - mean) ** 2 for s in self.scores) / (len(self.scores) - 1)
        return math.sqrt(var) / math.sqrt(len(self.scores))

    def to_dict(self) -> dict[str, Any]:
        return {
            "params": dict(self.params),
            "replicates": self.replicates,
            "mean_score": round(self.mean_score, 6),
            "std_error": round(self.std_error, 6),
            "metrics": self.metrics_history[-1] if self.metrics_history else {},
        }


@dataclass
class SweepReport:
    name: str
    best_params: dict[str, float | int]
    best_score: float
    heldout_score: float
    candidates: list[CandidateEval]
    scope_notice: str = SCOPE_NOTICE

    def to_dict(self) -> dict[str, Any]:
        ordered = sorted(self.candidates, key=lambda c: c.mean_score, reverse=True)
        return {
            "schema": "rblx-loom.balance/1",
            "name": self.name,
            "best_params": dict(self.best_params),
            "best_score": round(self.best_score, 6),
            "heldout_score": round(self.heldout_score, 6),
            "total_evaluations": sum(c.replicates for c in self.candidates),
            "candidates": [c.to_dict() for c in ordered],
            "luau_overrides": format_luau_table(self.best_params),
            "scope_notice": self.scope_notice,
        }


EvaluatorFn = Callable[[dict[str, float | int], int], dict[str, float]]


class BalanceSweeper:
    """Adaptive surrogate + replicate-allocation sweeper over bounded rule parameters."""

    def __init__(
        self,
        params: list[BalanceParam],
        *,
        name: str = "rule_balance",
        seed: int = 42,
    ) -> None:
        if not params:
            raise ValueError("BalanceSweeper requires at least one BalanceParam.")
        self.params = params
        self.name = name
        self.rng = random.Random(seed)

    def run(
        self,
        evaluator: EvaluatorFn,
        *,
        budget: int = 12,
        initial_replicates: int = 1,
        top_k_adaptive: int = 3,
        extra_replicates: int = 2,
        heldout_seeds: int = 4,
    ) -> SweepReport:
        """Explore parameter space via stratified sampling + UCB-like local search, then re-verify top-K."""
        if budget < 2:
            raise ValueError("budget must be >= 2")

        candidates: list[CandidateEval] = []
        n_init = max(2, min(budget // 2, len(self.params) * 2 + 2))

        # Phase 1: Latin-hypercube-style stratified initial sweep across each dimension.
        init_points = self._stratified_samples(n_init)
        for pt in init_points:
            cand = self._evaluate_candidate(pt, evaluator, replicates=initial_replicates, seed_base=100)
            candidates.append(cand)

        # Phase 2: Surrogate-guided exploration + local perturbations around top performers.
        for step_idx in range(budget - n_init):
            proposal = self._propose_next(candidates, step_idx)
            cand = self._evaluate_candidate(
                proposal,
                evaluator,
                replicates=initial_replicates,
                seed_base=500 + step_idx * 17,
            )
            candidates.append(cand)

        # Phase 3: Adaptive resampling of top-K candidates (RuleSmith variance reduction).
        ranked = sorted(candidates, key=lambda c: c.mean_score, reverse=True)
        for idx, top_cand in enumerate(ranked[: max(1, min(top_k_adaptive, len(ranked)))]):
            for rep in range(extra_replicates):
                seed = 1000 + idx * 31 + rep
                res = evaluator(top_cand.params, seed)
                top_cand.scores.append(float(res["score"]))
                top_cand.metrics_history.append(dict(res))

        best = max(candidates, key=lambda c: c.mean_score)

        # Phase 4: Held-out evaluation on unseen seeds.
        held_scores: list[float] = []
        for h in range(max(1, heldout_seeds)):
            res = evaluator(best.params, 9000 + h)
            held_scores.append(float(res["score"]))
        heldout_mean = sum(held_scores) / len(held_scores)

        return SweepReport(
            name=self.name,
            best_params=dict(best.params),
            best_score=best.mean_score,
            heldout_score=heldout_mean,
            candidates=candidates,
        )

    def _stratified_samples(self, count: int) -> list[dict[str, float | int]]:
        perms: dict[str, list[int]] = {}
        for p in self.params:
            order = list(range(count))
            self.rng.shuffle(order)
            perms[p.name] = order

        points: list[dict[str, float | int]] = []
        for i in range(count):
            pt: dict[str, float | int] = {}
            for p in self.params:
                bucket = perms[p.name][i]
                u = (bucket + self.rng.random()) / count
                raw = p.low + u * (p.high - p.low)
                pt[p.name] = p.clamp_and_snap(raw)
            points.append(pt)
        return points

    def _propose_next(self, candidates: list[CandidateEval], step_idx: int) -> dict[str, float | int]:
        # Generate random pool and score via IDW surrogate mean + exploration UCB bonus.
        best_score = max(c.mean_score for c in candidates)
        pool: list[dict[str, float | int]] = []

        # Half local perturbations around current best, half global uniform.
        best_params = max(candidates, key=lambda c: c.mean_score).params
        for j in range(24):
            pt: dict[str, float | int] = {}
            if j < 14:
                scale = 0.25 / (1.0 + 0.15 * step_idx)
                for p in self.params:
                    span = p.high - p.low
                    val = float(best_params[p.name]) + self.rng.gauss(0.0, scale * span)
                    pt[p.name] = p.clamp_and_snap(val)
            else:
                for p in self.params:
                    pt[p.name] = p.clamp_and_snap(self.rng.uniform(p.low, p.high))
            pool.append(pt)

        def _acq(pt: dict[str, float | int]) -> float:
            dists: list[tuple[float, float]] = []
            min_d = float("inf")
            for c in candidates:
                d2 = 0.0
                for p in self.params:
                    span = max(1e-9, p.high - p.low)
                    diff = (float(pt[p.name]) - float(c.params[p.name])) / span
                    d2 += diff * diff
                d = math.sqrt(d2)
                if d < min_d:
                    min_d = d
                dists.append((d, c.mean_score))
            if min_d < 1e-6:
                return float("-inf")
            weights = [1.0 / (d * d + 1e-4) for d, _ in dists]
            w_sum = sum(weights)
            pred = sum(w * s for w, (_, s) in zip(weights, dists, strict=True)) / w_sum
            explore = 0.35 * max(0.0, abs(best_score) + 1.0) * min_d
            return pred + explore

        return max(pool, key=_acq)

    def _evaluate_candidate(
        self,
        params: dict[str, float | int],
        evaluator: EvaluatorFn,
        *,
        replicates: int,
        seed_base: int,
    ) -> CandidateEval:
        cand = CandidateEval(params=dict(params))
        for r in range(max(1, replicates)):
            res = evaluator(cand.params, seed_base + r)
            cand.scores.append(float(res["score"]))
            cand.metrics_history.append(dict(res))
        return cand


def format_luau_table(params: dict[str, float | int]) -> str:
    """Format winning parameter overrides as a deterministic Luau return table."""
    lines = ["return {"]
    for k in sorted(params):
        lines.append(f"    {k} = {params[k]},")
    lines.append("}")
    return "\n".join(lines)


def build_offline_spec_evaluator(spec: dict[str, Any]) -> EvaluatorFn:
    """Build a safe evaluator from a JSON balance spec with target metrics & linear/power weights.

    Spec format:
      {
        "name": "...",
        "params": [{"name": "Damage", "low": 10, "high": 40, "kind": "int"}],
        "targets": {"ttk": 4.0, "cost_ratio": 1.5},
        "formulas": {
          "ttk": "EnemyHP / max(1.0, Damage)",
          "cost_ratio": "UpgradeCost / max(1.0, Reward)"
        },
        "constants": {"EnemyHP": 100, "Reward": 50},
        "noise_std": 0.0
      }
    """
    constants = {str(k): float(v) for k, v in (spec.get("constants") or {}).items()}
    targets = {str(k): float(v) for k, v in (spec.get("targets") or {}).items()}
    formulas = {str(k): str(v) for k, v in (spec.get("formulas") or {}).items()}
    noise_std = float(spec.get("noise_std") or 0.0)
    safe_globals = {"__builtins__": {}, "min": min, "max": max, "abs": abs, "pow": pow, "sqrt": math.sqrt}

    def _eval(params: dict[str, float | int], seed: int) -> dict[str, float]:
        env: dict[str, Any] = {**constants, **{k: float(v) for k, v in params.items()}}
        rng = random.Random(seed)
        metrics: dict[str, float] = {}
        total_loss = 0.0
        for m_name, expr in formulas.items():
            val = float(eval(expr, safe_globals, env))  # noqa: S307 — restricted math env on local spec
            if noise_std > 0:
                val += rng.gauss(0.0, noise_std)
            metrics[m_name] = round(val, 6)
            if m_name in targets:
                denom = max(1.0, abs(targets[m_name]))
                err = (val - targets[m_name]) / denom
                total_loss += err * err
        metrics["score"] = round(-total_loss, 6)
        return metrics

    return _eval


def load_balance_spec(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in balance spec {path}")
    return data
