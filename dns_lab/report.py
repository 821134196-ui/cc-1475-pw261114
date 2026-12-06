"""实验产物输出：CSV / JSON / 文本轨迹 / 自包含 HTML 报告。"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from statistics import mean

from . import config as C
from .runner import ExperimentBundle, SUMMARY_FIELDS
from .trace import render_trace
from . import svg_charts as svg

SHORT = {
    "abrupt": "骤然基线",
    "ttl_first": "提前降TTL",
    "dual_serve": "旧服务双跑",
    "ttl_dual": "降TTL+双跑",
}

CAUSE_CLS = {
    C.R_PARTIAL_EP: "cause-partial",
    C.R_NEG_CACHED: "cause-neg",
    C.R_NXDOMAIN: "cause-nx",
    C.R_OLD_EP_DEAD: "cause-ep",
    C.R_NS_DEAD: "cause-ns",
}

CAUSE_VAR = {
    C.R_PARTIAL_EP: "--c-partial",
    C.R_NEG_CACHED: "--c-neg",
    C.R_NXDOMAIN: "--c-nx",
    C.R_OLD_EP_DEAD: "--c-ep",
    C.R_NS_DEAD: "--c-ns",
}


# ---------------------------------------------------------------- 数据整理
def bin_ticks(tick_mean: list[dict], bin_sec: int = 30) -> list[dict]:
    """把 DT=5s 的均值序列聚合成 bin_sec 秒桶（计数求和，否定缓存取桶内均值）。"""
    dt = C.DT
    per = max(1, bin_sec // dt)
    bins: list[dict] = []
    count_keys = ["req", "ok_new", "ok_old", "fail", "f_ns_dead", "f_old_ep",
                   "f_nxdom", "f_neg_hit", "f_partial", "old_ns_q",
                   "planner_allowed", "old_fleet_up"]
    for start in range(0, len(tick_mean), per):
        chunk = tick_mean[start:start + per]
        if not chunk:
            break
        row = {"t": chunk[0]["t"]}
        for k in count_keys:
            row[k] = sum(r[k] for r in chunk)
        row["neg_entries"] = mean(r["neg_entries"] for r in chunk)
        bins.append(row)
    return bins


def _ms(stat: dict, digits: int = 1) -> str:
    return f"{stat['mean']:.{digits}f}±{stat['std']:.{digits}f}"


def _mi(stat: dict) -> str:
    return f"{stat['mean']:.1f}±{stat['std']:.1f}"


def comparison_table_text(bundle: ExperimentBundle) -> str:
    lines = []
    header = (f"{'策略':<16}{'失败(均±σ)':>16}{'失败率':>9}{'旧兜底成功':>12}"
              f"{'末失败-切':>11}{'新收敛-切':>11}{'下线-切':>10}{'推断-切':>10}"
              f"{'预言机-切':>11}{'下线后旧败':>10}")
    lines.append(header)
    lines.append("-" * len(header) * 2)
    for s in C.STRATEGIES:
        a = bundle.agg[s.key]
        lines.append(
            f"{s.key:<16}"
            f"{_mi(a['fail']):>16}"
            f"{a['fail_rate']['mean'] * 100:>8.2f}%"
            f"{a['ok_old']['mean']:>12.0f}"
            f"{_ms(a['failure_converged_rel']):>11}"
            f"{_ms(a['new_converged_rel']):>11}"
            f"{_ms(a['decommission_rel']):>10}"
            f"{_ms(a['planner_recommended_rel']):>10}"
            f"{_ms(a['oracle_safe_rel']):>11}"
            f"{a['post_decommission_old_failures']['mean']:>10.1f}"
        )
    lines.append("")
    lines.append("时间单位均为虚拟秒（相对 t=720s 委派切换）；种子数 "
                 f"{len(bundle.seeds)}，seed={bundle.seeds}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 文件输出
def write_artifacts(bundle: ExperimentBundle, out_dir: Path,
                    trace_seed: int = C.TRACE_SEED) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    # metrics.csv（每种子×策略一行）
    metrics_path = out_dir / "metrics.csv"
    fields = (["seed", "strategy"] + SUMMARY_FIELDS
              + ["last_failure_at", "new_converged_at"]
              + [f"reason:{r}" for r in C.FAILURE_REASONS])
    with metrics_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in bundle.all_runs():
            row = {"seed": r.seed, "strategy": r.strategy_key}
            row.update(r.summary)
            for reason in C.FAILURE_REASONS:
                row[f"reason:{reason}"] = r.summary["by_reason"].get(reason, 0)
            # by_reason 是嵌套 dict，DictWriter 会写 str；移除避免混乱
            row.pop("by_reason", None)
            w.writerow(row)
    paths["metrics_csv"] = metrics_path

    # tick_series.csv（每运行每 tick 一行）
    ticks_path = out_dir / "tick_series.csv"
    tkeys = ["t", "req", "ok_new", "ok_old", "fail", "f_ns_dead", "f_old_ep",
             "f_nxdom", "f_neg_hit", "f_partial", "ep_attempt_fail",
             "neg_entries", "old_ns_q", "phase", "delegation_new",
             "old_fleet_up", "planner_allowed", "decommissioned"]
    with ticks_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seed", "strategy"] + tkeys)
        for r in bundle.all_runs():
            for row in r.ticks:
                w.writerow([r.seed, r.strategy_key] + [row[k] for k in tkeys])
    paths["tick_csv"] = ticks_path

    # summary.json（聚合 + 每运行摘要）
    summary_path = out_dir / "summary.json"
    payload = {
        "config": {k: getattr(C, k) for k in dir(C)
                   if k.isupper() and not k.startswith("_")},
        "seeds": bundle.seeds,
        "aggregate": bundle.agg,
        "runs": [r.summary for r in bundle.all_runs()],
    }
    summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                                       default=str), encoding="utf-8")
    paths["summary_json"] = summary_path

    # 对比表文本
    table_path = out_dir / "comparison.txt"
    table_path.write_text(comparison_table_text(bundle) + "\n", encoding="utf-8")
    paths["comparison_txt"] = table_path

    # 每个策略的完整逐 tick 轨迹（指定 trace_seed）
    for s in C.STRATEGIES:
        run = next((r for r in bundle.results[s.key] if r.seed == trace_seed),
                   bundle.results[s.key][0])
        tp = out_dir / f"trace_{s.key}_seed{run.seed}.txt"
        tp.write_text(render_trace(run), encoding="utf-8")
        paths[f"trace_{s.key}"] = tp

    # HTML 报告
    html_path = out_dir / "report.html"
    html_path.write_text(build_html(bundle), encoding="utf-8")
    paths["report_html"] = html_path
    return paths


# ---------------------------------------------------------------- HTML 报告
CSS = """
:root{
  color-scheme: light;
  --page:#f9f9f7; --surface:#fcfcfb; --ink:#0b0b0b; --ink-2:#52514e;
  --muted:#898781; --grid:#e1e0d9; --axis:#c3c2b7; --ring:rgba(11,11,11,.10);
  --s1:#2a78d6; --s2:#eb6834; --s3:#1baf7a; --s4:#eda100;
  --c-partial:#2a78d6; --c-neg:#eb6834; --c-nx:#1baf7a;
  --c-ep:#eda100; --c-ns:#e87ba4;
  --m-a:#2a78d6; --m-b:#eb6834; --m-c:#6250d6;
  --good:#006300; --bad:#d03b3b; --warn-bg:#fff4e0; --warn-ink:#8a5a00;
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){
    color-scheme: dark;
    --page:#0d0d0d; --surface:#1a1a19; --ink:#f0efec; --ink-2:#c3c2b7;
    --muted:#898781; --grid:#2c2c2a; --axis:#383835; --ring:rgba(255,255,255,.10);
    --s1:#3987e5; --s2:#d95926; --s3:#199e70; --s4:#c98500;
    --c-partial:#3987e5; --c-neg:#d95926; --c-nx:#199e70;
    --c-ep:#c98500; --c-ns:#d55181;
    --m-a:#3987e5; --m-b:#d95926; --m-c:#9085e9;
    --good:#0ca30c; --bad:#e66767; --warn-bg:#2a2113; --warn-ink:#e8c47a;
  }
}
:root[data-theme="dark"]{
  color-scheme: dark;
  --page:#0d0d0d; --surface:#1a1a19; --ink:#f0efec; --ink-2:#c3c2b7;
  --muted:#898781; --grid:#2c2c2a; --axis:#383835; --ring:rgba(255,255,255,.10);
  --s1:#3987e5; --s2:#d95926; --s3:#199e70; --s4:#c98500;
  --c-partial:#3987e5; --c-neg:#d95926; --c-nx:#199e70;
  --c-ep:#c98500; --c-ns:#d55181;
  --m-a:#3987e5; --m-b:#d95926; --m-c:#9085e9;
  --good:#0ca30c; --bad:#e66767; --warn-bg:#2a2113; --warn-ink:#e8c47a;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--page); color:var(--ink);
  font-family:system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  line-height:1.6; font-size:15px;}
.wrap{max-width:1080px; margin:0 auto; padding:32px 24px 80px;}
header.hero{border-bottom:1px solid var(--grid); padding-bottom:20px; margin-bottom:24px; position:relative;}
h1{font-size:26px; margin:0 0 8px; letter-spacing:.2px; padding-right:128px;}
h2{font-size:20px; margin:38px 0 12px; padding-left:10px; border-left:4px solid var(--s1);}
h3{font-size:16px; margin:22px 0 8px;}
p{margin:8px 0}
.sub{color:var(--ink-2); font-size:14px}
code{background:var(--grid); padding:1px 6px; border-radius:4px; font-size:13px;
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;}
.card{background:var(--surface); border:1px solid var(--ring); border-radius:12px;
  padding:18px 20px; margin:16px 0; box-shadow:0 1px 2px rgba(0,0,0,.04);}
.chart-card{position:relative; padding-bottom:10px;}
.chart-svg{width:100%; height:auto; display:block;}
.chart-title{font:600 15px system-ui,sans-serif; fill:var(--ink);}
.axis-text{font:11px system-ui,sans-serif; fill:var(--muted);}
.axis-label{font:12px system-ui,sans-serif; fill:var(--ink-2);}
.grid-line{stroke:var(--grid); stroke-width:1;}
.axis-line{stroke:var(--axis); stroke-width:1;}
.event-line{stroke:var(--axis); stroke-width:1; stroke-dasharray:4 4;}
.event-label{font:10px system-ui,sans-serif; fill:var(--muted);}
.lc-path{fill:none; stroke-width:2.4; stroke-linejoin:round; stroke-linecap:round;}
.lc-s1{stroke:var(--s1); color:var(--s1)} .lc-s2{stroke:var(--s2); color:var(--s2)}
.lc-s3{stroke:var(--s3); color:var(--s3)} .lc-s4{stroke:var(--s4); color:var(--s4)}
.lc-hit{cursor:crosshair; fill:transparent;}
.lc-cross{stroke:var(--ink-2); stroke-width:1; stroke-dasharray:3 3; pointer-events:none;}
.lc-dot{fill:currentColor; stroke:var(--surface); stroke-width:2; pointer-events:none;}
.bar-seg{stroke:var(--surface); stroke-width:2;}
.cause-partial{fill:var(--c-partial)} .cause-neg{fill:var(--c-neg)}
.cause-nx{fill:var(--c-nx)} .cause-ep{fill:var(--c-ep)} .cause-ns{fill:var(--c-ns)}
.metric-a{fill:var(--m-a)} .metric-b{fill:var(--m-b)} .metric-c{fill:var(--m-c)}
.bar-total{font:600 12px system-ui,sans-serif; fill:var(--ink);}
.bar-value{font:10px system-ui,sans-serif; fill:var(--ink-2);}
.group-label{font-weight:600; fill:var(--ink-2);}
.legend{display:flex; flex-wrap:wrap; gap:14px; margin:10px 2px 2px; font-size:13px; color:var(--ink-2);}
.legend-item{display:inline-flex; align-items:center; gap:6px;}
.chip{width:22px; height:4px; border-radius:2px; display:inline-block;}
.chart-tip{position:absolute; z-index:20; background:var(--surface); border:1px solid var(--ring);
  border-radius:8px; padding:8px 10px; font-size:12px; box-shadow:0 4px 16px rgba(0,0,0,.18);
  pointer-events:none; min-width:150px;}
.chart-tip .tip-t{font-weight:700; margin-bottom:4px; color:var(--ink);}
.tip-row{display:flex; align-items:center; gap:6px; color:var(--ink-2);}
.tip-row b{margin-left:auto; color:var(--ink); font-variant-numeric:tabular-nums;}
.tip-dot{width:9px; height:9px; border-radius:50%; display:inline-block;}
.tip-dot.lc-s1{background:var(--s1)} .tip-dot.lc-s2{background:var(--s2)}
.tip-dot.lc-s3{background:var(--s3)} .tip-dot.lc-s4{background:var(--s4)}
#global-tip{position:fixed; z-index:50; background:var(--surface); border:1px solid var(--ring);
  border-radius:6px; padding:5px 9px; font-size:12px; pointer-events:none;
  box-shadow:0 4px 14px rgba(0,0,0,.16); max-width:340px;}
table.data{width:100%; border-collapse:collapse; font-size:13px; margin:10px 0;}
table.data th,table.data td{padding:7px 9px; border-bottom:1px solid var(--grid);
  text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap;}
table.data th:first-child,table.data td:first-child{text-align:left;}
table.data thead th{color:var(--ink-2); font-weight:600; border-bottom:2px solid var(--axis);}
table.data tbody tr:hover{background:var(--grid);}
.table-wrap{overflow-x:auto; margin:10px 0; -webkit-overflow-scrolling:touch;}
.table-wrap table.data{margin:0; min-width:680px;}
.tag{display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px; font-weight:600;}
.tag.s1{background:color-mix(in srgb, var(--s1) 15%, transparent); color:var(--s1);}
.tag.s2{background:color-mix(in srgb, var(--s2) 15%, transparent); color:var(--s2);}
.tag.s3{background:color-mix(in srgb, var(--s3) 18%, transparent); color:var(--s3);}
.tag.s4{background:color-mix(in srgb, var(--s4) 20%, transparent); color:var(--s4);}
.grid2{display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:14px;}
.strat-card{border:1px solid var(--ring); border-radius:10px; padding:14px 16px; background:var(--surface);}
.strat-card h4{margin:0 0 6px; font-size:15px; display:flex; align-items:center; gap:8px;}
.strat-card p{font-size:13px; color:var(--ink-2); margin:4px 0;}
.flow{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:12.5px;
  white-space:pre; overflow-x:auto; background:var(--surface); border:1px solid var(--ring);
  border-radius:10px; padding:16px; color:var(--ink-2); line-height:1.7;}
.note{background:var(--warn-bg); color:var(--warn-ink); border-radius:10px; padding:12px 16px;
  font-size:13.5px; margin:14px 0; border:1px solid color-mix(in srgb, currentColor 25%, transparent);}
.findings li{margin:7px 0;}
details.seeds{margin-top:18px;}
details.seeds summary{cursor:pointer; font-weight:600; color:var(--ink-2); padding:8px 0;}
.btn{position:absolute; top:18px; right:20px; border:1px solid var(--axis); background:var(--surface);
  color:var(--ink-2); border-radius:8px; padding:6px 12px; font-size:13px; cursor:pointer;}
.btn:hover{border-color:var(--ink-2); color:var(--ink);}
footer{margin-top:50px; padding-top:18px; border-top:1px solid var(--grid); color:var(--muted); font-size:12.5px;}
@media (max-width:640px){ .wrap{padding:20px 12px 60px} h1{font-size:21px; padding-right:0} .btn{position:static; margin-bottom:12px;} .table-wrap table.data{min-width:560px;} }
"""

JS = """
(function(){
  function fmt(v){ return (Math.round(v*10)/10).toString(); }
  // 折线图 hover / crosshair
  document.querySelectorAll('figure[data-line-figure]').forEach(function(fig){
    var cfgEl = fig.querySelector('.lc-config');
    if(!cfgEl) return;
    var cfg = JSON.parse(cfgEl.textContent);
    var svg = fig.querySelector('.chart-svg');
    var hit = svg.querySelector('.lc-hit');
    var cross = svg.querySelector('.lc-cross');
    var dotsG = svg.querySelector('.lc-dots');
    var tip = fig.querySelector('.chart-tip');
    var NS = 'http://www.w3.org/2000/svg';
    var dots = cfg.series.map(function(s){
      var c = document.createElementNS(NS,'circle');
      c.setAttribute('r',4.5); c.setAttribute('class','lc-dot '+s.cls);
      c.style.display='none'; dotsG.appendChild(c); return c;
    });
    function indexFromEvent(ev){
      var r = hit.getBoundingClientRect();
      var x = (ev.clientX - r.left) * (cfg.pw / r.width);
      var frac = Math.max(0, Math.min(1, x / cfg.pw));
      return Math.round(frac * (cfg.xs.length - 1));
    }
    hit.addEventListener('mousemove', function(ev){
      var i = indexFromEvent(ev), t = cfg.xs[i];
      var X = cfg.ml + (t - cfg.x0)/(cfg.x1 - cfg.x0) * cfg.pw;
      cross.setAttribute('x1', X); cross.setAttribute('x2', X);
      cross.style.display = '';
      var html = '<div class="tip-t">虚拟时间 ' + t + 's（' + Math.round(t/60) + ' 分钟）</div>';
      cfg.series.forEach(function(s, k){
        var v = s.ys[i];
        var Y = cfg.mt + cfg.ph - (v / cfg.ymax) * cfg.ph;
        dots[k].setAttribute('cx', X); dots[k].setAttribute('cy', Y);
        dots[k].style.display = '';
        html += '<div class="tip-row"><span class="tip-dot ' + s.cls + '"></span>' +
                s.label + '：<b>' + fmt(v) + '</b></div>';
      });
      tip.innerHTML = html; tip.hidden = false;
      var fr = fig.getBoundingClientRect();
      var tx = ev.clientX - fr.left + 14, ty = ev.clientY - fr.top + 14;
      if (tx + 230 > fr.width) tx = ev.clientX - fr.left - 220;
      if (ty + 120 > fr.height) ty = ev.clientY - fr.top - 110;
      tip.style.left = tx + 'px'; tip.style.top = ty + 'px';
    });
    hit.addEventListener('mouseleave', function(){
      cross.style.display = 'none';
      dots.forEach(function(d){ d.style.display='none'; });
      tip.hidden = true;
    });
  });
  // 柱状图全局 tooltip
  var gtip = document.getElementById('global-tip');
  document.addEventListener('mouseover', function(e){
    var el = e.target.closest ? e.target.closest('[data-tip]') : null;
    if(el){ gtip.textContent = el.getAttribute('data-tip'); gtip.hidden = false; }
  });
  document.addEventListener('mousemove', function(e){
    if(!gtip.hidden){ gtip.style.left = (e.clientX + 14) + 'px';
                     gtip.style.top = (e.clientY + 14) + 'px'; }
  });
  document.addEventListener('mouseout', function(e){
    if(e.target.closest && e.target.closest('[data-tip]')) gtip.hidden = true;
  });
  // 主题切换
  var btn = document.getElementById('theme-toggle');
  function effectiveDark(){
    var cur = document.documentElement.getAttribute('data-theme');
    return cur ? cur === 'dark'
               : window.matchMedia('(prefers-color-scheme: dark)').matches;
  }
  if(btn){
    var root = document.documentElement;
    btn.textContent = effectiveDark() ? '切换浅色' : '切换深色';
    btn.addEventListener('click', function(){
      var dark = effectiveDark();
      root.setAttribute('data-theme', dark ? 'light' : 'dark');
      btn.textContent = dark ? '切换深色' : '切换浅色';
    });
  }
})();
"""


def _legend(items: list[dict]) -> str:
    spans = []
    for it in items:
        dash = f' stroke-dasharray="{it["dash"]}"' if it.get("dash") else ""
        chip = (f'<svg width="26" height="8" aria-hidden="true">'
                f'<line x1="1" y1="4" x2="25" y2="4" class="lc-path {it["cls"]}" '
                f'stroke-width="2.6"{dash}/></svg>')
        spans.append(f'<span class="legend-item">{chip}<span>{it["label"]}</span></span>')
    return '<div class="legend">' + "".join(spans) + "</div>"


def _chart_figure(fid: str, svg: str, config: str, legend_html: str,
                   caption: str) -> str:
    return (f'<figure class="card chart-card" id="fig-{fid}" data-line-figure>'
            f'{svg}<div class="chart-tip" hidden></div>'
            f'<script type="application/json" class="lc-config">{config}</script>'
            f'{legend_html}<figcaption class="sub" style="margin-top:8px">{caption}</figcaption>'
            f'</figure>')


def _build_findings(bundle: ExperimentBundle) -> list[str]:
    a = bundle.agg
    g = lambda k, f: a[k][f]["mean"]
    lines: list[str] = []
    n = bundle.seeds and len(bundle.seeds) or 1
    lines.append(
        f"在 {len(bundle.seeds)} 个确定性种子上，基线「骤然切换」平均产生 "
        f"<b>{g('abrupt','fail'):.0f}</b> 次失败请求，其中旧委派 NS 不可达 "
        f"{a['abrupt']['by_reason'][C.R_NS_DEAD]['mean']:.0f} 次、"
        f"旧端点死链 {a['abrupt']['by_reason'][C.R_OLD_EP_DEAD]['mean']:.0f} 次、"
        f"否定缓存命中 {a['abrupt']['by_reason'][C.R_NEG_CACHED]['mean']:.0f} 次；"
        f"发布器推断的安全下线时刻平均为切换后 "
        f"{g('abrupt','planner_recommended_rel'):.0f}s，而基线在切换瞬间（0s）"
        f"就关闭旧舰队，平均提前 {g('abrupt','oracle_safe_rel'):.0f}s，"
        f"下线后仍有 {g('abrupt','post_decommission_old_failures'):.0f} 次旧路径失败。")
    lines.append(
        f"「提前降 TTL」把 NS/A/否定 TTL 从 {C.OLD_NS_TTL}/{C.OLD_A_TTL}/{C.OLD_NEG_TTL}s "
        f"压到 {C.LOW_NS_TTL}s 并预留 {C.T_CUTOVER}s 预热（≥ 旧 NS TTL），"
        f"失败总数降到 {g('ttl_first','fail'):.0f}，最后一次失败距切换 "
        f"{g('ttl_first','failure_converged_rel'):.0f}s（基线 "
        f"{g('abrupt','failure_converged_rel'):.0f}s），新路径收敛 "
        f"{g('ttl_first','new_converged_rel'):.0f}s（基线 "
        f"{g('abrupt','new_converged_rel'):.0f}s）。但切换即下线仍留下 "
        f"{g('ttl_first','post_decommission_old_failures'):.0f} 次 "
        f"低 TTL 残余缓存导致的死链——TTL 降低把风险窗口从数百秒压缩到约 30s，"
        f"并未把它降为零。")
    lines.append(
        f"「保留旧服务双跑」不调 TTL，旧舰队平均多保留 "
        f"{g('dual_serve','decommission_rel'):.0f}s（由 TTL 边界 + 120s 静默 "
        f"+ 30s 余量推断），期间平均兜底 {g('dual_serve','ok_old') - g('abrupt','ok_old'):.0f} "
        f"次本会失败的旧路径请求；失败总数最少（{g('dual_serve','fail'):.0f}），"
        f"且规划下线后旧路径失败为 0。代价是新路径完全收敛要到切换后 "
        f"{g('dual_serve','new_converged_rel'):.0f}s——常规 600s NS TTL 让部分"
        f"客户端迟迟不转向新委派。")
    lines.append(
        f"组合策略「降 TTL + 双跑」把旧舰队保留时间压缩到平均 "
        f"{g('ttl_dual','decommission_rel'):.0f}s（双跑 alone 为 "
        f"{g('dual_serve','decommission_rel'):.0f}s），新路径收敛 "
        f"{g('ttl_dual','new_converged_rel'):.0f}s，且下线后旧路径失败为 0；"
        f"它用极短的旧服务停留覆盖了降 TTL 后 30s 残余窗口（对比 ttl_first 的 "
        f"{g('ttl_first','post_decommission_old_failures'):.0f} 次残余死链，"
        f"ttl_dual 为 0）。")
    lines.append(
        "一个反直觉但符合机制的发现：TTL 策略下失败请求中 NXDOMAIN/否定缓存"
        "占比更高（平均 NXDOMAIN 应答 "
        f"{g('ttl_dual','nxdomain_answers'):.0f} 次 vs 双跑 "
        f"{g('dual_serve','nxdomain_answers'):.0f} 次）——短 TTL 让缓存更快转向"
        "尚缺内容的新子区，更多查询在缺口期撞上 NXDOMAIN；但低否定 TTL "
        f"({C.LOW_NEG_TTL}s) 使每条否定缓存的寿命显著缩短，最后失败时刻反而更早。"
        "因此两类杠杆互补：降 TTL 决定‘转向与排空的速度’，保留旧服务决定"
        "‘残余缓存期间是否有人兜底’；而要消除缺口期的 NXDOMAIN，正解是发布器"
        "用探测确认新子区全量就绪后再切换委派（本实验把缺内容/部分发布作为"
        "固定注入的故障，用以度量两种缓解手段的边界）。")
    return lines


def build_html(bundle: ExperimentBundle) -> str:
    seeds = bundle.seeds
    strat_keys = [s.key for s in C.STRATEGIES]

    # ---- 图表数据（30s 桶，多种子均值）
    bins_by_key = {k: bin_ticks(bundle.tick_mean[k]) for k in strat_keys}
    xs = [b["t"] for b in bins_by_key["abrupt"]]

    line_series_cum_fail, line_series_fail, line_series_oldq, line_series_neg = [], [], [], []
    for s in C.STRATEGIES:
        b = bins_by_key[s.key]
        cum = []
        running = 0.0
        for row in b:
            running += row["fail"]
            cum.append(running)
        cls = f"lc-{s.color_var[2:]}"
        common = {"label": s.name_cn, "cls": cls, "dash": s.dash}
        line_series_cum_fail.append({**common, "ys": [round(v, 2) for v in cum]})
        line_series_fail.append({**common,
                                 "ys": [round(row["fail"], 2) for row in b]})
        line_series_oldq.append({**common,
                                 "ys": [round(row["old_ns_q"], 2) for row in b]})
        line_series_neg.append({**common,
                                "ys": [round(row["neg_entries"], 2) for row in b]})

    event_vlines = [
        {"t": C.T_CUTOVER, "label": "委派切换 12m", "cls": "event-line"},
        {"t": C.P_PARTIAL1_AT, "label": "部分① 15m", "cls": "event-line"},
        {"t": C.P_PARTIAL2_AT, "label": "部分② 19m", "cls": "event-line"},
        {"t": C.P_FULL_AT, "label": "全量 22m", "cls": "event-line"},
    ]

    legend_items = [{"label": s.name_cn, "cls": f"lc-{s.color_var[2:]}",
                     "dash": s.dash} for s in C.STRATEGIES]

    svg1, cfg1 = svg.line_chart("cum-fail", xs, line_series_cum_fail,
                                title="图1 累计失败请求数（多种子均值，虚拟时间）",
                                y_label="累计失败请求数", vlines=event_vlines)
    fig1 = _chart_figure("cum-fail", svg1, cfg1, _legend(legend_items),
                         "纵轴为实验开始以来累计失败请求的多种子平均值；竖线为"
                         "委派切换与子区发布阶段。曲线抬升越晚、总量越低，收敛越好。"
                         "鼠标移动可查看各策略逐桶数值。")

    svg2, cfg2 = svg.line_chart("fail-rate", xs, line_series_fail,
                                 title="图2 每 30s 桶失败请求数（均值）",
                                 y_label="失败请求数 / 30s", vlines=event_vlines)
    fig2 = _chart_figure("fail-rate", svg2, cfg2, _legend(legend_items),
                         "失败波的时间分布：骤然基线上的双峰（旧委派死链 + 缺口"
                         "否定缓存）与 TTL 策略在缺口期的高频短失败形成对比。")

    # 旧节点流量衰减：加每策略实际下线时刻竖线。下线竖线与切换时刻可能重合
    # （immediate 策略）或彼此接近，不再在图内叠文字标签（会与阶段标签相撞）；
    # 颜色/线型与图例一致，精确时刻见 §3 主表，悬停竖线有 <title> 提示。
    oldq_vlines = list(event_vlines)
    for s in C.STRATEGIES:
        dt = bundle.agg[s.key]["decommission_rel"]["mean"]
        if dt is not None:
            t_abs = C.T_CUTOVER + dt
            oldq_vlines.append({
                "t": t_abs,
                "label": "",
                "title": f"{s.name_cn} 平均实际下线（切换后 {dt:.0f}s）",
                "cls": f"event-line lc-{s.color_var[2:]}",
            })
    svg3, cfg3 = svg.line_chart("oldq", xs, line_series_oldq,
                                title="图3 到达旧 NS 的客户端查询量衰减（均值）",
                                y_label="旧NS客户端查询 / 30s",
                                vlines=oldq_vlines)
    fig3 = _chart_figure("oldq", svg3, cfg3, _legend(legend_items),
                         "旧 NS 收到的权威客户端查询量（30s 桶，多种子均值）。"
                         "提前降 TTL 的两条曲线在切换前本就更高（TTL=30s 使缓存"
                         "约每 30s 刷新一次，而非 600s）；关键信号是各曲线在"
                         "委派切换/实际下线竖线处归零的时刻——immediate 策略在 "
                         "12m 切换即归零（旧 NS 被关机），planner 策略则在彩色"
                         "下线竖线处才归零，且双跑期间仍有少量残余查询被旧服务承接。"
                         "彩色竖线为各策略平均实际下线时刻（数值见上方主表）。")

    svg4, cfg4 = svg.line_chart("neg", xs, line_series_neg,
                                title="图4 存活否定缓存条目数（24 客户端合计均值）",
                                y_label="否定缓存条目数", vlines=event_vlines)
    fig4 = _chart_figure("neg", svg4, cfg4, _legend(legend_items),
                         "NXDOMAIN/NODATA 否定缓存的存量。常规否定 TTL=120s 时"
                         "缺口产生的否定条目滞留更久；提前降到 30s 后存量快速回落。")

    # 图5 失败原因堆叠柱
    cause_segments = []
    for reason in C.CAUSE_ORDER:
        cause_segments.append({
            "label": C.REASON_CN[reason],
            "cls": CAUSE_CLS[reason],
            "values": [round(bundle.agg[k]["by_reason"][reason]["mean"], 1)
                       for k in strat_keys],
        })
    svg5 = svg.stacked_bar("causes", [SHORT[k] for k in strat_keys],
                           cause_segments,
                           title="图5 失败请求原因构成（多种子均值）",
                           y_label="失败请求数（均值/种子）")
    cause_legend_items = []
    for reason in C.CAUSE_ORDER:
        cause_legend_items.append(
            '<span class="legend-item">'
            f'<span class="chip" style="background:var({CAUSE_VAR[reason]})"></span>'
            f'<span>{C.REASON_CN[reason]}</span></span>')
    cause_legend = '<div class="legend">' + "".join(cause_legend_items) + "</div>"
    fig5 = (f'<figure class="card chart-card" id="fig-causes">{svg5}'
            f'{cause_legend}<figcaption class="sub" style="margin-top:8px">'
            f'每根柱为一个策略在 {len(seeds)} 个种子上的平均失败数，按原因堆叠；'
            f'柱顶为总失败均值，悬停分段查看具体数值。</figcaption></figure>')

    # 图6 收敛/保留下线时间分组柱
    time_metrics = [
        {"label": "最后失败−切换", "cls": "metric-a",
         "values": [round(bundle.agg[k]["failure_converged_rel"]["mean"], 1)
                    for k in strat_keys]},
        {"label": "新路径收敛−切换", "cls": "metric-b",
         "values": [round(bundle.agg[k]["new_converged_rel"]["mean"], 1)
                    for k in strat_keys]},
        {"label": "旧节点保留−切换", "cls": "metric-c",
         "values": [round(bundle.agg[k]["decommission_rel"]["mean"] or 0, 1)
                    for k in strat_keys]},
    ]
    svg6 = svg.grouped_bar("conv", [SHORT[k] for k in strat_keys], time_metrics,
                           title="图6 收敛与旧节点保留时间（相对 t=720s 切换，均值）",
                           y_label="虚拟秒")
    metric_legend = ('<div class="legend">'
                     '<span class="legend-item"><span class="chip" style="background:var(--m-a)"></span>最后失败−切换</span>'
                     '<span class="legend-item"><span class="chip" style="background:var(--m-b)"></span>新路径收敛−切换</span>'
                     '<span class="legend-item"><span class="chip" style="background:var(--m-c)"></span>旧节点保留−切换</span>'
                     '</div>')
    fig6 = (f'<figure class="card chart-card" id="fig-conv">{svg6}{metric_legend}'
            f'<figcaption class="sub" style="margin-top:8px">“最后失败”衡量服务'
            f'恢复；“新路径收敛”衡量全部客户端都经新委派/新端点成功；“旧节点保留”'
            f'为切换到旧舰队下线的时长（骤然/降TTL-immediate 策略在切换瞬间下线=0）。'
            f'悬停查看数值。</figcaption></figure>')

    # ---- 主表
    main_rows = []
    for s in C.STRATEGIES:
        a = bundle.agg[s.key]
        main_rows.append(
            "<tr>"
            f'<td><span class="tag {s.color_var[2:]}">{s.key}</span> '
            f'{s.name_cn}</td>'
            f"<td>{_mi(a['fail'])}</td>"
            f"<td>{a['fail_rate']['mean'] * 100:.2f}%</td>"
            f"<td>{a['ok_old']['mean']:.0f}</td>"
            f"<td>{_ms(a['failure_converged_rel'])}</td>"
            f"<td>{_ms(a['new_converged_rel'])}</td>"
            f"<td>{_ms(a['decommission_rel'])}</td>"
            f"<td>{_ms(a['planner_recommended_rel'])}</td>"
            f"<td>{_ms(a['oracle_safe_rel'])}</td>"
            f"<td>{a['post_decommission_old_failures']['mean']:.1f}</td>"
            "</tr>")
    main_table = (
        '<table class="data"><thead><tr>'
        "<th>策略</th><th>失败总数</th><th>失败率</th><th>旧服务兜底<br>成功</th>"
        "<th>最后失败<br>−切换(s)</th><th>新路径收敛<br>−切换(s)</th>"
        "<th>实际下线<br>−切换(s)</th><th>规划推断<br>安全时刻</th>"
        "<th>预言机安全<br>−切换(s)</th><th>下线后<br>旧路径失败</th>"
        "</tr></thead><tbody>" + "".join(main_rows) + "</tbody></table>")

    # 原因表
    cause_head = "<th>失败原因</th>" + "".join(
        f"<th>{SHORT[k]}</th>" for k in strat_keys)
    cause_rows = []
    for reason in C.CAUSE_ORDER:
        tds = "".join(f"<td>{bundle.agg[k]['by_reason'][reason]['mean']:.1f}"
                      f"<br><span class='sub'>σ={bundle.agg[k]['by_reason'][reason]['std']:.1f}</span></td>"
                      for k in strat_keys)
        cause_rows.append(f"<tr><td>{C.REASON_CN[reason]}<br>"
                          f"<code>{reason}</code></td>{tds}</tr>")
    cause_table = ('<table class="data"><thead><tr>' + cause_head +
                   "</tr></thead><tbody>" + "".join(cause_rows) + "</tbody></table>")

    # 种子明细
    seed_rows = []
    for r in bundle.all_runs():
        s = r.summary
        seed_rows.append(
            "<tr>"
            f"<td>{r.seed}</td><td>{r.strategy_key}</td>"
            f"<td>{s['fail']}</td><td>{s['ok_new']}</td><td>{s['ok_old']}</td>"
            f"<td>{s['failure_converged_rel']}</td>"
            f"<td>{s['new_converged_rel']}</td>"
            f"<td>{s['decommission_rel']}</td>"
            f"<td>{s['planner_recommended_rel']}</td>"
            f"<td>{s['oracle_safe_rel']}</td>"
            f"<td>{s['post_decommission_old_failures']}</td>"
            "</tr>")
    seed_table = (
        '<details class="seeds"><summary>展开查看全部 '
        f"{len(bundle.all_runs())} 个种子×策略的明细</summary>"
        '<table class="data"><thead><tr><th>seed</th><th>策略</th><th>失败</th>'
        "<th>ok_new</th><th>ok_old</th><th>末失败−切</th><th>新收敛−切</th>"
        "<th>下线−切</th><th>推断−切</th><th>预言机−切</th><th>下线后旧败</th>"
        "</tr></thead><tbody>" + "".join(seed_rows) + "</tbody></table></details>")

    strat_cards = '<div class="grid2">' + "".join(
        f'<div class="strat-card"><h4><span class="tag {s.color_var[2:]}">{s.key}</span>'
        f'{s.name_cn}</h4><p>{s.summary}</p></div>'
        for s in C.STRATEGIES) + "</div>"

    findings = "<ul class='findings'>" + "".join(
        f"<li>{f}</li>" for f in _build_findings(bundle)) + "</ul>"

    flow_diagram = (
        "客户端 ×24（各自独立缓存：NS/胶水 TTL、www A TTL、NXDOMAIN 否定 TTL）\n"
        "        │  查询 www.lab.test A（仅处理 lab.test，无任何真实网络）\n"
        "        ▼\n"
        "父区 test 权威 ◄── 发布器修改委派（t=720s）\n"
        "        │  lab.test NS + 胶水（旧 TTL 600s / 预热后 30s）\n"
        "        ├── 旧委派 ns-old-a/b  10.66.0.11/12 ──► 旧子区 lab.test（旧 www RRset）\n"
        "        │                                      └─► 旧端点 10.77.0.101/102（E1/E2）\n"
        "        └── 新委派 ns-new-a/b  10.66.0.21/22 ──► 新子区（分阶段发布）\n"
        "                                               900s: 仅 ns-new-a 有 [P1]\n"
        "                                               1140s: 两台有 [P1,P2]\n"
        "                                               1320s: 两台完整 [P1,P2,P3]\n"
        "发布器 DrainPlanner：每 20s 探测父区/新旧 NS/旧端点 + 旧 NS 客户端计数遥测\n"
        "  安全下线 = max(委派TTL边界, 旧A记录TTL尾部, 末次客户端流量+静默120s) + 余量30s\n"
        "  → planner 策略在推断时刻才关闭旧 NS 与旧端点；immediate 策略在 t=720 直接关闭"
    )

    timeline_table = (
        '<table class="data"><thead><tr><th>虚拟时刻</th><th>事件</th><th>影响</th></tr></thead><tbody>'
        "<tr><td>t=0s</td><td>TTL 预热（仅 ttl_first / ttl_dual）</td>"
        "<td>NS/胶水 600→30s、www A 300→30s、否定 120→30s；预热 720s ≥ 旧 NS TTL 600s，"
        "切换前所有旧高 TTL 缓存已排空</td></tr>"
        f"<tr><td>t={C.T_CUTOVER}s（12m）</td><td>父区更换 lab.test 委派为新 NS 集合</td>"
        "<td>父区即时生效；客户端/解析器缓存仍按各自 TTL 保留旧委派与旧 A；"
        "immediate 策略同时关闭旧舰队</td></tr>"
        f"<tr><td>t={C.P_PARTIAL1_AT}s（15m）</td><td>部分发布①：新 NS-A 仅发布 P1</td>"
        "<td>新 NS-B 仍无 www → NXDOMAIN + 否定缓存；轮询到 B 的客户端失败</td></tr>"
        f"<tr><td>t={C.P_PARTIAL2_AT}s（19m）</td><td>部分发布②：两台新 NS 发布 [P1,P2]</td>"
        "<td>缺内容阶段结束；P3 仍缺失，但已发布端点均可连</td></tr>"
        f"<tr><td>t={C.P_FULL_AT}s（22m）</td><td>全量发布 [P1,P2,P3]</td>"
        "<td>新子区内容完整、端点全健康；残余失败仅来自未过期否定缓存</td></tr>"
        "<tr><td>每 20s</td><td>发布器探测轮</td><td>核对父委派/TTL、新 NS 内容就绪度、"
        "旧 NS 存活与客户端查询增量、旧端点健康，驱动 DrainPlanner</td></tr>"
        f"<tr><td>t={C.T_END}s（40m）</td><td>实验结束</td>"
        "<td>所有策略均已恢复；汇总收敛时间、失败构成与下线推断准确性</td></tr>"
        "</tbody></table>")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DNS 委派迁移 · 虚拟时间收敛实验报告</title>
<style>{CSS}</style>
</head>
<body>
<div id="global-tip" hidden></div>
<div class="wrap">
  <header class="hero">
    <button class="btn" id="theme-toggle" type="button">切换浅色</button>
    <h1>自定义测试域 DNS 委派迁移：缓存、否定缓存与旧节点下线的虚拟时间实验</h1>
    <p class="sub">仅模拟自定义测试域 <code>{C.DOMAIN}</code>（RFC 2606 保留 .test）· 进程内离散事件仿真，
    无真实 DNS/网络流量 · 步长 {C.DT}s 虚拟时间 · {len(seeds)} 个确定性种子
    （{seeds[0]}–{seeds[-1]}）× 4 种策略 · 每策略 {C.N_CLIENTS} 个带缓存客户端</p>
  </header>

  <section>
    <h2>1. 实验要回答的问题</h2>
    <p>更换父区委派后，客户端缓存中的旧 NS/胶水与旧 A 记录仍会把查询引向<b>不再服务的旧端点</b>；
    父区已切到新委派、子区内容却缺失或仅部分发布时，新路径还会产生 NXDOMAIN 并被<b>否定缓存</b>
    延续一段时间。本实验用虚拟时间逐步复现「缺少子区内容 → 部分发布 → 全量」的完整过程，
    并让发布器依据<b>主动探测 + TTL 边界 + 旧节点流量计数</b>推断安全下线时刻，
    对照两种缓解杠杆：<b>提前降低 TTL</b> 与 <b>同时保留旧服务（双跑 drain）</b>。</p>
    <div class="flow">{flow_diagram}</div>
    <div class="table-wrap">{timeline_table}</div>
  </section>

  <section>
    <h2>2. 四种对照策略（2×2 因子）</h2>
    {strat_cards}
    <div class="note">说明：四种策略共享同一套按种子派生的客户端调度与故障时间线，差异仅在 TTL 政策与旧舰队
    下线方式，因此策略间差异来自被操纵的变量本身。<code>planner</code> 下线由 DrainPlanner 决策；
    <code>immediate</code> 在切换瞬间下线，DrainPlanner 仍在后台运行并给出“本应何时下线”的影子推断，
    可与真实动作和预言机（从缓存过期/使用轨迹反推的最早安全时刻）对照。</div>
  </section>

  <section>
    <h2>3. 核心结果对比</h2>
    <div class="table-wrap">{main_table}</div>
    <p class="sub">单元格为 {len(seeds)} 个种子的均值±标准差。时间均为虚拟秒，
    「−切换」表示相对 t={C.T_CUTOVER}s 委派切换。完整逐种子数据见 <code>metrics.csv</code>。</p>
    <h3>失败原因构成（均值）</h3>
    <div class="table-wrap">{cause_table}</div>
  </section>

  <section>
    <h2>4. 收敛过程曲线</h2>
    {fig1}
    {fig2}
    {fig3}
    {fig4}
    {fig5}
    {fig6}
  </section>

  <section>
    <h2>5. 结论</h2>
    {findings}
    <div class="note">工程含义：① TTL 预热必须在变更前至少等待一个旧 TTL 周期，否则降 TTL 不保护已存在的
    高 TTL 缓存；② 下线旧节点不能只看“委派已切换”，应同时满足委派 TTL 边界、已下发旧 A 记录的
    TTL 尾部、探测观测到的客户端流量静默三个条件；③ 双跑是缓存残余期最可靠的兜底，但成本是旧舰队
    按最长 TTL 尾部保留；④ 探测确认新子区全量就绪应先于（或至少作为）委派切换的门禁，否则缺口期
    的否定缓存会把故障拉长——这正是本实验注入并量化的父区/子区不同步风险。</div>
  </section>

  <section>
    <h2>6. 复现方式与产物</h2>
    <div class="card">
      <p><code>python3 -m dns_lab run --seeds 16</code>　运行全部对照并生成本报告与 CSV/JSON/轨迹</p>
      <p><code>python3 -m dns_lab replay --strategy ttl_dual --seed 7</code>　控制台逐步回放单个策略</p>
      <p><code>python3 -m unittest discover -s tests -v</code>　运行缓存/推断/仿真不变量测试</p>
      <p class="sub">产物：<code>report.html</code>（本报告）、<code>metrics.csv</code>（种子×策略指标）、
      <code>tick_series.csv</code>（逐 tick 序列）、<code>summary.json</code>（聚合与配置）、
      <code>comparison.txt</code>（终端对比表）、<code>trace_&lt;策略&gt;_seed7.txt</code>（完整逐步轨迹）。</p>
    </div>
    <div class="table-wrap">{seed_table}</div>
  </section>

  <footer>
    dns_lab · 仅处理 {C.DOMAIN} 自定义测试域的本地解析实验 · 纯 Python 标准库实现 ·
    虚拟时钟确定性仿真，可重复运行。图表配色遵循数据可视化调色板校验（相邻系列 CVD 通过），
    并提供图例、线型次级编码、悬停数值与完整数据表。
  </footer>
</div>
<script>{JS}</script>
</body>
</html>"""
