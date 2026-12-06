"""虚拟时间离散事件模拟引擎。

:func:`run_simulation` 以 ``DT=5s`` 为一个 pointwise tick 逐步推进：

每个 tick 的顺序：

1. 应用到期的世界事件（TTL 预热、父区委派切换、子区发布阶段）；
2. 处理本 tick 到期的客户端查询（走缓存 → 父区/权威 NS → 端点连接）；
3. 发布器执行一轮探测（每 ``PROBE_EVERY`` 秒）并喂给 :class:`DrainPlanner`；
4. 发布器评估下线推断；planner 策略下若条件满足则执行旧舰队下线；
5. 采集本 tick 指标快照。

同一 ``seed`` + ``strategy`` 的结果完全确定（客户端调度与 RR 选择使用
按客户端派生的独立 RNG，跨策略共享同一 workload）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, asdict
from typing import Optional

from . import config as C
from .dns_cache import Cache, RR
from .topology import Topology, NodeUnreachable
from .publisher import DrainPlanner, run_probes


KEY_WWW = (C.WWW, "A")
KEY_NS = (C.DOMAIN, "NS")


@dataclass
class Client:
    id: int
    cache: Cache
    rng: object
    next_at: float
    ns_cursor: int = 0
    rr_cursor: int = 0


@dataclass
class RequestRecord:
    t: float
    client: int
    outcome: str = ""          # "ok" | "fail"
    reason: str = ""           # 失败原因码（C.R_*）
    fleet: str = ""            # 实际服务代际 "old" | "new" | ""
    dns_source: str = ""       # cache / auth:ns-old-a / ...
    ips_tried: list[tuple[str, bool]] = field(default_factory=list)
    ns_attempts: list[str] = field(default_factory=list)


@dataclass
class Event:
    t: float
    kind: str
    msg: str
    data: dict = field(default_factory=dict)


@dataclass
class RunResult:
    strategy_key: str
    seed: int
    ticks: list[dict]
    requests: list[RequestRecord]
    events: list[Event]
    summary: dict

    def to_jsonable(self) -> dict:
        return {
            "strategy": self.strategy_key,
            "seed": self.seed,
            "summary": self.summary,
            "ticks": self.ticks,
            "events": [asdict(e) for e in self.events],
        }


class Simulation:
    def __init__(self, strategy: C.Strategy, seed: int):
        self.strategy = strategy
        self.seed = seed
        self.topo = Topology()
        self.planner = DrainPlanner(strategy.ttl_prelower)
        self.clients: list[Client] = []
        self.events: list[Event] = []
        self.requests: list[RequestRecord] = []
        self.ticks: list[dict] = []

        self.actual_decommission_at: Optional[float] = None
        self.cutover_done = False
        self.last_phase = 0

        # 预言机：从真实缓存状态/使用轨迹反推的“最早可安全下线时刻”
        self.oracle_old_cache_expiry = 0.0
        self.oracle_last_old_touch = -1.0

        self._probe_client_snap = {n.id: 0 for n in self.topo.old_ns}
        self._tick_old_q_start = {n.id: 0 for n in self.topo.old_ns}
        self._bucket: dict[str, int] = {}

        self._build_clients()
        self._init_world()

    # ------------------------------------------------------------ 初始化
    def _build_clients(self) -> None:
        """构造客户端：确定性查询调度 + 切换前已预热的缓存（含旧 TTL 残留）。"""
        for i in range(C.N_CLIENTS):
            sched_rng = random.Random(self.seed * 100003 + i * 97 + 17)
            select_rng = random.Random(self.seed * 7919 + i * 131 + 5)
            first_at = float(sched_rng.randint(0, C.QUERY_INTERVAL))
            client = Client(id=i, cache=Cache(), rng=sched_rng, next_at=first_at)
            self.clients.append(client)

            # --- 预热缓存：这些条目在 t=0 之前写入，携带“旧世代 TTL” ---
            ns_age = select_rng.randint(0, C.OLD_NS_TTL)
            ns_entry = client.cache.put_positive(
                KEY_NS,
                [RR(C.DOMAIN, "NS", n, C.OLD_NS_TTL) for n in C.OLD_NS_IPS],
                C.OLD_NS_TTL, 0.0, fetched_at=-float(ns_age),
                fleet="old", node_id="parent.test",
            )
            self._track_old_entry(ns_entry.expires_at)
            for name, ip in C.OLD_NS_IPS.items():
                g = client.cache.put_positive(
                    (name, "A"), [RR(name, "A", ip, C.OLD_NS_TTL)],
                    C.OLD_NS_TTL, 0.0, fetched_at=-float(ns_age),
                    fleet="old", node_id="parent.test",
                )
                self._track_old_entry(g.expires_at)

            a_age = select_rng.randint(0, C.OLD_A_TTL)
            old_ips = [ip for _, ip in C.OLD_BACKENDS]
            a_entry = client.cache.put_positive(
                KEY_WWW,
                [RR(C.WWW, "A", ip, C.OLD_A_TTL) for ip in old_ips],
                C.OLD_A_TTL, 0.0, fetched_at=-float(a_age),
                fleet="old", node_id="ns-old-warm",
            )
            self._track_old_entry(a_entry.expires_at)

    def _init_world(self) -> None:
        if self.strategy.ttl_prelower:
            self.topo.apply_ttl_lowering()
            self.events.append(Event(
                0.0, "ttl_lower",
                f"发布器提前降低 TTL：NS/胶水 {C.OLD_NS_TTL}→{C.LOW_NS_TTL}s，"
                f"www A {C.OLD_A_TTL}→{C.LOW_A_TTL}s，否定 TTL "
                f"{C.OLD_NEG_TTL}→{C.LOW_NEG_TTL}s（预热期 {C.T_CUTOVER}s "
                f"> 旧 NS TTL {C.OLD_NS_TTL}s）",
                {"old_ns_ttl": C.OLD_NS_TTL, "low_ns_ttl": C.LOW_NS_TTL},
            ))
        self.topo.apply_publication(0.0)

    def _track_old_entry(self, expires_at: float) -> None:
        if expires_at > self.oracle_old_cache_expiry:
            self.oracle_old_cache_expiry = expires_at

    # ------------------------------------------------------------ 主循环
    def run(self) -> RunResult:
        for now in range(0, C.T_END + C.DT, C.DT):
            now_f = float(now)
            self._bucket = {k: 0 for k in
                            ("req", "ok_new", "ok_old", "fail",
                             "f_ns_dead", "f_old_ep", "f_nxdom",
                             "f_neg_hit", "f_partial", "ep_attempt_fail")}
            self._tick_old_q_start = {n.id: n.client_queries
                                       for n in self.topo.old_ns}

            self._process_world_events(now_f)
            self._process_clients(now_f)

            if now % C.PROBE_EVERY == 0:
                self._run_probe_tick(now_f)

            decision = self.planner.evaluate(now_f)
            self._maybe_decommission(now_f, decision)

            self._record_tick(now_f, decision)

        summary = self._build_summary()
        return RunResult(
            strategy_key=self.strategy.key,
            seed=self.seed,
            ticks=self.ticks,
            requests=self.requests,
            events=self.events,
            summary=summary,
        )

    # ------------------------------------------------------------ 世界事件
    def _process_world_events(self, now: float) -> None:
        if now >= C.T_CUTOVER and not self.cutover_done:
            self.cutover_done = True
            self.topo.cutover_delegation()
            ttl = self.topo.parent.delegation_ttl
            self.events.append(Event(
                now, "cutover",
                f"父区 {C.PARENT_ZONE} 更换 {C.DOMAIN} 委派："
                f"{', '.join(C.OLD_NS_IPS)} → {', '.join(C.NEW_NS_IPS)}"
                f"（委派 TTL={ttl}s）",
                {"delegation_ttl": ttl},
            ))
            if self.strategy.drain == "immediate":
                self._decommission(now,
                                   f"策略 {self.strategy.key}：切换同时立即下线旧舰队")

        phase = self.topo.apply_publication(now)
        if phase > self.last_phase:
            self.last_phase = phase
            desc = {
                1: f"部分发布①：仅 {C.NEW_NS_A} 载入 www RRset 且只含端点 "
                   f"{C.NEW_BACKENDS[0][1]}（P1 可连）；{C.NEW_NS_B} 仍无 www → NXDOMAIN",
                2: f"部分发布②：两台新 NS 均发布 [P1,P2]（{C.NEW_BACKENDS[0][1]},"
                   f"{C.NEW_BACKENDS[1][1]}）；P3 未发布",
                3: f"全量发布：两台新 NS 完整 RRset [P1,P2,P3]，全部新端点健康",
            }[phase]
            self.events.append(Event(now, "publish", desc, {"phase": phase}))

    def _decommission(self, now: float, msg: str) -> None:
        if not self.topo.old_fleet_up:
            return
        self.topo.decommission_old_fleet(now)
        self.actual_decommission_at = now
        self.events.append(Event(
            now, "decommission", msg,
            {"planner_recommended_at": self.planner.recommended_at},
        ))

    def _maybe_decommission(self, now: float, decision) -> None:
        if (self.strategy.drain == "planner"
                and self.topo.old_fleet_up and decision.allowed):
            self._decommission(
                now,
                f"发布器推断安全（{'; '.join(decision.reasons)}）→ 下线旧 NS 与旧端点",
            )

    # ------------------------------------------------------------ 探测
    def _run_probe_tick(self, now: float) -> None:
        deltas = {
            n.id: max(0, n.client_queries - self._probe_client_snap[n.id])
            for n in self.topo.old_ns
        }
        round_ = run_probes(self.topo, self.planner, now, client_deltas=deltas)
        self.planner.note_probe(round_)
        self._probe_client_snap = {n.id: n.client_queries
                                   for n in self.topo.old_ns}
        status = "; ".join(f"{nid}={st}" for nid, st in round_.new_ns_status.items())
        self.events.append(Event(
            now, "probe",
            f"探测@{now:.0f}s 父委派={round_.parent_delegation}(TTL "
            f"{round_.parent_ttl}) 新NS[{status}] 旧NS存活="
            f"{all(round_.old_ns_alive.values())} 旧客户端查询增量="
            f"{round_.old_client_query_delta} 内容全量={round_.content_full}",
            {"round": round_.__dict__},
        ))

    # ------------------------------------------------------------ 客户端请求
    def _process_clients(self, now: float) -> None:
        for c in self.clients:
            if c.next_at <= now:
                self._handle_request(c, now)
                jitter = c.rng.randint(-C.QUERY_JITTER, C.QUERY_JITTER)
                interval = max(6, C.QUERY_INTERVAL + jitter)
                c.next_at = now + interval

    def _record(self, rec: RequestRecord, detail_key: str = "") -> None:
        """登记一条请求并累加本 tick 桶。

        结果桶（ok_new/ok_old/fail）由 ``rec.outcome/fleet`` 统一推导；
        ``detail_key`` 额外累加具体失败原因桶（f_*）。
        """
        self.requests.append(rec)
        self._bucket["req"] += 1
        if rec.outcome == "ok":
            self._bucket["ok_new" if rec.fleet == "new" else "ok_old"] += 1
        else:
            self._bucket["fail"] += 1
            if detail_key:
                self._bucket[detail_key] += 1

    def _handle_request(self, c: Client, now: float) -> None:
        rec = RequestRecord(t=now, client=c.id)

        # 1) www A 客户端缓存
        entry = c.cache.get(KEY_WWW, now)
        if entry is not None:
            if not entry.positive:
                rec.outcome, rec.reason, rec.fleet, rec.dns_source = (
                    "fail", C.R_NEG_CACHED, "", "cache-negative")
                self._record(rec, "f_neg_hit")
                return
            rec.fleet = entry.fleet
            rec.dns_source = "cache"
            if entry.fleet == "old":
                self.oracle_last_old_touch = max(self.oracle_last_old_touch, now)
            self._connect(c, now, [r.rdata for r in entry.rrs], entry.fleet, rec)
            return

        # 2) lab.test NS 委派缓存；未命中则查询父区
        ns_entry = c.cache.get(KEY_NS, now)
        if ns_entry is None:
            parent_ans = self.topo.parent.query(C.DOMAIN, "NS", now,
                                                 source="client")
            ns_entry = c.cache.put_positive(
                KEY_NS, parent_ans.rrs, parent_ans.ttl, now,
                fleet=self.topo.parent.delegation_set, node_id=self.topo.parent.id)
            if ns_entry.fleet == "old":
                self._track_old_entry(ns_entry.expires_at)
            for glue in self.topo.glue_for(parent_ans):
                g = c.cache.put_positive(
                    (glue.name, "A"), [glue], glue.ttl, now,
                    fleet="old" if glue.rdata in C.OLD_NS_IPS.values() else "new",
                    node_id=self.topo.parent.id)
                if g.fleet == "old":
                    self._track_old_entry(g.expires_at)

        delegation_fleet = ns_entry.fleet or "old"
        ns_names = [r.rdata for r in ns_entry.rrs]
        order = [ns_names[(c.ns_cursor + k) % len(ns_names)]
                 for k in range(len(ns_names))]
        c.ns_cursor = (c.ns_cursor + 1) % max(1, len(ns_names))

        # 3) 依次尝试委派中的 NS（传输失败才 failover；NXDOMAIN 是权威结论）
        for ns_name in order:
            glue_entry = c.cache.get((ns_name, "A"), now)
            if glue_entry is None:
                try:
                    gans = self.topo.parent.query(ns_name, "A", now,
                                                  source="client")
                except NodeUnreachable:
                    rec.ns_attempts.append(f"{ns_name}:parent-unreachable")
                    continue
                if gans.nxdomain or not gans.rrs:
                    rec.ns_attempts.append(f"{ns_name}:no-glue")
                    continue
                glue_entry = c.cache.put_positive(
                    (ns_name, "A"), gans.rrs, gans.ttl, now,
                    fleet="old" if gans.rrs[0].rdata in C.OLD_NS_IPS.values()
                    else "new", node_id=self.topo.parent.id)
                if glue_entry.fleet == "old":
                    self._track_old_entry(glue_entry.expires_at)

            ip = glue_entry.rrs[0].rdata
            node = self.topo.nodes_by_ip.get(ip)
            if node is None:
                rec.ns_attempts.append(f"{ns_name}:unknown-ip")
                continue
            try:
                ans = node.query(C.WWW, "A", now, source="client")
            except NodeUnreachable:
                rec.ns_attempts.append(f"{node.id}:unreachable")
                if delegation_fleet == "old":
                    self.oracle_last_old_touch = max(
                        self.oracle_last_old_touch, now)
                continue

            if ans.nxdomain:
                c.cache.put_negative(KEY_WWW, ans.neg_ttl, now,
                                     node_id=node.id)
                rec.outcome = "fail"
                rec.reason = C.R_NXDOMAIN
                rec.fleet = node.fleet
                rec.dns_source = f"auth:{node.id}"
                self._record(rec, "f_nxdom")
                return

            # 权威正向应答：写入 www 缓存并记录旧服务遥测
            www_entry = c.cache.put_positive(
                KEY_WWW, ans.rrs, ans.ttl, now,
                fleet=ans.fleet, node_id=node.id)
            if ans.fleet == "old":
                self._track_old_entry(www_entry.expires_at)
                self.planner.note_old_client_query(now)
                self.planner.note_old_a_answer(now, ans.ttl)
                self.oracle_last_old_touch = max(self.oracle_last_old_touch, now)
            rec.dns_source = f"auth:{node.id}"
            self._connect(c, now, [r.rdata for r in ans.rrs], ans.fleet, rec)
            return

        # 所有委派 NS 都不可达
        rec.outcome = "fail"
        rec.fleet = delegation_fleet
        if delegation_fleet == "old":
            rec.reason = C.R_NS_DEAD
            self._record(rec, "f_ns_dead")
        else:
            rec.reason = "new_ns_unreachable"
            self._record(rec)

    def _connect(self, c: Client, now: float, ips: list[str],
                 fleet: str, rec: RequestRecord) -> None:
        """数据面连接：按客户端 RR 游标轮询返回的端点，逐个尝试故障转移。"""
        if not ips:
            rec.outcome, rec.reason = "fail", C.R_PARTIAL_EP
            self._record(rec, "f_partial")
            return
        start = c.rr_cursor % len(ips)
        c.rr_cursor = (c.rr_cursor + 1) % len(ips)
        order = ips[start:] + ips[:start]

        for ip in order:
            backend = self.topo.endpoint_by_ip.get(ip)
            ok = backend.connect_ok(now) if backend is not None else False
            rec.ips_tried.append((ip, ok))
            if not ok:
                self._bucket["ep_attempt_fail"] += 1
            if ok:
                rec.outcome = "ok"
                rec.fleet = fleet
                if fleet == "old":
                    self._record(rec)
                    self.oracle_last_old_touch = max(
                        self.oracle_last_old_touch, now)
                else:
                    self._record(rec)
                return

        rec.outcome = "fail"
        rec.fleet = fleet
        if fleet == "old":
            rec.reason = C.R_OLD_EP_DEAD
            self._record(rec, "f_old_ep")
        else:
            rec.reason = C.R_PARTIAL_EP
            self._record(rec, "f_partial")

    # ------------------------------------------------------------ tick 快照
    def _record_tick(self, now: float, decision) -> None:
        old_q = sum(n.client_queries - self._tick_old_q_start[n.id]
                    for n in self.topo.old_ns)
        neg = sum(c.cache.alive_negative_count(now) for c in self.clients)
        b = self._bucket
        self.ticks.append({
            "t": now,
            "req": b["req"],
            "ok_new": b["ok_new"],
            "ok_old": b["ok_old"],
            "fail": b["fail"],
            "f_ns_dead": b["f_ns_dead"],
            "f_old_ep": b["f_old_ep"],
            "f_nxdom": b["f_nxdom"],
            "f_neg_hit": b["f_neg_hit"],
            "f_partial": b["f_partial"],
            "ep_attempt_fail": b["ep_attempt_fail"],
            "neg_entries": neg,
            "old_ns_q": old_q,
            "phase": self.topo.new_phase,
            "delegation_new": 1 if self.topo.parent.delegation_set == "new" else 0,
            "old_fleet_up": 1 if self.topo.old_fleet_up else 0,
            "planner_allowed": 1 if decision.allowed else 0,
            "decommissioned": 1 if (self.actual_decommission_at == now) else 0,
        })

    # ------------------------------------------------------------ 汇总
    def _build_summary(self) -> dict:
        reqs = self.requests
        by_reason: dict[str, int] = {}
        ok_new = ok_old = fail = 0
        last_failure_at: Optional[float] = None
        last_non_new_at: float = -1.0
        post_decom_old_failures = 0
        decom = self.actual_decommission_at

        for r in reqs:
            if r.outcome == "ok":
                if r.fleet == "new":
                    ok_new += 1
                else:
                    ok_old += 1
                if r.fleet != "new":
                    last_non_new_at = max(last_non_new_at, r.t)
            else:
                fail += 1
                by_reason[r.reason] = by_reason.get(r.reason, 0) + 1
                last_failure_at = max(last_failure_at or -1.0, r.t)
                last_non_new_at = max(last_non_new_at, r.t)
                if (decom is not None and r.t >= decom
                        and r.reason in (C.R_NS_DEAD, C.R_OLD_EP_DEAD)):
                    post_decom_old_failures += 1

        oracle_safe = max(self.oracle_old_cache_expiry,
                          self.oracle_last_old_touch if self.oracle_last_old_touch >= 0 else 0.0)
        planner_rec = self.planner.recommended_at
        ep_attempt_fail_total = sum(
            1 for r in reqs for _ip, ok in r.ips_tried if not ok)
        ep_attempt_fail_new = sum(
            1 for r in reqs for _ip, ok in r.ips_tried
            if not ok and r.fleet == "new")
        ep_attempt_fail_old = ep_attempt_fail_total - ep_attempt_fail_new
        return {
            "strategy": self.strategy.key,
            "seed": self.seed,
            "requests": len(reqs),
            "ok_new": ok_new,
            "ok_old": ok_old,
            "fail": fail,
            "fail_rate": round(fail / len(reqs), 6) if reqs else 0.0,
            "by_reason": by_reason,
            "endpoint_attempt_failures": ep_attempt_fail_total,
            "endpoint_attempt_failures_new": ep_attempt_fail_new,
            "endpoint_attempt_failures_old": ep_attempt_fail_old,
            "nxdomain_answers": by_reason.get(C.R_NXDOMAIN, 0),
            "negative_cache_hits": by_reason.get(C.R_NEG_CACHED, 0),
            "last_failure_at": last_failure_at,
            "failure_converged_rel": (round(last_failure_at - C.T_CUTOVER, 1)
                                      if last_failure_at is not None else 0),
            "new_converged_at": last_non_new_at if last_non_new_at >= 0 else None,
            "new_converged_rel": (round(last_non_new_at - C.T_CUTOVER, 1)
                                  if last_non_new_at >= 0 else None),
            "actual_decommission_at": decom,
            "decommission_rel": (round(decom - C.T_CUTOVER, 1)
                                 if decom is not None else None),
            "planner_recommended_at": planner_rec,
            "planner_recommended_rel": (round(planner_rec - C.T_CUTOVER, 1)
                                        if planner_rec is not None else None),
            "oracle_safe_at": round(oracle_safe, 1),
            "oracle_safe_rel": round(oracle_safe - C.T_CUTOVER, 1),
            "decommission_minus_oracle": (round(decom - oracle_safe, 1)
                                          if decom is not None else None),
            "post_decommission_old_failures": post_decom_old_failures,
            "content_full_at": self.planner.content_full_at or C.P_FULL_AT,
            "delegation_bound": self.planner.delegation_bound,
            "old_a_tail_final": round(self.planner.old_a_tail_until, 1),
        }


def run_simulation(strategy_key: str, seed: int) -> RunResult:
    strategy = C.STRATEGY_BY_KEY[strategy_key]
    return Simulation(strategy, seed).run()
