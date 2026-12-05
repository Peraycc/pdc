// Симуляция физики игрока «в уме» тем же движком, что двигает бота (prismarine-physics).
// На LAN-сервере положение считает клиент, поэтому то, что удалось в симуляции, почти всегда удаётся и в игре.
const { Vec3 } = require('vec3')

const yawTo = (dx, dz) => Math.atan2(-dx, -dz) // соглашение mineflayer

function control (c = {}) {
  return { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false, ...c }
}

// Состояние для physics.simulatePlayer (без зависимости от инвентаря — подходит и тестовому боту)
function makeState (src = {}) {
  return {
    pos: src.pos ? src.pos.clone() : new Vec3(0, 0, 0),
    // стоящий на земле игрок всегда «падает» на −0,0784 за тик; с нулём первый тик считается полётом
    vel: src.vel ? src.vel.clone() : new Vec3(0, (src.onGround ?? true) ? -0.0784 : 0, 0),
    onGround: src.onGround ?? true,
    isInWater: src.isInWater ?? false,
    isInLava: false,
    isInWeb: false,
    isCollidedHorizontally: false,
    isCollidedVertically: false,
    elytraFlying: false,
    jumpTicks: src.jumpTicks ?? 0,
    jumpQueued: false,
    fireworkRocketDuration: 0,
    attributes: src.attributes,
    yaw: src.yaw ?? 0,
    pitch: src.pitch ?? 0,
    control: control(),
    jumpBoost: 0,
    speed: 0,
    slowness: 0,
    dolphinsGrace: 0,
    slowFalling: 0,
    levitation: 0,
    depthStrider: 0,
    elytraEquipped: false
  }
}

function stateFromBot (bot) {
  const e = bot.entity
  return makeState({ pos: e.position, vel: e.velocity, onGround: e.onGround, isInWater: e.isInWater, yaw: e.yaw, pitch: e.pitch, attributes: e.attributes, jumpTicks: bot.jumpTicks || 0 })
}

function cloneState (s) {
  const c = makeState({ pos: s.pos, vel: s.vel, onGround: s.onGround, isInWater: s.isInWater, yaw: s.yaw, pitch: s.pitch, attributes: s.attributes, jumpTicks: s.jumpTicks })
  c.isCollidedHorizontally = s.isCollidedHorizontally
  return c
}

// ---------------- прыжки ----------------
// План прыжка: { yaw — куда бежать перед отрывом, sprint, jumpAt — отрыв, когда центр тела ушёл от центра
// клетки старта на столько по направлению бега, steer — в воздухе доворачивать на цель (нео, «огибание») }.
// Как человек: короткую яму — шагом, длинную — с разбегом; над целью отпускает «вперёд».

// Управление прыжком на один тик (одно и то же в симуляции и в исполнителе)
// airTicks — сколько тиков уже в воздухе (для нео: сначала пролетаем мимо стены, потом доворачиваем)
function jumpStep (s, from, to, plan, jumped, airTicks = 0) {
  const fx = from.x + 0.5; const fz = from.z + 0.5
  const tx = to.x + 0.5; const tz = to.z + 0.5
  const rx = -Math.sin(plan.yaw); const rz = -Math.cos(plan.yaw)
  const along = (s.pos.x - fx) * rx + (s.pos.z - fz) * rz
  const jump = !jumped && s.onGround && along >= plan.jumpAt
  const left = Math.hypot(tx - s.pos.x, tz - s.pos.z)
  const airborne = jumped || jump
  // в воздухе: при steer — смотрим на цель (доворот, через steerAfter тиков), над целью отпускаем «вперёд»
  const steerNow = plan.steer && airTicks >= (plan.steerAfter || 0)
  const yaw = airborne && steerNow && left > 0.2 ? yawTo(tx - s.pos.x, tz - s.pos.z) : plan.yaw
  const toward = (tx - s.pos.x) * -Math.sin(yaw) + (tz - s.pos.z) * -Math.cos(yaw)
  const forward = !airborne || (left > 0.3 && toward > 0.25)
  // перелетаем (цель уже позади) — тормозим «назад», как игрок в длинном прыжке вниз
  const back = airborne && toward < -0.15
  return { along, yaw, c: control({ forward, back, sprint: plan.sprint && forward, jump }) }
}

// Сыграть прыжок до приземления. jumpNow — прыгнуть в первый же тик (исполнитель решает «прыгать ли сейчас»).
// margin — запас от края клетки приземления. Возвращает true, если стоим в целевой клетке.
function playJump (physics, world, s, from, to, plan, { jumpNow = false, margin = 0.05, maxTicks = 45 } = {}) {
  let jumped = false
  let air = 0
  // прыжок в воду: годится приземление в соседнюю клетку той же воды (точно в одну клетку с высоты не попасть)
  const tb = world.getBlock(new Vec3(to.x, to.y, to.z))
  const toWater = !!tb && tb.name === 'water'
  for (let t = 0; t < maxTicks; t++) {
    const r = jumpStep(s, from, to, jumpNow && !jumped ? { ...plan, jumpAt: -9 } : plan, jumped, air)
    s.yaw = r.yaw
    s.control = r.c
    if (r.c.jump) jumped = true
    if (jumped) air++
    if (!jumped && !s.onGround) return false // сошли с края, так и не прыгнув
    if (!jumped && t > 30) return false
    physics.simulatePlayer(s, world)
    if (jumped && t > 1 && (s.onGround || s.isInWater)) {
      const cx = Math.floor(s.pos.x); const cz = Math.floor(s.pos.z); const cy = Math.floor(s.pos.y + 0.6)
      if (toWater && s.isInWater) return Math.abs(cx - to.x) <= 1 && Math.abs(cz - to.z) <= 1
      if (cx === to.x && cz === to.z && cy === to.y) {
        const ox = s.pos.x - to.x; const oz = s.pos.z - to.z
        return ox > margin && ox < 1 - margin && oz > margin && oz < 1 - margin
      }
      if (s.onGround && cy >= Math.min(from.y, to.y)) {
        // приземлились по пути (на край старта или рядом) — не то
        if (!(cx === from.x && cz === from.z)) return false
      }
    }
    if (s.pos.y < Math.min(from.y, to.y) - 2.5) return false
    // явный промах: улетели дальше цели или ниже её уровня — дальше не считаем
    if (jumped && air > 3 && s.pos.y < to.y - (toWater ? 1.5 : 0.6)) return false
  }
  return false
}

const VARIANTS = [
  { sprint: false, jumpAt: 0.55 }, { sprint: false, jumpAt: 0.75 }, { sprint: false, jumpAt: 0.35 },
  { sprint: true, jumpAt: 0.75 }, { sprint: true, jumpAt: 0.55 }, { sprint: true, jumpAt: 0.35 }
]

const RUN_VEL = 0.1532 // установившаяся vel на спринте (замерено той же физикой)
const WALK_VEL = 0.1179

// нео: только на спринте; удачный отрыв — в узком окне около 0,5 (найдено перебором)
const NEO_VARIANTS = [0.45, 0.5, 0.55, 0.4, 0.6, 0.35].map(jumpAt => ({ sprint: true, jumpAt }))
// нео без разбега — короткий шаг-прыжок по диагонали на 1 вверх вокруг угла стены (башня-спираль): отрыв почти с места
const NEO_STILL = [0.1, 0.2, 0.3, 0.4].flatMap(jumpAt => [true, false].map(sprint => ({ sprint, jumpAt })))

// Свободна ли прямая для тела от центра from до центра to (на уровне ног и головы) — иначе нужен нео
function straightClear (world, from, to) {
  const ax = from.x + 0.5; const az = from.z + 0.5; const bx = to.x + 0.5; const bz = to.z + 0.5
  const n = Math.ceil(Math.hypot(bx - ax, bz - az) / 0.2)
  const ys = [Math.max(from.y, to.y), Math.max(from.y, to.y) + 1]
  for (let i = 1; i < n; i++) {
    const x = ax + (bx - ax) * i / n; const z = az + (bz - az) * i / n
    for (const [ox, oz] of [[0.3, 0.3], [-0.3, -0.3], [0.3, -0.3], [-0.3, 0.3]]) {
      for (const y of ys) {
        const b = world.getBlock(new Vec3(Math.floor(x + ox), y, Math.floor(z + oz)))
        if (b && b.boundingBox === 'block' && b.shapes && b.shapes.length) return false
      }
    }
  }
  return true
}

// Проверка прыжка из клетки from (ноги) в клетку to при планировании.
// runup — откуда подбегаем: { dx, dz } (прошлый ход пути шёл по прямой с той же высоты) или null — прыжок с места;
// strict — над лавой/бездной: прыжок должен удаваться и со смещением старта вбок на 0,15. Возвращает план или null.
function checkJump (physics, world, from, to, runup, strict = false) {
  const dx = to.x - from.x; const dz = to.z - from.z
  const direct = yawTo(dx, dz)
  const straight = straightClear(world, from, to)
  // прямо (в т.ч. по диагонали), а если прямая перекрыта — разбег наискось и доворот в воздухе (нео).
  // Нео без разбега физически не выходит (проверено перебором) — только с подбегом.
  let strategies
  if (straight) strategies = [{ yaw: direct, steer: false }, { yaw: direct, steer: true }]
  else if (runup || Math.hypot(dx, dz) < 2) {
    strategies = [-1, 1].flatMap(sgn => [0.3, 0.45, 0.6, 0.8].flatMap(a => [0, 2, 4].map(after =>
      ({ yaw: direct + sgn * a, steer: true, steerAfter: after, neo: true }))))
  } else return null
  const sides = strict ? [0, 0.15, -0.15] : [0]
  const ru = runup ? norm(runup) : null
  for (const st of strategies) {
    for (const v of (st.neo ? (ru ? NEO_VARIANTS : NEO_STILL) : VARIANTS)) {
      const plan = { ...st, ...v }
      const rx = -Math.sin(plan.yaw); const rz = -Math.cos(plan.yaw)
      const ok = sides.every(side => {
        // подбегаем по направлению прошлого хода: на 0,5 блока (прямо) или с целого блока (нео)
        const back = ru ? (st.neo ? 1.0 : 0.5) : 0
        const sx = from.x + 0.5 - (ru ? ru.x : 0) * back - rz * side
        const sz = from.z + 0.5 - (ru ? ru.z : 0) * back + rx * side
        const s = makeState({ pos: new Vec3(sx, from.y, sz), yaw: plan.yaw })
        // скорость на разбеге: в состоянии хранится уже после трения о землю — 0,153 на спринте, 0,118 шагом
        // (раньше ставил 0,28 — это пройденное за тик, а не vel; прыжки с разбега выходили «в уме», но не в жизни)
        if (ru) { const sp = v.sprint ? RUN_VEL : WALK_VEL; s.vel.x = ru.x * sp; s.vel.z = ru.z * sp }
        // нео приземляется у самого края цели — иначе он физически не выходит; далеко вниз — полёт длиннее
        return playJump(physics, world, s, from, to, plan, { margin: st.neo ? 0 : 0.05, maxTicks: 45 + 4 * Math.max(0, from.y - to.y) })
      })
      if (ok) return plan
    }
  }
  return null
}

// Подобрать прыжок под настоящее положение и скорость (у края, если заранее посчитанный план не выходит):
// перебор направления разбега вокруг plan.yaw, точки отрыва и момента доворота той же симуляцией.
function findJumpFromState (physics, world, s0, from, to, plan, margin = 0) {
  const direct = yawTo(to.x - from.x, to.z - from.z)
  const yaws = []
  for (const a of [0, 0.1, -0.1, 0.2, -0.2, 0.3, -0.3]) yaws.push(plan.yaw + a)
  if (plan.neo) for (const a of [0.3, 0.45, 0.6, 0.8]) yaws.push(direct + a, direct - a)
  const ats = plan.neo ? [-9, 0.1, 0.2, 0.3, 0.4, 0.45, 0.5, 0.55, 0.6, 0.7] : [-9, 0.35, 0.55, 0.75]
  for (const yaw of yaws) {
    for (const jumpAt of ats) {
      for (const steerAfter of plan.neo ? [0, 2, 4] : [0]) {
        for (const sprint of plan.neo ? [true, false] : [plan.sprint, !plan.sprint]) {
          const p = { ...plan, yaw, jumpAt, steerAfter, sprint, steer: plan.steer || plan.neo }
          const s = cloneState(s0); s.yaw = yaw
          const maxTicks = 45 + 4 * Math.max(0, from.y - to.y)
          if (playJump(physics, world, s, from, to, p, { margin, jumpNow: jumpAt === -9, maxTicks })) return { ...p, jumpAt: jumpAt === -9 ? -9 : jumpAt }
        }
      }
    }
  }
  return null
}

function norm (v) { const l = Math.hypot(v.dx, v.dz) || 1; return { x: v.dx / l, z: v.dz / l } }

// Лестница/лиана ловит тело: падение остановлено и урона не будет (fallDistance на зацепе сбрасывается).
// Та же логика, что у prismarine-physics isOnLadder — чтобы симуляция совпадала с реальным поведением.
function onClimbable (world, pos) {
  const b = world.getBlock(pos)
  return !!b && (b.name === 'ladder' || b.name === 'vine' || b.name.endsWith('_vines') || b.name.endsWith('_vines_plant'))
}

// Прогноз для страховки у края: держим управление c ctlTicks тиков, потом «отпускаем клавиши» и смотрим,
// где окажемся. Возвращает { fall, landed, lava }.
function predictFall (physics, world, s0, c, ctlTicks = 10, maxTicks = 40) {
  const s = cloneState(s0)
  const y0 = s.pos.y
  let peak = y0
  for (let t = 0; t < maxTicks; t++) {
    s.control = control(t < ctlTicks ? c : { sneak: c.sneak })
    physics.simulatePlayer(s, world)
    if (s.isInLava) return { fall: peak - s.pos.y, landed: true, lava: true, pos: s.pos }
    peak = Math.max(peak, s.pos.y)
    if (s.isInWater) return { fall: 0, landed: true, water: true, pos: s.pos }
    if (onClimbable(world, s.pos)) return { fall: 0, landed: true, ladder: true, pos: s.pos }
    if (s.onGround && t > 0 && s.pos.y >= y0 - 0.6) { if (t >= ctlTicks + 4) return { fall: 0, landed: true, pos: s.pos } }
    if (s.onGround && s.pos.y < y0 - 0.6) return { fall: peak - s.pos.y, landed: true, pos: s.pos }
  }
  return { fall: peak - s.pos.y, landed: false }
}

module.exports = { yawTo, control, makeState, stateFromBot, cloneState, checkJump, jumpStep, playJump, predictFall, findJumpFromState }
