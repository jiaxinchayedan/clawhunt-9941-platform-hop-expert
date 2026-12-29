#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""04-rubric/check.py —— 逐条自动判定。

用法（仓库根目录）：
    python task/04-rubric/check.py
用法（task/ 目录）：
    python 04-rubric/check.py
可选：
    --shots DIR   把关键状态截图写入 DIR（不传则只计数不落盘）

退出码：0 全部通过；1 结构检查或判据未全部通过；2 缺少 Playwright，无法判定。
输出只含相对路径（唯一一处绝对路径是首行的仓库根），因此仓库根与干净副本的输出
逐字节一致、只差根路径一行。计时类断言一律走 window.__LEAP_STEP__ 步进接口，
实时只断言能量核计数、胜负与关卡状态。
"""
from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import http.server
import io
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TASK = ROOT / "task"
REF = TASK / "03-reference"
PAGE = REF / "index.html"

CRITERIA = ["V1", "V2", "V3", "F1", "F2", "F3", "F4", "F5", "Q1", "Q2", "Q3"]
# 合同写死的物理量：判据断言直接钉这些值，不跟着成品暴露的常量走。
CONTRACT = {
    "gravity": 2400.0,
    "jump": 700.0,
    "wallJump": 560.0,
    "dashSpeed": 480.0,
    "dashTime": 0.15,
    "spring": -900.0,
    "wallSlideMax": 120.0,
}
DT = 1 / 60
GROUP_OF = {"V1": "视觉", "V2": "视觉", "V3": "视觉",
            "F1": "功能", "F2": "功能", "F3": "功能", "F4": "功能", "F5": "功能",
            "Q1": "定量", "Q2": "定量", "Q3": "定量"}
GROUP_COUNT = {"视觉": 3, "功能": 5, "定量": 3}

CONTRACT_FILES = [
    "01-brief/需求原文.md",
    "02-inputs/levels.csv",
    "02-inputs/参考图-关卡.svg",
    "03-reference/index.html",
    "03-reference/src/level_data.js",
    "03-reference/src/game.js",
    "03-reference/assets/stage.css",
    "03-reference/README.md",
    "04-rubric/rubric.md",
    "04-rubric/check.py",
    "05-licenses/来源与授权.md",
    "tools/build_levels.py",
]

IGNORE_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
IGNORE_SUFFIXES = (".pyc", ".pyo", ".bak", ".swp", ".swo", ".orig", ".rej", "~")

DOM_JS = """() => {
  const stage = document.getElementById('stage');
  const s = stage.getBoundingClientRect();
  const count = sel => document.querySelectorAll(sel).length;
  const rects = Array.from(stage.querySelectorAll('.plat, .wall')).map(e => {
    const r = e.getBoundingClientRect();
    return {id: e.getAttribute('data-id'), x: r.left - s.left, y: r.top - s.top, w: r.width, h: r.height};
  });
  const bgUrl = Array.from(stage.querySelectorAll('*'))
    .map(e => getComputedStyle(e).backgroundImage)
    .filter(v => v && v.indexOf('url(') >= 0).length;
  const refs = Array.from(document.querySelectorAll('script[src], link[href], img[src]'))
    .map(e => e.getAttribute('src') || e.getAttribute('href'));
  const badRefs = refs.filter(u => !(u.startsWith('data:') || (u.indexOf('://') < 0 && !u.startsWith('//')))).length;
  const p = document.getElementById('player').getBoundingClientRect();
  return {
    rects: rects,
    spike: count('#stage .spike'), spring: count('#stage .spring'), portal: count('#stage .portal'),
    core: count('#stage .core'), gate: count('#stage .gate'),
    portalA: count('#stage .portal.portal-a'), portalB: count('#stage .portal.portal-b'),
    gateOpen: count('#stage .gate.open'), coreTaken: count('#stage .core.taken'),
    img: count('img, canvas, video, svg image'), bgUrl: bgUrl, refs: refs.length, badRefs: badRefs,
    player: {x: p.left - s.left, y: p.top - s.top, w: p.width, h: p.height}
  };
}"""


# ---------------------------------------------------------------- 通用工具

def rects_overlap(a, b):
    return (a["x"] < b["x"] + b["w"] and a["x"] + a["w"] > b["x"]
            and a["y"] < b["y"] + b["h"] and a["y"] + a["h"] > b["y"])


def box_distance(a, b):
    dx = max(b["x"] - (a["x"] + a["w"]), a["x"] - (b["x"] + b["w"]), 0)
    dy = max(b["y"] - (a["y"] + a["h"]), a["y"] - (b["y"] + b["h"]), 0)
    return (dx * dx + dy * dy) ** 0.5


def fmt_box(b):
    return "(%.1f,%.1f,%.1f,%.1f)" % (b["x"], b["y"], b["w"], b["h"])


def list_files(base: Path):
    out = []
    if not base.is_dir():
        return out
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if any(part == "__pycache__" for part in rel.parts):
            continue
        if path.name in IGNORE_NAMES or path.name.endswith(IGNORE_SUFFIXES):
            continue
        out.append(rel.as_posix())
    return out


def parse_rubric(text):
    groups = {"视觉": [], "功能": [], "定量": []}
    group = None
    current = None
    for line in text.splitlines():
        m = re.match(r"^##\s+(视觉|功能|定量)\s*$", line)
        if m:
            group = m.group(1)
            current = None
            continue
        m = re.match(r"^###\s+([VFQ]\d+)\s+(.+?)\s+·\s+((?:R\d+\s*)+)$", line)
        if m and group:
            current = {"id": m.group(1), "title": m.group(2),
                       "r": re.findall(r"R\d+", m.group(3)), "cond": None, "assert": None}
            groups[group].append(current)
            continue
        if current is not None:
            m = re.match(r"^-\s+达标条件：(.+)$", line)
            if m:
                current["cond"] = m.group(1).strip()
            m = re.match(r"^-\s+断言：`crit_([a-z0-9]+)\(\)`$", line)
            if m:
                current["assert"] = m.group(1)
    return groups


def load_level_data():
    text = (REF / "src" / "level_data.js").read_text(encoding="utf-8")
    m = re.search(r"window\.LEAP_LEVELS\s*=\s*(\[.*?\]);\s*\nwindow\.LEAP_META\s*=\s*(\{.*?\});\s*$",
                  text, re.S)
    if not m:
        raise SystemExit("无法解析 src/level_data.js")
    return json.loads(m.group(1)), json.loads(m.group(2))


CURRENT = {"cid": None}


class Check:
    def __init__(self, cid, title):
        self.cid = cid
        self.title = title
        self.rows = []

    def add(self, label, ok, measured=""):
        CURRENT["cid"] = self.cid
        self.rows.append((label, bool(ok), measured))

    @property
    def ok(self):
        return bool(self.rows) and all(row[1] for row in self.rows)


# ---------------------------------------------------------------- 结构检查

def structure_checks():
    rows = []

    def add(sid, title, ok, measured):
        rows.append((sid, title, bool(ok), measured))

    dirs = ["01-brief", "02-inputs", "03-reference", "04-rubric", "05-licenses", "tools"]
    present = [d for d in dirs if (TASK / d).is_dir()]
    add("S1", "四个部分与授权、工具目录齐全", len(present) == len(dirs), "实测=%s" % ",".join(present))

    missing = [f for f in CONTRACT_FILES if not (TASK / f).is_file()]
    ga = ROOT / ".gitattributes"
    if not ga.is_file():
        missing.append(".gitattributes")
    add("S2", "合同点名的文件齐全", not missing,
        "文件=%d 缺=%s" % (len(CONTRACT_FILES) + 1, ",".join(missing) if missing else "无"))

    brief_path = TASK / "01-brief" / "需求原文.md"
    brief = brief_path.read_text(encoding="utf-8") if brief_path.is_file() else ""
    rs = re.findall(r"^###\s+(R\d+)\s+\S", brief, re.M)
    expect_r = ["R%d" % i for i in range(1, 10)]
    add("S3", "需求原文含 R1–R9 且编号连续", rs == expect_r, "实测=%s" % ",".join(rs))

    rubric_path = TASK / "04-rubric" / "rubric.md"
    rubric = parse_rubric(rubric_path.read_text(encoding="utf-8")) if rubric_path.is_file() else {
        "视觉": [], "功能": [], "定量": []}
    counts = {g: len(v) for g, v in rubric.items()}
    add("S4", "rubric.md 分视觉 3 条、功能 5 条、定量 3 条",
        all(counts.get(g, -1) == n for g, n in GROUP_COUNT.items()),
        "实测=视觉%d 功能%d 定量%d" % (counts.get("视觉", 0), counts.get("功能", 0), counts.get("定量", 0)))

    covered = set()
    items = [it for g in ("视觉", "功能", "定量") for it in rubric.get(g, [])]
    for it in items:
        covered.update(it["r"])
    missing_r = [r for r in expect_r if r not in covered]
    extra_r = sorted(covered - set(expect_r))
    cond_ok = all(it["cond"] for it in items)
    assert_ok = all(it["assert"] == it["id"].lower() for it in items)
    add("S5", "R1–R9 与 rubric 判据双向覆盖，每条判据有达标条件与断言",
        not missing_r and not extra_r and cond_ok and assert_ok and len(items) == len(CRITERIA),
        "判据=%d 缺R=%s 多余R=%s 达标条件=%s 断言=%s"
        % (len(items), ",".join(missing_r) if missing_r else "无",
           ",".join(extra_r) if extra_r else "无", "齐" if cond_ok else "缺", "齐" if assert_ok else "缺"))

    lic_path = TASK / "05-licenses" / "来源与授权.md"
    lic = lic_path.read_text(encoding="utf-8") if lic_path.is_file() else ""
    entries = []
    for base in ("02-inputs", "03-reference"):
        for rel in list_files(TASK / base):
            entries.append("%s/%s" % (base, rel))
    lic_rows = []
    for ln in lic.splitlines():
        if ln.startswith("|"):
            lic_rows.append([cell.strip() for cell in ln.strip().strip("|").split("|")])
    bad = []
    for entry in entries:
        matched = [cells for cells in lic_rows if cells and cells[0] == "`%s`" % entry]
        if len(matched) != 1:
            bad.append(entry)
            continue
        m = re.search(r"`([0-9a-f]{64})`", matched[0][-1])
        digest = hashlib.sha256((TASK / entry).read_bytes()).hexdigest()
        if not m or m.group(1) != digest:
            bad.append(entry)
    add("S6", "02-inputs 与 03-reference 下每个文件都在来源与授权.md 里且 sha256 一致",
        not bad and len(entries) > 0,
        "文件=%d 不符=%s" % (len(entries), ",".join(bad) if bad else "无"))

    topic = {}
    for key in ("场景", "题型", "难度"):
        m = re.search(r"^-\s+%s：(.+)$" % key, brief, re.M)
        topic[key] = m.group(1).strip() if m else ""
    html = (REF / "index.html").read_text(encoding="utf-8") if PAGE.is_file() else ""
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    title = m.group(1).strip() if m else ""
    expect_title = " · ".join([topic["场景"], topic["题型"], topic["难度"]])
    add("S7", "需求原文选题段与页面标题的场景、题型、难度三处吻合",
        all(topic.values()) and title == expect_title,
        "标题=%s｜场景=%s 题型=%s 难度=%s" % (title, topic["场景"], topic["题型"], topic["难度"]))

    ga_text = ga.read_text(encoding="utf-8").strip() if ga.is_file() else ""
    add("S8", "repo/.gitattributes 为 * text=auto eol=lf", ga_text == "* text=auto eol=lf",
        "实测=%s" % ga_text.replace("\n", "\\n"))

    refs = re.findall(r"(?:src|href)\s*=\s*[\"']([^\"']+)[\"']", html)
    bad_refs = [u for u in refs if not (u.startswith("data:") or ("://" not in u and not u.startswith("//")))]
    has_icon = 'rel="icon"' in html and 'href="data:,"' in html
    add("S9", "index.html 无外链引用且带 data: 图标", not bad_refs and has_icon,
        "引用=%d 外链=%d 图标=%s" % (len(refs), len(bad_refs), "有" if has_icon else "无"))

    missing_fn = [cid for cid in CRITERIA if not callable(globals().get("crit_" + cid.lower()))]
    add("S10", "rubric.md 每条判据在 check.py 里都有对应断言函数", not missing_fn,
        "判据=%d 缺函数=%s" % (len(CRITERIA), ",".join(missing_fn) if missing_fn else "无"))

    return rows, expect_title


# ---------------------------------------------------------------- 浏览器侧

class Monitor:
    def __init__(self, page):
        self.errors = []
        self.requests = []
        page.on("console", self._console)
        page.on("pageerror", self._pageerror)
        page.on("request", self._request)

    def _console(self, msg):
        if msg.type == "error":
            self.errors.append("console:" + msg.text)

    def _pageerror(self, exc):
        self.errors.append("pageerror:" + str(exc))

    def _request(self, req):
        self.requests.append(req.url)

    def external(self, prefixes):
        return [u for u in self.requests if not u.startswith(prefixes)]


class Bot:
    """发真实 keydown / keyup，并用步进接口推进逻辑帧。"""

    def __init__(self, page):
        self.page = page
        self.held = set()

    def state(self):
        return self.page.evaluate("() => window.__LEAP_STATE__")

    def step(self, n=1):
        return self.page.evaluate("(n) => window.__LEAP_STEP__(n)", n)

    def press(self, key):
        if key not in self.held:
            self.page.keyboard.down(key)
            self.held.add(key)

    def release(self, key):
        if key in self.held:
            self.page.keyboard.up(key)
            self.held.discard(key)

    def set_keys(self, keys):
        keys = set(keys)
        for key in list(self.held - keys):
            self.release(key)
        for key in keys:
            self.press(key)

    def tap(self, key):
        self.press(key)
        st = self.step(1)
        self.release(key)
        return st

    def run_until(self, cond, max_frames=600, keys=None):
        if keys is not None:
            self.set_keys(keys)
        for _ in range(max_frames):
            st = self.state()
            if cond(st):
                return st
            self.step(1)
        raise AssertionError("run_until 超时（%d 帧）" % max_frames)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


def start_server(directory):
    handler = functools.partial(QuietHandler, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def open_page(browser, url, width, height):
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    monitor = Monitor(page)
    page.goto(url)
    page.wait_for_timeout(150)
    return page, monitor


def norm_box(b):
    return {"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]}


def measure_hud(page, vw, vh):
    hud = norm_box(page.locator("#hud").bounding_box())
    stage = norm_box(page.locator("#stage").bounding_box())
    cores_box = norm_box(page.locator("#hud-cores").bounding_box())
    text = page.locator("#hud-cores").text_content()
    st = page.evaluate("() => window.__LEAP_STATE__")
    collected = st["cores"]["collected"]
    inside_view = all(
        b["x"] >= 0 and b["y"] >= 0 and b["x"] + b["w"] <= vw and b["y"] + b["h"] <= vh
        for b in (hud, stage)
    )
    disjoint = not (hud["x"] < stage["x"] + stage["w"] and hud["x"] + hud["w"] > stage["x"]
                    and hud["y"] < stage["y"] + stage["h"] and hud["y"] + hud["h"] > stage["y"])
    inside_hud = (cores_box["x"] >= hud["x"] - 0.01 and cores_box["y"] >= hud["y"] - 0.01
                  and cores_box["x"] + cores_box["w"] <= hud["x"] + hud["w"] + 0.01
                  and cores_box["y"] + cores_box["h"] <= hud["y"] + hud["h"] + 0.01)
    return {
        "hud": hud, "stage": stage, "cores": cores_box, "text": text, "collected": collected,
        "inside_view": inside_view, "disjoint": disjoint, "inside_hud": inside_hud,
        "text_ok": text == str(collected), "gap": stage["y"] - (hud["y"] + hud["h"]),
    }


# ---------------------------------------------------------------- 判据断言

def crit_v1(C, part, m, expect_collected=None, realtime=False):
    """视觉 1：关卡与状态栏同屏、包围盒互不相交、能量核计数文本等于快照且落在状态栏内。

    realtime=True 时只断言能量核计数（实时只断言计数、胜负与关卡状态）。
    """
    text_label = "%s：能量核计数文本等于快照已收集数量" % part
    if not realtime:
        text_label += "且完全落在状态栏内"
    collected_ok = True if expect_collected is None else (m["collected"] == expect_collected)
    measured = "文本=%s 快照=%d" % (m["text"], m["collected"])
    if not realtime:
        measured += " cores=%s hud=%s" % (fmt_box(m["cores"]), fmt_box(m["hud"]))
    C["V1"].add(text_label,
                m["text_ok"] and collected_ok and (realtime or m["inside_hud"]), measured)
    if realtime:
        return
    C["V1"].add("%s：关卡与状态栏同屏可见且两者包围盒互不相交" % part,
                m["inside_view"] and m["disjoint"],
                "hud=%s stage=%s 竖直间隙=%.1f" % (fmt_box(m["hud"]), fmt_box(m["stage"]), m["gap"]))


def crit_v2(C, part, **kw):
    """视觉 2：关卡按关卡表渲染；两种打开方式都无 console error、无对外请求。"""
    if part == "render":
        page, levels, index, label = kw["page"], kw["levels"], kw["index"], kw["label"]
        with_player = kw.get("with_player", True)
        items = levels[index]["items"]
        dom = page.evaluate(DOM_JS)
        expected = [it for it in items if it["kind"] in ("plat", "wall")]
        by_id = {r["id"]: r for r in dom["rects"]}
        ok = len(dom["rects"]) == len(expected)
        worst = 0.0
        for it in expected:
            r = by_id.get(it["id"])
            if r is None:
                ok = False
                continue
            d = max(abs(r["x"] - it["x"]), abs(r["y"] - it["y"]),
                    abs(r["w"] - it["w"]), abs(r["h"] - it["h"]))
            worst = max(worst, d)
            if d > 0.5:
                ok = False
        C["V2"].add("%s：平台与墙体 div 的数量和几何与 level_data.js 一致" % label, ok,
                    "期望=%d 实测=%d 最大偏差=%.2fpx" % (len(expected), len(dom["rects"]), worst))
        if with_player:
            st = page.evaluate("() => window.__LEAP_STATE__")
            p = dom["player"]
            dev = max(abs(p["x"] - st["player"]["x"]), abs(p["y"] - st["player"]["y"]))
            pok = (abs(p["w"] - 28) <= 0.5 and abs(p["h"] - 40) <= 0.5 and dev <= 0.5)
            C["V2"].add("%s：角色 div 尺寸等于 28×40 且位置等于快照坐标" % label, pok,
                        "尺寸=(%.1f,%.1f) 与快照位置偏差=%.2fpx" % (p["w"], p["h"], dev))
        return dom
    if part == "title":
        C["V2"].add("页面标题与需求原文选题段的场景、题型、难度一致", kw["title"] == kw["expect"],
                    "标题=%s" % kw["title"])
        return None
    if part == "open":
        mon, prefixes, label = kw["monitor"], kw["prefixes"], kw["label"]
        external = mon.external(prefixes)
        C["V2"].add("%s：无 console error、无对外请求" % label,
                    not mon.errors and not external,
                    "console_error=%d 对外请求=%d" % (len(mon.errors), len(external)))
        return None
    raise AssertionError("crit_v2 未知分段：%s" % part)


def crit_v3(C, part, **kw):
    """视觉 3：机关以带类名的 div 渲染、状态反馈正确、页面无位图与外链。"""
    if part == "level":
        dom, levels, index, label = kw["dom"], kw["levels"], kw["index"], kw["label"]
        gate_open, taken = kw["gate_open"], kw["taken"]
        items = levels[index]["items"]
        exp = {k: sum(1 for it in items if it["kind"] == k)
               for k in ("spike", "spring", "portal", "core", "gate")}
        cok = all(dom[k] == exp[k] for k in exp)
        C["V3"].add("%s：尖刺/弹簧板/传送门/能量核/终点门 div 数量与关卡表一致" % label, cok,
                    "实测 尖刺=%d 弹簧=%d 传送门=%d 能量核=%d 终点门=%d"
                    % (dom["spike"], dom["spring"], dom["portal"], dom["core"], dom["gate"]))
        if exp["portal"]:
            C["V3"].add("%s：两个传送门分别带 portal-a 与 portal-b" % label,
                        dom["portalA"] == 1 and dom["portalB"] == 1,
                        "portal-a=%d portal-b=%d" % (dom["portalA"], dom["portalB"]))
        want_open = 1 if gate_open else 0
        C["V3"].add("%s：终点门与能量核的类名反映当前状态" % label,
                    dom["gateOpen"] == want_open and dom["coreTaken"] == taken,
                    "gate.open=%d core.taken=%d 期望 gate.open=%d core.taken=%d"
                    % (dom["gateOpen"], dom["coreTaken"], want_open, taken))
        return None
    if part == "static":
        dom = kw["dom"]
        C["V3"].add("页面无位图元素、舞台内无 url() 背景、引用均为本地或 data:",
                    dom["img"] == 0 and dom["bgUrl"] == 0 and dom["badRefs"] == 0,
                    "位图元素=%d url背景=%d 引用=%d 外链=%d"
                    % (dom["img"], dom["bgUrl"], dom["refs"], dom["badRefs"]))
        return None
    raise AssertionError("crit_v3 未知分段：%s" % part)


def crit_f1(C, part, **kw):
    """功能 1：按住平移、松开即停、撞墙被挡住。"""
    bot = kw["bot"]
    label = kw.get("label", "")
    if part == "run":
        st_a = bot.state()
        bot.set_keys(["ArrowRight"])
        st_b = bot.step(1)
        C["F1"].add("%s按住 → ：vx=300 且 x 增加 5" % label,
                    abs(st_b["player"]["vx"] - 300) < 1e-6
                    and abs(st_b["player"]["x"] - st_a["player"]["x"] - 5) < 1e-6,
                    "vx=%.1f Δx=%.2f" % (st_b["player"]["vx"], st_b["player"]["x"] - st_a["player"]["x"]))
        bot.set_keys([])
        st_c = bot.step(1)
        C["F1"].add("%s松开 → ：vx=0" % label, st_c["player"]["vx"] == 0, "vx=%.1f" % st_c["player"]["vx"])
        return None
    if part == "wall":
        levels = kw["levels"]
        wall_x = [it for it in levels[0]["items"] if it["id"] == "wall-1a"][0]["x"]
        bot.set_keys(["ArrowRight"])
        st = bot.run_until(lambda s: s["player"]["x"] >= wall_x - 28 - 1e-6 and s["player"]["vx"] == 0, 400)
        C["F1"].add("%s撞墙被挡住：x 停在墙体左缘且 vx=0" % label,
                    abs(st["player"]["x"] - (wall_x - 28)) < 1e-6 and st["player"]["vx"] == 0,
                    "x=%.1f 墙左缘=%d vx=%.1f" % (st["player"]["x"], wall_x, st["player"]["vx"]))
        return st
    raise AssertionError("crit_f1 未知分段：%s" % part)


def crit_f2(C, bot):
    """功能 2：空格起跳、重力、空中无二段跳。返回起跳轨迹供 Q1 使用。"""
    st0 = bot.state()
    ground_y = st0["player"]["y"]
    phys = st0["physics"]
    step_g = CONTRACT["gravity"] * DT
    ys = []
    vys = []

    def record(st):
        ys.append(st["player"]["y"])
        vys.append(st["player"]["vy"])

    st1 = bot.tap("Space")
    record(st1)
    C["F2"].add("空格起跳首帧：vy = -(700 - 40) 且离地",
                abs(st1["player"]["vy"] + (CONTRACT["jump"] - step_g)) < 1e-6 and not st1["player"]["onGround"],
                "vy=%.1f onGround=%s" % (st1["player"]["vy"], st1["player"]["onGround"]))
    for _ in range(3):
        st = bot.step(1)
        record(st)
    pre_vy = st["player"]["vy"]
    st = bot.tap("Space")
    record(st)
    C["F2"].add("空中再按空格不产生二段跳：vy 只按重力增加",
                abs(st["player"]["vy"] - (pre_vy + step_g)) < 1e-6,
                "按前vy=%.1f 按后vy=%.1f" % (pre_vy, st["player"]["vy"]))
    for _ in range(120):
        st = bot.step(1)
        record(st)
        if st["player"]["onGround"]:
            break
    airborne = vys[:-1]
    incs = [airborne[i + 1] - airborne[i] for i in range(len(airborne) - 1)]
    C["F2"].add("滞空段 vy 每帧增加 g÷60 = 40",
                len(incs) > 5 and all(abs(d - step_g) < 1e-6 for d in incs),
                "滞空帧=%d 增量最小=%.1f 最大=%.1f" % (len(airborne), min(incs), max(incs)))
    return {"ground_y": ground_y, "ys": ys, "vys": vys, "phys": phys}


def crit_f3(C, bot, shot, shot_name, label=""):
    """功能 3：贴墙下滑限速与蹬墙跳；连续蹬墙跳翻过墙顶。返回翻过墙顶时的状态。"""
    st = bot.state()
    phys = st["physics"]
    step_g = CONTRACT["gravity"] * DT
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["onWall"] == 1
                       and s["player"]["vy"] >= CONTRACT["wallSlideMax"] - 1e-9, 80)
    C["F3"].add("%s贴墙下滑：onWall=1 且下落速度被限制在 120" % label,
                st["player"]["onWall"] == 1 and abs(st["player"]["vy"] - CONTRACT["wallSlideMax"]) < 1e-6,
                "onWall=%d vy=%.1f" % (st["player"]["onWall"], st["player"]["vy"]))
    bot.set_keys(["ArrowLeft"])
    st = bot.tap("Space")
    C["F3"].add("%s蹬墙跳：vy = -(560 - 40) 且 vx = -300 背离墙面" % label,
                abs(st["player"]["vy"] + (CONTRACT["wallJump"] - step_g)) < 1e-6
                and abs(st["player"]["vx"] + phys["wallJumpVx"]) < 1e-6,
                "vy=%.1f vx=%.1f" % (st["player"]["vy"], st["player"]["vx"]))
    jumps = 1
    shot_done = False
    for _ in range(900):
        p = st["player"]
        if p["y"] + p["h"] < 150 and p["onWall"] == 0:
            break
        if p["onWall"] != 0 and p["vy"] > 0:
            bot.set_keys(["ArrowLeft" if p["onWall"] == 1 else "ArrowRight"])
            st = bot.tap("Space")
            jumps += 1
            if jumps == 3 and not shot_done:
                shot(shot_name)
                shot_done = True
            continue
        st = bot.step(1)
    C["F3"].add("%s连续蹬墙跳翻过墙顶：蹬墙跳次数 ≥ 3 且角色底部高于墙顶" % label,
                jumps >= 3 and st["player"]["y"] + st["player"]["h"] < 150,
                "蹬墙跳=%d 次 角色底=%.1f 墙顶=150" % (jumps, st["player"]["y"] + st["player"]["h"]))
    return st


def crit_f4(C, part, **kw):
    """功能 4：冲刺后落地前再按 Shift 不叠加；能量核未集齐时踩门不过关。"""
    if part == "dash":
        bot = kw["bot"]
        st = bot.tap("Shift")
        C["F4"].add("空中冲刺首帧：vx=480 且 dashReady=false",
                    abs(st["player"]["vx"] - 480) < 1e-6 and st["dashReady"] is False,
                    "vx=%.1f dashReady=%s" % (st["player"]["vx"], st["dashReady"]))
        bot.step(3)
        st = bot.tap("Shift")
        C["F4"].add("冲刺中再按 Shift：水平速度不叠加、dashReady 保持 false",
                    abs(st["player"]["vx"] - 480) < 1e-6 and st["dashReady"] is False,
                    "vx=%.1f dashReady=%s dashing=%s"
                    % (st["player"]["vx"], st["dashReady"], st["player"]["dashing"]))
        bot.step(4)
        st = bot.tap("Shift")
        C["F4"].add("冲刺结束后落地前再按 Shift：不产生第二次冲刺、dashReady 仍为 false",
                    not st["player"]["dashing"] and st["dashReady"] is False,
                    "dashing=%s dashReady=%s" % (st["player"]["dashing"], st["dashReady"]))
        st = bot.run_until(lambda s: s["player"]["onGround"], 200)
        C["F4"].add("落地后 dashReady 重置为 true", st["dashReady"] is True, "dashReady=%s" % st["dashReady"])
        return st
    if part == "gate":
        st = kw["st"]
        C["F4"].add("能量核未集齐时踩门：gateOpen=false、status=playing、关卡不变",
                    st["gateOpen"] is False and st["status"] == "playing" and st["level"] == 3,
                    "gateOpen=%s status=%s 关卡=%d 已收集=%d"
                    % (st["gateOpen"], st["status"], st["level"], st["cores"]["collected"]))
        return None
    raise AssertionError("crit_f4 未知分段：%s" % part)


def crit_f5(C, part, **kw):
    """功能 5：扣命、判负与三关流程。"""
    if part == "fall":
        post = kw["post"]
        C["F5"].add("步进模式下掉出底部：lives 由 3 变 2 且 player 回到出生点",
                    post["lives"] == 2 and post["player"]["x"] == post["spawn"]["x"]
                    and post["player"]["y"] == post["spawn"]["y"] and post["status"] == "playing",
                    "lives=%d player=(%.1f,%.1f) 出生点=(%d,%d) status=%s"
                    % (post["lives"], post["player"]["x"], post["player"]["y"],
                       post["spawn"]["x"], post["spawn"]["y"], post["status"]))
        return None
    if part == "spike":
        pre, post = kw["pre"], kw["post"]
        dt = pre["physics"]["dt"]
        moved = {
            "x": pre["player"]["x"] + pre["player"]["vx"] * dt,
            "y": pre["player"]["y"] + pre["player"]["vy"] * dt,
            "w": pre["player"]["w"], "h": pre["player"]["h"],
        }
        hit = [sp["id"] for sp in pre["spikes"] if rects_overlap(moved, sp)]
        C["F5"].add("步进模式下走进尖刺：lives 由 3 变 2、扣命那一帧角色与尖刺重叠、player 回到出生点、status 仍为 playing",
                    pre["lives"] == 3 and post["lives"] == 2 and bool(hit)
                    and post["player"]["x"] == post["spawn"]["x"]
                    and post["player"]["y"] == post["spawn"]["y"]
                    and post["status"] == "playing",
                    "lives %d→%d 扣命帧与尖刺重叠=%s player=(%.1f,%.1f) 出生点=(%d,%d) status=%s"
                    % (pre["lives"], post["lives"], ",".join(hit) if hit else "无",
                       post["player"]["x"], post["player"]["y"],
                       post["spawn"]["x"], post["spawn"]["y"], post["status"]))
        return None
    if part == "lost":
        seen, st = kw["seen"], kw["st"]
        C["F5"].add("实时持续掉出底部：lives 依次降到 1、0 且命用完判负",
                    seen == [1, 0] and st["status"] == "lost" and st["lives"] == 0,
                    "lives=%s status=%s" % (",".join(str(v) for v in seen), st["status"]))
        return None
    if part == "level":
        st, page, name, index = kw["st"], kw["page"], kw["name"], kw["index"]
        hud_name = page.locator("#hud-level-name").text_content()
        C["F5"].add("第 %d 关过关后进入第 %d 关，状态栏关卡名同步" % (index, index + 1),
                    st["level"] == index + 1 and st["levelName"] == name and hud_name == name,
                    "关卡=%d 关卡名=%s 状态栏=%s" % (st["level"], st["levelName"], hud_name))
        return None
    if part == "won":
        st, names = kw["st"], kw["names"]
        C["F5"].add("三关依次过关后通关：status=won 且关卡名依次正确",
                    st["status"] == "won" and st["level"] == 3 and st["levelName"] == names[2],
                    "status=%s 关卡=%d 关卡名=%s" % (st["status"], st["level"], st["levelName"]))
        return None
    if part == "realtime":
        st = kw["st"]
        C["F5"].add("恢复实时后关卡与胜负状态不变", st["status"] == "won" and st["level"] == 3,
                    "status=%s 关卡=%d" % (st["status"], st["level"]))
        return None
    raise AssertionError("crit_f5 未知分段：%s" % part)


def crit_q1(C, traj, meta):
    """定量 1：跳跃解析式、合同物理量、关卡表预检与脚本可复现。"""
    phys = traj["phys"]
    apex = traj["ground_y"] - min(traj["ys"])
    apex_expect = CONTRACT["jump"] ** 2 / (2 * CONTRACT["gravity"])
    C["Q1"].add("实测单跳最大高度与 v²÷2g 相差不超过 0.5 px", abs(apex - apex_expect) <= 0.5,
                "实测=%.2f 解析=%.2f 差=%.2f" % (apex, apex_expect, abs(apex - apex_expect)))
    C["Q1"].add("快照里的合同物理量：重力 2400、起跳 700、蹬墙跳 560、冲刺 480×0.15、弹簧 -900",
                phys["gravity"] == 2400 and phys["jump"] == 700 and phys["wallJump"] == 560
                and phys["dashSpeed"] == 480 and abs(phys["dashTime"] - 0.15) < 1e-9
                and phys["spring"] == -900 and phys["dashFrames"] == 9,
                "重力=%s 起跳=%s 蹬墙=%s 冲刺=%sx%s(%s帧) 弹簧=%s"
                % (phys["gravity"], phys["jump"], phys["wallJump"], phys["dashSpeed"],
                   phys["dashTime"], phys["dashFrames"], phys["spring"]))
    pre = meta["precheck"]
    range_now = phys["run"] * 2 * phys["jump"] / phys["gravity"]
    C["Q1"].add("关卡表预检所用的单跳射程与高度同成品物理量一致",
                abs(range_now - pre["range"]) < 1e-6 and abs(apex_expect - pre["apex"]) < 1e-6,
                "射程=%.4f 高度=%.4f" % (pre["range"], pre["apex"]))

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        run = subprocess.run(
            [sys.executable, str(TASK / "tools" / "build_levels.py"),
             "--csv", str(tdp / "levels.csv"), "--out-js", str(tdp / "level_data.js"),
             "--out-svg", str(tdp / "ref.svg"), "--write-csv"],
            capture_output=True)
        same = (run.returncode == 0
                and (tdp / "levels.csv").read_bytes() == (TASK / "02-inputs" / "levels.csv").read_bytes()
                and (tdp / "level_data.js").read_bytes() == (REF / "src" / "level_data.js").read_bytes()
                and (tdp / "ref.svg").read_bytes() == (TASK / "02-inputs" / "参考图-关卡.svg").read_bytes())
    C["Q1"].add("重跑 tools/build_levels.py（加 --write-csv）：关卡表、页面数据、参考图逐字节一致且退出码为 0",
                same, "退出码=%d" % run.returncode)

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        text = (TASK / "02-inputs" / "levels.csv").read_text(encoding="utf-8")
        rows = list(csv.reader(io.StringIO(text)))
        header, body = rows[0], rows[1:]
        plats = [r for r in body if r[0] == "1" and r[1] == "plat"]
        plats[1][3] = str(int(plats[1][3]) + 200)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(body)
        (tdp / "bad.csv").write_text(buf.getvalue(), encoding="utf-8")
        run2 = subprocess.run(
            [sys.executable, str(TASK / "tools" / "build_levels.py"),
             "--csv", str(tdp / "bad.csv"),
             "--out-js", str(tdp / "level_data.js"), "--out-svg", str(tdp / "ref.svg")],
            capture_output=True)
    C["Q1"].add("把相邻平台间隙改到超限后重跑（默认只读 CSV）：脚本以非零码退出", run2.returncode != 0,
                "退出码=%d" % run2.returncode)


def crit_q2(C, part, **kw):
    """定量 2：冲刺位移与弹簧板。"""
    if part == "dash":
        bot = kw["bot"]
        st0 = bot.state()
        phys = st0["physics"]
        x0 = st0["player"]["x"]
        st1 = bot.tap("Shift")
        dash_vx, dash_vy, dashing = st1["player"]["vx"], st1["player"]["vy"], st1["player"]["dashing"]
        st2 = bot.step(8)
        dx = st2["player"]["x"] - x0
        expect_dash = CONTRACT["dashSpeed"] * CONTRACT["dashTime"]
        C["Q2"].add("一次冲刺的水平位移与 480×0.15 相差不超过 1 px", abs(dx - expect_dash) <= 1,
                    "位移=%.2f 期望=%.2f" % (dx, expect_dash))
        C["Q2"].add("冲刺期间水平速度 480、竖直速度 0，9 帧后结束",
                    abs(dash_vx - CONTRACT["dashSpeed"]) < 1e-6 and dash_vy == 0
                    and dashing and not st2["player"]["dashing"],
                    "vx=%.1f vy=%.1f 首帧dashing=%s 末帧dashing=%s"
                    % (dash_vx, dash_vy, dashing, st2["player"]["dashing"]))
        return None
    if part == "cross":
        st = kw["st"]
        C["Q2"].add("冲刺越涧落在对岸平台", st["player"]["y"] == 375,
                    "落点=(%.1f,%.1f)" % (st["player"]["x"], st["player"]["y"]))
        return None
    if part == "spring":
        bot = kw["bot"]
        st = bot.state()
        phys = st["physics"]
        C["Q2"].add("站在弹簧板上走动不触发：仍在地面且 vy=0",
                    st["player"]["onGround"] and st["player"]["vy"] == 0,
                    "onGround=%s vy=%.1f" % (st["player"]["onGround"], st["player"]["vy"]))
        bot.tap("Space")
        st = bot.run_until(lambda s: s["player"]["vy"] == CONTRACT["spring"], 200)
        spring_y = st["player"]["y"]
        C["Q2"].add("下落进入弹簧板：触发帧 vy = -900", st["player"]["vy"] == CONTRACT["spring"],
                    "vy=%.1f y=%.1f" % (st["player"]["vy"], st["player"]["y"]))
        ys = [spring_y]
        for _ in range(80):
            st = bot.step(1)
            ys.append(st["player"]["y"])
            if st["player"]["vy"] >= 0:
                break
        rise = spring_y - min(ys)
        rise_expect = CONTRACT["spring"] ** 2 / (2 * CONTRACT["gravity"])
        C["Q2"].add("弹簧顶点高度与 900²÷2g 相差不超过 0.5 px", abs(rise - rise_expect) <= 0.5,
                    "实测=%.2f 解析=%.2f" % (rise, rise_expect))
        C["Q2"].add("弹簧把角色送到高处的能量核", st["cores"]["collected"] == 3,
                    "已收集=%d" % st["cores"]["collected"])
        return st
    raise AssertionError("crit_q2 未知分段：%s" % part)


def crit_q3(C, part, pre, post, air=False):
    """定量 3：传送门对把角色送到配对门并保留速度。

    地面入门时传送帧不涉及重力，vx、vy 与传送前严格相等；空中跳入门时传送帧仍走一帧重力，
    判据为 vx 不变、vy 只按一帧重力推进（即传送本身不改动速度）。
    """
    src = min(pre["portals"], key=lambda pt: box_distance(pre["player"], pt))
    dest = [pt for pt in post["portals"] if pt["id"] == src["mate"]][0]
    step_g = post["physics"]["gravity"] * post["physics"]["dt"]
    C["Q3"].add("%s：传送前角色位于进入的那扇门旁" % part, box_distance(pre["player"], src) <= 40,
                "进入门=%s 距离=%.1fpx" % (src["id"], box_distance(pre["player"], src)))
    C["Q3"].add("%s：传送后 player 的 x、y 等于配对门坐标" % part,
                post["player"]["x"] == dest["x"] and post["player"]["y"] == dest["y"],
                "传送后=(%.1f,%.1f) 配对门 %s=(%d,%d)"
                % (post["player"]["x"], post["player"]["y"], dest["id"], dest["x"], dest["y"]))
    if air:
        ok = (post["player"]["vx"] == pre["player"]["vx"]
              and abs(post["player"]["vy"] - (pre["player"]["vy"] + step_g)) < 1e-6)
        C["Q3"].add("%s：vx 不变、vy 只按一帧重力推进（传送不改动速度）" % part, ok,
                    "传送前 vx=%.1f vy=%.1f｜传送后 vx=%.1f vy=%.1f（重力步进 %.1f）"
                    % (pre["player"]["vx"], pre["player"]["vy"],
                       post["player"]["vx"], post["player"]["vy"], step_g))
    else:
        ok = post["player"]["vx"] == pre["player"]["vx"] and post["player"]["vy"] == pre["player"]["vy"]
        C["Q3"].add("%s：传送前后 vx、vy 不变" % part, ok,
                    "传送前 vx=%.1f vy=%.1f｜传送后 vx=%.1f vy=%.1f"
                    % (pre["player"]["vx"], pre["player"]["vy"], post["player"]["vx"], post["player"]["vy"]))


# ---------------------------------------------------------------- 场景流程

def reclimb(bot, levels):
    """回到出生点后重新翻过 wall-1a 并落在墙顶（路线用，不重复 F3 的断言）。"""
    wall_x = [it for it in levels[0]["items"] if it["id"] == "wall-1a"][0]["x"]
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= wall_x - 28 - 1e-6 and s["player"]["vx"] == 0, 400)
    bot.tap("Space")
    for _ in range(900):
        p = st["player"]
        if p["y"] + p["h"] < 150 and p["onWall"] == 0:
            break
        if p["onWall"] != 0 and p["vy"] > 0:
            bot.set_keys(["ArrowLeft" if p["onWall"] == 1 else "ArrowRight"])
            st = bot.tap("Space")
            continue
        st = bot.step(1)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 320, 80)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 80)
    return st


def play_page_a(page, C, shot, levels, meta):
    bot = Bot(page)
    names = [lv["name"] for lv in levels]

    bot.step(1)  # 进入步进模式：此后逐帧断言都走步进接口
    crit_v1(C, "1280×720 初始", measure_hud(page, 1280, 720), expect_collected=0)
    shot("a1-level1-start.png")

    dom = crit_v2(C, "render", page=page, levels=levels, index=0, label="第 1 关")
    crit_v3(C, "level", dom=dom, levels=levels, index=0, label="第 1 关", gate_open=False, taken=0)
    crit_v3(C, "static", dom=dom)

    traj = crit_f2(C, bot)
    crit_q1(C, traj, meta)
    crit_q2(C, "dash", bot=bot)
    crit_f1(C, "run", bot=bot)
    crit_f1(C, "wall", bot=bot, levels=levels)

    st = crit_f3(C, bot, shot, "a2-level1-walljump.png")
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 320, 80)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 80)

    crit_v1(C, "1280×720 集齐 3 个能量核后", measure_hud(page, 1280, 720), expect_collected=3)
    dom = crit_v2(C, "render", page=page, levels=levels, index=0, label="第 1 关（集齐后）",
                  with_player=False)
    crit_v3(C, "level", dom=dom, levels=levels, index=0, label="第 1 关（集齐后）", gate_open=True, taken=3)

    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 356, 80)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)

    # 走进 spike-1a：碰尖刺扣命并回出生点
    bot.set_keys(["ArrowRight"])
    pre = post = None
    for _ in range(200):
        pre = bot.state()
        post = bot.step(1)
        if post["lives"] < pre["lives"]:
            break
    crit_f5(C, "spike", pre=pre, post=post)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 40)

    # 回到出生点后重新翻顶，再跳过尖刺上 plat-1c
    st = reclimb(bot, levels)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 356, 80)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 450, 300)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 628, 300)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["onGround"] and s["player"]["y"] < 400, 200)
    st = bot.run_until(lambda s: s["level"] == 2, 500)
    crit_f5(C, "level", st=st, page=page, name=names[1], index=1)
    dom = crit_v2(C, "render", page=page, levels=levels, index=1, label="第 2 关")
    crit_v3(C, "level", dom=dom, levels=levels, index=1, label="第 2 关", gate_open=False, taken=0)

    # 第 2 关：起跳 + 顶点冲刺越过第一道涧
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 252, 300)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["vy"] >= 0, 80)
    shot("a3-level2-dash.png")
    st = crit_f4(C, "dash", bot=bot)
    crit_q2(C, "cross", st=st)

    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 536, 300)
    bot.set_keys([])
    st = crit_q2(C, "spring", bot=bot)
    bot.set_keys(["ArrowRight"])
    bot.step(18)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 642, 300)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["vy"] >= 0, 80)
    bot.tap("Shift")
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 900, 300)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["level"] == 3, 500)
    crit_f5(C, "level", st=st, page=page, name=names[2], index=2)
    dom = crit_v2(C, "render", page=page, levels=levels, index=2, label="第 3 关")
    crit_v3(C, "level", dom=dom, levels=levels, index=2, label="第 3 关", gate_open=False, taken=0)

    # 第 3 关：先踩终点门（未集齐），再走传送门
    bot.set_keys(["ArrowLeft"])
    st = bot.run_until(lambda s: s["player"]["x"] <= 75, 400)
    crit_f4(C, "gate", st=st)
    bot.set_keys(["ArrowRight"])
    pre = post = None
    for _ in range(400):
        pre = bot.state()
        post = bot.step(1)
        if abs(post["player"]["x"] - pre["player"]["x"]) > 100:
            break
    crit_q3(C, "去程", pre, post)
    shot("a4-level3-portal.png")
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowRight"])
    plat_x = [it for it in levels[2]["items"] if it["id"] == "plat-3c"][0]["x"]
    st = bot.run_until(lambda s: s["player"]["x"] >= plat_x - 28 - 1e-6 and s["player"]["vx"] == 0, 400)
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["onGround"] and s["player"]["y"] < 350, 200)
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["cores"]["collected"] >= 2, 300)
    bot.set_keys(["ArrowLeft"])
    st = bot.run_until(lambda s: s["player"]["onGround"] and s["player"]["y"] > 350, 300)
    st = bot.run_until(lambda s: 700 <= s["player"]["x"] <= 720, 400)
    bot.set_keys([])
    bot.tap("Space")
    st = bot.run_until(lambda s: s["player"]["vy"] == CONTRACT["spring"], 200)
    st = bot.run_until(lambda s: s["cores"]["collected"] >= 3, 80)
    bot.set_keys(["ArrowLeft"])
    bot.step(18)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowLeft"])
    st = bot.run_until(lambda s: 515 <= s["player"]["x"] <= 525, 400)
    pre = bot.state()
    post = bot.tap("Space")
    for _ in range(40):
        if abs(post["player"]["x"] - pre["player"]["x"]) > 100:
            break
        pre = post
        post = bot.step(1)
    crit_q3(C, "回程（空中跳入门）", pre, post, air=True)
    st = bot.run_until(lambda s: s["player"]["onGround"], 200)
    bot.set_keys(["ArrowLeft"])
    st = bot.run_until(lambda s: s["status"] != "playing", 500)
    crit_f5(C, "won", st=st, names=names)
    shot("a5-won.png")
    bot.set_keys([])
    bot.step(0)
    page.wait_for_timeout(120)
    crit_f5(C, "realtime", st=page.evaluate("() => window.__LEAP_STATE__"))


def play_page_b(page, C, shot):
    bot = Bot(page)
    bot.step(1)
    bot.set_keys(["ArrowLeft"])
    pre = post = None
    for _ in range(400):
        pre = bot.state()
        post = bot.step(1)
        if post["lives"] < pre["lives"]:
            break
    crit_f5(C, "fall", post=post)
    bot.set_keys([])
    bot.step(0)
    page.keyboard.down("ArrowLeft")
    seen = []
    for target in (1, 0):
        deadline = time.time() + 20
        st = None
        while time.time() < deadline:
            st = page.evaluate("() => window.__LEAP_STATE__")
            if st["lives"] <= target:
                break
            page.wait_for_timeout(20)
        seen.append(st["lives"] if st else -1)
    page.keyboard.up("ArrowLeft")
    crit_f5(C, "lost", seen=seen, st=page.evaluate("() => window.__LEAP_STATE__"))
    shot("b1-lost.png")


def play_page_c(page, C, shot, levels):
    shot("c1-level1-start.png")
    page.keyboard.down("ArrowRight")
    deadline = time.time() + 15
    st = None
    while time.time() < deadline:
        st = page.evaluate("() => window.__LEAP_STATE__")
        if st["cores"]["collected"] >= 1:
            break
        page.wait_for_timeout(20)
    page.keyboard.up("ArrowRight")
    page.wait_for_timeout(150)
    crit_v1(C, "1440×900 实时收集到 1 个能量核", measure_hud(page, 1440, 900),
            expect_collected=1, realtime=True)
    shot("c2-level1-core.png")

    bot = Bot(page)
    bot.step(1)
    crit_v1(C, "1440×900 步进模式", measure_hud(page, 1440, 900), expect_collected=1)
    # 实时收集后角色停在哪一帧不固定，先回到确定位置再测平移
    bot.set_keys(["ArrowLeft"])
    bot.run_until(lambda s: s["player"]["x"] <= 100, 400)
    bot.set_keys([])
    crit_f1(C, "run", bot=bot, label="静态站点：")
    dom = crit_v2(C, "render", page=page, levels=levels, index=0, label="静态站点第 1 关")
    crit_v3(C, "level", dom=dom, levels=levels, index=0, label="静态站点第 1 关", gate_open=False, taken=1)

    wall_x = [it for it in levels[0]["items"] if it["id"] == "wall-1a"][0]["x"]
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= wall_x - 28 - 1e-6 and s["player"]["vx"] == 0, 400)
    st = crit_f3(C, bot, shot, "c3-level1-climb.png", label="静态站点：")
    bot.set_keys(["ArrowRight"])
    st = bot.run_until(lambda s: s["player"]["x"] >= 320, 80)
    bot.set_keys([])
    st = bot.run_until(lambda s: s["player"]["onGround"], 80)
    shot("c4-level1-top.png")


def browser_phase(shots_dir, expect_title):
    levels, meta = load_level_data()
    C = {cid: Check(cid, "") for cid in CRITERIA}
    counter = {"n": 0}

    def shot(name):
        counter["n"] += 1
        if shots_dir:
            page_holder["page"].screenshot(path=str(Path(shots_dir) / name))

    page_holder = {"page": None}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        server = None
        try:
            page_a, mon_a = open_page(browser, PAGE.as_uri(), 1280, 720)
            page_holder["page"] = page_a
            play_page_a(page_a, C, shot, levels, meta)
            page_b, mon_b = open_page(browser, PAGE.as_uri(), 1280, 720)
            page_holder["page"] = page_b
            play_page_b(page_b, C, shot)
            server, port = start_server(REF)
            page_c, mon_c = open_page(browser, "http://127.0.0.1:%d/index.html" % port, 1440, 900)
            page_holder["page"] = page_c
            play_page_c(page_c, C, shot, levels)
            crit_v2(C, "title", title=page_a.evaluate("() => document.title"), expect=expect_title)
            crit_v2(C, "open", monitor=mon_a, label="file:// 打开",
                    prefixes=("file://", "data:", "about:", "blob:"))
            crit_v2(C, "open", monitor=mon_b, label="file:// 打开（掉命那一页）",
                    prefixes=("file://", "data:", "about:", "blob:"))
            crit_v2(C, "open", monitor=mon_c, label="静态站点打开",
                    prefixes=("http://127.0.0.1:%d" % port, "data:", "about:", "blob:"))
        except Exception as exc:  # 成品被改坏时如实报 FAIL，不让脚本崩掉
            reason = "%s: %s" % (type(exc).__name__, " ".join(str(exc).split())[:160])
            targets = set(cid for cid in CRITERIA if not C[cid].rows)
            targets.add("V2")
            if CURRENT["cid"]:
                targets.add(CURRENT["cid"])
            for cid in sorted(targets):
                C[cid].add("判定过程异常终止", False, reason)
        finally:
            browser.close()
            if server is not None:
                server.shutdown()
                server.server_close()
    return C, counter["n"]


# ---------------------------------------------------------------- 主流程

def main():
    parser = argparse.ArgumentParser(description="逐条自动判定")
    parser.add_argument("--shots", default=None, help="把关键状态截图写入该目录")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except Exception:
        pass

    shots_dir = None
    if args.shots:
        shots_dir = Path(args.shots)
        shots_dir.mkdir(parents=True, exist_ok=True)

    print("repo_root\t%s" % ROOT)
    struct_rows, expect_title = structure_checks()

    titles = {}
    rubric_path = TASK / "04-rubric" / "rubric.md"
    if rubric_path.is_file():
        for group in parse_rubric(rubric_path.read_text(encoding="utf-8")).values():
            for item in group:
                titles[item["id"]] = item["title"]

    try:
        import playwright  # noqa: F401
    except Exception as exc:  # 缺 Playwright：如实报因，不假装通过
        print("== 结构 ==")
        for sid, title, ok, measured in struct_rows:
            print("%s\t%s\t%s\t%s" % (sid, "PASS" if ok else "FAIL", title, measured))
        print("== 判据 ==")
        print("无法判定：缺少 Playwright（%s）。请先 pip install playwright 并 playwright install chromium。" % exc)
        print("== 汇总 ==")
        print("结构\t%d/%d" % (sum(1 for r in struct_rows if r[2]), len(struct_rows)))
        print("判据\t0/11（未判定）")
        print("结论\t未判定（退出码 2）")
        return 2

    checks, shots = browser_phase(shots_dir, expect_title)
    for cid in CRITERIA:
        checks[cid].title = titles.get(cid, "")

    print("== 结构 ==")
    for sid, title, ok, measured in struct_rows:
        print("%s\t%s\t%s\t%s" % (sid, "PASS" if ok else "FAIL", title, measured))
    print("== 判据 ==")
    for cid in CRITERIA:
        c = checks[cid]
        print("%s\t%s\t%s" % (cid, "PASS" if c.ok else "FAIL", c.title))
        for i, (label, ok, measured) in enumerate(c.rows, 1):
            print("\t%s.%d\t%s\t%s\t%s" % (cid, i, "ok" if ok else "fail", label, measured))

    struct_pass = sum(1 for r in struct_rows if r[2])
    crit_pass = sum(1 for cid in CRITERIA if checks[cid].ok)
    by_group = {g: sum(1 for cid in CRITERIA if GROUP_OF[cid] == g and checks[cid].ok) for g in GROUP_COUNT}
    all_ok = struct_pass == len(struct_rows) and crit_pass == len(CRITERIA)
    print("== 汇总 ==")
    print("结构\t%d/%d" % (struct_pass, len(struct_rows)))
    print("判据\t%d/%d（视觉 %d/3 · 功能 %d/5 · 定量 %d/3）"
          % (crit_pass, len(CRITERIA), by_group["视觉"], by_group["功能"], by_group["定量"]))
    print("截图\t%d" % shots)
    print("结论\t%s" % ("ALL PASS" if all_ok else "FAIL"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
