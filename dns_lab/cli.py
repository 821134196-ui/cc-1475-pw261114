"""命令行入口：``python3 -m dns_lab run|replay``。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as C
from .runner import run_experiment
from .report import write_artifacts, comparison_table_text
from .simulation import run_simulation
from .trace import render_replay_curated, render_trace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PROJECT_ROOT / "results"


def _cmd_run(args: argparse.Namespace) -> int:
    seeds = list(range(1, args.seeds + 1))
    print(f"[dns_lab] 运行实验：{len(seeds)} 个种子 × {len(C.STRATEGIES)} 策略 "
          f"(DT={C.DT}s, T_END={C.T_END}s) ...")
    bundle = run_experiment(seeds)
    out_dir = Path(args.out) if args.out else DEFAULT_OUT
    paths = write_artifacts(bundle, out_dir, trace_seed=C.TRACE_SEED)
    print()
    print(comparison_table_text(bundle))
    print()
    print("[dns_lab] 产物已写入：")
    for name, path in paths.items():
        print(f"  - {name:<18} {path}")
    print(f"\n[dns_lab] 打开报告：{paths['report_html']}")
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    if args.strategy not in C.STRATEGY_BY_KEY:
        print(f"未知策略 {args.strategy}；可选：{', '.join(C.STRATEGY_BY_KEY)}",
              file=sys.stderr)
        return 2
    result = run_simulation(args.strategy, args.seed)
    if args.full:
        text = render_trace(result, probes=args.probes)
    else:
        text = render_replay_curated(
            result, max_failures=args.max_failures,
            show_all_ticks=args.all_ticks)
    print(text)
    if args.write:
        out_dir = Path(args.out) if args.out else DEFAULT_OUT
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"trace_{args.strategy}_seed{args.seed}.txt"
        path.write_text(render_trace(result, probes=True), encoding="utf-8")
        print(f"\n[dns_lab] 完整轨迹已写入 {path}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dns_lab",
        description="仅处理 lab.test 自定义测试域的 DNS 委派迁移虚拟时间实验")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="批量运行四种策略并生成报告/数据")
    p_run.add_argument("--seeds", type=int, default=C.DEFAULT_SEEDS,
                       help=f"种子数量（种子取 1..N，默认 {C.DEFAULT_SEEDS}）")
    p_run.add_argument("--out", type=str, default=None,
                       help="输出目录（默认 <项目>/results）")
    p_run.set_defaults(func=_cmd_run)

    p_rep = sub.add_parser("replay", help="逐步回放单个策略的虚拟时间轨迹")
    p_rep.add_argument("--strategy", choices=list(C.STRATEGY_BY_KEY),
                       default="ttl_dual", help="策略（默认 ttl_dual）")
    p_rep.add_argument("--seed", type=int, default=C.TRACE_SEED,
                        help=f"随机种子（默认 {C.TRACE_SEED}）")
    p_rep.add_argument("--full", action="store_true",
                       help="输出完整轨迹（含全部 tick 与失败明细）")
    p_rep.add_argument("--all-ticks", action="store_true",
                       help="精简视图中显示全部 tick")
    p_rep.add_argument("--probes", action="store_true",
                       help="完整轨迹中包含每轮探测事件")
    p_rep.add_argument("--max-failures", type=int, default=120,
                        help="精简视图控制台最多展示的失败条数")
    p_rep.add_argument("--write", action="store_true",
                        help="同时把完整轨迹写入 results/")
    p_rep.add_argument("--out", type=str, default=None, help="输出目录")
    p_rep.set_defaults(func=_cmd_replay)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
