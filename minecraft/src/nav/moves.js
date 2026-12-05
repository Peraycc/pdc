// Граф ходов: из узла n вызывает add(x, y, z, cost, move, extra).
// Цена — примерно в «секундах человека», чтобы сравнивать ходьбу, плавание и прыжки честно.
//
// Ходы: walk, up (шаг/прыжок на 1 вверх), drop (спуск/падение), jump (паркур через яму),
//       swim (по воде вбок), swim_up, swim_down, exit (из воды на берег на 1 выше),
//       climb_up, climb_down (лестница, лиана).
const { K, bubble } = require('./cells')

const DIR4 = [[1, 0], [-1, 0], [0, 1], [0, -1]]
const DIAG = [[1, 1], [1, -1], [-1, 1], [-1, -1]]

// ---------- урон от падения (как в игре) ----------
// урон = ceil((высота − 3) × множитель), множитель — по блоку, на который приземлились
function fallMult (b) {
  if (!b) return 1
  const n = b.name
  if (n === 'slime_block') return 0 // не приседая — без урона (отскок)
  if (n === 'hay_block' || n === 'honey_block') return 0.2
  if (n.endsWith('_bed')) return 0.5
  return 1
}
const fallDamage = (h, mult) => (h > 3 && mult > 0 ? Math.ceil((h - 3) * mult - 1e-9) : 0)

const AIR_MAX = 300 // тиков воздуха у игрока (15 с)
const AIR_RESERVE = 80 // не планировать так, чтобы осталось меньше 4 с
const AIR_COST = { swim: 11, swim_diag: 15, swim_up: 12, swim_down: 9 }
const AIR_COST_SPRINT = { swim: 6, swim_diag: 8, swim_up: 12, swim_down: 9 } // спринт-плавание ~3,7 бл/с

function expand (w, n, add, opt) {
  const { x, y, z } = n
  const feet = w.k(x, y, z)
  const inWater = feet === K.WATER
  const onClimb = feet === K.CLIMB
  // n.placed — под ногами блок, который поставим сами по пути (мост, столб)
  const grounded = n.placed || w.ground(x, y - 1, z) || w.k(x, y - 1, z) === K.CLIMB
  const canPlace = (opt.blocks || 0) > (n.used || 0)
  const used = { used: (n.used || 0) + 1, placed: true }
  const maxDrop = opt.maxDrop ?? 3

  // расход воздуха: под водой убывает, с головой над водой — восстанавливается
  const fast = !!opt.swimSprint // сыт — может плыть спринтом
  const air = (tx, ty, tz, kind) => (w.under(tx, ty, tz) ? (n.air ?? AIR_MAX) - (fast ? AIR_COST_SPRINT : AIR_COST)[kind] : AIR_MAX)
  const addAir = (tx, ty, tz, cost, move, kind) => {
    const a = air(tx, ty, tz, kind)
    if (a < AIR_RESERVE) return
    add(tx, ty, tz, cost, move, { air: a })
  }
  const extra = (tx, ty, tz) => {
    let c = 0
    if (w.flowing(tx, ty, tz)) c += 1.5 // течение: медленно, по возможности обойти
    if (w.thin(tx, ty, tz) || w.thin(tx, ty + 1, tz)) c += 0.8 // протискиваться мимо капельника — чуть дольше
    if (w.k(tx, ty, tz) === K.DOOR || w.k(tx, ty + 1, tz) === K.DOOR) c += 1.5
    if (w.nearLava(tx, ty, tz)) c += 10
    return c
  }

  if (!inWater && !onClimb && !grounded) {
    // висим в воздухе (старт в прыжке/падении) — только вниз до опоры
    const land = dropTarget(w, x, y, z, 64)
    if (land) add(x, land.y, z, 1, 'drop', {})
    return
  }

  // ---------- по горизонтали ----------
  let edge = false // рядом обрыв/яма — значит, имеет смысл искать прыжки
  for (const [dx, dz] of [...DIR4, ...DIAG]) {
    const diag = dx !== 0 && dz !== 0
    const tx = x + dx; const tz = z + dz
    if (diag && !(w.pass(x + dx, y, z) && w.pass(x + dx, y + 1, z) && w.pass(x, y, z + dz) && w.pass(x, y + 1, z + dz))) continue
    const base = diag ? 1.414 : 1

    if (inWater) {
      if (w.water(tx, y, tz) && w.pass(tx, y + 1, tz)) {
        const under = w.under(tx, y, tz)
        const mul = fast ? (under ? 1.3 : 1.2) : (under ? 2.4 : 1.9)
        addAir(tx, y, tz, base * mul + extra(tx, y, tz), 'swim', diag ? 'swim_diag' : 'swim')
      } else if (w.standable(tx, y, tz)) {
        add(tx, y, tz, base * 1.6 + extra(tx, y, tz), 'walk', {}) // мелководье → суша
      } else if (!diag && w.surface(x, y, z) && w.ground(tx, y, tz) && w.pass(x, y + 2, z) && w.standable(tx, y + 1, tz)) {
        add(tx, y + 1, tz, 3 + extra(tx, y + 1, tz), 'exit', {}) // выпрыгнуть на берег
      }
      continue
    }

    if (w.standable(tx, y, tz) && w.k(tx, y, tz) !== K.WATER) {
      // мимо капельников — только по прямой и если тело действительно пролезает (формы со сдвигом известны точно)
      const thin = w.thinCol(tx, y, tz) || w.thinCol(x, y, z)
      if (!thin || (!diag && w.passThin(x, y, z, tx, tz) !== null)) add(tx, y, tz, base + extra(tx, y, tz), 'walk', {})
      continue
    }
    if (w.water(tx, y, tz) && w.pass(tx, y + 1, tz)) {
      if (!diag) add(tx, y, tz, 2 + extra(tx, y, tz), 'swim', { air: AIR_MAX }) // зайти в воду
      continue
    }
    if (diag) {
      if (w.pass(tx, y, tz) && w.pass(tx, y + 1, tz) && !w.standable(tx, y, tz)) edge = true
      continue
    }

    // шаг/прыжок на блок вверх
    if (w.ground(tx, y, tz) && w.pass(x, y + 2, z) && w.standable(tx, y + 1, tz)) {
      add(tx, y + 1, tz, 2.2 + extra(tx, y + 1, tz), 'up', { rk: `${dx},${dz}` }) // rk: с какой стороны запрыгнули — от этого зависит разбег для прыжка со ступеньки
      continue
    }

    // спуск: шагнуть в пустоту и упасть на опору. Без урона: до 3 блоков, в воду с любой высоты, на слизь;
    // на сено/мёд/кровать — урон меньше (в пределах «бюджета»); на твёрдое высоко — только с ведром воды (сейв)
    if (w.pass(tx, y, tz) && w.pass(tx, y + 1, tz)) {
      const land = dropTarget(w, tx, y, tz, 40)
      if (land) {
        const h = y - land.y
        const dmg = land.water ? 0 : fallDamage(h, land.mult)
        const cost = 1 + 0.4 * Math.min(h, 6) + 0.1 * Math.max(0, h - 6) + extra(tx, land.y, tz)
        // «бюджет» урона — только для мягких блоков (сено, мёд, кровать); на обычный блок — без урона или с ведром
        const ok = h <= maxDrop || dmg === 0 || (land.mult < 1 && dmg <= (opt.fallBudget || 0))
        if (ok) add(tx, land.y, tz, cost + dmg * 4, 'drop', {})
        else if (opt.waterBucket && h <= 30 && land.mult === 1) add(tx, land.y, tz, cost + 3, 'drop', { mlg: true })
      }
      edge = true
      // мост: поставить блок под следующую клетку (с края, присев)
      if (grounded && canPlace && w.k(tx, y - 1, tz) === K.AIR && !w.water(tx, y, tz)) {
        add(tx, y, tz, 5 + extra(tx, y, tz), 'bridge', used)
      }
    }
  }

  // паркур: только у края (рядом есть яма) — прыжки в любую сторону, проверенные физикой
  if (edge && grounded && !onClimb && opt.jumpCheck) parkour(w, n, add, opt)

  // столб: подпрыгнуть и поставить блок под себя (стена выше 1 блока = столб + шаг наверх)
  if (grounded && canPlace && !inWater && !onClimb && w.k(x, y, z) === K.AIR && w.pass(x, y + 2, z) && w.k(x, y + 2, z) !== K.WATER) {
    add(x, y + 1, z, 5.5, 'pillar', used)
  }

  // ---------- по вертикали ----------
  if (inWater) {
    const bub = bubble(w.block(x, y, z))
    if (w.water(x, y + 1, z) && w.pass(x, y + 2, z) && bub !== 'down') addAir(x, y + 1, z, bub === 'up' ? 0.6 : 1.6, 'swim_up', 'swim_up')
    if (w.water(x, y - 1, z)) addAir(x, y - 1, z, bub === 'down' ? 0.6 : 1.3, 'swim_down', 'swim_down')
  }
  if (onClimb) {
    if (w.k(x, y + 1, z) === K.CLIMB && w.pass(x, y + 2, z)) add(x, y + 1, z, 1.5, 'climb_up', {})
    if (w.k(x, y - 1, z) === K.CLIMB || (w.pass(x, y - 1, z) && w.standable(x, y - 1, z))) add(x, y - 1, z, 1.2, 'climb_down', {})
  } else if (w.k(x, y - 1, z) === K.CLIMB) {
    add(x, y - 1, z, 1.2, 'climb_down', {})
  }
}

// Куда упадём из клетки (x,y,z): первая опора или вода внизу. mult — множитель урона по блоку приземления.
function dropTarget (w, x, y, z, maxScan) {
  for (let k = 1; k <= maxScan; k++) {
    const ty = y - k
    const kind = w.k(x, ty, z)
    if (kind === K.WATER) return { y: ty, water: true, mult: 0 }
    if (kind === K.LAVA || kind === K.HURT || kind === K.UNKNOWN) return null
    if (kind === K.THIN) return null // падать на сталагмит больно
    if (!w.pass(x, ty, z)) return null
    if (w.standable(x, ty, z)) return { y: ty, water: false, mult: kind === K.CLIMB ? 0 : fallMult(w.block(x, ty - 1, z)) }
  }
  return null
}

// Прыжки в любую сторону: прямо, по диагонали, со сдвигом вбок, вокруг стены (нео), под низким потолком.
// Цели — клетки в радиусе ~4,7 блока, на том же уровне, на 1 выше или до 2 ниже. Пешком туда по прямой не дойти
// (на линии есть яма). Каждый прыжок проверяется симуляцией физики (opt.jumpCheck): она и решает, хватит ли
// разбега, высоты потолка, получится ли облететь стену.
function parkour (w, n, add, opt) {
  const { x, y, z } = n
  const p = n.parent
  // подбег: прошлый ход — шаг по горизонтали на той же высоте; или запрыгнули на ступеньку на бегу (скорость остаётся)
  const pp = p && p.parent
  const runup = p && n.move === 'walk' && p.y === y ? { dx: x - p.x, dz: z - p.z }
    : p && n.move === 'up' && pp && p.move === 'walk' && pp.y === p.y ? { dx: x - p.x, dz: z - p.z } : null
  // шаг-прыжок по диагонали на 1 вверх (угол стены/колонны мешает пройти пешком): так лезут по башне-спирали,
  // где каждая следующая ступенька — на блок выше и по диагонали от прошлой
  if (w.pass(x, y + 2, z)) {
    for (const [dx, dz] of DIAG) {
      const tx = x + dx; const tz = z + dz; const ty = y + 1
      if (!w.standable(tx, ty, tz) || w.k(tx, ty, tz) === K.CLIMB || w.thin(tx, ty, tz) || !w.pass(tx, y + 2, tz)) continue
      const how = opt.jumpCheck({ x, y, z }, { x: tx, y: ty, z: tz }, null, false)
      if (how) add(tx, ty, tz, 2.3 + 1.2 + (how.neo ? 4 : 0), 'jump', { jump: how })
    }
  }
  for (let dx = -4; dx <= 4; dx++) {
    for (let dz = -4; dz <= 4; dz++) {
      const h = Math.hypot(dx, dz)
      if (h < 1.9 || h > (runup ? 4.7 : 4.0)) continue
      const tx = x + dx; const tz = z + dz
      const sx = Math.sign(dx); const sz = Math.sign(dz)
      // что на прямой между стартом и целью: яма (нет опоры) — нужен прыжок; бездна/лава под ямой — смертельно
      // стена на прямой (у края) — повод для нео: прыжок вокруг неё
      let gap = false; let deadly = false; let blocked = false
      const steps = Math.ceil(h * 3)
      for (let i = 1; i < steps; i++) {
        const cx = Math.floor(x + 0.5 + dx * i / steps); const cz = Math.floor(z + 0.5 + dz * i / steps)
        if ((cx === x && cz === z) || (cx === tx && cz === tz)) continue
        if (!w.pass(cx, y, cz) || !w.pass(cx, y + 1, cz)) { blocked = true; continue }
        if (!w.standable(cx, y, cz) && !w.water(cx, y, cz)) {
          gap = true
          if (!deadly) {
            const land = dropTarget(w, cx, y, cz, 40)
            deadly = !land || (!land.water && fallDamage(y - land.y, land.mult) > 0) || hasLavaBelow(w, cx, y, cz)
          }
        }
      }
      if (!gap && !blocked) continue
      if (blocked && !runup) continue // нео без разбега не выходит
      const neoOnly = blocked && !gap // смертельность нео не проверить строго (окно узкое) — просто дороже
      let landed = false
      for (const dh of [0, 1, -1, -2]) {
        if (dh === 1 && h > (runup ? 4.3 : 3.2)) continue // дальше решает физика: пустые прыжки отсеет jumpCheck
        const ty = y + dh
        if (!w.standable(tx, ty, tz) || w.k(tx, ty, tz) === K.CLIMB || w.thin(tx, ty, tz)) continue
        // прыгать вглубь площадки незачем, если ближняя к нам её клетка тоже годится (приземлимся на край и дойдём)
        const nearer = [[sx, 0], [0, sz], [sx, sz]].some(([bx, bz]) => (bx || bz) && !(tx - bx === x && tz - bz === z) &&
          Math.hypot(tx - bx - x, tz - bz - z) >= 1.9 && w.standable(tx - bx, ty, tz - bz) && w.k(tx - bx, ty, tz - bz) !== K.CLIMB)
        if (nearer) continue
        if (dh < 0 && !(w.pass(tx, y, tz) && w.pass(tx, y + 1, tz))) continue
        const how = opt.jumpCheck({ x, y, z }, { x: tx, y: ty, z: tz }, runup, deadly && !neoOnly)
        if (!how) continue
        add(tx, ty, tz, 1.5 + h * 1.1 + (dh > 0 ? 0.8 : 0) + (deadly ? 4 : 0) + (how.neo ? 4 : 0), 'jump', { jump: how })
        landed = true
        break // в этот столбик долетели — ниже/выше не нужно
      }
      // далеко вниз — только на мягкое: в воду, на слизь, на сено (урон в пределах «бюджета»)
      if (!landed && !neoOnly && w.pass(tx, y, tz) && w.pass(tx, y + 1, tz)) {
        const land = dropTarget(w, tx, y, tz, 40)
        if (land && y - land.y >= 3) {
          const fall = y - land.y + 1.25 // + высота прыжка
          const dmg = land.water ? 0 : fallDamage(fall, land.mult)
          if (dmg === 0 || (land.mult < 1 && dmg <= (opt.fallBudget || 0))) {
            const how = opt.jumpCheck({ x, y, z }, { x: tx, y: land.y, z: tz }, runup, false)
            if (how) add(tx, land.y, tz, 1.5 + h * 1.1 + 0.1 * (y - land.y) + dmg * 4, 'jump', { jump: how })
          }
        }
      }
    }
  }
}

function hasLavaBelow (w, x, y, z) {
  for (let k = 1; k <= 6; k++) {
    const kind = w.k(x, y - k, z)
    if (kind === K.LAVA) return true
    if (!w.pass(x, y - k, z)) return false
  }
  return false
}

module.exports = { expand, dropTarget, fallMult, fallDamage, AIR_MAX }
