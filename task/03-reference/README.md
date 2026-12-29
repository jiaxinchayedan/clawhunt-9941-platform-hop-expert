# 平台跳跃 · Visual Coding 网页游戏 · 专家 —— 参考成品

零构建、零外链的横版平台跳跃网页游戏：贴墙蹬跳、冲刺、弹簧板与传送门对，共三关
（第 1 关「蹬壁登高」、第 2 关「疾冲越涧」、第 3 关「双门回环」）。角色与平台都是带类名的
div，用 CSS 图形绘制，不引位图、不引外部库。

## 打开

- 双击 `index.html`（file:// 直接可玩）。
- 或在 `task/` 目录下运行 `python -m http.server 4173 --directory 03-reference`，
  然后访问 `http://127.0.0.1:4173/`。

## 操作

| 键 | 动作 |
|---|---|
| ← → | 平移（300 px/s） |
| 空格 | 起跳；贴墙下滑时再按为蹬墙跳（初速 560 px/s，背离墙面；贴墙下滑与蹬墙跳都要按住朝向墙的方向键） |
| Shift | 冲刺（水平速度 480 px/s，持续 0.15 秒，落地前限一次） |

集齐本关三个能量核后终点门开启，踩门过关。弹簧板把下落角色的竖直速度改为 −900；传送门对
把角色送到配对门并保留速度。碰尖刺或掉出底部回出生点并扣 1 条命（初始 3 条），命用完判负。

## 构建

无构建步骤：页面只引用本目录下的 `src/level_data.js`、`src/game.js`、`assets/stage.css`。
关卡数据由 `task/tools/build_levels.py` 从 `task/02-inputs/levels.csv` 生成：

    python task/tools/build_levels.py

脚本同时预检可达性（每关相邻平台的水平间隙不超过单跳水平射程 175 px、高度差不超过单跳高度
v² ÷ 2g ≈ 102.08 px），预检不过以非零码退出，并重画 `task/02-inputs/参考图-关卡.svg`。
脚本默认只读 `levels.csv`、不会改写它，改完 CSV 再跑不会丢改动；只有要从脚本内嵌的关卡设计表
重新生成 CSV 时才加 `--write-csv`。输出不含随机数与时间戳，可复跑且逐字节稳定。

## 导出

不提供导出功能（合同不包含）。需要截图时用浏览器开发者工具，或
`python task/04-rubric/check.py --shots <目录>`。

## 判定

    python 04-rubric/check.py         （在 task/ 目录下）
    python task/04-rubric/check.py    （在仓库根目录下）

判定脚本用 file:// 打开两页（主流程页与掉命／判负页）、静态站点打开一页，发真实 keydown / keyup，决策读
`window.__LEAP_STATE__`；实时只断言能量核计数、胜负与关卡状态，逐帧位移断言走
`window.__LEAP_STEP__(n)` 步进接口。缺 Playwright 时脚本以退出码 2 结束并写明原因。

## 状态与步进接口

- `window.__LEAP_STATE__`：状态快照，含 player、cores、gateOpen、dashReady、lives、level、
  status，以及 levelName、physics、gate、springs、portals、spikes、spawn 等辅助字段。
- `window.__LEAP_STEP__(n)`：只推进 n 个逻辑帧、不改分数与状态；n ≥ 1 进入步进模式（实时循环
  暂停），n = 0 退出步进模式。逻辑帧固定 1/60 秒。

## 目录

    index.html          页面入口
    src/level_data.js   关卡数据（由 task/tools/build_levels.py 生成，勿手改）
    src/game.js         成品逻辑（自写）
    assets/stage.css    舞台样式（自写，CSS 图形，无位图）
    README.md           本文件
