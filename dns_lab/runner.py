"""批量运行实验并聚合多种子结果。"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, stdev

from . import config as C
from .simulation import run_simulation, RunResult


@dataclass
class ExperimentBundle:
    seeds: list[int]
    results: dict[str, list[RunResult]]   # strategy key -> runs per seed
    agg: dict[str, dict]                 # strategy key -> 聚合指标
    tick_mean: dict[str, list[dict]]     # strategy key -> 每 tick 均值序列

    def all_runs(self) -> list[RunResult]:
        return [r for key in C.STRATEGY_BY_KEY for r in self.results[key]]


def _stats(values: list[float]) -> dict:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0, "n": 0}
    return {
        "mean": mean(vals),
        "std": stdev(vals) if len(vals) > 1 else 0.0,
        "min": min(vals),
        "max": max(vals),
        "n": len(vals),
    }


SUMMARY_FIELDS = [
    "requests", "ok_new", "ok_old", "fail", "fail_rate",
    "endpoint_attempt_failures", "endpoint_attempt_failures_new",
    "endpoint_attempt_failures_old",
    "failure_converged_rel", "new_converged_rel",
    "actual_decommission_at", "decommission_rel",
    "planner_recommended_at", "planner_recommended_rel",
    "oracle_safe_at", "oracle_safe_rel",
    "decommission_minus_oracle", "post_decommission_old_failures",
    "nxdomain_answers", "negative_cache_hits", "content_full_at",
    "delegation_bound", "old_a_tail_final",
]


def run_experiment(seeds: list[int]) -> ExperimentBundle:
    results: dict[str, list[RunResult]] = {s.key: [] for s in C.STRATEGIES}
    for seed in seeds:
        for strat in C.STRATEGIES:
            results[strat.key].append(run_simulation(strat.key, seed))

    agg: dict[str, dict] = {}
    tick_mean: dict[str, list[dict]] = {}

    for strat in C.STRATEGIES:
        runs = results[strat.key]
        a: dict = {"seed_count": len(runs)}
        for field in SUMMARY_FIELDS:
            a[field] = _stats([r.summary.get(field) for r in runs])
        # 失败原因计数（按原因码）
        reason_stats: dict[str, dict] = {}
        all_reasons = set()
        for r in runs:
            all_reasons.update(r.summary["by_reason"].keys())
        for reason in C.FAILURE_REASONS + tuple(sorted(all_reasons - set(C.FAILURE_REASONS))):
            reason_stats[reason] = _stats(
                [r.summary["by_reason"].get(reason, 0) for r in runs])
        a["by_reason"] = reason_stats
        agg[strat.key] = a

        # 逐 tick 均值（时间网格在所有运行间一致：0..T_END step DT）
        n_ticks = len(runs[0].ticks)
        keys = ["req", "ok_new", "ok_old", "fail", "f_ns_dead", "f_old_ep",
                "f_nxdom", "f_neg_hit", "f_partial", "neg_entries",
                "old_ns_q", "planner_allowed", "old_fleet_up"]
        series: list[dict] = []
        for i in range(n_ticks):
            row = {"t": runs[0].ticks[i]["t"]}
            for k in keys:
                row[k] = mean(r.ticks[i][k] for r in runs)
            series.append(row)
        tick_mean[strat.key] = series

    return ExperimentBundle(seeds=list(seeds), results=results,
                            agg=agg, tick_mean=tick_mean)
