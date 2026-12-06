"""报告产物管线测试：批量实验 → CSV/JSON/轨迹/自包含 HTML。"""

import csv
import json
import re
import tempfile
import unittest
from pathlib import Path

from dns_lab.runner import run_experiment
from dns_lab.report import write_artifacts


class ReportPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name)
        cls.bundle = run_experiment([1, 2])
        cls.paths = write_artifacts(cls.bundle, cls.out, trace_seed=7)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_all_artifact_files_exist(self):
        for key in ("metrics_csv", "tick_csv", "summary_json",
                    "comparison_txt", "report_html"):
            self.assertTrue(self.paths[key].exists(), key)
        for s in ("abrupt", "ttl_first", "dual_serve", "ttl_dual"):
            self.assertTrue((self.out / f"trace_{s}_seed1.txt").exists(), s)

    def test_metrics_csv_rows(self):
        with (self.out / "metrics.csv").open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 8)  # 2 种子 × 4 策略
        self.assertEqual({r["strategy"] for r in rows},
                         {"abrupt", "ttl_first", "dual_serve", "ttl_dual"})
        self.assertIn("reason:negative_cache_hit", rows[0])
        self.assertIn("endpoint_attempt_failures_new", rows[0])
        for r in rows:
            self.assertGreater(int(r["requests"]), 0)

    def test_tick_series_csv_rows(self):
        with (self.out / "tick_series.csv").open(encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader)
            n = sum(1 for _ in reader)
        self.assertIn("ep_attempt_fail", header)
        # 8 个运行 × 481 个 tick（0..2400 步长 5）
        self.assertEqual(n, 8 * (2400 // 5 + 1))

    def test_summary_json_is_valid_and_aggregated(self):
        payload = json.loads((self.out / "summary.json").read_text("utf-8"))
        self.assertEqual(payload["seeds"], [1, 2])
        self.assertEqual(set(payload["aggregate"]),
                         {"abrupt", "ttl_first", "dual_serve", "ttl_dual"})
        self.assertEqual(len(payload["runs"]), 8)
        for key, agg in payload["aggregate"].items():
            self.assertEqual(agg["seed_count"], 2)
            self.assertIn("fail", agg)
            self.assertIn("by_reason", agg)

    def test_comparison_text_mentions_strategies(self):
        text = (self.out / "comparison.txt").read_text("utf-8")
        for token in ("abrupt", "ttl_first", "dual_serve", "ttl_dual"):
            self.assertIn(token, text)

    def test_trace_contains_timeline_and_summary(self):
        trace = (self.out / "trace_ttl_dual_seed1.txt").read_text("utf-8")
        self.assertIn("t=    0s (00:00)", trace)
        self.assertIn("t=  720s (12:00)", trace)
        self.assertIn("结果汇总", trace)

    def test_html_is_self_contained_with_svg_and_configs(self):
        html = (self.out / "report.html").read_text("utf-8")
        self.assertIn("<!DOCTYPE html>", html)
        self.assertGreater(html.count("<svg"), 6)          # 6 张图均为内联 SVG
        # 4 张折线图各带一个 JSON 配置块
        configs = re.findall(
            r'<script type="application/json" class="lc-config">(.*?)</script>',
            html, flags=re.S)
        self.assertEqual(len(configs), 4)
        for raw in configs:
            cfg = json.loads(raw)  # 必须是合法 JSON
            self.assertIn("xs", cfg)
            self.assertIn("series", cfg)
            self.assertTrue(cfg["xs"])
            self.assertTrue(cfg["series"])
        # 自包含：不引用任何外部 http(s) 资源（SVG 命名空间声明除外）
        self.assertNotRegex(html, r'(?:src|href)\s*=\s*["\']https?://')
        # 主题切换与跨图 JS 钩子存在
        self.assertIn("data-theme", html)
        self.assertIn("lc-cross", html)


if __name__ == "__main__":
    unittest.main()
