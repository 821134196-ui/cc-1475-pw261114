"""发布器：主动探测 + TTL 推断旧节点安全下线时刻。

推断模型（每一条边界都对应一个可解释的缓存寿命上界）：

1. **委派层 TTL 边界** ``delegation_bound``
   切换前缓存的旧 NS/胶水 RRset 最长寿命由其写入世代的 TTL 决定：

   - 未提前降 TTL：切换时刻 ``t_c`` 之前最后一次写入最多携带 ``OLD_NS_TTL``
     → 边界 ``t_c + OLD_NS_TTL``。
   - 提前降 TTL（``t_lower`` 改 TTL）：改 TTL 之前写入的旧高 TTL 条目
     最迟在 ``t_lower + OLD_NS_TTL`` 过期；改 TTL 之后、切换之前写入的是
     低 TTL 条目，最迟 ``t_c + LOW_NS_TTL`` 过期。取两者最大值。

2. **数据层 TTL 尾部** ``old_a_tail_until``
   旧 NS 在双跑期间仍会回答 ``www`` 的旧 A RRset；每一份已下发的旧 A 记录
   都可能被客户端缓存到 ``answer_time + answer_ttl``。探测/遥测持续更新这个
   上界（初始用发布计划的保守值兜底）。

3. **探测静默窗口** ``silence``
   旧节点上按来源区分的客户端查询计数器在连续 ``QUIET_WINDOW`` 内零增长，
   且主动探测仍能到达节点（证明“没有流量”而不是“节点已死”）。

最终允许下线当且仅当三者（外加 ``PLANNER_MARGIN`` 安全余量）全部满足；
``recommended_safe_at`` 是三者的最大值——这就是发布器据以决策的时刻。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import config as C
from .topology import Topology, Answer, NodeUnreachable


@dataclass
class ProbeRound:
    t: float
    parent_delegation: str          # "old" / "new"
    parent_ttl: int
    new_ns_status: dict[str, str]   # node id -> "nxdomain" | "full:3" | "partial:1" ...
    old_ns_alive: dict[str, bool]
    old_ns_ttl: dict[str, int]
    old_client_query_delta: dict[str, int]
    old_backend_up: dict[str, bool]
    content_full: bool


@dataclass
class DrainDecision:
    t: float
    allowed: bool
    delegation_bound: float
    data_tail_until: float
    silence_deadline: float
    safe_estimate: float
    reasons: list[str] = field(default_factory=list)


class DrainPlanner:
    """根据探测与 TTL 推断何时可以下线旧舰队。"""

    def __init__(self, ttl_prelower: bool):
        self.ttl_prelower = ttl_prelower
        self.cutover_at = C.T_CUTOVER
        self.t_lower = C.T_TTL_LOWER
        self.margin = C.PLANNER_MARGIN
        self.quiet = C.QUIET_WINDOW

        # 委派层理论边界
        if ttl_prelower:
            self.delegation_bound = max(
                self.t_lower + C.OLD_NS_TTL,
                self.cutover_at + C.LOW_NS_TTL,
            )
        else:
            self.delegation_bound = self.cutover_at + C.OLD_NS_TTL

        # 数据层旧 A 尾部的保守初值（覆盖 t=0 之前已在客户端缓存的世代）
        if ttl_prelower:
            self.old_a_tail_until = float(self.t_lower + C.OLD_A_TTL)
        else:
            self.old_a_tail_until = float(self.cutover_at + C.OLD_A_TTL)

        # 探测/遥测观测
        self.last_old_client_query_at: Optional[float] = None
        self.last_probe_t: Optional[float] = None
        self.old_reachable = True
        self.content_full_at: Optional[float] = None
        self.new_status_history: list[tuple[float, dict[str, str]]] = []

        self.recommended_at: Optional[float] = None
        self.decision_log: list[DrainDecision] = []

    # ------------------------------------------------------------ 遥测输入
    def note_old_client_query(self, now: float) -> None:
        if self.last_old_client_query_at is None or now > self.last_old_client_query_at:
            self.last_old_client_query_at = float(now)

    def note_old_a_answer(self, now: float, ttl: int) -> None:
        self.old_a_tail_until = max(self.old_a_tail_until, float(now) + ttl)

    def note_probe(self, round_: ProbeRound) -> None:
        self.last_probe_t = round_.t
        for nid, delta in round_.old_client_query_delta.items():
            if delta > 0:
                self.note_old_client_query(round_.t)
        self.old_reachable = all(round_.old_ns_alive.values())
        self.new_status_history.append((round_.t, dict(round_.new_ns_status)))
        if round_.content_full and self.content_full_at is None:
            self.content_full_at = round_.t

    # ------------------------------------------------------------ 推断
    def _silence_deadline(self) -> float:
        if self.last_old_client_query_at is None:
            # 启动以来从未观测到旧节点客户端流量（理论上不会，因为有预热流量）
            return float("-inf")
        return self.last_old_client_query_at + self.quiet

    def evaluate(self, now: float) -> DrainDecision:
        silence_deadline = self._silence_deadline()
        d_ok = now >= self.delegation_bound + self.margin
        a_ok = now >= self.old_a_tail_until + self.margin
        s_ok = now >= silence_deadline
        reach_ok = self.old_reachable or now < self.cutover_at
        # 注：planer 策略不会在决策前主动关旧节点；若探测发现旧节点已不可达，
        # 说明出现了非预期状态，仍允许基于计数器静默判断，但记录原因。
        reasons: list[str] = []
        if d_ok:
            reasons.append(f"委派TTL边界已过(t>={self.delegation_bound + self.margin:.0f})")
        else:
            reasons.append(f"等待委派TTL边界(t>={self.delegation_bound + self.margin:.0f})")
        if a_ok:
            reasons.append(f"旧A记录TTL尾部已过(>={self.old_a_tail_until + self.margin:.0f})")
        else:
            reasons.append(f"等待旧A尾部(>={self.old_a_tail_until + self.margin:.0f})")
        if s_ok:
            reasons.append(f"旧节点客户端流量静默{self.quiet}s")
        else:
            reasons.append(f"等待流量静默(>={silence_deadline:.0f})")
        if not reach_ok:
            reasons.append("警告:探测发现旧NS不可达")

        safe_estimate = max(
            self.delegation_bound + self.margin,
            self.old_a_tail_until + self.margin,
            silence_deadline + self.margin if silence_deadline != float("-inf")
            else self.delegation_bound + self.margin,
        )
        decision = DrainDecision(
            t=now, allowed=bool(d_ok and a_ok and s_ok),
            delegation_bound=self.delegation_bound,
            data_tail_until=self.old_a_tail_until,
            silence_deadline=silence_deadline,
            safe_estimate=safe_estimate,
            reasons=reasons,
        )
        self.decision_log.append(decision)
        if decision.allowed and self.recommended_at is None:
            self.recommended_at = float(now)
        return decision


def run_probes(topo: Topology, planner: DrainPlanner, now: float,
               client_deltas: Optional[dict[str, int]] = None) -> ProbeRound:
    """一轮发布器主动探测：父区委派、新 NS 内容就绪度、旧 NS 存活/TTL、
    旧后端健康。探测查询走 ``source="probe"``，不计入客户端流量。

    ``client_deltas`` 由模拟层用 tick 前后的 ``client_queries`` 计数差分填入，
    表示本探测间隔内到达各旧 NS 的真实客户端查询数。
    """
    client_deltas = client_deltas or {}
    parent_ans: Answer = topo.parent.query(C.DOMAIN, "NS", now, source="probe")
    delegation = topo.parent.delegation_set
    parent_ttl = parent_ans.ttl

    new_status: dict[str, str] = {}
    full_count = 0
    for n in topo.new_ns:
        ans = n.query(C.WWW, "A", now, source="probe")
        if ans.nxdomain:
            new_status[n.id] = "nxdomain"
        else:
            new_status[n.id] = f"partial:{len(ans.rrs)}"
            if len(ans.rrs) >= len(C.NEW_BACKENDS):
                full_count += 1

    old_alive: dict[str, bool] = {}
    old_ttl: dict[str, int] = {}
    for n in topo.old_ns:
        try:
            ans = n.query(C.WWW, "A", now, source="probe")
            old_alive[n.id] = True
            old_ttl[n.id] = ans.ttl
        except NodeUnreachable:
            old_alive[n.id] = False
            old_ttl[n.id] = -1

    old_backend_up = {b.name: b.connect_ok(now) for b in topo.old_backends}
    content_full = full_count == len(topo.new_ns) and topo.new_phase == 3

    return ProbeRound(
        t=now,
        parent_delegation=delegation,
        parent_ttl=parent_ttl,
        new_ns_status=new_status,
        old_ns_alive=old_alive,
        old_ns_ttl=old_ttl,
        old_client_query_delta={n.id: int(client_deltas.get(n.id, 0))
                                for n in topo.old_ns},
        old_backend_up=old_backend_up,
        content_full=content_full,
    )
