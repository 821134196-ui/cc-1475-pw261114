"""命令行入口冒烟测试。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from dns_lab.cli import main


class CliTests(unittest.TestCase):
    def test_replay_curated_seed7_returns_zero_and_prints(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["replay", "--strategy", "ttl_dual", "--seed", "7"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("ttl_dual", out)
        self.assertIn("720", out)  # 切换时刻出现在时间线视图中

    def test_replay_full_with_probes(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["replay", "--strategy", "abrupt", "--seed", "1",
                       "--full", "--probes"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("探测", out)
        self.assertIn("失败请求明细", out)

    def test_unknown_strategy_exits_2(self):
        # argparse 的 choices 约束在解析阶段即拒绝未知策略并 SystemExit(2)
        with self.assertRaises(SystemExit) as cm:
            main(["replay", "--strategy", "nope"])
        self.assertEqual(cm.exception.code, 2)

    def test_run_one_seed_writes_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["run", "--seeds", "1", "--out", tmp])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmp) / "report.html").exists())
            self.assertTrue((Path(tmp) / "metrics.csv").exists())
            self.assertIn("产物已写入", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
