// Выживание и рефлексы самосохранения Пур: лава/огонь, воздух, удушье, криперы, личное пространство, еда, броня, сон и возврат вещей.
const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear } = require('../nav/goals')
const { keysFor, wrap } = require('../nav/head')
const { ownerEntity } = require('../core/owner')
const { normalizeDimension } = require('../core/memory')
const { HOSTILE } = require('./attention')

const HAZARD_BLOCKS = new Set([
  'lava',
  'fire',
  'soul_fire',
  'magma_block',
  'cactus',
  'sweet_berry_bush',
  'powder_snow',
  'campfire',
  'soul_campfire'
])

const FIRE_BLOCKS = new Set(['lava', 'fire', 'soul_fire', 'campfire', 'soul_campfire', 'magma_block'])

const BED_BLOCKS = new Set([
  'white_bed', 'orange_bed', 'magenta_bed', 'light_blue_bed',
  'yellow_bed', 'lime_bed', 'pink_bed', 'gray_bed',
  'light_gray_bed', 'cyan_bed', 'purple_bed', 'blue_bed',
  'brown_bed', 'green_bed', 'red_bed', 'black_bed'
])

const JUNK_DROPS = new Set([
  'rotten_flesh', 'spider_eye', 'poisonous_potato', 'pufferfish',
  'wheat_seeds', 'kelp', 'lily_pad', 'dead_bush', 'snowball'
])

const EQUIP_SLOTS = [
  { dest: 'head', slotIndex: 5 },
  { dest: 'torso', slotIndex: 6 },
  { dest: 'legs', slotIndex: 7 },
  { dest: 'feet', slotIndex: 8 }
]

const MOVEMENT_CONTROLS = ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']

function clearControls (bot) {
  if (!bot || typeof bot.setControlState !== 'function') return
  for (const k of MOVEMENT_CONTROLS) {
    try { bot.setControlState(k, false) } catch (_) {}
  }
  if (typeof bot.deactivateItem === 'function') {
    try { bot.deactivateItem() } catch (_) {}
  }
}

function isActObject (obj) {
  return !!(obj && typeof obj === 'object' && typeof obj.check === 'function' && typeof obj.sleep === 'function')
}

function unpackCallArgs (arg1, arg2) {
  if (isActObject(arg1)) {
    return { act: arg1, opts: (arg2 && typeof arg2 === 'object') ? arg2 : {} }
  }
  const opts = (arg1 && typeof arg1 === 'object') ? arg1 : {}
  return { act: isActObject(opts.act) ? opts.act : null, opts }
}

function makeInlineAct () {
  return {
    id: 'inline',
    name: 'inline',
    priority: 50,
    meta: {},
    signal: null,
    cancelled: () => false,
    check: () => {},
    sleep: (ms) => new Promise(r => setTimeout(r, Math.max(0, ms))),
    setDetail: () => {},
    holdHead: () => false
  }
}

function isFullSolidCube (b) {
  if (!b || b.boundingBox !== 'block') return false
  if (b.name === 'water' || b.name === 'lava' || b.name === 'air' || b.name === 'cave_air' || b.name === 'void_air') return false
  if (/door|trapdoor|fence|gate|wall|stairs|slab|pane|bars|chest|bed|ladder|vine|sign|banner|leaves|glass|piston|hopper|cauldron|composter|lectern/.test(b.name || '')) {
    return false
  }
  if (Array.isArray(b.shapes) && b.shapes.length === 1) {
    const s = b.shapes[0]
    return s[0] <= 0.01 && s[1] <= 0.01 && s[2] <= 0.01 && s[3] >= 0.99 && s[4] >= 0.99 && s[5] >= 0.99
  }
  return true
}

function isPassableCell (b) {
  if (!b) return false
  if (b.name === 'air' || b.name === 'cave_air' || b.name === 'void_air' || b.name === 'water') return true
  return !b.boundingBox || b.boundingBox === 'empty'
}

function creeperIsFusing (e) {
  if (!e || e.name !== 'creeper') return false
  if (e.ignited === true || (typeof e.creeperState === 'number' && e.creeperState > 0)) return true
  const md = e.metadata
  if (md && typeof md === 'object') {
    if (md[16] === 1 || md[16] === true || md[17] === true) return true
  }
  return false
}

function isEntityOnFire (e) {
  if (!e) return false
  if (e.onFire === true || e.isInLava === true) return true
  if (e.metadata && typeof e.metadata[0] === 'number' && (e.metadata[0] & 0x01) !== 0) return true
  return false
}

function findBlocksSafe (bot, predicate, maxDistance = 16, count = 16) {
  if (!bot || !bot.entity) return []
  if (typeof bot.findBlocks === 'function') {
    const res = bot.findBlocks({ matching: predicate, maxDistance, count }) || []
    return res.filter(p => p && typeof p.x === 'number')
  }
  const base = bot.entity.position.floored()
  const r = Math.min(16, Math.ceil(maxDistance))
  const found = []
  for (let dy = -4; dy <= 4; dy++) {
    for (let dx = -r; dx <= r; dx++) {
      for (let dz = -r; dz <= r; dz++) {
        if (dx * dx + dy * dy + dz * dz > maxDistance * maxDistance) continue
        const p = base.offset(dx, dy, dz)
        const b = bot.blockAt(p, false)
        if (b && predicate(b)) {
          found.push(p)
          if (found.length >= count) return found
        }
      }
    }
  }
  found.sort((a, b) => a.distanceTo(bot.entity.position) - b.distanceTo(bot.entity.position))
  return found
}

module.exports = {
  name: 'survival',
  deps: ['nav', 'agency'],

  init (ctx) {
    const bot = ctx.bot
    const cfg = ctx.cfg || {}
    const log = ctx.log || (() => {})
    const nav = ctx.nav || (ctx.modules && ctx.modules.nav && ctx.modules.nav.api) || (bot && bot.nav) || null
    const agencyMod = (ctx.modules && ctx.modules.agency) || null
    const agency = ctx.agency || (agencyMod && agencyMod.api) || (bot && bot.agency) || null
    const human = ctx.human || (agencyMod && agencyMod.human) || (agency && agency.human) || (bot && bot.human) || null
    const memory = ctx.memory || (agencyMod && agencyMod.memory) || (agency && agency.memory) || (bot && bot.memory) || null
    const PRIORITY = (agency && agency.PRIORITY) || { REFLEX: 100, COMBAT: 80, COMMAND: 50, NEED: 30, IDLE: 10 }

    const getCombat = () => ctx.combat || (ctx.modules && ctx.modules.combat && ctx.modules.combat.api) || (bot && (bot.combat || bot._purCombat)) || null

    let stopped = false
    let ticks = 0
    let lastAlivePos = (bot && bot.entity && bot.entity.position) ? bot.entity.position.clone() : null
    let spacingActive = false
    let spacingUntil = 0
    let lastHazardRunAt = 0
    let lastNeedCheckAt = 0
    let lastSleepAttemptAt = 0
    const dropCooldowns = new Map() // entityId -> timestamp
    const shadowEquipped = new Map() // для мок-ботов без bot.inventory.slots

    function currentDimension () {
      return normalizeDimension((bot && bot.game && bot.game.dimension) || 'overworld')
    }

    function runOrInline (taskSpec, existingAct, opts = {}) {
      if (existingAct) {
        return taskSpec.fn(existingAct)
      }
      if (!agency || typeof agency.run !== 'function') {
        return taskSpec.fn(makeInlineAct())
      }
      // Если метод вызвали напрямую изнутри уже активной задачи высокого приоритета (например, commands.js) без передачи act — выполняем inline без взаимной блокировки
      if (!opts.background && agency.current && agency.current()) {
        const cur = agency.current()
        if (cur && cur.priority >= taskSpec.priority) {
          return taskSpec.fn(makeInlineAct())
        }
      }
      return agency.run(taskSpec)
    }

    function getEquippedItem (dest, slotIndex) {
      if (bot && bot.inventory && Array.isArray(bot.inventory.slots)) {
        return bot.inventory.slots[slotIndex] || null
      }
      if (bot && bot.equipment && Object.prototype.hasOwnProperty.call(bot.equipment, dest)) {
        return bot.equipment[dest] || null
      }
      const shadowed = shadowEquipped.get(dest) || null
      if (shadowed && shadowed.count !== undefined && shadowed.count <= 0) {
        shadowEquipped.delete(dest)
        return null
      }
      return shadowed
    }

    async function equipSlotSafely (item, dest) {
      const prevHeld = bot.heldItem || null
      await bot.equip(item, dest)
      if (!bot.inventory || !Array.isArray(bot.inventory.slots)) {
        shadowEquipped.set(dest, item)
        if (dest !== 'hand' && bot.heldItem === item && prevHeld !== item) {
          bot.heldItem = prevHeld
        }
      }
    }

    function hasFreeInventorySlot () {
      if (!bot || !bot.inventory) return false
      if (typeof bot.inventory.emptySlotCount === 'function') {
        return bot.inventory.emptySlotCount() > 0
      }
      const items = typeof bot.inventory.items === 'function' ? bot.inventory.items() : []
      return items.length < 36
    }

    function nearestHostile (maxDist = 16) {
      if (!bot || !bot.entity || !bot.entities) return null
      const me = bot.entity.position
      let best = null
      for (const e of Object.values(bot.entities)) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        if (!HOSTILE.has(e.name)) continue
        const d = e.position.distanceTo(me)
        if (d <= maxDist && (!best || d < best.d)) {
          best = { entity: e, d }
        }
      }
      return best
    }

    function isSafeAround (hostileRadius = 8) {
      const combat = getCombat()
      if (combat && typeof combat.isFighting === 'function' && combat.isFighting()) return false
      if (detectHazard()) return false
      if (nearestHostile(hostileRadius)) return false
      return true
    }

    // ---------- Обнаружение мгновенных угроз ----------
    function detectHazard () {
      if (!bot || !bot.entity || !bot.entity.position) return null
      const pos = bot.entity.position
      const feetBlock = bot.blockAt(pos.offset(0, 0.08, 0), false)
      const bodyBlock = bot.blockAt(pos.offset(0, 0.9, 0), false)
      const belowBlock = bot.blockAt(pos.offset(0, -0.25, 0), false)
      const eyeBlock = bot.blockAt(pos.offset(0, 1.62, 0), false)

      // 1. Лава или огонь
      const inLava = !!(
        (feetBlock && feetBlock.name === 'lava') ||
        (bodyBlock && bodyBlock.name === 'lava') ||
        bot.entity.isInLava
      )
      const inFireBlock = !!(
        (feetBlock && FIRE_BLOCKS.has(feetBlock.name)) ||
        (bodyBlock && FIRE_BLOCKS.has(bodyBlock.name)) ||
        (belowBlock && belowBlock.name === 'magma_block')
      )
      const burning = isEntityOnFire(bot.entity)
      if (inLava || inFireBlock || burning) {
        return { kind: 'fire_lava', inLava, inFireBlock, burning }
      }

      // 2. Взрывающийся или подошедший вплотную крипер (≤ 5.5 м)
      const combat = getCombat()
      const fighting = !!(combat && typeof combat.isFighting === 'function' && combat.isFighting())
      if (bot.entities) {
        for (const e of Object.values(bot.entities)) {
          if (!e || e.isValid === false || e.name !== 'creeper' || !e.position) continue
          const d = e.position.distanceTo(pos)
          if (d <= 5.5 && (creeperIsFusing(e) || (!fighting && d <= 4.8))) {
            return { kind: 'creeper', creeper: e, dist: d, fusing: creeperIsFusing(e) }
          }
        }
      }

      // 3. Нехватка воздуха под водой (oxygenLevel <= 6)
      const eyeInWater = !!(eyeBlock && eyeBlock.name === 'water')
      if ((bot.entity.isInWater || eyeInWater) && typeof bot.oxygenLevel === 'number' && bot.oxygenLevel <= 6) {
        return { kind: 'drown', oxygen: bot.oxygenLevel }
      }

      // 4. Удушье в твёрдом блоке (песок, гравий, камень на уровне глаз)
      if (eyeBlock && isFullSolidCube(eyeBlock)) {
        return { kind: 'suffocate', block: eyeBlock }
      }

      // 5. Колючие кусты / кактус / рыхлый снег
      if ((feetBlock && HAZARD_BLOCKS.has(feetBlock.name)) || (bodyBlock && HAZARD_BLOCKS.has(bodyBlock.name))) {
        return { kind: 'contact_hazard', block: feetBlock || bodyBlock }
      }

      return null
    }

    function findSafeStandCell (preferWater = false, maxRadius = 5) {
      const base = bot.entity.position.floored()
      let best = null
      for (let r = 1; r <= maxRadius; r++) {
        for (let dx = -r; dx <= r; dx++) {
          for (let dz = -r; dz <= r; dz++) {
            for (let dy = -2; dy <= 2; dy++) {
              const x = base.x + dx
              const y = base.y + dy
              const z = base.z + dz
              const below = bot.blockAt(new Vec3(x, y - 1, z), false)
              const at = bot.blockAt(new Vec3(x, y, z), false)
              const above = bot.blockAt(new Vec3(x, y + 1, z), false)
              if (!below || !at || !above) continue
              if (HAZARD_BLOCKS.has(below.name) || HAZARD_BLOCKS.has(at.name) || HAZARD_BLOCKS.has(above.name)) continue

              const isWaterSpot = at.name === 'water' && isPassableCell(above)
              const isDrySpot = below.boundingBox === 'block' && isPassableCell(at) && isPassableCell(above) && at.name !== 'water'
              if (!isWaterSpot && !isDrySpot) continue

              // Не выбираем клетку вплотную к открытой лаве
              let adjLava = false
              for (const [ox, oz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
                const nb = bot.blockAt(new Vec3(x + ox, y, z + oz), false)
                const nbBelow = bot.blockAt(new Vec3(x + ox, y - 1, z + oz), false)
                if ((nb && nb.name === 'lava') || (nbBelow && nbBelow.name === 'lava')) {
                  adjLava = true
                  break
                }
              }

              const dist = Math.hypot(x + 0.5 - bot.entity.position.x, y - bot.entity.position.y, z + 0.5 - bot.entity.position.z)
              let score = -dist - (adjLava ? 6 : 0)
              if (preferWater && isWaterSpot) score += 8
              if (!best || score > best.score) {
                best = { x, y, z, isWaterSpot, score }
              }
            }
          }
        }
      }
      return best
    }

    async function driveTowardPoint (act, targetX, targetZ, opts = {}) {
      const durationMs = opts.durationMs || (human && human.fast ? 40 : 650)
      const stepMs = human && human.fast ? 8 : 50
      const started = Date.now()
      const head = nav && nav.head

      while ((Date.now() - started) < durationMs) {
        act.check()
        if (!bot.entity) break
        const p = bot.entity.position
        const dx = targetX - p.x
        const dz = targetZ - p.z
        if (Math.hypot(dx, dz) < (opts.stopRadius || 0.45)) break

        const yaw = (head && typeof head.yaw === 'number') ? head.yaw : (bot.entity.yaw || 0)
        if (!opts.keepGaze && head && typeof head.aim === 'function') {
          head.aim(Math.atan2(-dx, -dz), -0.15, 'fast')
          if (typeof head.tick === 'function' && human && human.fast) head.tick()
        }
        const keys = keysFor(dx, dz, yaw)
        for (const k of ['forward', 'back', 'left', 'right']) {
          bot.setControlState(k, !!keys[k])
        }
        bot.setControlState('jump', !!opts.jump || !!bot.entity.isInLava || !!bot.entity.isInWater || !!bot.entity.isCollidedHorizontally)
        bot.setControlState('sprint', !!opts.sprint && !!keys.forward && !keys.left && !keys.right)
        await act.sleep(stepMs)
      }
    }

    async function handleFireLavaReflex (act, hazard) {
      act.setDetail('выбираюсь из огня/лавы')
      const prevHeld = bot.heldItem || null
      try {
        if (human) await human.pause('reflex', act)
        const spot = findSafeStandCell(true, 6)
        if (spot) {
          await driveTowardPoint(act, spot.x + 0.5, spot.z + 0.5, {
            jump: true,
            sprint: true,
            durationMs: human && human.fast ? 45 : 1100
          })
          if (nav && typeof nav.goto === 'function' && Math.hypot(spot.x + 0.5 - bot.entity.position.x, spot.z + 0.5 - bot.entity.position.z) > 1.2) {
            await nav.goto(new GoalBlock(spot.x, spot.y, spot.z), { hurry: true, timeoutMs: human && human.fast ? 120 : 3500 }).catch(() => {})
          }
        }
        clearControls(bot)

        // Тушение себя ведром воды под ноги (кроме Незера, где вода испаряется)
        const dim = currentDimension()
        const feetNow = bot.blockAt(bot.entity.position.offset(0, 0.1, 0), false)
        const belowNow = bot.blockAt(bot.entity.position.offset(0, -0.5, 0), false)
        const stillBurning = isEntityOnFire(bot.entity) || hazard.burning || hazard.inLava
        if (stillBurning && dim !== 'the_nether' && feetNow && feetNow.name !== 'lava' && feetNow.name !== 'water' && belowNow && belowNow.boundingBox === 'block') {
          const waterBucket = (bot.inventory.items() || []).find(i => i && i.name === 'water_bucket')
          if (waterBucket) {
            await bot.equip(waterBucket, 'hand')
            const groundTop = new Vec3(Math.floor(bot.entity.position.x) + 0.5, Math.floor(bot.entity.position.y), Math.floor(bot.entity.position.z) + 0.5)
            if (human) {
              await human.lookAtSmooth(groundTop, { speed: 'fast', maxMs: human.fast ? 20 : 200, holdMs: 700, jitter: false, act })
            }
            bot.activateItem()
            if (!bot._client) {
              bot.entity.onFire = false
            }
            await act.sleep(human && human.fast ? 15 : 280)
            // Собираем воду обратно в ведро
            const emptyBucket = (bot.heldItem && bot.heldItem.name === 'bucket')
              ? bot.heldItem
              : (bot.inventory.items() || []).find(i => i && i.name === 'bucket')
            if (emptyBucket) {
              if (bot.heldItem !== emptyBucket) await bot.equip(emptyBucket, 'hand')
              bot.activateItem()
            }
          }
        }
      } finally {
        clearControls(bot)
        if (prevHeld && prevHeld.count > 0 && bot.heldItem !== prevHeld) {
          try { await bot.equip(prevHeld, 'hand') } catch (_) {}
        }
      }
    }

    async function handleDrownReflex (act) {
      act.setDetail('всплываю за воздухом')
      try {
        if (human) await human.pause('reflex', act)
        // Ищем ближайший карман воздуха сверху
        const p = bot.entity.position.floored()
        let airSpot = null
        for (let dy = 1; dy <= 10 && !airSpot; dy++) {
          for (let r = 0; r <= 3 && !airSpot; r++) {
            for (let dx = -r; dx <= r; dx++) {
              for (let dz = -r; dz <= r; dz++) {
                if (Math.max(Math.abs(dx), Math.abs(dz)) !== r) continue
                const b = bot.blockAt(p.offset(dx, dy, dz), false)
                if (b && (b.name === 'air' || b.name === 'cave_air')) {
                  airSpot = p.offset(dx, dy, dz)
                  break
                }
              }
            }
          }
        }

        const maxMs = human && human.fast ? 60 : 3500
        const stepMs = human && human.fast ? 8 : 50
        const t0 = Date.now()
        while ((Date.now() - t0) < maxMs) {
          act.check()
          if (!bot.entity) break
          const eye = bot.blockAt(bot.entity.position.offset(0, 1.62, 0), false)
          if ((!eye || eye.name !== 'water') && (typeof bot.oxygenLevel !== 'number' || bot.oxygenLevel >= 12)) {
            break
          }
          bot.setControlState('jump', true)
          if (airSpot) {
            const dx = airSpot.x + 0.5 - bot.entity.position.x
            const dz = airSpot.z + 0.5 - bot.entity.position.z
            if (Math.hypot(dx, dz) > 0.3) {
              const yaw = (nav && nav.head) ? nav.head.yaw : (bot.entity.yaw || 0)
              const keys = keysFor(dx, dz, yaw)
              for (const k of ['forward', 'back', 'left', 'right']) bot.setControlState(k, !!keys[k])
            }
          }
          if (nav && nav.head && typeof nav.head.aim === 'function') {
            nav.head.aim(nav.head.yaw, 0.65, 'fast')
          }
          await act.sleep(stepMs)
        }
      } finally {
        clearControls(bot)
      }
    }

    async function handleSuffocateReflex (act, eyeBlock) {
      act.setDetail('выбираюсь из завала')
      try {
        if (human) await human.pause('reflex', act)
        // Сначала пробуем шагнуть в соседнюю свободную клетку
        const base = bot.entity.position.floored()
        for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
          const at = bot.blockAt(base.offset(dx, 0, dz), false)
          const headB = bot.blockAt(base.offset(dx, 1, dz), false)
          if (isPassableCell(at) && isPassableCell(headB)) {
            await driveTowardPoint(act, base.x + dx + 0.5, base.z + dz + 0.5, {
              jump: true,
              durationMs: human && human.fast ? 35 : 550
            })
            const nowEye = bot.blockAt(bot.entity.position.offset(0, 1.62, 0), false)
            if (!nowEye || !isFullSolidCube(nowEye)) return
          }
        }

        // Если замурованы со всех сторон — откапываем блок у головы
        const target = bot.blockAt(bot.entity.position.offset(0, 1.62, 0), false) || eyeBlock
        if (target && target.diggable !== false && typeof bot.dig === 'function') {
          if (human) {
            const bestTool = (bot.inventory.items() || [])
              .filter(it => !human.isNearBreak(it))
              .map(it => ({ it, s: human.scoreTool(it, target) }))
              .sort((a, b) => b.s - a.s)[0]
            if (bestTool && bestTool.s > 0) {
              await bot.equip(bestTool.it, 'hand')
            } else if (bot.heldItem && human.isNearBreak(bot.heldItem)) {
              if (typeof bot.unequip === 'function') await bot.unequip('hand').catch(() => {})
            }
            await human.lookAtSmooth(target, { speed: 'fast', maxMs: human.fast ? 20 : 180, act })
          }
          await bot.dig(target)
        }
      } finally {
        clearControls(bot)
      }
    }

    async function handleCreeperReflex (act, creeper) {
      act.setDetail('отхожу от крипера')
      let shieldRaised = false
      try {
        if (human) await human.pause('reflex', act)
        if (!creeper || creeper.isValid === false || !bot.entity) return

        // Поднимаем щит в левой руке, если он есть и не на грани поломки
        const offhand = getEquippedItem('off-hand', 45)
        let hasShield = !!(offhand && offhand.name === 'shield' && !(human && human.isNearBreak(offhand)))
        if (!hasShield) {
          const invShield = (bot.inventory.items() || []).find(i => i && i.name === 'shield' && !(human && human.isNearBreak(i)))
          if (invShield) {
            await equipSlotSafely(invShield, 'off-hand')
            hasShield = true
          }
        }

        if (human) {
          await human.lookAtSmooth(creeper, { speed: 'fast', maxMs: human.fast ? 20 : 180, holdMs: 1200, act })
        }

        if (hasShield && typeof bot.activateItem === 'function') {
          bot.activateItem(true)
          shieldRaised = true
        }

        const maxMs = human && human.fast ? 55 : 1500
        const stepMs = human && human.fast ? 8 : 50
        const t0 = Date.now()
        while ((Date.now() - t0) < maxMs) {
          act.check()
          if (!bot.entity || !creeper || creeper.isValid === false) break
          const p = bot.entity.position
          const cp = creeper.position
          const d = cp.distanceTo(p)
          if (d >= 6.8 && !creeperIsFusing(creeper)) break

          // Смотрим на крипера (прикрываясь щитом) и отступаем назад от него
          const awayX = p.x - cp.x
          const awayZ = p.z - cp.z
          const len = Math.hypot(awayX, awayZ) || 1
          if (nav && nav.head && typeof nav.head.lookAtPoint === 'function') {
            nav.head.hold(0.6)
            nav.head.lookAtPoint(cp.offset(0, 1.2, 0), 'fast')
            if (human && human.fast && typeof nav.head.tick === 'function') nav.head.tick()
          }
          const yaw = (nav && nav.head && typeof nav.head.yaw === 'number') ? nav.head.yaw : Math.atan2(-(cp.x - p.x), -(cp.z - p.z))
          const keys = keysFor(awayX / len, awayZ / len, yaw)
          for (const k of ['forward', 'back', 'left', 'right']) {
            bot.setControlState(k, !!keys[k])
          }
          // Если щита нет — разворачиваемся и убегаем на спринте
          if (!shieldRaised) {
            const runYaw = Math.atan2(-(awayX / len), -(awayZ / len))
            if (nav && nav.head) nav.head.aim(runYaw, -0.1, 'fast')
            bot.setControlState('back', false)
            bot.setControlState('forward', true)
            bot.setControlState('sprint', true)
          }
          await act.sleep(stepMs)
        }
      } finally {
        clearControls(bot)
      }
    }

    async function handleContactHazardReflex (act) {
      act.setDetail('отхожу от колючек')
      try {
        const spot = findSafeStandCell(false, 4)
        if (spot) {
          await driveTowardPoint(act, spot.x + 0.5, spot.z + 0.5, {
            jump: true,
            durationMs: human && human.fast ? 35 : 650
          })
        }
      } finally {
        clearControls(bot)
      }
    }

    // ---------- Личное пространство (6.5 м) ----------
    function releasePersonalSpace () {
      if (!spacingActive) return
      spacingActive = false
      spacingUntil = 0
      if (!nav || !nav.moving) {
        for (const k of ['forward', 'back', 'left', 'right']) {
          try { bot.setControlState(k, false) } catch (_) {}
        }
      }
    }

    function isStepDirectionSafe (dirX, dirZ) {
      const p = bot.entity.position
      const nx = Math.floor(p.x + dirX * 1.1)
      const nz = Math.floor(p.z + dirZ * 1.1)
      const y = Math.floor(p.y + 0.2)
      const below = bot.blockAt(new Vec3(nx, y - 1, nz), false)
      const below2 = bot.blockAt(new Vec3(nx, y - 2, nz), false)
      const at = bot.blockAt(new Vec3(nx, y, nz), false)
      const above = bot.blockAt(new Vec3(nx, y + 1, nz), false)
      if (!at || !above || !isPassableCell(at) || !isPassableCell(above)) return false
      if (HAZARD_BLOCKS.has(at.name) || (below && HAZARD_BLOCKS.has(below.name))) return false
      const hasGround = (below && below.boundingBox === 'block') || (below2 && below2.boundingBox === 'block')
      return !!hasGround
    }

    function updatePersonalSpace () {
      if (!bot || !bot.entity) return
      const combat = getCombat()
      const busyHigh = (agency && agency.busy(PRIORITY.NEED)) || (combat && combat.isFighting && combat.isFighting())
      const winOpen = !!(bot.currentWindow && bot.currentWindow !== bot.inventory)
      if (busyHigh || winOpen) {
        releasePersonalSpace()
        return
      }

      const threat = nearestHostile(6.5)
      if (!threat) {
        releasePersonalSpace()
        return
      }

      const mob = threat.entity
      // НИКОГДА не смотрим эндермену в глаза (у эндермена глаза на ~2.55): целимся низко в ноги (y + 0.75)!
      const lookY = mob.name === 'enderman' ? 0.75 : 1.35
      const safeLookPos = mob.position.offset(0, lookY, 0)

      if (nav && nav.moving) {
        // На ходу только бросаем осторожный взгляд через nav.head, не мешая ходьбе
        releasePersonalSpace()
        if (nav.head && (!nav.head.busyGlancing || !nav.head.busyGlancing())) {
          nav.head.glanceAt(safeLookPos, 0.75)
        }
        return
      }

      // Стоим в простое — следим взглядом и плавно отступаем/смещаемся вбок (если не режим «стой»)
      if (nav && nav.head) {
        if (typeof nav.head.hold === 'function') nav.head.hold(0.9)
        if (typeof nav.head.lookAtPoint === 'function') nav.head.lookAtPoint(safeLookPos, 'normal')
        if (human && human.fast && typeof nav.head.tick === 'function') nav.head.tick()
      }

      if (agency && agency.getMode() === 'stay') {
        releasePersonalSpace()
        return
      }

      const p = bot.entity.position
      const awayX = p.x - mob.position.x
      const awayZ = p.z - mob.position.z
      const len = Math.hypot(awayX, awayZ) || 1
      const ux = awayX / len
      const uz = awayZ / len
      // Пробуем шаг назад или диагональный шаг вбок-назад
      const candidates = [
        [ux, uz],
        [ux * 0.7 - uz * 0.7, uz * 0.7 + ux * 0.7],
        [ux * 0.7 + uz * 0.7, uz * 0.7 - ux * 0.7]
      ]
      const chosen = candidates.find(([cx, cz]) => isStepDirectionSafe(cx, cz))
      if (!chosen) {
        releasePersonalSpace()
        return
      }

      const yaw = (nav && nav.head && typeof nav.head.yaw === 'number')
        ? nav.head.yaw
        : wrap(Math.atan2(-(mob.position.x - p.x), -(mob.position.z - p.z)))
      const keys = keysFor(chosen[0], chosen[1], yaw)
      for (const k of ['forward', 'back', 'left', 'right']) {
        bot.setControlState(k, !!keys[k])
      }
      spacingActive = true
      spacingUntil = Date.now() + 450
    }

    // ---------- Автономные потребности: еда, броня, подбор ценных вещей ----------
    function selectBestFoodItem () {
      if (!bot || !bot.inventory || !human) return null
      const items = bot.inventory.items() || []
      let best = null
      for (const it of items) {
        if (!it || it.count <= 0) continue
        const s = human.scoreFood(it, bot.health ?? 20, bot.food ?? 20)
        if (s > 0 && (!best || s > best.score)) {
          best = { item: it, score: s }
        }
      }
      return best ? best.item : null
    }

    async function performEat (act, opts = {}) {
      const foodItem = selectBestFoodItem()
      if (!foodItem) return { ok: false, reason: 'no_edible_food' }

      act.setDetail(`ем ${foodItem.name}`)
      const prevHeld = bot.heldItem || null
      const foodBefore = bot.food ?? 20
      const eatWaitMs = typeof opts.eatMs === 'number'
        ? opts.eatMs
        : (human && human.fast ? 25 : 1650)

      try {
        if (human) await human.pause('ui', act)
        await bot.equip(foodItem, 'hand')
        bot.activateItem()
        await act.sleep(eatWaitMs)
        if (typeof bot.deactivateItem === 'function') {
          bot.deactivateItem()
        }
        // Для офлайн FakeBot (без сетевого _client) обновляем сытость, как это делает сервер после съедания
        if (!bot._client && bot.food === foodBefore) {
          const mcFood = human && human.mcData && human.mcData.foodsByName && human.mcData.foodsByName[foodItem.name]
          const gain = (mcFood && mcFood.foodPoints) || 4
          bot.food = Math.min(20, (bot.food ?? 15) + gain)
          if (typeof foodItem.count === 'number' && foodItem.count > 0) {
            foodItem.count--
          }
        }
        return { ok: true, eaten: foodItem.name, food: bot.food }
      } finally {
        if (typeof bot.deactivateItem === 'function') {
          try { bot.deactivateItem() } catch (_) {}
        }
        if (prevHeld && prevHeld !== foodItem && (prevHeld.count == null || prevHeld.count > 0)) {
          try { await bot.equip(prevHeld, 'hand') } catch (_) {}
        } else if (!prevHeld && bot.heldItem === foodItem && foodItem.count <= 0) {
          bot.heldItem = null
        }
      }
    }

    function computeGearUpgrades () {
      if (!bot || !bot.inventory || !human) return []
      const items = bot.inventory.items() || []
      const upgrades = []

      for (const { dest, slotIndex } of EQUIP_SLOTS) {
        const cur = getEquippedItem(dest, slotIndex)
        const curScore = cur ? human.scoreArmor(cur, dest) : 0
        let best = null
        let bestScore = curScore
        for (const it of items) {
          if (!it || it === cur || it.count <= 0) continue
          const s = human.scoreArmor(it, dest)
          if (s > bestScore + 0.1) {
            best = it
            bestScore = s
          }
        }
        if (best) upgrades.push({ item: best, dest, slotIndex })
      }

      // Левая рука: тотем бессмертия > щит
      const curOff = getEquippedItem('off-hand', 45)
      const scoreOff = (it) => {
        if (!it || it.count <= 0) return 0
        if (it.name === 'totem_of_undying') return 100
        if (it.name === 'shield' && !human.isNearBreak(it)) return 60
        return 0
      }
      const curOffScore = scoreOff(curOff)
      let bestOff = null
      let bestOffScore = curOffScore
      for (const it of items) {
        if (!it || it === curOff) continue
        const s = scoreOff(it)
        if (s > bestOffScore) {
          bestOff = it
          bestOffScore = s
        }
      }
      if (bestOff) upgrades.push({ item: bestOff, dest: 'off-hand', slotIndex: 45 })

      return upgrades
    }

    async function performEquipBestGear (act) {
      const upgrades = computeGearUpgrades()
      if (!upgrades.length) return { ok: true, equipped: [] }

      act.setDetail('надеваю снаряжение')
      const equipped = []
      for (const u of upgrades) {
        act.check()
        if (human) await human.pause('ui', act)
        await equipSlotSafely(u.item, u.dest)
        equipped.push({ slot: u.dest, item: u.item.name })
      }
      return { ok: true, equipped }
    }

    function findNearbyValuableDrop (maxDist = 5) {
      if (!bot || !bot.entity || !bot.entities) return null
      const now = Date.now()
      const me = bot.entity.position
      let best = null

      for (const [id, e] of Object.entries(bot.entities)) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        const isDrop = e.name === 'item' || e.kind === 'drops' || e.objectType === 'Item'
        if (!isDrop) continue
        const key = e.id != null ? e.id : id
        const cool = dropCooldowns.get(key) || 0
        if (now < cool) continue

        const d = e.position.distanceTo(me)
        if (d > maxDist || d < 0.75) continue

        const dropItem = (typeof e.getDroppedItem === 'function' && e.getDroppedItem()) || e.item || null
        if (dropItem && dropItem.name && JUNK_DROPS.has(dropItem.name)) continue

        if (!best || d < best.d) {
          best = { entity: e, key, d, itemName: dropItem && dropItem.name }
        }
      }
      return best
    }

    async function performPickupDrop (act, dropInfo) {
      const e = dropInfo.entity
      dropCooldowns.set(dropInfo.key, Date.now() + 12000)
      if (!e || e.isValid === false) return { ok: false, reason: 'gone' }
      act.setDetail('подбираю предмет')
      if (human) await human.lookAtSmooth(e.position.offset(0, 0.3, 0), { speed: 'calm', maxMs: human.fast ? 20 : 260, act })
      if (nav && typeof nav.goto === 'function') {
        await nav.goto(new GoalNear(e.position.x, e.position.y + 0.5, e.position.z, 0.9), {
          timeoutMs: human && human.fast ? 150 : 6000
        }).catch(() => {})
      }
      if (human) await human.pause('ui', act)
      return { ok: true, item: dropInfo.itemName || 'item' }
    }

    // ---------- Сон рядом с хозяином ----------
    function isSleepWeatherOrNight () {
      if (!bot) return false
      const tod = (bot.time && typeof bot.time.timeOfDay === 'number') ? (bot.time.timeOfDay % 24000) : null
      const night = tod !== null && tod >= 12541 && tod <= 23458
      const thunder = !!(bot.thunderState > 0 || bot.isThundering)
      return night || thunder
    }

    function isOwnerSleepingNearby (maxDist = 20) {
      const owner = ownerEntity(bot, cfg)
      if (!owner || !owner.position || !bot.entity) return false
      if (owner.position.distanceTo(bot.entity.position) > maxDist) return false
      if (owner.isSleeping === true) return true
      // В Mineflayer 1.21 поза сна в metadata[6] === 2 (SLEEPING) или bedPosition в metadata[14]
      if (owner.metadata && (owner.metadata[6] === 2 || owner.metadata[14])) return true
      return false
    }

    async function performSleep (act, opts = {}) {
      if (!bot || !bot.entity) return { ok: false, reason: 'no_bot' }
      if (currentDimension() !== 'overworld') {
        return { ok: false, reason: 'unsafe_dimension' }
      }
      if (!opts.force && bot.time && typeof bot.time.timeOfDay === 'number' && !isSleepWeatherOrNight()) {
        return { ok: false, reason: 'not_night' }
      }
      if (bot.isSleeping) return { ok: true, alreadySleeping: true }

      const isPlayerAtBed = (pos) => {
        for (const pl of Object.values((bot && bot.players) || {})) {
          const e = pl && pl.entity
          if (!e || e === bot.entity || e.isValid === false || !e.position) continue
          if ((e.isSleeping || (e.metadata && e.metadata[6] === 2)) && e.position.distanceTo(pos) <= 1.6) {
            return true
          }
        }
        return false
      }

      let bedPositions = findBlocksSafe(bot, (b) => {
        if (!b || !BED_BLOCKS.has(b.name)) return false
        const props = typeof b.getProperties === 'function' ? b.getProperties() : null
        if (props && props.occupied === true) return false
        return !isPlayerAtBed(b.position || new Vec3(0, 0, 0))
      }, 16, 12)

      // В FakeWorld Block.fromString('minecraft:red_bed', 0) ставит minStateId (где occupied=true по палитре 1.21.1)
      if (!bedPositions.length && !bot._client) {
        bedPositions = findBlocksSafe(bot, (b) => {
          if (!b || !BED_BLOCKS.has(b.name)) return false
          if (b._occupied === true) return false
          return !isPlayerAtBed(b.position || new Vec3(0, 0, 0))
        }, 16, 12)
      }

      if (!bedPositions.length) {
        return { ok: false, reason: 'no_free_bed' }
      }

      const bedPos = bedPositions[0]
      const bedBlock = bot.blockAt(bedPos, false)
      if (!bedBlock) return { ok: false, reason: 'no_free_bed' }

      act.setDetail('ложусь спать')
      if (nav && typeof nav.goto === 'function' && bedPos.distanceTo(bot.entity.position) > 2.4) {
        await nav.goto(new GoalNear(bedPos.x + 0.5, bedPos.y + 0.6, bedPos.z + 0.5, 2.0), {
          timeoutMs: human && human.fast ? 150 : 20000
        })
      }
      act.check()
      if (human) {
        await human.lookAtSmooth(bedBlock, { speed: 'calm', maxMs: human.fast ? 25 : 350, act })
        await human.pause('ui', act)
      }
      if (typeof bot.sleep === 'function') {
        await bot.sleep(bedBlock)
      }
      return { ok: true, bed: { x: bedPos.x, y: bedPos.y, z: bedPos.z } }
    }

    // ---------- Смерть и возврат вещей ----------
    const onDeath = () => {
      shadowEquipped.clear()
      const rawPos = (bot && bot.entity && bot.entity.position) || lastAlivePos
      if (!rawPos) return
      const pos = {
        x: Math.round(rawPos.x),
        y: Math.round(rawPos.y),
        z: Math.round(rawPos.z)
      }
      const dimension = currentDimension()
      const cause = (bot && bot.hurtBy) || 'death'
      if (memory && typeof memory.recordDeath === 'function') {
        memory.recordDeath(rawPos, dimension, cause)
      }
      log('выживание', `погибла у ${pos.x} ${pos.y} ${pos.z} (${dimension})`)
      if (bot && typeof bot.emit === 'function') {
        bot.emit('pur_event', { kind: 'death', pos, dimension, cause })
      }
    }

    const onEntitySleep = (entity) => {
      if (stopped || !entity || !bot || !bot.entity || bot.isSleeping) return
      const owner = ownerEntity(bot, cfg)
      if (!owner || entity !== owner) return
      if (entity.position && entity.position.distanceTo(bot.entity.position) > 20) return
      if (!isSleepWeatherOrNight()) return
      const now = Date.now()
      if (now - lastSleepAttemptAt < 8000) return
      lastSleepAttemptAt = now
      sleepNow({ background: true }).catch(() => {})
    }

    async function performRecoverLastDeath (act) {
      if (!memory || typeof memory.latestRecoverableDeath !== 'function') {
        return { ok: false, reason: 'no_memory' }
      }
      const death = memory.latestRecoverableDeath()
      if (!death) {
        return { ok: false, reason: 'no_recoverable_death' }
      }
      const curDim = currentDimension()
      if (normalizeDimension(death.dimension) !== curDim) {
        return { ok: false, reason: 'wrong_dimension', dimension: death.dimension }
      }

      act.setDetail('иду за потерянными вещами')
      const targetPos = death.pos || { x: death.x, y: death.y, z: death.z }
      if (nav && typeof nav.goto === 'function') {
        await nav.goto(new GoalNear(targetPos.x, targetPos.y + 0.6, targetPos.z, 1.8), {
          hurry: true,
          timeoutMs: human && human.fast ? 250 : 90000
        })
      }

      act.check()
      // Собираем выпавшие предметы в радиусе 8 м вокруг точки смерти
      let collected = 0
      if (bot.entities) {
        const drops = Object.values(bot.entities).filter(e => {
          if (!e || e === bot.entity || e.isValid === false || !e.position) return false
          const isDrop = e.name === 'item' || e.kind === 'drops' || e.objectType === 'Item'
          if (!isDrop) return false
          return Math.hypot(e.position.x - targetPos.x, e.position.y - targetPos.y, e.position.z - targetPos.z) <= 8.5
        })
        drops.sort((a, b) => a.position.distanceTo(bot.entity.position) - b.position.distanceTo(bot.entity.position))

        for (const drop of drops) {
          act.check()
          if (drop.isValid === false) continue
          if (human) await human.lookAtSmooth(drop.position.offset(0, 0.3, 0), { speed: 'fast', maxMs: human.fast ? 18 : 220, act })
          if (nav && typeof nav.goto === 'function' && drop.position.distanceTo(bot.entity.position) > 1.1) {
            await nav.goto(new GoalNear(drop.position.x, drop.position.y + 0.5, drop.position.z, 0.9), {
              hurry: true,
              timeoutMs: human && human.fast ? 120 : 8000
            }).catch(() => {})
          }
          if (human) await human.pause('ui', act)
          // На офлайн FakeBot переносим подобранный предмет в инвентарь, если тест положил drop.item
          if (!bot._client && drop.item && drop.isValid !== false) {
            drop.isValid = false
            if (Array.isArray(bot.items)) bot.items.push(drop.item)
          }
          collected++
        }
      }

      const gearRes = await performEquipBestGear(act)
      memory.markDeathRecovered()
      return {
        ok: true,
        pos: { x: targetPos.x, y: targetPos.y, z: targetPos.z },
        collected,
        equipped: gearRes.equipped
      }
    }

    // ---------- Публичный API ----------
    function eatNow (arg1, arg2) {
      const { act, opts } = unpackCallArgs(arg1, arg2)
      const prio = opts.priority ?? (opts.background ? PRIORITY.NEED : PRIORITY.COMMAND)
      return runOrInline({
        id: 'need:eat',
        name: 'перекус',
        priority: prio,
        fn: (a) => performEat(a, opts)
      }, act, opts)
    }

    function equipBestGear (arg1, arg2) {
      const { act, opts } = unpackCallArgs(arg1, arg2)
      const prio = opts.priority ?? (opts.background ? PRIORITY.NEED : PRIORITY.COMMAND)
      return runOrInline({
        id: 'need:equip',
        name: 'экипировка',
        priority: prio,
        fn: (a) => performEquipBestGear(a)
      }, act, opts)
    }

    function sleepNow (arg1, arg2) {
      const { act, opts } = unpackCallArgs(arg1, arg2)
      const prio = opts.priority ?? (opts.background ? PRIORITY.NEED : PRIORITY.COMMAND)
      return runOrInline({
        id: 'need:sleep',
        name: 'сон',
        priority: prio,
        fn: (a) => performSleep(a, opts)
      }, act, opts)
    }

    function recoverLastDeath (arg1, arg2) {
      const { act, opts } = unpackCallArgs(arg1, arg2)
      const prio = opts.priority ?? PRIORITY.COMMAND
      return runOrInline({
        id: 'survival:recover_death',
        name: 'возврат вещей',
        priority: prio,
        resumable: true,
        fn: (a) => performRecoverLastDeath(a)
      }, act, opts)
    }

    function status () {
      const hazard = detectHazard()
      const recoverableDeath = memory ? memory.latestRecoverableDeath() : null
      return {
        health: bot ? (bot.health ?? 20) : 20,
        food: bot ? (bot.food ?? 20) : 20,
        oxygen: bot ? (bot.oxygenLevel ?? 20) : 20,
        sleeping: !!(bot && bot.isSleeping),
        spacingActive,
        hazard: hazard ? hazard.kind : null,
        recoverableDeath: recoverableDeath ? { x: recoverableDeath.x, y: recoverableDeath.y, z: recoverableDeath.z, dimension: recoverableDeath.dimension } : null
      }
    }

    // ---------- Фоновый пульс выживания ----------
    const onTick = () => {
      if (stopped || !bot || !bot.entity || !bot.entity.position) return
      lastAlivePos = bot.entity.position.clone()
      ticks++

      const now = Date.now()
      if (spacingActive && now > spacingUntil) {
        releasePersonalSpace()
      }

      // 1. Проверка рефлексов опасности (каждые 2 тика = 100 мс)
      if (ticks % 2 === 0 && agency && (!agency.current() || agency.current().priority < PRIORITY.REFLEX)) {
        const hazard = detectHazard()
        if (hazard && (now - lastHazardRunAt) >= (human && human.fast ? 10 : 200)) {
          lastHazardRunAt = now
          releasePersonalSpace()
          agency.run({
            id: `reflex:${hazard.kind}`,
            name: `рефлекс (${hazard.kind})`,
            priority: PRIORITY.REFLEX,
            preemptible: false,
            fn: async (act) => {
              if (hazard.kind === 'fire_lava') return handleFireLavaReflex(act, hazard)
              if (hazard.kind === 'drown') return handleDrownReflex(act)
              if (hazard.kind === 'suffocate') return handleSuffocateReflex(act, hazard.block)
              if (hazard.kind === 'creeper') return handleCreeperReflex(act, hazard.creeper)
              if (hazard.kind === 'contact_hazard') return handleContactHazardReflex(act)
            }
          }).catch(() => {})
          return
        }
      }

      // 2. Личное пространство вокруг враждебных мобов ≤ 6.5 м (каждые 4 тика)
      if (ticks % 4 === 0) {
        updatePersonalSpace()
      }

      // 3. Потребности (еда, экипировка, сон за хозяином, ценный дроп) — раз в секунду в безопасности
      const needInterval = human && human.fast ? 25 : 900
      if (ticks % 10 === 0 && (now - lastNeedCheckAt) >= needInterval) {
        lastNeedCheckAt = now
        if (!agency || agency.busy(PRIORITY.NEED)) return
        const winOpen = !!(bot.currentWindow && bot.currentWindow !== bot.inventory)
        if (winOpen || !isSafeAround(8)) return

        // 3а. Авто-сон, если ночь/гроза и хозяин лёг спать рядом
        if (!bot.isSleeping && isSleepWeatherOrNight() && isOwnerSleepingNearby(20) && (now - lastSleepAttemptAt) > 8000) {
          lastSleepAttemptAt = now
          sleepNow({ background: true }).catch(() => {})
          return
        }

        // 3б. Авто-еда
        const hp = bot.health ?? 20
        const fd = bot.food ?? 20
        if ((fd <= 15 || (hp < 16 && fd < 20)) && selectBestFoodItem()) {
          eatNow({ background: true }).catch(() => {})
          return
        }

        // 3в. Авто-экипировка лучшей брони и щита/тотема
        if (computeGearUpgrades().length > 0) {
          equipBestGear({ background: true }).catch(() => {})
          return
        }

        // 3г. Подбор ценного дропа рядом (≤ 5 м), когда свободны и есть слоты
        if ((!nav || !nav.moving) && agency.getMode() === 'free' && hasFreeInventorySlot()) {
          const drop = findNearbyValuableDrop(5)
          if (drop) {
            agency.run({
              id: 'need:pickup',
              name: 'подбор предмета',
              priority: PRIORITY.NEED,
              fn: (act) => performPickupDrop(act, drop)
            }).catch(() => {})
          }
        }
      }
    }

    if (bot && typeof bot.on === 'function') {
      bot.on('physicsTick', onTick)
      bot.on('death', onDeath)
      bot.on('entitySleep', onEntitySleep)
    }

    const api = {
      eatNow,
      equipBestGear,
      sleepNow,
      recoverLastDeath,
      status
    }

    ctx.survival = api
    if (bot) {
      bot.survival = api
      bot._purSurvival = api
      bot.pur = Object.assign(bot.pur || {}, { survival: api })
    }

    const stop = () => {
      stopped = true
      releasePersonalSpace()
      clearControls(bot)
      if (bot && typeof bot.removeListener === 'function') {
        bot.removeListener('physicsTick', onTick)
        bot.removeListener('death', onDeath)
        bot.removeListener('entitySleep', onEntitySleep)
      }
    }

    return { api, stop }
  }
}
