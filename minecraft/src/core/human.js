// Человекоподобная моторика, реакции, плавный взгляд и оценка снаряжения/еды (Minecraft 1.21.1).
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')
const { wrap } = require('../nav/head')

let cachedMcData = null
function getMcData (version = '1.21.1') {
  if (!cachedMcData || cachedMcData.version?.minecraftVersion !== version) {
    try {
      cachedMcData = minecraftData(version)
    } catch (_) {
      cachedMcData = minecraftData('1.21.1')
    }
  }
  return cachedMcData
}

const DELAY_RANGES = {
  reflex: [140, 260],
  combat: [170, 320],
  order: [280, 600],
  ui: [130, 260],
  place: [170, 300]
}

const FAST_DELAYS = {
  reflex: 2,
  combat: 3,
  order: 4,
  ui: 2,
  place: 3
}

const ARMOR_SLOTS = {
  head: 'head',
  helmet: 'head',
  torso: 'torso',
  chest: 'torso',
  chestplate: 'torso',
  legs: 'legs',
  leggings: 'legs',
  feet: 'feet',
  boots: 'feet'
}

const ARMOR_STATS = {
  netherite: { slots: { head: 3, torso: 8, legs: 6, feet: 3 }, toughness: 3, kb: 1, tierBonus: 18 },
  diamond: { slots: { head: 3, torso: 8, legs: 6, feet: 3 }, toughness: 2, kb: 0, tierBonus: 12 },
  iron: { slots: { head: 2, torso: 6, legs: 5, feet: 2 }, toughness: 0, kb: 0, tierBonus: 7 },
  chainmail: { slots: { head: 2, torso: 5, legs: 4, feet: 1 }, toughness: 0, kb: 0, tierBonus: 4.5 },
  turtle: { slots: { head: 2 }, toughness: 0, kb: 0, tierBonus: 5 },
  golden: { slots: { head: 2, torso: 5, legs: 3, feet: 1 }, toughness: 0, kb: 0, tierBonus: 2 },
  leather: { slots: { head: 1, torso: 3, legs: 2, feet: 1 }, toughness: 0, kb: 0, tierBonus: 1 }
}

// 1.9+ / 1.21.1 оценка оружия с учётом перезарядки удара (мечи быстрее и бьют по площади, топоры — запасной вариант)
const WEAPON_SCORES = {
  netherite_sword: 96,
  diamond_sword: 86,
  netherite_axe: 80,
  trident: 76,
  mace: 75,
  diamond_axe: 74,
  iron_sword: 70,
  iron_axe: 62,
  stone_sword: 56,
  stone_axe: 49,
  wooden_sword: 42,
  golden_sword: 39,
  wooden_axe: 35,
  golden_axe: 32,
  netherite_pickaxe: 28,
  diamond_pickaxe: 24,
  iron_pickaxe: 20,
  stone_pickaxe: 16,
  wooden_pickaxe: 12,
  netherite_shovel: 22,
  diamond_shovel: 19,
  iron_shovel: 16,
  stone_shovel: 13,
  wooden_shovel: 10
}

const TOOL_TIER_BONUS = {
  netherite: 7,
  diamond: 5,
  iron: 3,
  stone: 1.5,
  wooden: 0.5,
  golden: -4
}

// Еда с негативными эффектами или побочной телепортацией
const PENALIZED_FOODS = {
  pufferfish: { normal: -100, starving: -60 },
  spider_eye: { normal: -65, starving: 2 },
  poisonous_potato: { normal: -45, starving: 3 },
  rotten_flesh: { normal: -28, starving: 8 },
  chicken: { normal: -20, starving: 10 },
  raw_chicken: { normal: -20, starving: 10 },
  chorus_fruit: { normal: -22, starving: 6 },
  suspicious_stew: { normal: -15, starving: 5 }
}

const FOOD_ALIASES = {
  raw_chicken: 'chicken',
  raw_beef: 'beef',
  raw_porkchop: 'porkchop',
  raw_mutton: 'mutton',
  raw_rabbit: 'rabbit',
  raw_cod: 'cod',
  raw_salmon: 'salmon',
  steak: 'cooked_beef'
}

function rand (min, max) {
  return min + Math.random() * (max - min)
}

function humanRand (min, max) {
  const t = (Math.random() + Math.random()) * 0.5
  return Math.round(min + t * (max - min))
}

function stripNs (name) {
  return String(name || '').replace(/^minecraft:/, '')
}

function readComponentValue (item, key) {
  if (!item) return undefined
  const shortKey = stripNs(key)
  const fullKey = 'minecraft:' + shortKey

  if (item.componentMap && typeof item.componentMap.get === 'function') {
    const entry = item.componentMap.get(shortKey) ?? item.componentMap.get(fullKey)
    if (entry !== undefined) {
      if (typeof entry === 'number') return entry
      if (entry && typeof entry.data === 'number') return entry.data
      if (entry && typeof entry.value === 'number') return entry.value
    }
  }

  const comps = item.components
  if (Array.isArray(comps)) {
    for (const c of comps) {
      if (!c) continue
      const cName = stripNs(c.type || c.name || '')
      if (cName === shortKey) {
        if (typeof c.data === 'number') return c.data
        if (typeof c.value === 'number') return c.value
      }
    }
  } else if (comps && typeof comps === 'object') {
    const raw = comps[shortKey] ?? comps[fullKey]
    if (typeof raw === 'number') return raw
    if (raw && typeof raw.data === 'number') return raw.data
    if (raw && typeof raw.value === 'number') return raw.value
  }

  return undefined
}

function getEnchantLevel (item, enchName) {
  if (!item) return 0
  const target = stripNs(enchName)
  if (Array.isArray(item.enchants)) {
    const found = item.enchants.find(e => e && stripNs(e.name) === target)
    if (found && typeof found.lvl === 'number') return found.lvl
  }
  const compEnch = item.components && (item.components.enchantments || item.components['minecraft:enchantments'])
  if (compEnch && typeof compEnch === 'object') {
    const levels = compEnch.levels || compEnch.data?.levels || compEnch
    if (levels && typeof levels[target] === 'number') return levels[target]
    if (levels && typeof levels['minecraft:' + target] === 'number') return levels['minecraft:' + target]
  }
  return 0
}

function remainingDurability (item, mcData) {
  if (!item) return 0
  const mc = mcData || getMcData()
  const name = stripNs(item.name)
  const itemDef = (mc.itemsByName && mc.itemsByName[name]) || (item.type != null && mc.items && mc.items[item.type]) || null

  const compMax = readComponentValue(item, 'max_damage')
  const maxDur = typeof compMax === 'number'
    ? compMax
    : (typeof item.maxDurability === 'number' ? item.maxDurability : (itemDef && typeof itemDef.maxDurability === 'number' ? itemDef.maxDurability : null))

  if (maxDur == null || maxDur <= 0) return Infinity

  const compDmg = readComponentValue(item, 'damage')
  let used = 0
  if (typeof compDmg === 'number') {
    used = compDmg
  } else if (typeof item.durabilityUsed === 'number') {
    used = item.durabilityUsed
  } else if (typeof item.damage === 'number') {
    used = item.damage
  } else if (item.nbt && item.nbt.value && item.nbt.value.Damage && typeof item.nbt.value.Damage.value === 'number') {
    used = item.nbt.value.Damage.value
  }

  return Math.max(0, maxDur - Math.max(0, used))
}

function isNearBreak (item, mcData, floor = 2) {
  if (!item) return false
  const rem = remainingDurability(item, mcData)
  if (!Number.isFinite(rem)) return false
  return rem <= floor
}

function inferArmorSlot (itemName) {
  const n = stripNs(itemName)
  if (n.endsWith('_helmet') || n === 'turtle_helmet') return 'head'
  if (n.endsWith('_chestplate')) return 'torso'
  if (n.endsWith('_leggings')) return 'legs'
  if (n.endsWith('_boots')) return 'feet'
  return null
}

function scoreArmor (item, slotName, mcData) {
  if (!item || !item.name) return 0
  const mc = mcData || getMcData()
  if (isNearBreak(item, mc, 2)) return 0

  const name = stripNs(item.name)
  const itemSlot = inferArmorSlot(name)
  if (!itemSlot) return 0

  if (slotName) {
    const normSlot = ARMOR_SLOTS[String(slotName).toLowerCase()]
    if (!normSlot || normSlot !== itemSlot) return 0
  }

  let mat = null
  if (name === 'turtle_helmet') mat = 'turtle'
  else {
    const idx = name.lastIndexOf('_')
    if (idx > 0) mat = name.slice(0, idx)
  }
  const st = mat && ARMOR_STATS[mat]
  if (!st || !st.slots[itemSlot]) return 0

  const defense = st.slots[itemSlot]
  let score = defense * 10 + st.toughness * 4 + st.kb * 3 + st.tierBonus
  score += getEnchantLevel(item, 'protection') * 2.5
  score += getEnchantLevel(item, 'blast_protection') * 1.1
  score += getEnchantLevel(item, 'projectile_protection') * 1.1
  score += getEnchantLevel(item, 'fire_protection') * 1.0
  score += getEnchantLevel(item, 'unbreaking') * 0.6

  const rem = remainingDurability(item, mc)
  if (Number.isFinite(rem)) score += Math.min(2, rem / 300)
  return Math.round(score * 100) / 100
}

function scoreWeapon (item, mcData) {
  if (!item || !item.name) return 0
  const mc = mcData || getMcData()
  if (isNearBreak(item, mc, 2)) return 0

  const name = stripNs(item.name)
  const base = WEAPON_SCORES[name] || 0
  if (!base) return 0

  let score = base
  score += getEnchantLevel(item, 'sharpness') * 3.5
  score += getEnchantLevel(item, 'smite') * 1.5
  score += getEnchantLevel(item, 'fire_aspect') * 2.5
  score += getEnchantLevel(item, 'sweeping_edge') * 1.5
  score += getEnchantLevel(item, 'unbreaking') * 0.5

  const rem = remainingDurability(item, mc)
  if (Number.isFinite(rem) && rem <= 10) score -= (11 - rem) * 0.8
  return Math.round(score * 100) / 100
}

function scoreTool (item, block, mcData) {
  if (!item || !item.name) return 0
  const mc = mcData || getMcData()
  if (isNearBreak(item, mc, 2)) return 0

  const name = stripNs(item.name)
  const itemDef = mc.itemsByName && mc.itemsByName[name]
  if (!itemDef) return 0

  const blockName = typeof block === 'string' ? stripNs(block) : (block && block.name ? stripNs(block.name) : null)
  const blockDef = blockName && mc.blocksByName ? mc.blocksByName[blockName] : block
  if (!blockDef) return 0

  // Если блок требует конкретный инструмент для выпадения дропа, несовместимый инструмент не годится
  const harvestTools = blockDef.harvestTools
  if (harvestTools && Object.keys(harvestTools).length > 0) {
    if (!harvestTools[String(itemDef.id)] && !harvestTools[itemDef.id]) return 0
  }

  let speed = 1
  const matStr = blockDef.material || ''
  if (matStr && mc.materials) {
    const parts = String(matStr).split(';')
    for (const part of parts) {
      const table = mc.materials[part]
      if (table && table[itemDef.id]) {
        speed = Math.max(speed, table[itemDef.id])
      }
    }
  }

  // Ножницы для шерсти и листвы, мечи для паутины
  if (name === 'shears' && (matStr.includes('wool') || matStr.includes('leaves') || (blockName && (blockName.endsWith('_wool') || blockName.endsWith('_leaves') || blockName === 'cobweb')))) {
    speed = Math.max(speed, 10)
  }

  if (speed <= 1 && !(harvestTools && (harvestTools[String(itemDef.id)] || harvestTools[itemDef.id]))) {
    return 0
  }

  const tierPrefix = name.includes('_') ? name.slice(0, name.indexOf('_')) : ''
  const tierBonus = TOOL_TIER_BONUS[tierPrefix] || 0
  const eff = getEnchantLevel(item, 'efficiency')
  const effBonus = eff > 0 ? (eff * eff + 1) * 0.8 : 0
  const silkOrFortune = getEnchantLevel(item, 'fortune') * 1.2

  const rem = remainingDurability(item, mc)
  const durBonus = Number.isFinite(rem) ? Math.min(1.5, rem / 500) : 0

  return Math.max(0.5, Math.round((speed * 10 + tierBonus + effBonus + silkOrFortune + durBonus) * 100) / 100)
}

function scoreFood (item, health = 20, food = 20, mcData) {
  if (!item || !item.name) return 0
  const mc = mcData || getMcData()
  const rawName = stripNs(item.name)
  const canonical = FOOD_ALIASES[rawName] || rawName

  // Торт ставится как блок, а не съедается из руки через activateItem
  if (canonical === 'cake') return 0

  const emergencyStarving = food <= 4 || (food <= 6 && health <= 6)
  const penalty = PENALIZED_FOODS[rawName] || PENALIZED_FOODS[canonical]
  if (penalty) {
    return emergencyStarving ? penalty.starving : penalty.normal
  }

  const foodDef = mc.foodsByName && mc.foodsByName[canonical]
  if (!foodDef) return 0

  // Золотые яблоки бережём для боя/низкого здоровья, не тратим на обычный голод
  if (canonical === 'enchanted_golden_apple') {
    return health <= 7 ? 120 : (emergencyStarving ? 35 : 4)
  }
  if (canonical === 'golden_apple') {
    return health <= 9 ? 95 : (health <= 13 ? 45 : (emergencyStarving ? 30 : 6))
  }

  const pts = foodDef.foodPoints || 1
  const sat = foodDef.saturation || 0
  const deficit = Math.max(1, 20 - (typeof food === 'number' ? food : 14))

  // Базовая ценность + насыщение (важно для регенерации HP в 1.9+)
  let score = pts * 2.2 + sat * 1.6
  if (health < 16) score += sat * 0.8 // при ранении насыщенная еда (стейк, золотая морковь) особенно ценна

  // Небольшой штраф за сильный перерасход (например, стейк ради 2 единиц сытости, если есть яблоко/хлеб)
  const waste = Math.max(0, pts - deficit - 2)
  score -= waste * 0.9

  // Сырое мясо без яда съедобно, но хуже жареного
  if (['beef', 'porkchop', 'mutton', 'rabbit', 'cod', 'salmon', 'potato'].includes(canonical)) {
    score *= 0.65
  }

  return Math.round(score * 100) / 100
}

function extractTargetPoint (target, bot, addJitter) {
  if (!target) return null
  let p = null
  let jitterScale = 0.04

  if (typeof target.x === 'number' && typeof target.y === 'number' && typeof target.z === 'number') {
    p = new Vec3(target.x, target.y, target.z)
  } else if (target.position && typeof target.position.x === 'number') {
    const pos = target.position
    // Блок (есть boundingBox / diggable / shapes) -> центр грани блока
    if (target.boundingBox !== undefined || target.diggable !== undefined || Array.isArray(target.shapes)) {
      p = new Vec3(pos.x + 0.5, pos.y + 0.5, pos.z + 0.5)
      jitterScale = 0.06
    } else {
      // Сущность: эндермену НИКОГДА не смотрим в глаза (y + 1.6+), только в ноги/нижний торс!
      const entName = stripNs(target.name || '')
      const h = entName === 'enderman'
        ? 0.82
        : Math.min(1.52, Math.max(0.35, (typeof target.height === 'number' ? target.height : 1.62) * 0.8))
      p = new Vec3(pos.x, pos.y + h, pos.z)
      jitterScale = 0.045
    }
  }

  if (!p) return null
  if (addJitter) {
    p = p.offset(
      rand(-jitterScale, jitterScale),
      rand(-jitterScale * 0.75, jitterScale * 0.75),
      rand(-jitterScale, jitterScale)
    )
  }
  return p
}

function sleepAbortable (ms, signal, act) {
  if (act && typeof act.sleep === 'function') return act.sleep(ms)
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) {
      const err = new Error('Task cancelled')
      err.cancelled = true
      return reject(err)
    }
    let onAbort = null
    const timer = setTimeout(() => {
      if (signal && onAbort) signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    if (signal) {
      onAbort = () => {
        clearTimeout(timer)
        const err = new Error('Task cancelled')
        err.cancelled = true
        reject(err)
      }
      signal.addEventListener('abort', onAbort, { once: true })
    }
  })
}

function resolveNav (ctx) {
  if (!ctx) return null
  return ctx.nav ||
    (ctx.modules && ctx.modules.nav && ctx.modules.nav.api) ||
    (ctx.bot && (ctx.bot.nav || (ctx.bot.pur && ctx.bot.pur.nav))) ||
    null
}

function createHuman (ctx = {}, opts = {}) {
  const getBot = () => ctx.bot || opts.bot || null
  const isFast = () => !!(opts.fast || ctx.fastMode || (ctx.cfg && ctx.cfg.fastMode) || (getBot() && getBot().fastMode))
  const mc = opts.mcData || ctx.mcData || getMcData((ctx.cfg && ctx.cfg.version) || '1.21.1')

  function reactionDelay (kind = 'ui', delayOpts = {}) {
    if (isFast() && !delayOpts.raw) {
      return FAST_DELAYS[kind] || 2
    }
    const range = DELAY_RANGES[kind] || DELAY_RANGES.ui
    return humanRand(range[0], range[1])
  }

  async function pause (kindOrMs = 'ui', act = null) {
    const ms = typeof kindOrMs === 'number'
      ? (isFast() ? Math.min(5, Math.max(1, Math.round(kindOrMs * 0.02))) : kindOrMs)
      : reactionDelay(kindOrMs)
    if (act && typeof act.check === 'function') act.check()
    await sleepAbortable(ms, act && act.signal, act)
    if (act && typeof act.check === 'function') act.check()
  }

  async function lookAtSmooth (target, lookOpts = {}) {
    const bot = getBot()
    if (!bot || !bot.entity || !bot.entity.position) return false

    const fast = isFast()
    const addJitter = lookOpts.jitter !== false && !fast
    const point = extractTargetPoint(target, bot, addJitter)
    if (!point) return false

    const speed = lookOpts.speed || 'normal'
    const tolerance = typeof lookOpts.tolerance === 'number' ? lookOpts.tolerance : 0.12
    const maxMs = fast ? Math.min(lookOpts.maxMs ?? 36, 36) : (lookOpts.maxMs ?? 450)
    const holdMs = lookOpts.holdMs ?? 1200
    const signal = lookOpts.signal || (lookOpts.act && lookOpts.act.signal) || null
    const act = lookOpts.act || null

    const calcAngles = () => {
      const ePos = bot.entity.position
      const dx = point.x - ePos.x
      const dz = point.z - ePos.z
      const dy = point.y - (ePos.y + 1.62)
      const yaw = Math.atan2(-dx, -dz)
      const pitch = Math.max(-1.5, Math.min(1.5, Math.atan2(dy, Math.hypot(dx, dz))))
      return { yaw, pitch }
    }

    const nav = resolveNav(ctx)
    const head = (nav && nav.head) || lookOpts.head || null
    const stepMs = fast ? 4 : 25
    const startedAt = Date.now()

    if (head && typeof head.aim === 'function') {
      if (typeof head.hold === 'function' && holdMs > 0) {
        head.hold(holdMs / 1000)
      }
      if (typeof head.lookAtPoint === 'function') {
        head.lookAtPoint(point, speed)
      } else {
        const want = calcAngles()
        head.aim(want.yaw, want.pitch, speed)
      }

      let physFired = false
      const onPhys = () => { physFired = true }
      if (typeof bot.on === 'function') bot.on('physicsTick', onPhys)
      try {
        // Всегда делаем хотя бы один плавный шаг ожидания (без мгновенного 0-тикового рывка)
        let steps = 0
        while (true) {
          if (act && typeof act.check === 'function') act.check()
          await sleepAbortable(stepMs, signal, null)
          steps++
          if (!bot.entity) break
          if (!physFired && typeof head.tick === 'function') {
            head.tick()
          }
          physFired = false

          const want = calcAngles()
          const curYaw = typeof head.yaw === 'number' ? head.yaw : (bot.entity.yaw || 0)
          const curPitch = typeof head.pitch === 'number' ? head.pitch : (bot.entity.pitch || 0)
          const err = Math.hypot(wrap(want.yaw - curYaw), want.pitch - curPitch)
          if ((steps >= 1 && err <= tolerance) || (Date.now() - startedAt) >= maxMs) {
            break
          }
        }
      } finally {
        if (typeof bot.removeListener === 'function') bot.removeListener('physicsTick', onPhys)
      }
      return true
    }

    // Мягкая интерполяция для мок-ботов без nav.head (минимум несколько шагов, никогда не 0-тик snap)
    const rate = speed === 'fast' ? 0.65 : speed === 'calm' ? 0.28 : 0.45
    let curYaw = bot.entity.yaw || 0
    let curPitch = bot.entity.pitch || 0
    let steps = 0
    while (true) {
      if (act && typeof act.check === 'function') act.check()
      await sleepAbortable(stepMs, signal, null)
      steps++
      if (!bot.entity) break
      const want = calcAngles()
      const dy = wrap(want.yaw - curYaw)
      const dp = want.pitch - curPitch
      const stepFactor = (Date.now() - startedAt) >= maxMs ? 1 : rate
      curYaw = wrap(curYaw + dy * stepFactor)
      curPitch = Math.max(-1.5, Math.min(1.5, curPitch + dp * stepFactor))
      if (typeof bot.look === 'function') {
        await bot.look(curYaw, curPitch, true)
      } else {
        bot.entity.yaw = curYaw
        bot.entity.pitch = curPitch
      }
      const err = Math.hypot(wrap(want.yaw - curYaw), want.pitch - curPitch)
      if ((steps >= 2 && err <= tolerance) || (Date.now() - startedAt) >= maxMs) {
        break
      }
    }
    return true
  }

  function glanceAt (pos, ms = 650) {
    const bot = getBot()
    if (!bot || !bot.entity) return false
    const point = extractTargetPoint(pos, bot, !isFast())
    if (!point) return false
    const nav = resolveNav(ctx)
    const head = nav && nav.head
    if (head && typeof head.glanceAt === 'function') {
      head.glanceAt(point, Math.max(0.15, ms / 1000))
      return true
    }
    // Если head отсутствует, плавно довернуть взгляд в фоне
    lookAtSmooth(point, { speed: 'calm', maxMs: Math.min(300, ms), holdMs: ms, jitter: false }).catch(() => {})
    return true
  }

  async function nod (nodOpts = {}) {
    const bot = (nodOpts && nodOpts.bot) || getBot()
    if (!bot || !bot.entity) return false
    const fast = isFast() || !!(nodOpts && nodOpts.fast)
    const nav = resolveNav((nodOpts && nodOpts.bot) ? nodOpts : ctx)
    const head = nav && nav.head
    const origYaw = (head && typeof head.yaw === 'number') ? head.yaw : (bot.entity.yaw || 0)
    const origPitch = (head && typeof head.pitch === 'number') ? head.pitch : (bot.entity.pitch || 0)
    const downPitch = Math.max(-1.35, origPitch - 0.32)
    const beat = fast ? 6 : humanRand(120, 190)

    try {
      if (head && typeof head.hold === 'function') head.hold(fast ? 0.05 : 0.7)
      if (typeof bot.setControlState === 'function') bot.setControlState('sneak', true)
      if (head && typeof head.aim === 'function') {
        head.aim(origYaw, downPitch, 'normal')
        if (fast && typeof head.tick === 'function') head.tick()
      } else if (typeof bot.look === 'function') {
        await bot.look(origYaw, downPitch, true)
      }
      await sleepAbortable(beat, nodOpts && nodOpts.signal, nodOpts && nodOpts.act)
      if (typeof bot.setControlState === 'function') bot.setControlState('sneak', false)
      if (head && typeof head.aim === 'function') {
        head.aim(origYaw, origPitch, 'calm')
        if (fast && typeof head.tick === 'function') head.tick()
      } else if (typeof bot.look === 'function') {
        await bot.look(origYaw, origPitch, true)
      }
      await sleepAbortable(Math.max(2, Math.round(beat * 0.7)), nodOpts && nodOpts.signal, nodOpts && nodOpts.act)
    } finally {
      if (bot.entity && typeof bot.setControlState === 'function') {
        try { bot.setControlState('sneak', false) } catch (_) {}
      }
    }
    return true
  }

  return {
    get fast () { return isFast() },
    mcData: mc,
    reactionDelay,
    pause,
    lookAtSmooth,
    glanceAt,
    nod,
    remainingDurability: (item, d = mc) => remainingDurability(item, d),
    isNearBreak: (item, d = mc, floor = 2) => isNearBreak(item, d, floor),
    scoreArmor: (item, slotName, d = mc) => scoreArmor(item, slotName, d),
    scoreWeapon: (item, d = mc) => scoreWeapon(item, d),
    scoreTool: (item, block, d = mc) => scoreTool(item, block, d),
    scoreFood: (item, health, food, d = mc) => scoreFood(item, health, food, d)
  }
}

async function nodStandalone (ctxOrBot, opts = {}) {
  const ctx = (ctxOrBot && ctxOrBot.bot) ? ctxOrBot : { bot: ctxOrBot }
  const h = createHuman(ctx, opts)
  return h.nod(opts)
}

module.exports = {
  createHuman,
  getMcData,
  DELAY_RANGES,
  ARMOR_SLOTS,
  remainingDurability,
  isNearBreak,
  scoreArmor,
  scoreWeapon,
  scoreTool,
  scoreFood,
  nod: nodStandalone
}
