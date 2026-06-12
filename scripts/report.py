#!/usr/bin/env python3
"""
report.py —— Claude 用时分析 HTML 报告生成器

读取 track.py 写入的 ~/.claude/stats.db（可用 WAIT_TRACKER_DB 覆盖），
聚合 prompts / tool_calls / approvals 三张表，生成 self-contained 的
离线 HTML 报告（默认输出到 ./report.html）。

零第三方依赖、无 JS、无 CDN —— 所有图表由 Python 端预渲染成内嵌
SVG / CSS，双击即可在任何浏览器离线查看。
"""

import argparse
import os
import sqlite3
import sys
from datetime import datetime
from html import escape
from pathlib import Path


# ---------------------------------------------------------------------------
# 路径 & 格式化
# ---------------------------------------------------------------------------
def get_db_path() -> Path:
    override = os.environ.get("WAIT_TRACKER_DB")
    return Path(override) if override else Path.home() / ".claude" / "stats.db"


def fmt_duration(ms) -> str:
    """毫秒 → 中文人类可读：'4.6 小时' / '4.7 分钟' / '12.0 秒' / '120 毫秒'。"""
    if ms is None or ms == 0:
        return "0"
    if ms < 1000:
        return f"{int(ms)} 毫秒"
    s = ms / 1000
    if s < 60:
        return f"{s:.1f} 秒"
    m = s / 60
    if m < 60:
        return f"{m:.1f} 分钟"
    h = m / 60
    if h < 24:
        return f"{h:.1f} 小时"
    return f"{h / 24:.1f} 天"


def fmt_short(ms) -> str:
    """紧凑格式：4.6h / 4.7m / 12.0s / 120ms。"""
    if ms is None or ms == 0:
        return "0"
    if ms < 1000:
        return f"{int(ms)}ms"
    s = ms / 1000
    if s < 60:
        return f"{s:.1f}s"
    m = s / 60
    if m < 60:
        return f"{m:.1f}m"
    h = m / 60
    return f"{h:.1f}h"


def short_path(p: str, n: int = 38) -> str:
    """长路径缩成 '…\\末尾片段'。"""
    if not p:
        return "—"
    if len(p) <= n:
        return p
    return "…" + p[-(n - 1):]


def short_session(sid: str, n: int = 8) -> str:
    return (sid or "")[:n]


# ---------------------------------------------------------------------------
# 数据聚合
# ---------------------------------------------------------------------------
def fetch(conn: sqlite3.Connection) -> dict:
    """从三张表里聚合所有报告需要的指标，返回大字典。"""
    cur = conn.cursor()
    out: dict = {}

    # —— prompts 概览 ——
    row = cur.execute(
        """
        SELECT
            COUNT(*),
            SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END),
            SUM(CASE WHEN status='failed'    THEN 1 ELSE 0 END),
            SUM(CASE WHEN status='running'   THEN 1 ELSE 0 END),
            COALESCE(SUM(CASE WHEN status='completed' THEN duration_ms ELSE 0 END), 0),
            AVG(CASE WHEN status='completed' THEN duration_ms END),
            MAX(CASE WHEN status='completed' THEN duration_ms END),
            MIN(start_ts),
            MAX(start_ts),
            COUNT(DISTINCT session_id)
        FROM prompts
        """
    ).fetchone()
    (
        out["p_total"], out["p_done"], out["p_failed"], out["p_running"],
        out["wait_total"], out["wait_avg"], out["wait_max"],
        out["first_ts"], out["last_ts"], out["sessions"],
    ) = [v if v is not None else 0 for v in row]

    # —— tool_calls 概览 ——
    row = cur.execute(
        """
        SELECT
            COUNT(*),
            SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END),
            SUM(CASE WHEN status='failed'    THEN 1 ELSE 0 END),
            SUM(CASE WHEN status='running'   THEN 1 ELSE 0 END),
            COALESCE(SUM(duration_ms), 0)
        FROM tool_calls
        """
    ).fetchone()
    (
        out["t_total"], out["t_done"], out["t_failed"],
        out["t_running"], out["t_total_ms"],
    ) = [v if v is not None else 0 for v in row]

    # —— approvals ——
    out["approvals"] = cur.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] or 0

    # —— 净思考时长：总等待 − 工具运行（粗估，因工具可并行/嵌套，仅近似）——
    out["think_ms"] = max(0, out["wait_total"] - out["t_total_ms"])

    # —— 按日 ——
    out["by_day"] = [
        {"day": r[0], "prompts": r[1], "wait_ms": r[2] or 0}
        for r in cur.execute(
            """
            SELECT substr(start_ts, 1, 10) AS day,
                   COUNT(*),
                   SUM(CASE WHEN status='completed' THEN duration_ms ELSE 0 END)
            FROM prompts
            WHERE start_ts IS NOT NULL
            GROUP BY day
            ORDER BY day
            """
        ).fetchall()
    ]

    # —— 按小时（24 桶，缺失补 0）——
    hour_map = {
        r[0]: {"prompts": r[1], "wait_ms": r[2] or 0}
        for r in cur.execute(
            """
            SELECT CAST(substr(start_ts, 12, 2) AS INTEGER),
                   COUNT(*),
                   SUM(CASE WHEN status='completed' THEN duration_ms ELSE 0 END)
            FROM prompts
            WHERE start_ts IS NOT NULL
            GROUP BY 1
            """
        ).fetchall()
    }
    out["by_hour"] = [
        {"hour": h, **hour_map.get(h, {"prompts": 0, "wait_ms": 0})}
        for h in range(24)
    ]

    # —— 工具排行 ——
    out["tools"] = [
        {
            "name": r[0],
            "count": r[1],
            "total_ms": r[2] or 0,
            "avg_ms": r[3] or 0,
            "failed": r[4] or 0,
        }
        for r in cur.execute(
            """
            SELECT tool_name,
                   COUNT(*),
                   COALESCE(SUM(duration_ms), 0),
                   AVG(duration_ms),
                   SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END)
            FROM tool_calls
            WHERE tool_name IS NOT NULL AND tool_name <> ''
            GROUP BY tool_name
            ORDER BY COUNT(*) DESC
            """
        ).fetchall()
    ]

    # —— 按工作目录（项目）——
    out["by_cwd"] = [
        {"cwd": r[0], "prompts": r[1], "wait_ms": r[2] or 0}
        for r in cur.execute(
            """
            SELECT COALESCE(cwd, ''),
                   COUNT(*),
                   SUM(CASE WHEN status='completed' THEN duration_ms ELSE 0 END)
            FROM prompts
            WHERE cwd IS NOT NULL AND cwd <> ''
            GROUP BY cwd
            ORDER BY SUM(CASE WHEN status='completed' THEN duration_ms ELSE 0 END) DESC
            """
        ).fetchall()
    ]

    # —— 最长等待的 prompt top 10 ——
    out["longest"] = [
        {
            "ts": r[0], "ms": r[1], "preview": r[2] or "",
            "cwd": r[3] or "", "session": r[4] or "",
        }
        for r in cur.execute(
            """
            SELECT start_ts, duration_ms, prompt_preview, cwd, session_id
            FROM prompts
            WHERE status='completed' AND duration_ms IS NOT NULL
            ORDER BY duration_ms DESC LIMIT 10
            """
        ).fetchall()
    ]

    # —— 最慢工具调用 top 10 ——
    out["slowest"] = [
        {
            "name": r[0], "ms": r[1],
            "input": r[2] or "", "session": r[3] or "",
        }
        for r in cur.execute(
            """
            SELECT tool_name, duration_ms, tool_input_preview, session_id
            FROM tool_calls
            WHERE status='completed' AND duration_ms IS NOT NULL
            ORDER BY duration_ms DESC LIMIT 10
            """
        ).fetchall()
    ]

    # —— sessions 详情 ——
    sessions = [
        {
            "id": r[0],
            "started": r[1] or "",
            "prompts": r[2],
            "wait_ms": r[3] or 0,
            "cwd": r[4] or "",
        }
        for r in cur.execute(
            """
            SELECT p.session_id,
                   MIN(p.start_ts),
                   COUNT(*),
                   SUM(CASE WHEN p.status='completed' THEN p.duration_ms ELSE 0 END),
                   (SELECT cwd FROM prompts q
                    WHERE q.session_id = p.session_id
                    ORDER BY q.start_ns LIMIT 1)
            FROM prompts p
            GROUP BY p.session_id
            ORDER BY MIN(p.start_ns) DESC
            """
        ).fetchall()
    ]
    tool_count = dict(
        cur.execute(
            "SELECT session_id, COUNT(*) FROM tool_calls GROUP BY session_id"
        ).fetchall()
    )
    for s in sessions:
        s["tools"] = tool_count.get(s["id"], 0)
    out["sessions_list"] = sessions

    # —— 失败原因 ——
    out["failures"] = [
        {"reason": r[0] or "unknown", "count": r[1]}
        for r in cur.execute(
            """
            SELECT failure_reason, COUNT(*)
            FROM prompts WHERE status='failed'
            GROUP BY failure_reason
            """
        ).fetchall()
    ]

    return out


# ---------------------------------------------------------------------------
# SVG 折线图（按日趋势）
# ---------------------------------------------------------------------------
def svg_line(by_day: list, width: int = 760, height: int = 220) -> str:
    """根据按日数据画一张 SVG 折线 + 面积图。"""
    if not by_day:
        return '<div class="empty">暂无数据</div>'

    pad_l, pad_r, pad_t, pad_b = 50, 20, 20, 40
    inner_w = width - pad_l - pad_r
    inner_h = height - pad_t - pad_b

    days = [d["day"] for d in by_day]
    waits_min = [d["wait_ms"] / 60000 for d in by_day]  # 转分钟
    counts = [d["prompts"] for d in by_day]

    max_w = max(waits_min) if waits_min else 1
    max_w = max_w if max_w > 0 else 1
    # 顶部留 20% 空间
    y_max = max_w * 1.2

    n = len(by_day)
    step = inner_w / max(1, n - 1) if n > 1 else 0

    def x_at(i):
        return pad_l + (i * step if n > 1 else inner_w / 2)

    def y_at(v):
        return pad_t + inner_h * (1 - v / y_max)

    points = [(x_at(i), y_at(waits_min[i])) for i in range(n)]

    # 折线
    path_d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in points)
    # 面积（多边形）
    area_d = (
        path_d
        + f" L {points[-1][0]:.1f} {pad_t + inner_h:.1f}"
        + f" L {points[0][0]:.1f} {pad_t + inner_h:.1f} Z"
    )

    # Y 轴 4 条网格
    y_lines = []
    y_labels = []
    for k in range(5):
        v = y_max * k / 4
        y = pad_t + inner_h * (1 - k / 4)
        y_lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + inner_w}" y2="{y:.1f}" '
            f'stroke="#243049" stroke-width="1" stroke-dasharray="3 4"/>'
        )
        y_labels.append(
            f'<text x="{pad_l - 8}" y="{y:.1f}" fill="#64748b" font-size="11" '
            f'text-anchor="end" dominant-baseline="central">{v:.0f}m</text>'
        )

    # X 轴日期标签
    x_labels = []
    for i, item in enumerate(by_day):
        x = x_at(i)
        day_str = item["day"] or ""
        lbl = day_str[5:] if len(day_str) >= 10 else day_str  # MM-DD
        x_labels.append(
            f'<text x="{x:.1f}" y="{pad_t + inner_h + 22:.1f}" fill="#94a3b8" '
            f'font-size="11" text-anchor="middle">{escape(lbl)}</text>'
        )

    # 数据点 + 数值
    dots = []
    for i, (x, y) in enumerate(points):
        dots.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#a78bfa" '
            f'stroke="#0a0e1a" stroke-width="2"/>'
        )
        dots.append(
            f'<text x="{x:.1f}" y="{y - 10:.1f}" fill="#e2e8f0" font-size="11" '
            f'text-anchor="middle">{waits_min[i]:.0f}m·{counts[i]}次</text>'
        )

    return f'''<svg viewBox="0 0 {width} {height}" class="chart" preserveAspectRatio="xMidYMid meet">
  <defs>
    <linearGradient id="areaG" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%"   stop-color="#a78bfa" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="#a78bfa" stop-opacity="0.02"/>
    </linearGradient>
  </defs>
  {"".join(y_lines)}
  <path d="{area_d}" fill="url(#areaG)" stroke="none"/>
  <path d="{path_d}" fill="none" stroke="#a78bfa" stroke-width="2.5"
        stroke-linecap="round" stroke-linejoin="round"/>
  {"".join(y_labels)}
  {"".join(x_labels)}
  {"".join(dots)}
</svg>'''


# ---------------------------------------------------------------------------
# 24 小时柱状图
# ---------------------------------------------------------------------------
def svg_hour_bars(by_hour: list, width: int = 760, height: int = 200) -> str:
    pad_l, pad_r, pad_t, pad_b = 50, 20, 20, 40
    inner_w = width - pad_l - pad_r
    inner_h = height - pad_t - pad_b

    waits = [h["wait_ms"] / 60000 for h in by_hour]  # 分钟
    counts = [h["prompts"] for h in by_hour]
    max_w = max(waits) if any(waits) else 1
    max_w = max_w if max_w > 0 else 1
    y_max = max_w * 1.15

    bar_w = inner_w / 24 * 0.7
    gap = inner_w / 24

    bars = []
    labels = []
    for i, w in enumerate(waits):
        x = pad_l + gap * i + (gap - bar_w) / 2
        h = inner_h * (w / y_max) if y_max else 0
        y = pad_t + inner_h - h
        color = "#a78bfa" if w > 0 else "#1c2540"
        opacity = 0.35 + 0.65 * (w / y_max) if y_max else 0.35
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
            f'height="{max(2, h):.1f}" rx="2" fill="{color}" '
            f'opacity="{opacity:.2f}"/>'
        )
        if counts[i] > 0:
            bars.append(
                f'<text x="{x + bar_w/2:.1f}" y="{y - 4:.1f}" fill="#e2e8f0" '
                f'font-size="10" text-anchor="middle">{counts[i]}</text>'
            )
        if i % 3 == 0:
            labels.append(
                f'<text x="{x + bar_w/2:.1f}" y="{pad_t + inner_h + 18:.1f}" '
                f'fill="#94a3b8" font-size="11" text-anchor="middle">{i:02d}</text>'
            )

    return f'''<svg viewBox="0 0 {width} {height}" class="chart" preserveAspectRatio="xMidYMid meet">
  {"".join(bars)}
  {"".join(labels)}
  <text x="{pad_l - 8}" y="{pad_t + 8}" fill="#64748b" font-size="11"
        text-anchor="end">{max_w:.0f}m</text>
  <text x="{pad_l - 8}" y="{pad_t + inner_h:.1f}" fill="#64748b" font-size="11"
        text-anchor="end" dominant-baseline="central">0</text>
</svg>'''


# ---------------------------------------------------------------------------
# 横向柱状（工具排行 / cwd）
# ---------------------------------------------------------------------------
def hbar_rows(items, name_key, val_key, max_v, label_fmt=None, sub_fmt=None,
              max_show=15):
    """生成横向柱状图行（CSS flex）。"""
    rows = []
    for it in items[:max_show]:
        v = it[val_key]
        pct = (v / max_v * 100) if max_v else 0
        label = label_fmt(it) if label_fmt else f"{v}"
        sub = sub_fmt(it) if sub_fmt else ""
        rows.append(f'''
          <div class="hbar">
            <div class="hbar-label">{escape(str(it[name_key]))}</div>
            <div class="hbar-track">
              <div class="hbar-fill" style="width:{pct:.1f}%"></div>
              <div class="hbar-value">{escape(label)}{("　" + escape(sub)) if sub else ""}</div>
            </div>
          </div>''')
    return "".join(rows)


# ---------------------------------------------------------------------------
# 整页渲染
# ---------------------------------------------------------------------------
CSS = """
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  background: radial-gradient(ellipse at top, #131a2e 0%, #0a0e1a 60%);
  color: #e2e8f0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
               "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif;
  font-size: 14px;
  line-height: 1.6;
  min-height: 100vh;
}
.wrap { max-width: 1180px; margin: 0 auto; padding: 40px 28px 80px; }

/* —— 顶部 —— */
.hero { margin-bottom: 36px; }
.hero h1 {
  margin: 0 0 8px;
  font-size: 30px;
  font-weight: 600;
  letter-spacing: -0.5px;
  background: linear-gradient(135deg, #a78bfa 0%, #22d3ee 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.hero .sub { color: #94a3b8; font-size: 14px; }
.hero .sub strong { color: #cbd5e1; }

/* —— KPI 卡片 —— */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
  margin-bottom: 36px;
}
.kpi {
  background: linear-gradient(180deg, #15203b 0%, #11182b 100%);
  border: 1px solid #243049;
  border-radius: 12px;
  padding: 18px 20px;
  position: relative;
  overflow: hidden;
}
.kpi::before {
  content: "";
  position: absolute; top: 0; left: 0; right: 0; height: 3px;
  background: var(--accent, #a78bfa);
  opacity: 0.9;
}
.kpi .label { color: #94a3b8; font-size: 12px; margin-bottom: 8px;
              text-transform: uppercase; letter-spacing: 0.5px; }
.kpi .value { font-size: 26px; font-weight: 600; color: #f1f5f9;
              line-height: 1.1; }
.kpi .hint { color: #64748b; font-size: 11px; margin-top: 6px; }
.kpi-violet  { --accent: #a78bfa; }
.kpi-cyan    { --accent: #22d3ee; }
.kpi-emerald { --accent: #34d399; }
.kpi-amber   { --accent: #f59e0b; }
.kpi-rose    { --accent: #f43f5e; }
.kpi-sky     { --accent: #38bdf8; }

/* —— 区块 —— */
.section {
  background: #11182b;
  border: 1px solid #243049;
  border-radius: 14px;
  padding: 22px 24px;
  margin-bottom: 22px;
}
.section h2 {
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 600;
  color: #e2e8f0;
  display: flex; align-items: center; gap: 10px;
}
.section h2 .icon { width: 6px; height: 16px; border-radius: 3px;
                    background: var(--accent, #a78bfa); }
.section .desc { color: #64748b; font-size: 12px; margin-bottom: 18px; }

.two-col {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 22px;
}

/* —— SVG 图 —— */
.chart { width: 100%; height: auto; display: block; }
.empty { color: #64748b; padding: 40px; text-align: center; font-size: 12px; }

/* —— 横向柱状 —— */
.hbar { display: flex; align-items: center; gap: 12px;
        margin-bottom: 8px; font-size: 13px; }
.hbar-label { width: 200px; flex-shrink: 0; color: #cbd5e1;
              white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
              font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
              font-size: 12px; }
.hbar-track { flex: 1; position: relative; height: 26px;
              background: #0e1424; border-radius: 6px; overflow: hidden; }
.hbar-fill { position: absolute; left: 0; top: 0; bottom: 0;
             background: linear-gradient(90deg, #a78bfa 0%, #22d3ee 100%);
             opacity: 0.85; border-radius: 6px;
             transition: width 0.4s ease; }
.hbar-value { position: absolute; inset: 0; display: flex;
              align-items: center; padding: 0 10px; color: #f1f5f9;
              font-size: 12px; font-weight: 500;
              text-shadow: 0 1px 2px rgba(0,0,0,0.5); }

/* —— 表格 —— */
table { width: 100%; border-collapse: collapse; font-size: 13px; }
thead th { text-align: left; color: #94a3b8; font-weight: 500;
           padding: 10px 12px; border-bottom: 1px solid #243049;
           font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; }
tbody td { padding: 10px 12px; border-bottom: 1px solid #1a2237;
           color: #cbd5e1; vertical-align: top; }
tbody tr:hover { background: #131c33; }
tbody tr:last-child td { border-bottom: none; }
td.num { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
         color: #e2e8f0; }
td.mono { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
          font-size: 12px; color: #94a3b8; }
.preview { color: #94a3b8; max-width: 460px;
           overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tool-name { font-weight: 600; color: #22d3ee; }
.session-id { font-family: ui-monospace, monospace; font-size: 11px;
              color: #64748b; }

/* —— 状态徽章 —— */
.badge { display: inline-block; padding: 2px 8px; border-radius: 4px;
         font-size: 11px; font-weight: 500; }
.badge-ok   { background: rgba(52,211,153,0.15); color: #34d399; }
.badge-fail { background: rgba(244,63,94,0.15); color: #f87171; }
.badge-run  { background: rgba(245,158,11,0.15); color: #fbbf24; }

/* —— 状态条 —— */
.statbar { display: flex; height: 32px; border-radius: 8px; overflow: hidden;
           margin-top: 4px; background: #0e1424; }
.statbar > div { display: flex; align-items: center; justify-content: center;
                 color: #fff; font-size: 12px; font-weight: 500;
                 padding: 0 8px; min-width: 0;
                 text-shadow: 0 1px 1px rgba(0,0,0,0.5); }
.statbar .s-ok   { background: linear-gradient(90deg, #10b981 0%, #34d399 100%); }
.statbar .s-fail { background: linear-gradient(90deg, #dc2626 0%, #f43f5e 100%); }
.statbar .s-run  { background: linear-gradient(90deg, #d97706 0%, #f59e0b 100%); }

/* —— 失败原因列表 —— */
.fail-list { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 12px; }
.fail-tag { padding: 6px 12px; background: rgba(244,63,94,0.12);
            border: 1px solid rgba(244,63,94,0.3); border-radius: 6px;
            color: #fca5a5; font-size: 12px;
            font-family: ui-monospace, monospace; }
.fail-tag b { color: #fff; margin-left: 6px; }

/* —— 页脚 —— */
.footer { color: #475569; font-size: 11px; text-align: center;
          margin-top: 50px; padding-top: 24px; border-top: 1px solid #1a2237; }

/* —— 响应式 —— */
@media (max-width: 800px) {
  .kpi-grid { grid-template-columns: repeat(2, 1fr); }
  .two-col { grid-template-columns: 1fr; }
  .hbar-label { width: 130px; }
  .preview { max-width: 200px; }
}
"""


def render(d: dict) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 时间跨度
    first = d["first_ts"] or "—"
    last = d["last_ts"] or "—"
    span_days = "—"
    try:
        f = datetime.strptime(first[:10], "%Y-%m-%d")
        l = datetime.strptime(last[:10], "%Y-%m-%d")
        span_days = f"{(l - f).days + 1} 天"
    except Exception:
        pass

    # 成功率
    p_eff = d["p_done"] + d["p_failed"]
    succ_rate = (d["p_done"] / p_eff * 100) if p_eff else 0
    t_eff = d["t_done"] + d["t_failed"]
    t_succ_rate = (d["t_done"] / t_eff * 100) if t_eff else 0

    # 工具排行最大值
    tools_top = d["tools"][:15]
    max_tool_count = max((t["count"] for t in tools_top), default=1)

    # cwd 最大值
    max_cwd = max((c["wait_ms"] for c in d["by_cwd"]), default=1) or 1

    # —— prompts 状态条 ——
    p_total_eff = max(1, d["p_done"] + d["p_failed"] + d["p_running"])
    p_bar = ""
    if d["p_done"]:
        pct = d["p_done"] / p_total_eff * 100
        p_bar += f'<div class="s-ok" style="flex:{d["p_done"]}">完成 {d["p_done"]} · {pct:.0f}%</div>'
    if d["p_failed"]:
        pct = d["p_failed"] / p_total_eff * 100
        p_bar += f'<div class="s-fail" style="flex:{d["p_failed"]}">失败 {d["p_failed"]} · {pct:.0f}%</div>'
    if d["p_running"]:
        pct = d["p_running"] / p_total_eff * 100
        p_bar += f'<div class="s-run" style="flex:{d["p_running"]}">未结束 {d["p_running"]} · {pct:.0f}%</div>'

    # —— tools 状态条 ——
    t_total_eff = max(1, d["t_done"] + d["t_failed"] + d["t_running"])
    t_bar = ""
    if d["t_done"]:
        pct = d["t_done"] / t_total_eff * 100
        t_bar += f'<div class="s-ok" style="flex:{d["t_done"]}">完成 {d["t_done"]} · {pct:.0f}%</div>'
    if d["t_failed"]:
        pct = d["t_failed"] / t_total_eff * 100
        t_bar += f'<div class="s-fail" style="flex:{d["t_failed"]}">失败 {d["t_failed"]} · {pct:.0f}%</div>'
    if d["t_running"]:
        pct = d["t_running"] / t_total_eff * 100
        t_bar += f'<div class="s-run" style="flex:{d["t_running"]}">未结束 {d["t_running"]} · {pct:.0f}%</div>'

    # —— 工具排行 ——
    tools_html = hbar_rows(
        tools_top, "name", "count", max_tool_count,
        label_fmt=lambda t: f"{t['count']} 次",
        sub_fmt=lambda t: f"总 {fmt_short(t['total_ms'])} · 平均 {fmt_short(t['avg_ms'])}",
    )

    # —— cwd 排行 ——
    cwd_items = [
        {"label": short_path(c["cwd"], 36), "wait_ms": c["wait_ms"],
         "prompts": c["prompts"]}
        for c in d["by_cwd"]
    ]
    cwd_html = hbar_rows(
        cwd_items, "label", "wait_ms", max_cwd,
        label_fmt=lambda c: fmt_short(c["wait_ms"]),
        sub_fmt=lambda c: f"{c['prompts']} 次提问",
    )

    # —— longest 表 ——
    longest_rows = []
    for r in d["longest"]:
        preview = (r["preview"] or "").replace("\n", " ")[:80]
        longest_rows.append(f"""
        <tr>
          <td class="num">{escape(r['ts'][5:16] if r['ts'] else '—')}</td>
          <td class="num" style="color:#fbbf24">{fmt_duration(r['ms'])}</td>
          <td class="preview" title="{escape(r['preview'])}">{escape(preview)}</td>
          <td class="mono">{escape(short_path(r['cwd'], 22))}</td>
        </tr>""")

    # —— slowest 表 ——
    slowest_rows = []
    for r in d["slowest"]:
        inp = (r["input"] or "").replace("\n", " ")[:80]
        slowest_rows.append(f"""
        <tr>
          <td><span class="tool-name">{escape(r['name'])}</span></td>
          <td class="num" style="color:#fbbf24">{fmt_duration(r['ms'])}</td>
          <td class="preview mono" title="{escape(r['input'])}">{escape(inp)}</td>
          <td><span class="session-id">{short_session(r['session'])}</span></td>
        </tr>""")

    # —— sessions 表 ——
    sess_rows = []
    for s in d["sessions_list"]:
        sess_rows.append(f"""
        <tr>
          <td><span class="session-id">{short_session(s['id'])}</span></td>
          <td class="num">{escape(s['started'][:16] if s['started'] else '—')}</td>
          <td class="num">{s['prompts']}</td>
          <td class="num">{s['tools']}</td>
          <td class="num" style="color:#a78bfa">{fmt_duration(s['wait_ms'])}</td>
          <td class="mono">{escape(short_path(s['cwd'], 32))}</td>
        </tr>""")

    # —— 失败标签 ——
    fail_tags = "".join(
        f'<span class="fail-tag">{escape(f["reason"])}<b>{f["count"]}</b></span>'
        for f in d["failures"]
    ) or '<span style="color:#64748b">无失败记录</span>'

    # —— 平均工具/提问 ——
    tools_per_prompt = d["t_total"] / d["p_total"] if d["p_total"] else 0

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>Claude 用时分析报告</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>{CSS}</style>
</head>
<body>
<div class="wrap">

  <div class="hero">
    <h1>⏱  Claude 用时分析</h1>
    <div class="sub">
      统计周期 <strong>{escape(first[:10])}</strong> → <strong>{escape(last[:10])}</strong>
      （{span_days}） · 共 <strong>{d['sessions']}</strong> 个会话
      · 报告生成于 {now}
    </div>
  </div>

  <!-- KPI -->
  <div class="kpi-grid">
    <div class="kpi kpi-violet">
      <div class="label">总等待时长</div>
      <div class="value">{fmt_duration(d['wait_total'])}</div>
      <div class="hint">你等 Claude 干活的总时间</div>
    </div>
    <div class="kpi kpi-cyan">
      <div class="label">总提问数</div>
      <div class="value">{d['p_total']}</div>
      <div class="hint">{d['p_done']} 完成 · {d['p_failed']} 失败 · {d['p_running']} 未结束</div>
    </div>
    <div class="kpi kpi-emerald">
      <div class="label">平均每次等待</div>
      <div class="value">{fmt_duration(d['wait_avg'])}</div>
      <div class="hint">完成的提问平均耗时</div>
    </div>
    <div class="kpi kpi-amber">
      <div class="label">最长一次等待</div>
      <div class="value">{fmt_duration(d['wait_max'])}</div>
      <div class="hint">单轮最久</div>
    </div>

    <div class="kpi kpi-sky">
      <div class="label">总工具调用</div>
      <div class="value">{d['t_total']}</div>
      <div class="hint">平均每次提问 {tools_per_prompt:.1f} 个工具</div>
    </div>
    <div class="kpi kpi-violet">
      <div class="label">净思考时长（估）</div>
      <div class="value">{fmt_duration(d['think_ms'])}</div>
      <div class="hint">总等待 − 工具运行</div>
    </div>
    <div class="kpi kpi-cyan">
      <div class="label">工具总耗时</div>
      <div class="value">{fmt_duration(d['t_total_ms'])}</div>
      <div class="hint">所有工具运行时间合计</div>
    </div>
    <div class="kpi kpi-rose">
      <div class="label">提问成功率</div>
      <div class="value">{succ_rate:.1f}%</div>
      <div class="hint">权限审批弹了 {d['approvals']} 次</div>
    </div>
  </div>

  <!-- 按日趋势 -->
  <div class="section">
    <h2><span class="icon"></span>每日等待时长趋势</h2>
    <div class="desc">蓝紫色折线：当日累计等待时长（分钟）。数据点下方标注：分钟数 · 当日提问次数</div>
    {svg_line(d['by_day'])}
  </div>

  <!-- 按小时 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#22d3ee"></span>按小时分布（24h）</h2>
    <div class="desc">每个柱条 = 当前小时的累计等待时长（分钟）；柱顶数字 = 该小时的提问次数</div>
    {svg_hour_bars(d['by_hour'])}
  </div>

  <!-- 状态 -->
  <div class="two-col">
    <div class="section">
      <h2><span class="icon" style="--accent:#34d399"></span>提问状态</h2>
      <div class="desc">{d['p_total']} 个提问 · 成功率 {succ_rate:.1f}%</div>
      <div class="statbar">{p_bar or '<div class="s-run">无数据</div>'}</div>
      <div style="margin-top:18px;color:#94a3b8;font-size:12px">失败原因</div>
      <div class="fail-list">{fail_tags}</div>
    </div>
    <div class="section">
      <h2><span class="icon" style="--accent:#22d3ee"></span>工具状态</h2>
      <div class="desc">{d['t_total']} 次调用 · 成功率 {t_succ_rate:.1f}%</div>
      <div class="statbar">{t_bar or '<div class="s-run">无数据</div>'}</div>
      <div style="margin-top:18px;color:#94a3b8;font-size:12px">权限审批弹窗次数</div>
      <div style="font-size:22px;font-weight:600;color:#a78bfa;margin-top:4px">{d['approvals']}</div>
    </div>
  </div>

  <!-- 工具排行 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#22d3ee"></span>工具调用排行 Top 15</h2>
    <div class="desc">按调用次数排序，柱长 = 次数；右侧文字 = 总耗时 + 平均耗时</div>
    {tools_html or '<div class="empty">暂无工具调用</div>'}
  </div>

  <!-- 项目分布 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#34d399"></span>按工作目录（项目）耗时</h2>
    <div class="desc">柱长 = 该目录下累计等待时长</div>
    {cwd_html or '<div class="empty">暂无数据</div>'}
  </div>

  <!-- 最长等待 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#f59e0b"></span>最长等待 Top 10</h2>
    <div class="desc">单轮等待时间最长的提问 —— 鼠标悬停查看完整内容</div>
    <table>
      <thead>
        <tr>
          <th style="width:120px">时间</th>
          <th style="width:120px">等待时长</th>
          <th>提问内容</th>
          <th style="width:200px">工作目录</th>
        </tr>
      </thead>
      <tbody>{"".join(longest_rows) or '<tr><td colspan="4" class="empty">暂无数据</td></tr>'}</tbody>
    </table>
  </div>

  <!-- 最慢工具 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#f43f5e"></span>最慢工具调用 Top 10</h2>
    <div class="desc">单次耗时最长的工具调用 —— 鼠标悬停查看完整入参</div>
    <table>
      <thead>
        <tr>
          <th style="width:160px">工具</th>
          <th style="width:120px">耗时</th>
          <th>入参预览</th>
          <th style="width:100px">会话</th>
        </tr>
      </thead>
      <tbody>{"".join(slowest_rows) or '<tr><td colspan="4" class="empty">暂无数据</td></tr>'}</tbody>
    </table>
  </div>

  <!-- 会话 -->
  <div class="section">
    <h2><span class="icon" style="--accent:#a78bfa"></span>会话详情</h2>
    <div class="desc">按开始时间倒序，共 {d['sessions']} 个会话</div>
    <table>
      <thead>
        <tr>
          <th style="width:90px">会话</th>
          <th style="width:140px">开始时间</th>
          <th style="width:80px">提问</th>
          <th style="width:80px">工具</th>
          <th style="width:140px">累计等待</th>
          <th>工作目录</th>
        </tr>
      </thead>
      <tbody>{"".join(sess_rows) or '<tr><td colspan="6" class="empty">暂无会话</td></tr>'}</tbody>
    </table>
  </div>

  <div class="footer">
    数据来源：{escape(str(get_db_path()))} · track.py 自动采集
    · 报告由 report.py 离线生成（零依赖、无 CDN）
  </div>

</div>
</body>
</html>
"""
    return html


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="生成 Claude 用时分析 HTML 报告")
    ap.add_argument("-o", "--output", default="report.html",
                    help="HTML 输出路径（默认 ./report.html）")
    ap.add_argument("--db", default=None, help="覆盖数据库路径")
    args = ap.parse_args()

    db_path = Path(args.db) if args.db else get_db_path()
    if not db_path.exists():
        print(f"数据库不存在：{db_path}", file=sys.stderr)
        print("提示：先用 install.py 安装 hook 并产生几次对话再运行。", file=sys.stderr)
        return 1

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        data = fetch(conn)
    finally:
        conn.close()

    html = render(data)
    out = Path(args.output)
    out.write_text(html, encoding="utf-8")
    print(f"已生成报告：{out.resolve()}")
    print(f"  · {data['p_total']} 个提问 / {data['t_total']} 次工具调用 / "
          f"{data['sessions']} 个会话")
    print(f"  · 总等待 {fmt_duration(data['wait_total'])} · "
          f"平均 {fmt_duration(data['wait_avg'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
