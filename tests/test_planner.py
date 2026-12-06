"""DrainPlanner 分层 TTL 边界与静默闸门测试。"""

import unittest

from dns_lab import config as C
from dns_lab.publisher import DrainPlanner


class PlannerBoundsTests(unittest.TestCase):
    def test_non_lowered_delegation_bound_is_cutover_plus_old_ttl(self):
        p = DrainPlanner(ttl_prelower=False)
        self.assertEqual(p.delegation_bound, C.T_CUTOVER + C.OLD_NS_TTL)  # 1320
        # 加余量后的允许时刻
        self.assertEqual(p.delegation_bound + p.margin, 1350)
        self.assertIsNone(p.recommended_at)

    def test_lowered_delegation_bound_takes_max_of_two_generations(self):
        p = DrainPlanner(ttl_prelower=True)
        # max(0 + 600, 720 + 30) = 750
        self.assertEqual(p.delegation_bound, 750.0)
        self.assertEqual(p.delegation_bound + p.margin, 780.0)

    def test_evaluation_requires_all_three_gates(self):
        p = DrainPlanner(ttl_prelower=True)
        # 初始保守数据尾部 = 0 + 300 = 300；无客户端流量观测 → silence=-inf
        # t=700：委派边界+margin=780 未到 → 不允许
        d = p.evaluate(700)
        self.assertFalse(d.allowed)
        self.assertIsNone(p.recommended_at)

        # 到 800：TTL 两闸已过，但从未观测到旧客户端查询 → silence=-inf 视为已满足，
        # 仍需说明（仿真中预热流量保证有观测）。
        d = p.evaluate(800)
        self.assertTrue(d.allowed)
        self.assertEqual(p.recommended_at, 800.0)

    def test_client_query_extends_silence_deadline(self):
        p = DrainPlanner(ttl_prelower=True)
        p.note_old_client_query(760.0)
        # silence_deadline = 760 + 120 = 880；加上 margin 的 safe_estimate
        d = p.evaluate(800)
        self.assertFalse(d.allowed)  # 静默窗口未满
        self.assertAlmostEqual(d.silence_deadline, 880.0)
        d2 = p.evaluate(910)
        self.assertTrue(d2.allowed)  # 880 + margin 30? 注意 s_ok 只比较 now>=deadline
        # 闸门 s_ok 定义为 now >= silence_deadline（margin 只进 safe_estimate）
        self.assertEqual(p.recommended_at, 910.0)

    def test_old_a_answer_extends_data_tail(self):
        p = DrainPlanner(ttl_prelower=False)
        # 初始 data tail = 720 + 300 = 1020
        self.assertEqual(p.old_a_tail_until, 1020.0)
        # 双跑期间 t=1200 又回答了一条 TTL=300 的旧 A → 尾部推到 1500
        p.note_old_a_answer(1200.0, 300)
        self.assertEqual(p.old_a_tail_until, 1500.0)
        p.note_old_client_query(1200.0)
        # 1500+30=1530 数据闸；1320+30=1350 委派闸；静默 1320
        self.assertFalse(p.evaluate(1500).allowed)
        d = p.evaluate(1530)
        self.assertTrue(d.allowed)
        self.assertEqual(p.recommended_at, 1530.0)

    def test_recommended_at_is_first_allowed_tick_and_logged(self):
        p = DrainPlanner(ttl_prelower=True)
        p.note_old_client_query(0.0)  # 静默截止 120
        seen = []
        for t in range(0, 1000, 5):
            d = p.evaluate(float(t))
            if d.allowed:
                seen.append(t)
                break
        self.assertEqual(seen, [780])  # 委派+margin 是最严闸
        self.assertEqual(p.recommended_at, 780.0)
        # 首次允许即 break：评估了 t=0,5,...,780 共 157 次
        self.assertEqual(len(p.decision_log), 157)


if __name__ == "__main__":
    unittest.main()
