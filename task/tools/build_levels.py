#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把关卡表 levels.csv 转成 src/level_data.js，按跳跃解析式预检可达性，并画参考图。

在仓库根目录运行：

    python task/tools/build_levels.py

默认只读关卡表：把 --csv 指向的 levels.csv 校验、预检后转成 src/level_data.js 与参考图，
不会改写 levels.csv，所以改完 CSV 再跑不会丢改动。

可选参数：

    --csv PATH        关卡表路径（默认 task/02-inputs/levels.csv）
    --out-js PATH     页面数据输出路径（默认 task/03-reference/src/level_data.js）
    --out-svg PATH    参考图输出路径（默认 task/02-inputs/参考图-关卡.svg）
    --write-csv       先用脚本内嵌的关卡设计表重写 --csv 指向的关卡表，再从它读回转换
                      （只在要恢复默认关卡表时才加这个开关）

输出不含随机数与时间戳，可复跑且逐字节稳定。预检不通过时以非零码退出。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # 仓库根目录（其下有 task/）
TASK = ROOT / "task"

# ---- 舞台与跳跃解析式（与 src/game.js 的同名常量一致）----
STAGE_W, STAGE_H = 1120, 560
PLAYER_W, PLAYER_H = 28, 40
RUN_SPEED = 300.0
GRAVITY = 2400.0
JUMP_V = 700.0
APEX = JUMP_V ** 2 / (2 * GRAVITY)  # 单跳高度 v² ÷ 2g
RANGE = RUN_SPEED * (2 * JUMP_V / GRAVITY)  # 单跳水平射程
EPS = 1e-9

FIELDS = ["level", "kind", "id", "x", "y", "w", "h", "param"]
KINDS = {"name", "plat", "wall", "spawn", "core", "spike", "spring", "portal", "gate"}

# ---- 关卡设计表（level, kind, id, x, y, w, h, param）----
# 行序即设计路线顺序；kind=plat 的相邻两行是要预检的“相邻平台”。
LEVEL_TABLE = [
    # 第 1 关 · 蹬壁登高：贴墙蹬跳。两面墙夹出烟囱，翻过墙顶才能到右半边。
    (1, "name", "name-1", 0, 0, 0, 0, "蹬壁登高"),
    (1, "plat", "plat-1a", 20, 500, 300, 60, ""),
    (1, "plat", "plat-1b", 356, 500, 300, 60, ""),
    (1, "plat", "plat-1c", 700, 420, 400, 140, ""),
    (1, "wall", "wall-1a", 320, 150, 36, 410, ""),
    (1, "wall", "wall-1b", 216, 60, 36, 380, ""),
    (1, "spawn", "spawn-1", 60, 460, PLAYER_W, PLAYER_H, ""),
    (1, "core", "core-1a", 150, 470, 20, 20, ""),
    (1, "core", "core-1b", 276, 240, 20, 20, ""),
    (1, "core", "core-1c", 324, 128, 20, 20, ""),
    (1, "spike", "spike-1a", 500, 490, 60, 10, "up"),
    (1, "gate", "gate-1", 1040, 372, 40, 48, ""),
    # 第 2 关 · 疾冲越涧：冲刺。两道涧的间隙都在单跳射程内、高度差都在单跳高度内，
    # 但只有“起跳 + 顶点冲刺”才够得着对岸。
    (2, "name", "name-2", 0, 0, 0, 0, "疾冲越涧"),
    (2, "plat", "plat-2a", 20, 500, 260, 60, ""),
    (2, "plat", "plat-2b", 430, 415, 240, 145, ""),
    (2, "plat", "plat-2c", 820, 330, 280, 230, ""),
    (2, "spawn", "spawn-2", 50, 460, PLAYER_W, PLAYER_H, ""),
    (2, "core", "core-2a", 150, 470, 20, 20, ""),
    (2, "core", "core-2b", 480, 385, 20, 20, ""),
    (2, "core", "core-2c", 540, 210, 20, 20, ""),
    (2, "spring", "spring-2a", 526, 405, 48, 10, ""),
    (2, "spike", "spike-2a", 940, 320, 60, 10, "up"),
    (2, "gate", "gate-2", 1040, 282, 40, 48, ""),
    # 第 3 关 · 双门回环：传送门对。整面墙把舞台劈成两半，一对门来回各走一次。
    (3, "name", "name-3", 0, 0, 0, 0, "双门回环"),
    (3, "plat", "plat-3a", 20, 500, 400, 60, ""),
    (3, "plat", "plat-3b", 460, 420, 640, 140, ""),
    (3, "plat", "plat-3c", 900, 340, 200, 80, ""),
    (3, "wall", "wall-3a", 420, 0, 40, 560, ""),
    (3, "spawn", "spawn-3", 200, 460, PLAYER_W, PLAYER_H, ""),
    (3, "core", "core-3a", 150, 470, 20, 20, ""),
    (3, "core", "core-3b", 980, 310, 20, 20, ""),
    (3, "core", "core-3c", 712, 200, 20, 20, ""),
    (3, "portal", "portal-3a", 250, 460, PLAYER_W, PLAYER_H, "portal-3b"),
    (3, "portal", "portal-3b", 480, 330, PLAYER_W, PLAYER_H, "portal-3a"),
    (3, "spring", "spring-3a", 700, 410, 48, 10, ""),
    (3, "spike", "spike-3a", 1040, 330, 60, 10, "up"),
    (3, "gate", "gate-3", 40, 452, 40, 48, ""),
]

# 参考图配色（与成品同一套自拟色，不取自任何外部素材）
C_BG = "#0e1719"
C_PANEL = "#12222a"
C_PLAT = "#2f5d62"
C_WALL = "#24474d"
C_SPIKE = "#ff5d73"
C_SPRING = "#ffb347"
C_PORTAL_A = "#8f7bff"
C_PORTAL_B = "#4fc3f7"
C_CORE = "#7df0c8"
C_GATE = "#4a5f63"  # 与成品 stage.css 的终点门未开启色一致
C_SPAWN = "#e6f2ef"
C_TEXT = "#e6f2ef"
C_MUTED = "#9db8b4"
C_LINE = "#2f5d62"


def write_csv(path: Path) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(FIELDS)
    for row in LEVEL_TABLE:
        writer.writerow(list(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


def read_levels(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != FIELDS:
        raise SystemExit("关卡表表头必须是 %s，实际是 %s" % (",".join(FIELDS), ",".join(reader.fieldnames or [])))
    by_level: dict[int, dict] = {}
    seen_ids: set[str] = set()
    for row in reader:
        level = int(row["level"])
        kind = row["kind"]
        if kind not in KINDS:
            raise SystemExit("未知 kind：%s（行 %s）" % (kind, row["id"]))
        item = {
            "kind": kind,
            "id": row["id"],
            "x": int(row["x"]),
            "y": int(row["y"]),
            "w": int(row["w"]),
            "h": int(row["h"]),
            "param": row["param"],
        }
        if item["id"] in seen_ids:
            raise SystemExit("id 重复：%s" % item["id"])
        seen_ids.add(item["id"])
        if kind == "name":
            if level in by_level:
                raise SystemExit("第 %d 关的 name 行必须排在最前" % level)
            by_level[level] = {"level": level, "name": row["param"], "spawn": None, "items": []}
            continue
        if level not in by_level:
            raise SystemExit("第 %d 关缺少 name 行" % level)
        if kind == "spawn":
            by_level[level]["spawn"] = {k: item[k] for k in ("id", "x", "y", "w", "h")}
        else:
            by_level[level]["items"].append(item)
    return [by_level[k] for k in sorted(by_level)]


def validate(levels: list[dict]) -> list[str]:
    problems: list[str] = []
    for lv in levels:
        tag = "第 %d 关" % lv["level"]
        items = lv["items"]
        if lv["spawn"] is None:
            problems.append("%s 缺少出生点" % tag)
        gates = [it for it in items if it["kind"] == "gate"]
        cores = [it for it in items if it["kind"] == "core"]
        if len(gates) != 1:
            problems.append("%s 终点门应恰好 1 个，实际 %d 个" % (tag, len(gates)))
        if not cores:
            problems.append("%s 没有能量核" % tag)
        for it in items:
            if it["w"] <= 0 or it["h"] <= 0:
                problems.append("%s 的 %s 宽高必须为正" % (tag, it["id"]))
            if it["x"] < 0 or it["y"] < 0 or it["x"] + it["w"] > STAGE_W or it["y"] + it["h"] > STAGE_H:
                problems.append("%s 的 %s 超出舞台 %d×%d" % (tag, it["id"], STAGE_W, STAGE_H))
        portals = {it["id"]: it for it in items if it["kind"] == "portal"}
        for pid, portal in portals.items():
            mate = portal["param"]
            if mate not in portals:
                problems.append("%s 的传送门 %s 没有配对门（param=%s）" % (tag, pid, mate))
            elif portals[mate]["param"] != pid:
                problems.append("%s 的传送门 %s 与 %s 不是互指的一对" % (tag, pid, mate))
    return problems


def precheck(levels: list[dict]) -> tuple[list[str], list[dict]]:
    """可达性预检：每关相邻平台的水平间隙不超过单跳水平射程、高度差不超过单跳高度。"""
    problems: list[str] = []
    stats: list[dict] = []
    for lv in levels:
        plats = [it for it in lv["items"] if it["kind"] == "plat"]
        max_gap = 0.0
        max_dy = 0.0
        pairs = 0
        for a, b in zip(plats, plats[1:]):
            gap = max(0.0, b["x"] - (a["x"] + a["w"]))
            dy = abs(b["y"] - a["y"])
            pairs += 1
            max_gap = max(max_gap, gap)
            max_dy = max(max_dy, dy)
            if gap > RANGE + EPS:
                problems.append(
                    "第 %d 关 %s→%s 水平间隙 %.2f px 超过单跳水平射程 %.2f px"
                    % (lv["level"], a["id"], b["id"], gap, RANGE)
                )
            if dy > APEX + EPS:
                problems.append(
                    "第 %d 关 %s→%s 高度差 %.2f px 超过单跳高度 %.2f px"
                    % (lv["level"], a["id"], b["id"], dy, APEX)
                )
        stats.append(
            {
                "level": lv["level"],
                "name": lv["name"],
                "platforms": len(plats),
                "pairs": pairs,
                "maxGap": round(max_gap, 4),
                "maxRise": round(max_dy, 4),
            }
        )
    return problems, stats


def build_js(levels: list[dict], stats: list[dict]) -> str:
    meta = {
        "stage": {"w": STAGE_W, "h": STAGE_H},
        "player": {"w": PLAYER_W, "h": PLAYER_H},
        "precheck": {
            "run": RUN_SPEED,
            "gravity": GRAVITY,
            "jump": JUMP_V,
            "apex": round(APEX, 6),
            "range": round(RANGE, 6),
            "pairs": stats,
        },
        "generatedBy": "task/tools/build_levels.py",
    }
    body = json.dumps(levels, ensure_ascii=False, indent=2)
    meta_body = json.dumps(meta, ensure_ascii=False, indent=2)
    return (
        "/* 本文件由 task/tools/build_levels.py 生成，请勿手改。 */\n"
        "window.LEAP_LEVELS = " + body + ";\n"
        "window.LEAP_META = " + meta_body + ";\n"
    )


def esc(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def draw_level(lv: dict) -> str:
    out: list[str] = []
    for it in lv["items"]:
        x, y, w, h = it["x"], it["y"], it["w"], it["h"]
        kind = it["kind"]
        if kind == "plat":
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="4" fill="%s"/>' % (x, y, w, h, C_PLAT))
        elif kind == "wall":
            out.append('<rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>' % (x, y, w, h, C_WALL))
            out.append(
                '<rect x="%d" y="%d" width="%d" height="%d" fill="none" stroke="%s" stroke-width="2"/>'
                % (x + 1, y + 1, w - 2, h - 2, C_LINE)
            )
        elif kind == "spike":
            teeth = max(1, w // 12)
            step = w / teeth
            pts = []
            for i in range(teeth):
                x0 = x + i * step
                pts.append("%0.2f,%d" % (x0, y + h))
                pts.append("%0.2f,%d" % (x0 + step / 2, y))
                pts.append("%0.2f,%d" % (x0 + step, y + h))
            out.append('<polygon points="%s" fill="%s"/>' % (" ".join(pts), C_SPIKE))
        elif kind == "spring":
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="3" fill="%s"/>' % (x, y, w, h, C_SPRING))
        elif kind == "portal":
            color = C_PORTAL_A if it["id"].endswith("a") else C_PORTAL_B
            cx, cy = x + w / 2, y + h / 2
            out.append(
                '<ellipse cx="%0.1f" cy="%0.1f" rx="%0.1f" ry="%0.1f" fill="none" stroke="%s" stroke-width="5"/>'
                % (cx, cy, w / 2 - 3, h / 2 - 3, color)
            )
            out.append(
                '<ellipse cx="%0.1f" cy="%0.1f" rx="%0.1f" ry="%0.1f" fill="%s" fill-opacity="0.25"/>'
                % (cx, cy, w / 2 - 9, h / 2 - 9, color)
            )
        elif kind == "core":
            cx, cy = x + w / 2, y + h / 2
            r = w / 2
            out.append(
                '<polygon points="%0.1f,%0.1f %0.1f,%0.1f %0.1f,%0.1f %0.1f,%0.1f" fill="%s"/>'
                % (cx, cy - r, cx + r, cy, cx, cy + r, cx - r, cy, C_CORE)
            )
        elif kind == "gate":
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="6" fill="none" stroke="%s" stroke-width="5"/>' % (x, y, w, h, C_GATE))
            out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="3" fill="%s" fill-opacity="0.3"/>' % (x + 8, y + 8, w - 16, h - 8, C_GATE))
    sp = lv["spawn"]
    if sp:
        out.append(
            '<circle cx="%0.1f" cy="%0.1f" r="9" fill="none" stroke="%s" stroke-width="3"/>'
            % (sp["x"] + sp["w"] / 2, sp["y"] + sp["h"] / 2, C_SPAWN)
        )
        out.append(
            '<text x="%0.1f" y="%0.1f" font-size="20" fill="%s" text-anchor="middle">起点</text>'
            % (sp["x"] + sp["w"] / 2, sp["y"] - 12, C_SPAWN)
        )
    return "\n".join(out)


def build_svg(levels: list[dict], stats: list[dict]) -> str:
    pad = 24
    panel_w = STAGE_W * 0.5
    panel_h = STAGE_H * 0.5
    block_h = panel_h + 74
    width = int(panel_w + pad * 2)
    height = int(110 + block_h * len(levels) + 74)
    parts: list[str] = []
    parts.append('<?xml version="1.0" encoding="UTF-8"?>')
    parts.append(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
        'font-family="system-ui, -apple-system, \'Segoe UI\', \'PingFang SC\', \'Microsoft YaHei\', sans-serif">'
        % (width, height, width, height)
    )
    parts.append('<rect width="%d" height="%d" fill="%s"/>' % (width, height, C_BG))
    parts.append(
        '<text x="%d" y="38" font-size="20" fill="%s">平台跳跃 · Visual Coding 网页游戏 · 专家 · 关卡参考图</text>'
        % (pad, C_TEXT)
    )
    parts.append(
        '<text x="%d" y="62" font-size="12" fill="%s">舞台 %d×%d · 单跳射程 %.0f px · 单跳高度 %.2f px · 由 tools/build_levels.py 绘制</text>'
        % (pad, C_MUTED, STAGE_W, STAGE_H, RANGE, APEX)
    )
    for i, lv in enumerate(levels):
        top = 86 + i * block_h
        stat = stats[i]
        parts.append(
            '<text x="%d" y="%d" font-size="16" fill="%s">第 %d 关 · %s</text>'
            % (pad, top + 18, C_TEXT, lv["level"], esc(lv["name"]))
        )
        parts.append(
            '<text x="%d" y="%d" font-size="12" fill="%s">预检：%d 块平台、%d 对相邻平台，最大间隙 %.0f px（≤ %.0f），最大高度差 %.0f px（≤ %.2f）</text>'
            % (pad, top + 38, C_MUTED, stat["platforms"], stat["pairs"], stat["maxGap"], RANGE, stat["maxRise"], APEX)
        )
        parts.append('<g transform="translate(%d,%d) scale(0.5)">' % (pad, top + 50))
        parts.append('<rect width="%d" height="%d" fill="%s" stroke="%s" stroke-width="2"/>' % (STAGE_W, STAGE_H, C_PANEL, C_LINE))
        parts.append(draw_level(lv))
        parts.append("</g>")
    legend_y = 86 + len(levels) * block_h + 26
    legend = [
        ("平台", C_PLAT),
        ("墙", C_WALL),
        ("尖刺", C_SPIKE),
        ("弹簧板", C_SPRING),
        ("传送门 A", C_PORTAL_A),
        ("传送门 B", C_PORTAL_B),
        ("能量核", C_CORE),
        ("终点门（未开启）", C_GATE),
    ]
    x = pad
    for label, color in legend:
        parts.append('<rect x="%d" y="%d" width="14" height="14" rx="3" fill="%s"/>' % (x, legend_y - 11, color))
        parts.append('<text x="%d" y="%d" font-size="12" fill="%s">%s</text>' % (x + 20, legend_y, C_TEXT, label))
        x += 28 + len(label) * 13
    parts.append(
        '<text x="%d" y="%d" font-size="12" fill="%s">圆圈为出生点；坐标单位为舞台像素，y 轴向下；配色与成品 stage.css 一致。</text>'
        % (pad, legend_y + 24, C_MUTED)
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="把关卡表转成页面数据与参考图，并预检可达性")
    parser.add_argument("--csv", default=str(TASK / "02-inputs" / "levels.csv"))
    parser.add_argument("--out-js", default=str(TASK / "03-reference" / "src" / "level_data.js"))
    parser.add_argument("--out-svg", default=str(TASK / "02-inputs" / "参考图-关卡.svg"))
    parser.add_argument("--write-csv", action="store_true",
                        help="先用脚本内嵌的关卡设计表重写关卡表，再从它读回转换")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    js_path = Path(args.out_js)
    svg_path = Path(args.out_svg)

    if args.write_csv:
        write_csv(csv_path)
    if not csv_path.exists():
        print("找不到关卡表：%s（要恢复默认关卡表请加 --write-csv）" % csv_path)
        return 2

    levels = read_levels(csv_path)
    problems = validate(levels)
    pre_problems, stats = precheck(levels)
    problems.extend(pre_problems)
    if problems:
        print("预检未通过：")
        for line in problems:
            print("  - " + line)
        return 1

    js_path.parent.mkdir(parents=True, exist_ok=True)
    js_path.write_text(build_js(levels, stats), encoding="utf-8", newline="")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(build_svg(levels, stats), encoding="utf-8", newline="")

    print("关卡表：%s" % csv_path)
    print("页面数据：%s" % js_path)
    print("参考图：%s" % svg_path)
    print("预检通过：单跳水平射程 %.2f px，单跳高度 %.4f px" % (RANGE, APEX))
    for stat in stats:
        print(
            "  第 %d 关 %s：%d 块平台，最大间隙 %.2f px，最大高度差 %.2f px"
            % (stat["level"], stat["name"], stat["platforms"], stat["maxGap"], stat["maxRise"])
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
