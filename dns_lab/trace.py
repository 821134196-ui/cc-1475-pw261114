"""把一次运行的虚拟时间步进过程渲染成文本轨迹（replay / 落盘 trace）。"""

from __future__ import annotations

from . import config as C
from .simulation import RunResult


def clock(t: float) -> str:
    t = int(t)
    return f"t={t:5d}s ({t // 60:02d}:{t % 60:02d})"


def tick_line(row: dict) -> str:
    flags = []
    if row["phase"] == 0:
        flags.append("子区=缺内容")
    elif row["phase"] == 1:
        flags.append("子区=部分发布①")
    elif row["phase"] == 2:
        flags.append("子区=部分发布②")
    else:
        flags.append("子区=全量")
    flags.append("父委派=" + ("新" if row["delegation_new"] else "旧"))
    flags.append("旧舰队=" + ("在服" if row["old_fleet_up"] else "已下线"))
    if row["planner_allowed"]:
        flags.append("规划器=可下线")
    if row["decommissioned"]:
        flags.append(">>>下线动作")
    fail_parts = []
    for key, label in (("f_ns_dead", "旧NS死"), ("f_old_ep", "旧端点死"),
                       ("f_nxdom", "NXDOMAIN"), ("f_neg_hit", "否定命中"),
                       ("f_partial", "部分端点")):
        if row[key]:
            fail_parts.append(f"{label}={row[key]}")
    return (
        f"  {clock(row['t'])} tick req={row['req']:2d} "
        f"ok_new={row['ok_new']:2d} ok_old={row['ok_old']:2d} "
        f"fail={row['fail']:2d} "
        + (f"[{','.join(fail_parts)}] " if fail_parts else "")
        + f"neg缓存={row['neg_entries']:2d} 旧NS查询={row['old_ns_q']:2d} "
        + " ".join(flags)
    )


def failure_line(r) -> str:
    detail = C.REASON_CN.get(r.reason, r.reason)
    extra = ""
    if r.ips_tried:
        extra = " 端点尝试=" + ",".join(
            f"{ip}{'✓' if ok else '✗'}" for ip, ok in r.ips_tried)
    if r.ns_attempts:
        extra += " NS尝试=" + ";".join(r.ns_attempts)
    return (f"  {clock(r.t)} 客户端#{r.client:02d} 失败 "
            f"{r.reason}（{detail}）路径={r.dns_source}{extra}")


def render_trace(result: RunResult, *, ticks: bool = True,
                 failures: bool = True, probes: bool = False) -> str:
    s = result.summary
    strategy = C.STRATEGY_BY_KEY[result.strategy_key]
    out: list[str] = []
    out.append("=" * 78)
    out.append(f"DNS 迁移本地解析实验 · 虚拟时间逐步轨迹")
    out.append(f"策略: {strategy.key}（{strategy.name_cn}）  seed={result.seed}")
    out.append(f"配置: 步长 {C.DT}s / 总时长 {C.T_END}s / 客户端 {C.N_CLIENTS} / "
               f"切换时刻 {C.T_CUTOVER}s / 发布阶段 {C.P_PARTIAL1_AT},"
               f"{C.P_PARTIAL2_AT},{C.P_FULL_AT}s")
    out.append("=" * 78)

    out.append("\n[1] 关键事件时间线（探测轮次用 --probes 查看）")
    for e in result.events:
        if e.kind == "probe" and not probes:
            continue
        tag = {"ttl_lower": "TTL预热", "cutover": "委派切换",
               "publish": "发布", "decommission": "下线",
               "probe": "探测"}.get(e.kind, e.kind)
        out.append(f"  {clock(e.t)} [{tag}] {e.msg}")

    if ticks:
        out.append("\n[2] 逐 tick 步进快照（每 5 虚拟秒）")
        for row in result.ticks:
            out.append(tick_line(row))

    if failures:
        fails = [r for r in result.requests if r.outcome == "fail"]
        out.append(f"\n[3] 失败请求明细（共 {len(fails)} 条）")
        for r in fails:
            out.append(failure_line(r))

    out.append("\n[4] 结果汇总")
    for k, label in (
        ("requests", "请求总数"), ("ok_new", "新路径成功"),
        ("ok_old", "旧服务兜底成功"), ("fail", "失败总数"),
        ("failure_converged_rel", "最后失败距切换(s)"),
        ("new_converged_rel", "全量切到新路径距切换(s)"),
        ("actual_decommission_at", "实际下线时刻(s)"),
        ("decommission_rel", "实际下线距切换(s)"),
        ("planner_recommended_at", "规划器推断安全时刻(s)"),
        ("planner_recommended_rel", "推断安全距切换(s)"),
        ("oracle_safe_at", "预言机安全时刻(s)"),
        ("oracle_safe_rel", "预言机安全距切换(s)"),
        ("decommission_minus_oracle", "实际下线-预言机(s)"),
        ("post_decommission_old_failures", "下线后旧路径失败数"),
        ("nxdomain_answers", "NXDOMAIN 应答数"),
        ("negative_cache_hits", "否定缓存命中数"),
    ):
        out.append(f"  - {label}: {s.get(k)}")
    out.append("=" * 78)
    return "\n".join(out)


def render_replay_curated(result: RunResult, *, max_failures: int = 120,
                          show_all_ticks: bool = False) -> str:
    """控制台 replay：事件 + 有活动/状态变化的 tick + 失败明细（可截断）。"""
    s = result.summary
    strategy = C.STRATEGY_BY_KEY[result.strategy_key]
    out: list[str] = []
    out.append(f"▶ replay 策略={strategy.key}（{strategy.name_cn}） seed={result.seed}")
    out.append(f"  {strategy.summary}")
    out.append("")

    event_times = {e.t for e in result.events if e.kind != "probe"}
    prev_planner = 0
    prev_phase = 0
    for idx, row in enumerate(result.ticks):
        phase_changed = idx > 0 and row["phase"] != prev_phase
        interesting = (
            show_all_ticks
            or row["t"] in event_times
            or row["fail"] > 0
            or phase_changed
            or (row["planner_allowed"] == 1 and prev_planner != 1)
            or row["decommissioned"] == 1
        )
        prev_planner = row["planner_allowed"]
        prev_phase = row["phase"]
        if interesting:
            out.append(tick_line(row))

    out.append("")
    out.append("── 关键事件 ──")
    for e in result.events:
        if e.kind == "probe":
            continue
        tag = {"ttl_lower": "TTL预热", "cutover": "委派切换",
               "publish": "发布", "decommission": "下线"}.get(e.kind, e.kind)
        out.append(f"{clock(e.t)} [{tag}] {e.msg}")

    fails = [r for r in result.requests if r.outcome == "fail"]
    out.append("")
    out.append(f"── 失败请求（{len(fails)} 条，控制台最多展示 {max_failures} 条）──")
    for r in fails[:max_failures]:
        out.append(failure_line(r))
    if len(fails) > max_failures:
        out.append(f"  … 其余 {len(fails) - max_failures} 条见 results/trace_"
                   f"{result.strategy_key}_seed{result.seed}.txt")

    out.append("")
    out.append("── 结论指标 ──")
    out.append(f"  失败总数={s['fail']}  新路径成功={s['ok_new']}  "
              f"旧服务兜底={s['ok_old']}")
    out.append(f"  最后失败距切换={s['failure_converged_rel']}s  "
              f"新路径收敛距切换={s['new_converged_rel']}s")
    out.append(f"  实际下线距切换={s['decommission_rel']}s  "
              f"规划推断={s['planner_recommended_rel']}s  "
              f"预言机={s['oracle_safe_rel']}s  "
              f"下线后旧路径失败={s['post_decommission_old_failures']}")
    return "\n".join(out)
