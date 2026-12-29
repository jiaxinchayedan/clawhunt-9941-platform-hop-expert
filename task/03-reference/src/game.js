/* 平台跳跃 · Visual Coding 网页游戏 · 专家 —— 成品逻辑（自写，未用外部库）
 *
 * 状态接口：window.__LEAP_STATE__    返回当前状态快照（只读）
 * 步进接口：window.__LEAP_STEP__(n)  只推进 n 个逻辑帧；n ≥ 1 进入步进模式（实时循环暂停），
 *                                   n = 0 退出步进模式。步进本身不改分数与状态，
 *                                   能量核、命数、胜负仍按规则在帧内结算。
 * 逻辑帧固定 1/60 秒；竖直位移取梯形积分，使离散轨迹与跳跃解析式一致。
 */
(function () {
  'use strict';

  var LEVELS = window.LEAP_LEVELS;
  var META = window.LEAP_META;
  if (!LEVELS || !META) {
    document.body.textContent = '缺少 src/level_data.js，请先运行 task/tools/build_levels.py';
    return;
  }

  var STAGE_W = META.stage.w;
  var STAGE_H = META.stage.h;
  var PLAYER_W = META.player.w;
  var PLAYER_H = META.player.h;

  var DT = 1 / 60;
  var GRAVITY = 2400;        // 重力加速度 px/s²
  var JUMP_V = 700;          // 起跳初速 px/s
  var WALL_JUMP_V = 560;     // 蹬墙跳初速 px/s
  var WALL_JUMP_VX = 300;    // 蹬墙跳背离墙面的水平速度 px/s
  var RUN_SPEED = 300;       // 平移速度 px/s
  var DASH_SPEED = 480;      // 冲刺水平速度 px/s
  var DASH_TIME = 0.15;      // 冲刺持续秒数
  var DASH_FRAMES = Math.round(DASH_TIME / DT);
  var SPRING_VY = -900;      // 弹簧板赋予的竖直速度 px/s
  var MAX_FALL = 720;        // 下落速度上限 px/s
  var WALL_SLIDE_MAX = 120;  // 贴墙下滑速度上限 px/s
  var WALL_JUMP_LOCK = 9;    // 蹬墙跳后水平输入锁定帧数
  var LIVES_START = 3;
  var EPS = 1e-6;

  var keys = { left: false, right: false };
  var manual = false;
  var lastTs = 0;
  var acc = 0;

  var S = {
    levelIndex: 0,
    level: null,
    lives: LIVES_START,
    status: 'playing',
    frame: 0,
    gateOpen: false,
    dashReady: true,
    portalArmed: true,
    jumpQueued: false,
    dashQueued: false,
    player: null,
    cores: null,
    solids: [],
    spikes: [],
    springs: [],
    portals: [],
    gate: null,
    dom: { cores: {}, gate: null, player: null }
  };

  var hud = {
    level: document.getElementById('hud-level'),
    levelName: document.getElementById('hud-level-name'),
    cores: document.getElementById('hud-cores'),
    coresTotal: document.getElementById('hud-cores-total'),
    lives: document.getElementById('hud-lives'),
    dash: document.getElementById('hud-dash'),
    status: document.getElementById('hud-status')
  };

  function overlap(ax, ay, aw, ah, b) {
    return ax < b.x + b.w && ax + aw > b.x && ay < b.y + b.h && ay + ah > b.y;
  }

  function loadLevel(index) {
    var lv = LEVELS[index];
    S.levelIndex = index;
    S.level = lv;
    S.gateOpen = false;
    S.dashReady = true;
    S.portalArmed = true;
    S.jumpQueued = false;
    S.dashQueued = false;
    S.player = {
      x: lv.spawn.x, y: lv.spawn.y, w: PLAYER_W, h: PLAYER_H,
      vx: 0, vy: 0, facing: 1,
      onGround: false, onWall: 0,
      dashTimer: 0, dashDir: 1, wallJumpLock: 0
    };
    S.solids = [];
    S.spikes = [];
    S.springs = [];
    S.portals = [];
    S.gate = null;
    S.cores = { total: 0, collected: 0, items: [] };
    lv.items.forEach(function (it) {
      var rect = { id: it.id, x: it.x, y: it.y, w: it.w, h: it.h };
      if (it.kind === 'plat' || it.kind === 'wall') { S.solids.push(rect); }
      else if (it.kind === 'spike') { S.spikes.push(rect); }
      else if (it.kind === 'spring') { S.springs.push(rect); }
      else if (it.kind === 'gate') { S.gate = rect; }
      else if (it.kind === 'portal') {
        S.portals.push({ id: it.id, x: it.x, y: it.y, w: it.w, h: it.h, mate: it.param, inside: false });
      } else if (it.kind === 'core') {
        S.cores.items.push({ id: it.id, x: it.x, y: it.y, w: it.w, h: it.h, taken: false });
        S.cores.total += 1;
      }
    });
    buildDom();
    render();
  }

  function buildDom() {
    var stage = document.getElementById('stage');
    stage.textContent = '';
    S.dom = { cores: {}, gate: null, player: null };
    var portalCount = 0;
    S.level.items.forEach(function (it) {
      var el = document.createElement('div');
      el.className = it.kind;
      el.setAttribute('data-id', it.id);
      el.style.left = it.x + 'px';
      el.style.top = it.y + 'px';
      el.style.width = it.w + 'px';
      el.style.height = it.h + 'px';
      if (it.kind === 'portal') {
        el.classList.add(portalCount === 0 ? 'portal-a' : 'portal-b');
        portalCount += 1;
      }
      if (it.kind === 'spike') {
        var teeth = Math.max(1, Math.round(it.w / 12));
        var toothW = it.w / teeth;
        for (var i = 0; i < teeth; i++) {
          var tooth = document.createElement('div');
          tooth.className = 'spike-tooth';
          tooth.style.left = (i * toothW) + 'px';
          tooth.style.width = toothW + 'px';
          tooth.style.height = it.h + 'px';
          el.appendChild(tooth);
        }
      }
      stage.appendChild(el);
      if (it.kind === 'core') { S.dom.cores[it.id] = el; }
      if (it.kind === 'gate') { S.dom.gate = el; }
    });
    var player = document.createElement('div');
    player.className = 'player face-right';
    player.id = 'player';
    player.style.width = PLAYER_W + 'px';
    player.style.height = PLAYER_H + 'px';
    stage.appendChild(player);
    S.dom.player = player;
  }

  function render() {
    var p = S.player;
    var el = S.dom.player;
    el.style.left = p.x + 'px';
    el.style.top = p.y + 'px';
    el.className = 'player ' + (p.facing >= 0 ? 'face-right' : 'face-left');
    S.cores.items.forEach(function (c) {
      var node = S.dom.cores[c.id];
      if (c.taken) { node.classList.add('taken'); } else { node.classList.remove('taken'); }
    });
    if (S.dom.gate) {
      if (S.gateOpen) { S.dom.gate.classList.add('open'); } else { S.dom.gate.classList.remove('open'); }
    }
    hud.level.textContent = String(S.levelIndex + 1);
    hud.levelName.textContent = S.level.name;
    hud.cores.textContent = String(S.cores.collected);
    hud.coresTotal.textContent = String(S.cores.total);
    hud.lives.textContent = String(S.lives);
    hud.dash.textContent = S.dashReady ? '就绪' : '已用';
    hud.status.textContent = S.status === 'playing' ? '进行中' : (S.status === 'won' ? '已通关' : '已判负');
  }

  function respawn() {
    var p = S.player;
    p.x = S.level.spawn.x;
    p.y = S.level.spawn.y;
    p.vx = 0;
    p.vy = 0;
    p.facing = 1;
    p.onGround = false;
    p.onWall = 0;
    p.dashTimer = 0;
    p.wallJumpLock = 0;
    S.dashReady = true;
    S.portalArmed = true;
    S.jumpQueued = false;
    S.dashQueued = false;
    S.portals.forEach(function (pt) { pt.inside = false; });
  }

  function loseLife() {
    S.lives -= 1;
    if (S.lives <= 0) {
      S.lives = 0;
      S.status = 'lost';
      return;
    }
    respawn();
  }

  function completeLevel() {
    if (S.levelIndex < LEVELS.length - 1) {
      loadLevel(S.levelIndex + 1);
    } else {
      S.status = 'won';
    }
  }

  function teleport(portal) {
    var dest = null;
    for (var i = 0; i < S.portals.length; i++) {
      if (S.portals[i].id === portal.mate) { dest = S.portals[i]; }
    }
    if (!dest) { return; }
    var p = S.player;
    p.x = dest.x;   // 只改坐标，vx、vy 原样保留
    p.y = dest.y;
    p.onGround = false;
    S.portalArmed = false;
    S.portals.forEach(function (pt) { pt.inside = (pt.id === dest.id); });
  }

  function frame() {
    if (S.status !== 'playing') { return; }
    S.frame += 1;
    var p = S.player;
    var i, s;
    var dir = (keys.right ? 1 : 0) - (keys.left ? 1 : 0);
    if (dir !== 0) { p.facing = dir; }
    var wasOnGround = p.onGround;

    // 1) 起跳与蹬墙跳
    if (S.jumpQueued) {
      S.jumpQueued = false;
      if (p.onGround) {
        p.vy = -JUMP_V;
        p.onGround = false;
      } else if (p.onWall !== 0 && p.vy > 0) {
        p.vy = -WALL_JUMP_V;
        p.vx = -p.onWall * WALL_JUMP_VX;
        p.facing = -p.onWall;
        p.wallJumpLock = WALL_JUMP_LOCK;
        p.onWall = 0;
      }
    }

    // 2) 冲刺：落地前限一次
    if (S.dashQueued) {
      S.dashQueued = false;
      if (S.dashReady && p.dashTimer === 0) {
        S.dashReady = false;
        p.dashTimer = DASH_FRAMES;
        p.dashDir = dir !== 0 ? dir : (p.facing || 1);
        p.vx = p.dashDir * DASH_SPEED;
        p.vy = 0;
      }
    }

    // 3) 水平速度
    if (p.dashTimer > 0) {
      p.vx = p.dashDir * DASH_SPEED;
    } else if (p.wallJumpLock > 0) {
      p.wallJumpLock -= 1;
    } else {
      p.vx = dir * RUN_SPEED;
    }

    // 4) 水平位移与碰撞
    var airborne = !p.onGround;
    var dx = p.vx * DT;
    p.onWall = 0;
    if (dx > 0) {
      var limit = Infinity;
      for (i = 0; i < S.solids.length; i++) {
        s = S.solids[i];
        if (p.y < s.y + s.h - EPS && p.y + p.h > s.y + EPS &&
            p.x + p.w <= s.x + EPS && p.x + p.w + dx > s.x) {
          if (s.x < limit) { limit = s.x; }
        }
      }
      if (limit < Infinity) {
        dx = limit - (p.x + p.w);
        if (p.wallJumpLock === 0) { p.vx = 0; }
        if (p.dashTimer > 0) { p.dashTimer = 0; }
        if (airborne) { p.onWall = 1; }
      }
      p.x += dx;
    } else if (dx < 0) {
      var limitLeft = -Infinity;
      for (i = 0; i < S.solids.length; i++) {
        s = S.solids[i];
        if (p.y < s.y + s.h - EPS && p.y + p.h > s.y + EPS &&
            p.x >= s.x + s.w - EPS && p.x + dx < s.x + s.w) {
          if (s.x + s.w > limitLeft) { limitLeft = s.x + s.w; }
        }
      }
      if (limitLeft > -Infinity) {
        dx = limitLeft - p.x;
        if (p.wallJumpLock === 0) { p.vx = 0; }
        if (p.dashTimer > 0) { p.dashTimer = 0; }
        if (airborne) { p.onWall = -1; }
      }
      p.x += dx;
    }

    // 5) 竖直速度与位移（梯形积分）
    var vyOld = p.vy;
    var dy;
    if (p.dashTimer > 0) {
      p.vy = 0;
      vyOld = 0;
      dy = 0;
    } else {
      p.vy += GRAVITY * DT;
      if (p.vy > MAX_FALL) { p.vy = MAX_FALL; }
      if (p.onWall !== 0 && p.vy > WALL_SLIDE_MAX) { p.vy = WALL_SLIDE_MAX; }
      dy = (vyOld + p.vy) * 0.5 * DT;
    }

    // 6) 弹簧板：只有下落的角色进入弹簧板，竖直速度才改为 -900
    var bounced = false;
    if (airborne && p.vy > 0) {
      for (i = 0; i < S.springs.length; i++) {
        s = S.springs[i];
        if (overlap(p.x, p.y + dy, p.w, p.h, s)) {
          p.y = s.y - p.h;
          p.vy = SPRING_VY;
          p.onGround = false;
          bounced = true;
          break;
        }
      }
    }

    // 7) 竖直碰撞
    if (!bounced) {
      var ny = p.y + dy;
      p.onGround = false;
      if (dy >= 0) {
        var floor = Infinity;
        for (i = 0; i < S.solids.length; i++) {
          s = S.solids[i];
          if (p.x < s.x + s.w - EPS && p.x + p.w > s.x + EPS &&
              p.y + p.h <= s.y + EPS && ny + p.h >= s.y - EPS) {
            if (s.y < floor) { floor = s.y; }
          }
        }
        if (floor < Infinity) {
          p.y = floor - p.h;
          if (p.vy > 0) { p.vy = 0; }
          p.onGround = true;
        } else {
          p.y = ny;
        }
      } else {
        var ceiling = -Infinity;
        for (i = 0; i < S.solids.length; i++) {
          s = S.solids[i];
          if (p.x < s.x + s.w - EPS && p.x + p.w > s.x + EPS &&
              p.y >= s.y + s.h - EPS && ny < s.y + s.h) {
            if (s.y + s.h > ceiling) { ceiling = s.y + s.h; }
          }
        }
        if (ceiling > -Infinity) {
          p.y = ceiling;
          p.vy = 0;
        } else {
          p.y = ny;
        }
      }
    }

    // 8) 冲刺计时与落地重置
    if (p.dashTimer > 0) { p.dashTimer -= 1; }
    if (!wasOnGround && p.onGround) { S.dashReady = true; }

    // 9) 尖刺、能量核、终点门
    for (i = 0; i < S.spikes.length; i++) {
      if (overlap(p.x, p.y, p.w, p.h, S.spikes[i])) { loseLife(); return; }
    }
    for (i = 0; i < S.cores.items.length; i++) {
      var c = S.cores.items[i];
      if (!c.taken && overlap(p.x, p.y, p.w, p.h, c)) {
        c.taken = true;
        S.cores.collected += 1;
      }
    }
    if (!S.gateOpen && S.cores.collected >= S.cores.total) { S.gateOpen = true; }
    if (S.gateOpen && S.gate && overlap(p.x, p.y, p.w, p.h, S.gate)) { completeLevel(); return; }

    // 10) 传送门对：进入即送到配对门，速度原样保留；落地后才重新触发
    for (i = 0; i < S.portals.length; i++) {
      var pt = S.portals[i];
      if (!pt.inside && S.portalArmed && overlap(p.x, p.y, p.w, p.h, pt)) {
        teleport(pt);
        break;
      }
    }
    for (i = 0; i < S.portals.length; i++) {
      S.portals[i].inside = overlap(p.x, p.y, p.w, p.h, S.portals[i]);
    }
    if (p.onGround) { S.portalArmed = true; }

    // 11) 掉出底部
    if (p.y > STAGE_H) { loseLife(); return; }
  }

  function snapshot() {
    var p = S.player;
    return {
      player: {
        x: p.x, y: p.y, w: p.w, h: p.h,
        vx: p.vx, vy: p.vy, facing: p.facing,
        onGround: p.onGround, onWall: p.onWall,
        dashing: p.dashTimer > 0, dashTimer: p.dashTimer, dashDir: p.dashDir,
        wallJumpLock: p.wallJumpLock
      },
      cores: {
        total: S.cores.total,
        collected: S.cores.collected,
        items: S.cores.items.map(function (c) {
          return { id: c.id, x: c.x, y: c.y, w: c.w, h: c.h, taken: c.taken };
        })
      },
      gateOpen: S.gateOpen,
      dashReady: S.dashReady,
      lives: S.lives,
      level: S.levelIndex + 1,
      status: S.status,
      levelName: S.level.name,
      frame: S.frame,
      manual: manual,
      keys: { left: keys.left, right: keys.right },
      spawn: { x: S.level.spawn.x, y: S.level.spawn.y },
      gate: S.gate ? { id: S.gate.id, x: S.gate.x, y: S.gate.y, w: S.gate.w, h: S.gate.h } : null,
      springs: S.springs.map(function (r) { return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h }; }),
      spikes: S.spikes.map(function (r) { return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h }; }),
      portals: S.portals.map(function (r) {
        return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h, mate: r.mate, inside: r.inside };
      }),
      physics: {
        dt: DT, gravity: GRAVITY, jump: JUMP_V, wallJump: WALL_JUMP_V, wallJumpVx: WALL_JUMP_VX,
        run: RUN_SPEED, dashSpeed: DASH_SPEED, dashTime: DASH_TIME, dashFrames: DASH_FRAMES,
        spring: SPRING_VY, maxFall: MAX_FALL, wallSlideMax: WALL_SLIDE_MAX,
        wallJumpLock: WALL_JUMP_LOCK
      },
      stage: { w: STAGE_W, h: STAGE_H }
    };
  }

  function onKeyDown(e) {
    var k = e.key;
    if (k === 'ArrowLeft') { keys.left = true; e.preventDefault(); }
    else if (k === 'ArrowRight') { keys.right = true; e.preventDefault(); }
    else if (k === ' ' || k === 'Spacebar') { if (!e.repeat) { S.jumpQueued = true; } e.preventDefault(); }
    else if (k === 'Shift') { if (!e.repeat) { S.dashQueued = true; } e.preventDefault(); }
  }

  function onKeyUp(e) {
    var k = e.key;
    if (k === 'ArrowLeft') { keys.left = false; }
    else if (k === 'ArrowRight') { keys.right = false; }
  }

  function onBlur() {
    keys.left = false;
    keys.right = false;
  }

  function tick(ts) {
    window.requestAnimationFrame(tick);
    if (manual) { return; }
    if (!lastTs) { lastTs = ts; }
    var delta = Math.min(0.1, (ts - lastTs) / 1000);
    lastTs = ts;
    acc += delta;
    var guard = 0;
    while (acc >= DT && guard < 8) {
      frame();
      acc -= DT;
      guard += 1;
    }
    if (guard >= 8) { acc = 0; }
    render();
  }

  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('keyup', onKeyUp);
  window.addEventListener('blur', onBlur);

  Object.defineProperty(window, '__LEAP_STATE__', { get: snapshot, configurable: true });

  window.__LEAP_STEP__ = function (n) {
    var count = Math.floor(Number(n) || 0);
    if (count <= 0) {
      manual = false;
      lastTs = 0;
      acc = 0;
      return snapshot();
    }
    manual = true;
    for (var i = 0; i < count; i++) { frame(); }
    render();
    return snapshot();
  };

  loadLevel(0);
  window.requestAnimationFrame(tick);
})();
