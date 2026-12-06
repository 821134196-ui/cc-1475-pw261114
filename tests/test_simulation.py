"""仿真引擎不变量、确定性与策略安全性质测试。"""

import unittest

from dns_lab import config as C
from dns_lab.simulation import Simulation, run_simulation, RequestRecord


def _sig(run):
    """请求序列的确定性签名（含尝试过的 IP / NS 路径）。"""
    return [(r.t, r.client, r.outcome, r.reason, r.fleet, r.dns_source,
             tuple(r.ips_tried), tuple(r.ns_attempts))
            for r in run.requests]


class DeterminismTests(unittest.TestCase):
    def test_same_seed_strategy_is_byte_for_byte_deterministic(self):
        a = run_simulation("ttl_dual", C.TRACE_SEED)
        b = run_simulation("ttl_dual", C.TRACE_SEED)
        self.assertEqual(a.summary, b.summary)
        self.assertEqual(a.ticks, b.ticks)
        self.assertEqual(_sig(a), _sig(b))
        self.assertEqual([(e.t, e.kind, e.msg) for e in a.events],
                         [(e.t, e.kind, e.msg) for e in b.events])

    def test_different_seeds_differ(self):
        a = run_simulation("abrupt", 1)
        b = run_simulation("abrupt", 2)
        self.assertNotEqual(a.summary["fail"], b.summary["fail"])


class WorkloadGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {key: run_simulation(key, C.TRACE_SEED)
                    for key in C.STRATEGY_BY_KEY}

    def test_tick_grid_covers_horizon(self):
        for key, r in self.runs.items():
            self.assertEqual(len(r.ticks), C.T_END // C.DT + 1, key)
            self.assertEqual(r.ticks[0]["t"], 0)
            self.assertEqual(r.ticks[-1]["t"], C.T_END)
            self.assertTrue(all(row["t"] % C.DT == 0 for row in r.ticks))

    def test_workload_schedule_identical_across_strategies(self):
        # 调度 RNG 按 (seed, client) 派生，与策略无关：四策略请求数相同，
        # 且 (时刻, 客户端) 序列完全一致。
        base = self.runs["abrupt"]
        base_sched = [(r.t, r.client) for r in base.requests]
        for key, r in self.runs.items():
            self.assertEqual(len(r.requests), len(base.requests), key)
            self.assertEqual([(r.t, r.client) for r in r.requests], base_sched,
                             key)

    def test_tick_buckets_reconcile_with_requests(self):
        for key, r in self.runs.items():
            self.assertEqual(sum(row["req"] for row in r.ticks),
                             len(r.requests), key)
            self.assertEqual(sum(row["fail"] for row in r.ticks),
                             r.summary["fail"], key)
            self.assertEqual(sum(row["ok_new"] + row["ok_old"]
                                 for row in r.ticks),
                             r.summary["ok_new"] + r.summary["ok_old"], key)
            # 原因计数合计 = 失败总数
            self.assertEqual(sum(r.summary["by_reason"].values()),
                             r.summary["fail"], key)
            # 每个 tick 的桶计数非负
            for row in r.ticks:
                for k, v in row.items():
                    if isinstance(v, int):
                        self.assertGreaterEqual(v, 0, (key, row["t"], k))


class Seed7CharacteristicFaultsTests(unittest.TestCase):
    """种子 7 是报告附带轨迹的种子，其故障剖面必须覆盖题目要求复现的全部现象。"""

    @classmethod
    def setUpClass(cls):
        cls.abrupt = run_simulation("abrupt", C.TRACE_SEED)
        cls.ttl_first = run_simulation("ttl_first", C.TRACE_SEED)
        cls.dual = run_simulation("dual_serve", C.TRACE_SEED)
        cls.ttl_dual = run_simulation("ttl_dual", C.TRACE_SEED)

    def test_abrupt_reproduces_all_hazard_classes(self):
        reasons = self.abrupt.summary["by_reason"]
        self.assertGreater(reasons.get(C.R_NS_DEAD, 0), 0)       # 旧委派缓存指向死 NS
        self.assertGreater(reasons.get(C.R_OLD_EP_DEAD, 0), 0)  # 旧 A 缓存指向死端点
        self.assertGreater(reasons.get(C.R_NXDOMAIN, 0), 0)     # 新子区缺内容
        self.assertGreater(reasons.get(C.R_NEG_CACHED, 0), 0)   # 否定缓存持续
        # 骤然切换在切换时刻立即下线
        self.assertEqual(self.abrupt.summary["actual_decommission_at"], C.T_CUTOVER)
        self.assertEqual(self.abrupt.summary["post_decommission_old_failures"], 507)

    def test_ttl_first_shrinks_old_tail_but_raises_gap_hits(self):
        s = self.ttl_first.summary
        # 降 TTL 后旧路径残留仅 13 次旧端点失败（对照 abrupt 的 210+297）
        self.assertLess(s["by_reason"].get(C.R_OLD_EP_DEAD, 0), 30)
        self.assertEqual(s["by_reason"].get(C.R_NS_DEAD, 0), 0)
        # 但快速周转使更多客户端撞上缺内容窗口的 NXDOMAIN / 否定缓存
        self.assertGreater(s["by_reason"].get(C.R_NXDOMAIN, 0), 200)
        self.assertGreater(s["negative_cache_hits"], 300)
        # 立即下线策略仍有少量越过下线时刻的旧缓存失败
        self.assertGreater(s["post_decommission_old_failures"], 0)

    def test_dual_serve_rescues_cached_majority(self):
        s = self.dual.summary
        self.assertEqual(s["post_decommission_old_failures"], 0)
        self.assertEqual(s["by_reason"].get(C.R_NS_DEAD, 0), 0)
        self.assertEqual(s["by_reason"].get(C.R_OLD_EP_DEAD, 0), 0)
        self.assertGreater(s["ok_old"], 1500)  # 双跑兜底了大量旧缓存客户端
        # 规划器下线时刻 = 推断的 recommended_at
        self.assertEqual(s["actual_decommission_at"],
                         s["planner_recommended_at"])
        # 下线不早于预言机安全时刻（不 stranded 任何旧缓存）
        self.assertGreaterEqual(s["decommission_minus_oracle"], 0)

    def test_ttl_dual_gets_fast_drain_and_zero_stranding(self):
        s = self.ttl_dual.summary
        self.assertEqual(s["post_decommission_old_failures"], 0)
        self.assertEqual(s["actual_decommission_at"],
                         s["planner_recommended_at"])
        self.assertGreaterEqual(s["decommission_minus_oracle"], 0)
        # 降 TTL + 双跑把下线等待从 ~630s 压到 ~120s（相对切换）
        self.assertLessEqual(s["decommission_rel"], 120)
        self.assertLess(s["decommission_rel"],
                        self.dual.summary["decommission_rel"])


class PlannerSafetySweepTests(unittest.TestCase):
    """多种子下 planner 策略必须始终：零下线后旧路径失败、下线不早于预言机。"""

    def test_planner_strategies_safe_across_seeds(self):
        for seed in range(1, 5):
            for key in ("dual_serve", "ttl_dual"):
                s = run_simulation(key, seed).summary
                self.assertIsNotNone(s["actual_decommission_at"], (key, seed))
                self.assertEqual(s["post_decommission_old_failures"], 0,
                                 (key, seed))
                self.assertGreaterEqual(s["decommission_minus_oracle"], 0.0,
                                        (key, seed))
                self.assertEqual(s["actual_decommission_at"],
                                 s["planner_recommended_at"], (key, seed))

    def test_ttl_dual_always_drains_earlier_than_dual_serve(self):
        for seed in range(1, 5):
            d = run_simulation("dual_serve", seed).summary
            t = run_simulation("ttl_dual", seed).summary
            self.assertLess(t["decommission_rel"], d["decommission_rel"])


class ConnectUnitTests(unittest.TestCase):
    def _sim(self, key="ttl_dual"):
        sim = Simulation(C.STRATEGY_BY_KEY[key], 1)
        sim._bucket = {k: 0 for k in
                       ("req", "ok_new", "ok_old", "fail", "f_ns_dead",
                        "f_old_ep", "f_nxdom", "f_neg_hit", "f_partial",
                        "ep_attempt_fail")}
        return sim

    def test_unhealthy_new_endpoint_is_partial_failure_with_attempt_telemetry(self):
        sim = self._sim()
        c = sim.clients[0]
        rec = RequestRecord(client=0, t=1330.0)
        # P3 全量 RRset 在 1320 已发布，但健康门禁 1350 才转绿
        sim._connect(c, 1330.0, ["10.77.1.103"], "new", rec)
        self.assertEqual(rec.outcome, "fail")
        self.assertEqual(rec.reason, C.R_PARTIAL_EP)
        self.assertEqual(rec.ips_tried, [("10.77.1.103", False)])
        self.assertEqual(sim._bucket["ep_attempt_fail"], 1)
        self.assertEqual(sim._bucket["f_partial"], 1)
        # 门禁过后同一端点可连
        rec2 = RequestRecord(client=0, t=1360.0)
        sim._connect(c, 1360.0, ["10.77.1.103"], "new", rec2)
        self.assertEqual(rec2.outcome, "ok")
        self.assertEqual(rec2.fleet, "new")

    def test_failover_to_healthy_endpoint_records_failed_attempt_but_success(self):
        sim = self._sim()
        c = sim.clients[0]
        rec = RequestRecord(client=0, t=1330.0)
        # 游标从 P3 开始时先撞不健康 P3，再故障转移到 P1
        c.rr_cursor = 2  # len(ips)=3 → start=2 → 顺序 [P3, P1, P2]
        sim._connect(c, 1330.0,
                     ["10.77.1.101", "10.77.1.102", "10.77.1.103"],
                     "new", rec)
        self.assertEqual(rec.outcome, "ok")
        self.assertIn(("10.77.1.103", False), rec.ips_tried)
        self.assertTrue(rec.ips_tried[-1][1])
        self.assertEqual(sim._bucket["ep_attempt_fail"], 1)

    def test_old_endpoints_dead_after_decommission(self):
        sim = self._sim("abrupt")
        sim.topo.decommission_old_fleet(720.0)
        c = sim.clients[0]
        rec = RequestRecord(client=0, t=800.0)
        sim._connect(c, 800.0, ["10.77.0.101", "10.77.0.102"], "old", rec)
        self.assertEqual(rec.outcome, "fail")
        self.assertEqual(rec.reason, C.R_OLD_EP_DEAD)
        self.assertEqual(len(rec.ips_tried), 2)
        self.assertEqual(sim._bucket["ep_attempt_fail"], 2)

    def test_empty_ip_list_is_partial_publish(self):
        sim = self._sim()
        rec = RequestRecord(client=0, t=900.0)
        sim._connect(sim.clients[0], 900.0, [], "new", rec)
        self.assertEqual(rec.reason, C.R_PARTIAL_EP)


if __name__ == "__main__":
    unittest.main()
