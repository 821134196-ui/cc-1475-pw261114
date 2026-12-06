"""极简 SVG 图表生成（无第三方依赖）。

颜色全部通过 CSS 变量（``var(--s1)`` 等）引用，由报告页面的
``<style>`` 在浅色/深色主题下给出不同取值；图表本身只负责几何。
"""

from __future__ import annotations

import json
from html import escape
from typing import Optional


def _nice_max(v: float, ticks: int = 5) -> float:
    if v <= 0:
        return 1.0
    raw = v / ticks
    mag = 10 ** int(__import__("math").floor(__import__("math").log10(raw)))
    for step in (1, 2, 2.5, 5, 10):
        if raw <= step * mag:
            return step * mag * ticks
    return 10 * mag * ticks


def _fmt_num(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.1f}"


def line_chart(figure_id: str, xs: list[float], series: list[dict],
               *, title: str, y_label: str, x_tick_step: float = 300.0,
               vlines: Optional[list[dict]] = None,
               width: int = 940, height: int = 380,
               y_max: Optional[float] = None) -> tuple[str, str]:
    """生成多系列折线图 SVG 与供 hover JS 使用的 JSON 配置。

    ``series`` 每项：``{label, cls, dash, ys}``，``cls`` 对应 CSS 类
    （如 ``lc-s1``），颜色由主题变量驱动。
    """
    ml, mr, mt, mb = 64, 26, 44, 52
    pw, ph = width - ml - mr, height - mt - mb
    x0, x1 = xs[0], xs[-1]
    ytop = y_max if y_max is not None else _nice_max(
        max((max(s["ys"]) for s in series), default=1.0))
    ybot = 0.0

    def X(t: float) -> float:
        return ml + (t - x0) / (x1 - x0) * pw if x1 > x0 else ml

    def Y(v: float) -> float:
        return mt + ph - (v - ybot) / (ytop - ybot) * ph

    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" '
        f'aria-label="{escape(title)}" data-linechart="{escape(figure_id)}">',
        f'<text x="{ml}" y="22" class="chart-title">{escape(title)}</text>',
    ]

    # 网格 + Y 轴刻度
    n_grid = 5
    for i in range(n_grid + 1):
        v = ybot + (ytop - ybot) * i / n_grid
        y = Y(v)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + pw}" y2="{y:.1f}" '
                     f'class="grid-line"/>')
        parts.append(f'<text x="{ml - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'class="axis-text">{_fmt_num(v)}</text>')
    # X 轴刻度（虚拟时间，分钟）
    t = x0
    while t <= x1 + 1e-9:
        x = X(t)
        parts.append(f'<line x1="{x:.1f}" y1="{mt + ph}" x2="{x:.1f}" '
                     f'y2="{mt + ph + 5}" class="axis-line"/>')
        parts.append(f'<text x="{x:.1f}" y="{mt + ph + 22}" text-anchor="middle" '
                     f'class="axis-text">{int(t // 60)}m</text>')
        t += x_tick_step
    parts.append(f'<text x="{ml + pw / 2}" y="{height - 8}" text-anchor="middle" '
                 f'class="axis-label">虚拟时间（分钟，t=0 为实验起点）</text>')
    parts.append(f'<text x="18" y="{mt + ph / 2}" text-anchor="middle" '
                 f'class="axis-label" transform="rotate(-90 18 {mt + ph / 2})">'
                 f'{escape(y_label)}</text>')

    # 事件竖线（标签可通过 row/anchor 显式避让；label 为空则只画线与
    # <title> 悬停提示，用于多条同刻竖线的场景）
    for i, vl in enumerate(vlines or []):
        x = X(vl["t"])
        cls = vl.get("cls", "event-line")
        tip = vl.get("title") or vl.get("label", "")
        parts.append(f'<line x1="{x:.1f}" y1="{mt}" x2="{x:.1f}" '
                     f'y2="{mt + ph}" class="{cls}"><title>'
                     f'{escape(tip)} @ {vl["t"]:.0f}s</title></line>')
        label = vl.get("label", "")
        if label:
            row = int(vl.get("row", i % 2))
            ly = mt + 12 + row * 14
            anchor = vl.get("anchor", "start")
            if anchor == "end":
                tx = x - 4
            elif anchor == "middle":
                tx = x
            else:
                tx = x + 4
            parts.append(f'<text x="{tx:.1f}" y="{ly:.1f}" '
                         f'text-anchor="{anchor}" class="event-label">'
                         f'{escape(label)}</text>')

    # 数据线
    for s in series:
        d = "M " + " L ".join(
            f"{X(xv):.1f},{Y(yv):.1f}" for xv, yv in zip(xs, s["ys"]))
        dash = f' stroke-dasharray="{escape(s["dash"])}"' if s.get("dash") else ""
        parts.append(f'<path d="{d}" class="lc-path {s["cls"]}"{dash} '
                     f'data-series="{escape(s["label"])}"/>')

    # hover 层
    parts.append(f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" '
                 f'class="lc-hit" data-plot="1"/>')
    parts.append('<line class="lc-cross" x1="0" y1="{0}" x2="0" y2="{1}" '
                 'style="display:none"/>'.format(mt, mt + ph))
    parts.append('<g class="lc-dots"></g>')
    parts.append("</svg>")

    config = json.dumps({
        "id": figure_id,
        "xs": xs,
        "ml": ml, "mr": mr, "mt": mt, "mb": mb, "pw": pw, "ph": ph,
        "x0": x0, "x1": x1, "ymax": ytop,
        "series": [{"label": s["label"], "cls": s["cls"],
                    "dash": s.get("dash", ""), "ys": s["ys"]} for s in series],
    }, ensure_ascii=False)
    return "\n".join(parts), config


def stacked_bar(figure_id: str, groups: list[str], segments: list[dict],
                *, title: str, y_label: str, width: int = 940,
                height: int = 380) -> str:
    """堆叠柱状图。``segments``：``{label, cls, values[per group]}``。"""
    ml, mr, mt, mb = 64, 26, 44, 64
    pw, ph = width - ml - mr, height - mt - mb
    totals = [sum(seg["values"][g] for seg in segments) for g in range(len(groups))]
    ytop = _nice_max(max(totals, default=1.0))

    def Y(v: float) -> float:
        return mt + ph - v / ytop * ph

    n = len(groups)
    band = pw / n
    bw = min(96, band * 0.56)
    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" '
        f'aria-label="{escape(title)}">',
        f'<text x="{ml}" y="22" class="chart-title">{escape(title)}</text>',
    ]
    for i in range(6):
        v = ytop * i / 5
        y = Y(v)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + pw}" y2="{y:.1f}" '
                     f'class="grid-line"/>')
        parts.append(f'<text x="{ml - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'class="axis-text">{_fmt_num(v)}</text>')
    parts.append(f'<text x="18" y="{mt + ph / 2}" text-anchor="middle" '
                 f'class="axis-label" transform="rotate(-90 18 {mt + ph / 2})">'
                 f'{escape(y_label)}</text>')

    for gi, glabel in enumerate(groups):
        cx = ml + band * gi + band / 2
        x = cx - bw / 2
        cum = 0.0
        for seg in segments:
            v = seg["values"][gi]
            if v <= 0:
                cum += v
                continue
            y_top = Y(cum + v)
            y_bot = Y(cum)
            h = max(1.0, y_bot - y_top)
            tip = f"{glabel} · {seg['label']}: {_fmt_num(v)}"
            parts.append(
                f'<rect x="{x:.1f}" y="{y_top:.1f}" width="{bw:.1f}" '
                f'height="{h:.1f}" class="bar-seg {seg["cls"]}" '
                f'data-tip="{escape(tip)}"><title>{escape(tip)}</title></rect>')
            cum += v
        # 总计标签
        parts.append(f'<text x="{cx:.1f}" y="{Y(totals[gi]) - 8:.1f}" '
                     f'text-anchor="middle" class="bar-total">'
                     f'{_fmt_num(totals[gi])}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{mt + ph + 24}" text-anchor="middle" '
                     f'class="axis-text group-label">{escape(glabel)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def grouped_bar(figure_id: str, groups: list[str], metrics: list[dict],
                 *, title: str, y_label: str, width: int = 940,
                 height: int = 380) -> str:
    """分组柱状图：``metrics``：``{label, cls, values[per group]}``。"""
    ml, mr, mt, mb = 64, 26, 44, 64
    pw, ph = width - ml - mr, height - mt - mb
    ymax = max((max(m["values"]) for m in metrics), default=1.0)
    ytop = _nice_max(ymax)

    def Y(v: float) -> float:
        return mt + ph - v / ytop * ph

    n = len(groups)
    n_m = len(metrics)
    band = pw / n
    group_w = band * 0.62
    bw = group_w / n_m
    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" '
        f'aria-label="{escape(title)}">',
        f'<text x="{ml}" y="22" class="chart-title">{escape(title)}</text>',
    ]
    for i in range(6):
        v = ytop * i / 5
        y = Y(v)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + pw}" y2="{y:.1f}" '
                     f'class="grid-line"/>')
        parts.append(f'<text x="{ml - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'class="axis-text">{_fmt_num(v)}</text>')
    parts.append(f'<text x="18" y="{mt + ph / 2}" text-anchor="middle" '
                 f'class="axis-label" transform="rotate(-90 18 {mt + ph / 2})">'
                 f'{escape(y_label)}</text>')

    for gi, glabel in enumerate(groups):
        cx = ml + band * gi + band / 2
        x_start = cx - group_w / 2
        for mi, m in enumerate(metrics):
            v = m["values"][gi]
            if v <= 0:
                continue  # 零值指标（如 immediate 策略的保留时间=0）不画柱
            x = x_start + mi * bw
            y = Y(v)
            h = mt + ph - y
            tip = f"{glabel} · {m['label']}: {_fmt_num(v)}s"
            parts.append(
                f'<rect x="{x + 1:.1f}" y="{y:.1f}" width="{bw - 2:.1f}" '
                f'height="{h:.1f}" class="bar-seg {m["cls"]}" '
                f'data-tip="{escape(tip)}"><title>{escape(tip)}</title></rect>')
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" '
                         f'text-anchor="middle" class="bar-value">'
                         f'{_fmt_num(v)}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{mt + ph + 24}" text-anchor="middle" '
                     f'class="axis-text group-label">{escape(glabel)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)
