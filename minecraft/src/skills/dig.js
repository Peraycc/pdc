'use strict'

const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')
const { GoalNear, GoalBlock } = require('../nav/goals')

let cachedMcData = null
function getMcData (ctx) {
  if (ctx && ctx.mcData) return ctx.mcData
  if (!cachedMcData) cachedMcData = minecraftData('1.21.1')
  return cachedMcData
}

function getNav (ctx) {
  return ctx?.nav || ctx?.modules?.nav?.api || ctx?.bot?.pur?.nav || ctx?.bot?.nav || null
}

function getHuman (ctx) {
  const agency = ctx?.agency || ctx?.modules?.agency?.api || ctx?.bot?.pur?.agency || ctx?.bot?.agency
  return ctx?.human || ctx?.modules?.agency?.human || agency?.human || ctx?.bot?.pur?.human || ctx?.bot?.human || ctx?.bot?._purHuman || null
}

function getMemory (ctx) {
  const agency = ctx?.agency || ctx?.modules?.agency?.api || ctx?.bot?.pur?.agency || ctx?.bot?.agency
  return ctx?.memory || ctx?.modules?.agency?.memory || agency?.memory || ctx?.bot?.pur?.memory || ctx?.bot?.memory || null
}

function getCombat (ctx) {
  return ctx?.combat || ctx?.modules?.combat?.api || ctx?.bot?.pur?.combat || ctx?.bot?.combat || ctx?.bot?._purCombat || null
}

function getSkills (ctx) {
  return ctx?.skills || ctx?.modules?.skills?.api || ctx?.bot?.pur?.skills || ctx?.bot?.skills || null
}

function getDimension (bot) {
  const raw = bot?.game?.dimension || bot?.dimension || 'overworld'
  return String(raw).replace(/^minecraft:/, '')
}

function isFast (ctx, opts) {
  return Boolean(opts?.fast || ctx?.fastMode || ctx?.cfg?.fastMode)
}

function randInt (min, max) {
  return Math.floor(min + Math.random() * (max - min + 1))
}

function toBlockVec (p) {
  if (!p) return null
  if (Array.isArray(p)) return new Vec3(Math.floor(p[0]), Math.floor(p[1]), Math.floor(p[2]))
  if (p.position) return toBlockVec(p.position)
  return new Vec3(Math.floor(p.x), Math.floor(p.y), Math.floor(p.z))
}

function toExactVec (p) {
  if (!p) return null
  if (p instanceof Vec3) return p.clone()
  if (Array.isArray(p)) return new Vec3(p[0], p[1], p[2])
  if (p.position) return toExactVec(p.position)
  return new Vec3(p.x, p.y, p.z)
}

async function humanPause (ctx, act, minMs = 140, maxMs = 240, opts = {}) {
  act?.check?.()
  if (isFast(ctx, opts)) {
    if (act?.sleep) await act.sleep(0)
    act?.check?.()
    return
  }
  const human = getHuman(ctx)
  let ms
  if (typeof minMs === 'string') {
    ms = human?.reactionDelay ? human.reactionDelay(minMs) : randInt(160, 260)
  } else {
    ms = maxMs != null ? randInt(minMs, maxMs) : minMs
  }
  if (act?.sleep) await act.sleep(ms)
  else await new Promise((resolve) => setTimeout(resolve, ms))
  act?.check?.()
}

async function lookSmoothly (ctx, act, targetVec, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const target = toExactVec(targetVec)
  if (!bot || !bot.entity || !target) return

  const jitter = opts.exact || isFast(ctx, opts)
    ? 0
    : (opts.jitter ?? 0.05)
  const aim = jitter > 0
    ? target.offset((Math.random() - 0.5) * 2 * jitter, (Math.random() - 0.5) * 2 * jitter, (Math.random() - 0.5) * 2 * jitter)
    : target

  const holdMs = opts.holdMs ?? 1200
  const nav = getNav(ctx)
  const human = getHuman(ctx)

  if (nav?.head) {
    if (typeof nav.head.hold === 'function') nav.head.hold(holdMs / 1000)
    if (typeof nav.head.lookAtPoint === 'function') nav.head.lookAtPoint(aim, opts.speed || 'normal')
  }
  if (act?.holdHead) {
    try { act.holdHead(aim, holdMs) } catch (_) {}
  }

  if (human?.lookAtSmooth) {
    await human.lookAtSmooth(aim, {
      speed: opts.speed || 'normal',
      holdMs,
      maxMs: isFast(ctx, opts) ? 0 : (opts.maxMs ?? 320),
      jitter: false,
      signal: act?.signal
    })
    act?.check?.()
    return
  }

  if (nav?.head && typeof nav.head.tick === 'function') {
    const steps = isFast(ctx, opts) ? 3 : 5
    for (let i = 0; i < steps; i++) {
      nav.head.tick()
      if (!isFast(ctx, opts)) await humanPause(ctx, act, 25, 45, opts)
    }
    // Ensure final alignment is close enough for interaction
    const eye = bot.entity.position.offset(0, 1.62, 0)
    const dx = aim.x - eye.x
    const dy = aim.y - eye.y
    const dz = aim.z - eye.z
    const yaw = Math.atan2(-dx, -dz)
    const pitch = Math.atan2(dy, Math.hypot(dx, dz))
    nav.head.yaw = yaw
    nav.head.pitch = pitch
    nav.head.want = { yaw, pitch }
    if (typeof bot.look === 'function') await bot.look(yaw, pitch, false)
    act?.check?.()
    return
  }

  // Fallback on minimal mock bots without human or nav.head
  if (!isFast(ctx, opts)) await humanPause(ctx, act, 80, 140, opts)
  const eye = bot.entity.position.offset(0, 1.62, 0)
  const dx = aim.x - eye.x
  const dy = aim.y - eye.y
  const dz = aim.z - eye.z
  const yaw = Math.atan2(-dx, -dz)
  const pitch = Math.atan2(dy, Math.hypot(dx, dz))
  if (typeof bot.look === 'function') await bot.look(yaw, pitch, false)
  act?.check?.()
}

// ---------- Durability & Tool Selection (1.21.1) ----------

function readComponentNumber (item, keys) {
  if (!item) return null
  if (item.componentMap && typeof item.componentMap.get === 'function') {
    for (const k of keys) {
      const entry = item.componentMap.get(k)
      if (entry != null) {
        if (typeof entry === 'number') return entry
        if (typeof entry.data === 'number') return entry.data
        if (typeof entry.value === 'number') return entry.value
      }
    }
  }
  const comps = item.components
  if (Array.isArray(comps)) {
    for (const c of comps) {
      if (!c) continue
      const k = c.type || c.name
      if (keys.includes(k)) {
        if (typeof c.data === 'number') return c.data
        if (typeof c.value === 'number') return c.value
        if (typeof c.damage === 'number') return c.damage
      }
    }
  } else if (comps && typeof comps === 'object') {
    for (const k of keys) {
      const v = comps[k]
      if (typeof v === 'number') return v
      if (v && typeof v.data === 'number') return v.data
      if (v && typeof v.value === 'number') return v.value
    }
  }
  return null
}

function remainingDurability (item, mcData) {
  if (!item) return Infinity
  if (typeof item.remainingDurability === 'number') return Math.max(0, item.remainingDurability)

  const mc = mcData || getMcData()
  const meta = mc?.itemsByName?.[item.name] || (item.type != null ? mc?.items?.[item.type] : null)
  const compMax = readComponentNumber(item, ['max_damage', 'minecraft:max_damage'])
  const maxDur = compMax ?? item.maxDurability ?? meta?.maxDurability ?? null
  if (maxDur == null || maxDur <= 0) return Infinity

  const compDamage = readComponentNumber(item, ['damage', 'minecraft:damage'])
  const nbtDamage = item.nbt?.value?.Damage?.value
  const propUsed = typeof item.durabilityUsed === 'number' ? item.durabilityUsed : null
  const propDamage = typeof item.damage === 'number' ? item.damage : null

  let used = 0
  for (const candidate of [propUsed, propDamage, compDamage, nbtDamage]) {
    if (typeof candidate === 'number' && candidate > used) used = candidate
  }
  return Math.max(0, maxDur - used)
}

function isDamageableItem (item, mcData) {
  if (!item) return false
  return Number.isFinite(remainingDurability(item, mcData))
}

function isNearBreak (item, mcData, floor = 2) {
  if (!item) return false
  const rem = remainingDurability(item, mcData)
  if (!Number.isFinite(rem)) return false
  return rem <= floor
}

const HARVEST_TIER_ORDER = [
  'wooden_pickaxe',
  'stone_pickaxe',
  'iron_pickaxe',
  'diamond_pickaxe',
  'netherite_pickaxe',
  'wooden_shovel',
  'stone_shovel',
  'iron_shovel',
  'diamond_shovel',
  'netherite_shovel',
  'wooden_axe',
  'stone_axe',
  'iron_axe',
  'diamond_axe',
  'netherite_axe',
  'wooden_sword',
  'shears'
]

function inferMissingTier (harvestTools, mcData) {
  if (!harvestTools) return null
  const ids = Object.keys(harvestTools).filter((k) => harvestTools[k])
  if (!ids.length) return null
  const allowedNames = new Set(ids.map((id) => mcData.items?.[Number(id)]?.name).filter(Boolean))
  for (const tierName of HARVEST_TIER_ORDER) {
    if (allowedNames.has(tierName)) return tierName
  }
  return [...allowedNames][0] || null
}

function getMaterialMultiplier (itemId, material, mcData) {
  if (!material || !itemId || !mcData?.materials) return 1
  const direct = mcData.materials[material]?.[itemId] ?? mcData.materials[material]?.[String(itemId)]
  if (typeof direct === 'number' && direct > 1) return direct
  if (material.includes(';')) {
    let best = 1
    for (const part of material.split(';')) {
      const m = mcData.materials[part.trim()]?.[itemId] ?? mcData.materials[part.trim()]?.[String(itemId)]
      if (typeof m === 'number' && m > best) best = m
    }
    return best
  }
  return 1
}

function listAllBotItems (bot) {
  const list = []
  const seen = new Set()
  const invItems = bot?.inventory?.items?.() || []
  for (const it of invItems) {
    if (it && it.count > 0 && !seen.has(it)) {
      seen.add(it)
      list.push(it)
    }
  }
  if (bot?.heldItem && bot.heldItem.count > 0 && !seen.has(bot.heldItem)) {
    list.push(bot.heldItem)
  }
  return list
}

async function ensureSafeHand (bot, mcData, floor = 2) {
  const held = bot?.heldItem
  if (!held) return
  if (!isDamageableItem(held, mcData)) return
  // Unequip if near break, OR when caller wants bare hand / non-tool item so we don't waste tool durability
  const safeFiller = listAllBotItems(bot).find((it) => !isDamageableItem(it, mcData))
  if (typeof bot.unequip === 'function') {
    try {
      await bot.unequip('hand')
      if (!bot.heldItem || !isNearBreak(bot.heldItem, mcData, floor)) return
    } catch (_) {}
  }
  if (safeFiller && typeof bot.equip === 'function') {
    try {
      await bot.equip(safeFiller, 'hand')
      return
    } catch (_) {}
  }
  // Mock / FakeBot fallback where unequip isn't implemented
  if ('heldItem' in bot) bot.heldItem = null
}

async function equipBestToolFor (ctx, block, opts = {}) {
  const bot = ctx?.bot
  const mcData = getMcData(ctx)
  const floor = opts.durabilityFloor ?? 2
  const human = getHuman(ctx)

  if (!bot || !block) return { ok: false, tool: null, missingTier: null, reason: 'no_block' }

  const blockInfo = mcData.blocksByName?.[block.name] || (block.type != null ? mcData.blocks?.[block.type] : null) || block
  if (block.diggable === false || blockInfo?.diggable === false || (typeof blockInfo?.hardness === 'number' && blockInfo.hardness < 0)) {
    return { ok: false, tool: null, missingTier: null, reason: 'unbreakable' }
  }

  const harvestTools = block.harvestTools !== undefined ? block.harvestTools : blockInfo?.harvestTools
  const requiresTool = harvestTools != null
  if (requiresTool && Object.keys(harvestTools).length === 0) {
    return { ok: false, tool: null, missingTier: null, reason: 'unbreakable' }
  }

  const allItems = listAllBotItems(bot)
  const checkNearBreak = (it) => isNearBreak(it, mcData, floor) || Boolean(human?.isNearBreak?.(it, mcData, floor))

  const material = block.material || blockInfo?.material || ''
  let bestTool = null
  let bestScore = -1
  let hadNearBreakCapable = false

  for (const it of allItems) {
    const meta = mcData.itemsByName?.[it.name] || (it.type != null ? mcData.items?.[it.type] : null)
    const itemId = meta?.id ?? it.type
    if (!itemId) continue

    const inHarvest = requiresTool
      ? Boolean(harvestTools[itemId] || harvestTools[String(itemId)])
      : true
    if (requiresTool && !inHarvest) continue

    const mult = getMaterialMultiplier(itemId, material, mcData)
    // Don't pick swords/unrelated tools for normal blocks unless required by harvestTools or mult > 1
    const isSwordOnNonWeb = it.name?.endsWith('_sword') && block.name !== 'cobweb' && block.name !== 'bamboo'
    if (isSwordOnNonWeb) continue
    const effective = mult > 1 || (requiresTool && inHarvest)
    if (!effective) continue

    if (checkNearBreak(it)) {
      hadNearBreakCapable = true
      continue
    }

    // Score by speed multiplier (or inverse digTime) + durability margin
    let score = mult * 100
    if (typeof block.digTime === 'function') {
      try {
        const dt = block.digTime(itemId, false, false, false)
        if (Number.isFinite(dt) && dt > 0) score = Math.max(score, 100000 / dt)
      } catch (_) {}
    }
    // Prefer durable iron/diamond over fragile gold when both harvest at high speed
    if (it.name?.startsWith('golden_')) score *= 0.65
    const rem = remainingDurability(it, mcData)
    if (Number.isFinite(rem)) score += Math.min(25, rem * 0.05)

    if (score > bestScore) {
      bestScore = score
      bestTool = it
    }
  }

  if (requiresTool && !bestTool) {
    if (bot.heldItem && checkNearBreak(bot.heldItem)) {
      await ensureSafeHand(bot, mcData, floor)
    }
    const missingTier = inferMissingTier(harvestTools, mcData)
    return {
      ok: false,
      tool: null,
      missingTier,
      reason: hadNearBreakCapable ? 'tool_low_durability' : 'missing_tool'
    }
  }

  if (bestTool) {
    if (bot.heldItem !== bestTool && typeof bot.equip === 'function') {
      await bot.equip(bestTool, 'hand')
    }
    return { ok: true, tool: bestTool, missingTier: null }
  }

  // Block does not require a tool and we have no effective safe tool: protect any held tool/near-break item!
  if (bot.heldItem && (checkNearBreak(bot.heldItem) || isDamageableItem(bot.heldItem, mcData))) {
    await ensureSafeHand(bot, mcData, floor)
  }
  return { ok: true, tool: null, missingTier: null }
}

// ---------- Safety & Base Protection ----------

const AIR_NAMES = new Set(['air', 'cave_air', 'void_air'])
const LAVA_NAMES = new Set(['lava', 'flowing_lava'])
const WATER_NAMES = new Set(['water', 'flowing_water', 'bubble_column'])
const FALLING_NAMES = new Set([
  'sand', 'red_sand', 'gravel', 'suspicious_sand', 'suspicious_gravel',
  'anvil', 'chipped_anvil', 'damaged_anvil'
])
const HAZARD_UNDERFOOT = new Set([
  'lava', 'flowing_lava', 'fire', 'soul_fire', 'magma_block',
  'cactus', 'campfire', 'soul_campfire', 'pointed_dripstone', 'sweet_berry_bush'
])

const SIX_NEIGHBORS = [
  new Vec3(1, 0, 0),
  new Vec3(-1, 0, 0),
  new Vec3(0, 1, 0),
  new Vec3(0, -1, 0),
  new Vec3(0, 0, 1),
  new Vec3(0, 0, -1)
]

const CRAFTED_BASE_EXACT = new Set([
  'chest', 'trapped_chest', 'ender_chest', 'barrel',
  'furnace', 'blast_furnace', 'smoker', 'crafting_table',
  'cartography_table', 'fletching_table', 'smithing_table', 'loom',
  'stonecutter', 'grindstone', 'anvil', 'chipped_anvil', 'damaged_anvil',
  'enchanting_table', 'brewing_stand', 'lectern', 'cauldron', 'composter',
  'jukebox', 'note_block', 'bell', 'beacon', 'ladder', 'bookshelf',
  'chiseled_bookshelf', 'bricks', 'stone_bricks', 'glass', 'glass_pane',
  'iron_bars', 'chain', 'torch', 'wall_torch', 'soul_torch', 'lantern',
  'soul_lantern', 'campfire', 'soul_campfire', 'glowstone', 'sea_lantern'
])

function isCraftedBaseBlock (name) {
  if (!name) return false
  if (CRAFTED_BASE_EXACT.has(name)) return true
  if (
    name.endsWith('_planks') ||
    name.endsWith('_bed') ||
    name.endsWith('_door') ||
    name.endsWith('_trapdoor') ||
    name.endsWith('_fence') ||
    name.endsWith('_fence_gate') ||
    name.endsWith('_stairs') ||
    name.endsWith('_slab') ||
    name.endsWith('_sign') ||
    name.endsWith('_hanging_sign') ||
    name.endsWith('shulker_box') ||
    name.endsWith('_bricks') ||
    name.endsWith('_stained_glass') ||
    name.endsWith('_stained_glass_pane') ||
    name.endsWith('_carpet') ||
    name.startsWith('stripped_')
  ) {
    return true
  }
  return false
}

function isSolidSupport (block) {
  if (!block || AIR_NAMES.has(block.name)) return false
  if (LAVA_NAMES.has(block.name) || WATER_NAMES.has(block.name)) return false
  if (block.boundingBox) return block.boundingBox === 'block'
  const mc = getMcData()
  const info = mc.blocksByName?.[block.name]
  return Boolean(info && info.boundingBox === 'block')
}

function isBlockUnderBotFeet (botPos, pos) {
  if (!botPos || !pos) return false
  const supportY = Math.floor(botPos.y - 0.05)
  if (pos.y !== supportY) return false
  return (
    botPos.x + 0.3 > pos.x &&
    botPos.x - 0.3 < pos.x + 1 &&
    botPos.z + 0.3 > pos.z &&
    botPos.z - 0.3 < pos.z + 1
  )
}

function checkDigSafety (ctx, blockPos, opts = {}) {
  const bot = ctx?.bot
  const pos = toBlockVec(blockPos)
  if (!bot || !pos) return { safe: false, reason: 'invalid_pos' }

  const target = bot.blockAt(pos, false)
  if (!target || AIR_NAMES.has(target.name)) return { safe: true, reason: null }

  const mc = getMcData(ctx)
  const info = mc.blocksByName?.[target.name]
  if (target.diggable === false || info?.diggable === false || (typeof info?.hardness === 'number' && info.hardness < 0)) {
    return { safe: false, reason: 'unbreakable' }
  }

  // 1. Base grief protection within 12m of remembered 'база' unless opts.allowBase
  if (!opts.allowBase && isCraftedBaseBlock(target.name)) {
    const memory = getMemory(ctx)
    const base = memory?.getPlace?.('база') || memory?.getPlace?.('home')
    if (base) {
      const bx = base.x ?? base.pos?.x
      const by = base.y ?? base.pos?.y
      const bz = base.z ?? base.pos?.z
      const sameDim = !base.dimension || base.dimension === getDimension(bot)
      if (sameDim && bx != null && by != null && bz != null) {
        const dist = Math.hypot(pos.x + 0.5 - bx, pos.y + 0.5 - by, pos.z + 0.5 - bz)
        if (dist <= (opts.baseRadius ?? 12)) {
          return { safe: false, reason: 'base_protected' }
        }
      }
    }
  }

  // 2. Check all 6 neighbors for lava/flowing_lava
  for (const off of SIX_NEIGHBORS) {
    const nb = bot.blockAt(pos.plus(off), false)
    if (nb && LAVA_NAMES.has(nb.name)) {
      return { safe: false, reason: 'lava_neighbor' }
    }
  }

  // 3. Check overhead block for flooding water or falling sand/gravel/anvil
  const above = bot.blockAt(pos.offset(0, 1, 0), false)
  if (above) {
    if (!opts.allowWater && WATER_NAMES.has(above.name)) {
      return { safe: false, reason: 'overhead_water' }
    }
    if (!opts.allowFalling && (FALLING_NAMES.has(above.name) || above.name?.endsWith('_concrete_powder'))) {
      return { safe: false, reason: 'overhead_falling' }
    }
  }

  // 4. Never dig directly under bot's own feet over a drop or hazard
  const botPos = bot.entity?.position
  if (botPos && !opts.allowUnderfoot && isBlockUnderBotFeet(botPos, pos)) {
    const below1 = bot.blockAt(pos.offset(0, -1, 0), false)
    const below2 = bot.blockAt(pos.offset(0, -2, 0), false)
    if (!below1 || !isSolidSupport(below1) || HAZARD_UNDERFOOT.has(below1.name)) {
      return { safe: false, reason: 'underfoot_hazard' }
    }
    if (below2 && LAVA_NAMES.has(below2.name)) {
      return { safe: false, reason: 'underfoot_lava' }
    }
    if (opts.forbidUnderfoot) {
      return { safe: false, reason: 'underfoot' }
    }
  }

  return { safe: true, reason: null }
}

function isSafeToDig (ctx, blockPos, opts = {}) {
  return checkDigSafety(ctx, blockPos, opts).safe
}

// ---------- Drop Collection & Humanlike Digging ----------

function isDroppedItemEntity (e) {
  if (!e || e.isValid === false) return false
  const name = String(e.name || e.displayName || '').toLowerCase()
  return name === 'item' || e.objectType === 'Item' || e.kind === 'Drops'
}

async function collectDropsNear (ctx, act, centerPos, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  const center = toExactVec(centerPos)
  if (!bot || !bot.entity || !center) return 0

  await humanPause(ctx, act, 90, 160, opts)
  const radius = opts.collectRadius ?? 4.8
  const entities = Object.values(bot.entities || {}).filter((e) => {
    if (!isDroppedItemEntity(e) || !e.position) return false
    if (e.position.distanceTo(center) > radius) return false
    const atDrop = bot.blockAt(e.position.floored(), false)
    if (atDrop && LAVA_NAMES.has(atDrop.name)) return false
    return true
  })

  if (!entities.length) return 0
  entities.sort((a, b) => a.position.distanceTo(bot.entity.position) - b.position.distanceTo(bot.entity.position))

  let collected = 0
  for (const drop of entities.slice(0, opts.maxDrops ?? 6)) {
    act?.check?.()
    if (drop.isValid === false) continue
    const d = drop.position.distanceTo(bot.entity.position)
    if (d <= 1.35) {
      collected++
      continue
    }
    if (nav?.goto) {
      try {
        await nav.goto(new GoalNear(drop.position.x, drop.position.y + 0.4, drop.position.z, 1.0), {
          timeoutMs: opts.dropTimeoutMs ?? 5000
        })
        await humanPause(ctx, act, 70, 130, opts)
        collected++
      } catch (err) {
        if (err?.cancelled) throw err
      }
    }
  }
  return collected
}

function pickVisibleAimOnBlock (bot, block) {
  const center = block.position.offset(0.5, 0.5, 0.5)
  const eye = bot.entity?.position?.offset(0, 1.62, 0)
  if (!eye) return center
  let best = center
  let bestDist = Infinity
  for (const face of SIX_NEIGHBORS) {
    const nb = bot.blockAt(block.position.plus(face), false)
    if (nb && isSolidSupport(nb)) continue
    const pt = center.offset(face.x * 0.44, face.y * 0.44, face.z * 0.44)
    const d = eye.distanceTo(pt)
    if (d < bestDist) {
      bestDist = d
      best = pt
    }
  }
  return best
}

async function digBlock (ctx, act, blockOrPos, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  if (!bot || !bot.entity) return { ok: false, reason: 'no_bot' }

  const pos = toBlockVec(blockOrPos)
  if (!pos) return { ok: false, reason: 'invalid_pos' }

  let block = bot.blockAt(pos, false)
  if (!block || AIR_NAMES.has(block.name)) {
    return { ok: true, block: 'air', drops: 0, alreadyAir: true }
  }

  // 1. Pre-check safety & harvest tool before walking
  const safety = checkDigSafety(ctx, pos, opts)
  if (!safety.safe) return { ok: false, reason: safety.reason }

  const preTool = await equipBestToolFor(ctx, block, opts)
  if (!preTool.ok) {
    return {
      ok: false,
      reason: preTool.reason || 'missing_tool',
      missingTier: preTool.missingTier
    }
  }

  // 2. Navigate within reach (<= 3.8m)
  const maxReach = opts.reach ?? 3.8
  const eyeDist = () => bot.entity.position.offset(0, 1.62, 0).distanceTo(pos.offset(0.5, 0.5, 0.5))
  if (eyeDist() > maxReach) {
    if (!nav?.goto) return { ok: false, reason: 'out_of_reach' }
    act?.check?.()
    try {
      await nav.goto(new GoalNear(pos.x, pos.y, pos.z, opts.goalRadius ?? 2.6), {
        timeoutMs: opts.navTimeoutMs ?? 25000
      })
    } catch (err) {
      if (err?.cancelled) throw err
      if (eyeDist() > 4.4) return { ok: false, reason: 'unreachable' }
    }
    act?.check?.()
  }

  block = bot.blockAt(pos, false)
  if (!block || AIR_NAMES.has(block.name)) {
    return { ok: true, block: 'air', drops: 0, alreadyAir: true }
  }

  // Re-verify safety & tool now that Pur is standing next to the block
  const closeSafety = checkDigSafety(ctx, pos, opts)
  if (!closeSafety.safe) return { ok: false, reason: closeSafety.reason }

  const toolRes = await equipBestToolFor(ctx, block, opts)
  if (!toolRes.ok) {
    return {
      ok: false,
      reason: toolRes.reason || 'missing_tool',
      missingTier: toolRes.missingTier
    }
  }

  // 3. Smooth human gaze at block face & hold head during dig
  const aimPoint = pickVisibleAimOnBlock(bot, block)
  const estMs = typeof bot.digTime === 'function' ? Math.min(8000, Math.max(600, bot.digTime(block) || 800)) : 1200
  await lookSmoothly(ctx, act, aimPoint, { ...opts, holdMs: estMs + 500 })

  const blockName = block.name
  const onAbort = () => {
    try { bot.stopDigging?.() } catch (_) {}
  }
  if (act?.signal && typeof act.signal.addEventListener === 'function') {
    act.signal.addEventListener('abort', onAbort, { once: true })
  }

  try {
    act?.check?.()
    if (nav?.head && typeof nav.head.hold === 'function') {
      nav.head.hold((estMs + 400) / 1000)
    }
    if (typeof bot.dig === 'function') {
      await bot.dig(block, 'ignore')
    } else if (bot.fw && typeof bot.fw.put === 'function') {
      // Offline FakeBot fallback when bot.dig is not injected
      bot.fw.put(pos.x, pos.y, pos.z, 'air')
      if (toolRes.tool && typeof toolRes.tool.durabilityUsed === 'number') {
        toolRes.tool.durabilityUsed += 1
      }
    } else {
      return { ok: false, reason: 'dig_unsupported' }
    }
  } finally {
    if (act?.signal && typeof act.signal.removeEventListener === 'function') {
      act.signal.removeEventListener('abort', onAbort)
    }
  }

  act?.check?.()
  let drops = 0
  if (opts.collectDrops !== false) {
    drops = await collectDropsNear(ctx, act, pos.offset(0.5, 0.5, 0.5), opts)
  }

  return { ok: true, block: blockName, drops }
}

// ---------- Humanlike Block Placement (with Interactive Block Sneak) ----------

const INTERACTIVE_EXACT = new Set([
  'chest', 'trapped_chest', 'ender_chest', 'barrel',
  'furnace', 'smoker', 'blast_furnace', 'crafting_table',
  'anvil', 'chipped_anvil', 'damaged_anvil',
  'enchanting_table', 'brewing_stand', 'grindstone', 'stonecutter',
  'loom', 'cartography_table', 'smithing_table', 'lectern',
  'beacon', 'hopper', 'dispenser', 'dropper', 'lever',
  'note_block', 'bell'
])

const INTERACTIVE_BLOCKS = INTERACTIVE_EXACT

function isInteractiveBlock (name) {
  if (!name) return false
  if (INTERACTIVE_EXACT.has(name)) return true
  if (
    name.endsWith('_bed') ||
    name.endsWith('_door') ||
    name.endsWith('_trapdoor') ||
    name.endsWith('_fence_gate') ||
    name.endsWith('_button') ||
    name.endsWith('shulker_box')
  ) {
    return true
  }
  return false
}

const REPLACEABLE_NAMES = new Set([
  'air', 'cave_air', 'void_air', 'water', 'flowing_water',
  'short_grass', 'grass', 'tall_grass', 'fern', 'large_fern',
  'dead_bush', 'snow', 'vine', 'glow_lichen'
])

function isReplaceable (block) {
  if (!block) return true
  return REPLACEABLE_NAMES.has(block.name)
}

const NON_COLLIDING_PLACEABLES = new Set([
  'torch', 'soul_torch', 'redstone_torch',
  'wheat_seeds', 'carrot', 'potato', 'beetroot_seeds',
  'sugar_cane', 'mangrove_propagule'
])

const ITEM_TO_BLOCK_MAP = {
  wheat_seeds: 'wheat',
  carrot: 'carrots',
  potato: 'potatoes',
  beetroot_seeds: 'beetroots',
  redstone: 'redstone_wire',
  string: 'tripwire',
  sweet_berries: 'sweet_berry_bush'
}

function isNonCollidingItem (name) {
  if (!name) return false
  if (NON_COLLIDING_PLACEABLES.has(name)) return true
  if (name.endsWith('_sapling') || name.endsWith('_seeds') || name.endsWith('_carpet') || name.endsWith('_button')) {
    return true
  }
  return false
}

function matchesItemQuery (item, itemNameOrPred) {
  if (!item || item.count <= 0) return false
  if (typeof itemNameOrPred === 'function') return Boolean(itemNameOrPred(item))
  if (typeof itemNameOrPred === 'string') return item.name === itemNameOrPred
  if (Array.isArray(itemNameOrPred)) return itemNameOrPred.includes(item.name)
  if (itemNameOrPred instanceof Set) return itemNameOrPred.has(item.name)
  return false
}

function pickInventoryItem (bot, itemNameOrPred) {
  const items = listAllBotItems(bot)
  if (Array.isArray(itemNameOrPred)) {
    for (const wanted of itemNameOrPred) {
      const hit = items.find((i) => i.name === wanted)
      if (hit) return hit
    }
    return null
  }
  return items.find((i) => matchesItemQuery(i, itemNameOrPred)) || null
}

function botOverlapsCell (botPos, cellPos) {
  if (!botPos || !cellPos) return false
  return (
    botPos.x + 0.3 > cellPos.x &&
    botPos.x - 0.3 < cellPos.x + 1 &&
    botPos.z + 0.3 > cellPos.z &&
    botPos.z - 0.3 < cellPos.z + 1 &&
    botPos.y + 1.8 > cellPos.y &&
    botPos.y < cellPos.y + 1
  )
}

function findReferenceFace (bot, targetPos, itemName, opts = {}) {
  const candidates = opts.topOnly
    ? [new Vec3(0, -1, 0)]
    : (itemName === 'torch' || itemName === 'soul_torch' || itemName === 'redstone_torch')
        ? [new Vec3(0, -1, 0), new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1)]
        : [new Vec3(0, -1, 0), new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1), new Vec3(0, 1, 0)]

  let fallbackInteractive = null
  for (const off of candidates) {
    const refPos = targetPos.plus(off)
    const refBlock = bot.blockAt(refPos, false)
    if (!refBlock || !isSolidSupport(refBlock)) continue
    const faceVec = new Vec3(-off.x, -off.y, -off.z)
    if (!isInteractiveBlock(refBlock.name)) {
      return { refBlock, faceVec }
    }
    if (!fallbackInteractive) fallbackInteractive = { refBlock, faceVec }
  }
  return fallbackInteractive
}

function findStepAsideCell (bot, targetPos) {
  const dirs = [
    [1, 0], [-1, 0], [0, 1], [0, -1],
    [1, 1], [1, -1], [-1, 1], [-1, -1],
    [2, 0], [-2, 0], [0, 2], [0, -2]
  ]
  const baseY = Math.floor(bot.entity.position.y)
  for (const [dx, dz] of dirs) {
    for (const dy of [0, 1, -1]) {
      const cx = targetPos.x + dx
      const cy = baseY + dy
      const cz = targetPos.z + dz
      const testPos = new Vec3(cx + 0.5, cy, cz + 0.5)
      if (botOverlapsCell(testPos, targetPos)) continue
      if (testPos.offset(0, 1.62, 0).distanceTo(targetPos.offset(0.5, 0.5, 0.5)) > 4.1) continue
      const below = bot.blockAt(new Vec3(cx, cy - 1, cz), false)
      const feet = bot.blockAt(new Vec3(cx, cy, cz), false)
      const head = bot.blockAt(new Vec3(cx, cy + 1, cz), false)
      if (isSolidSupport(below) && isReplaceable(feet) && isReplaceable(head)) {
        return new Vec3(cx, cy, cz)
      }
    }
  }
  return null
}

function isBotCurrentlySneaking (bot) {
  return Boolean(bot?.controls?.sneak || bot?.controlState?.sneak)
}

async function placeBlockAt (ctx, act, targetPos, itemNameOrPred, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  if (!bot || !bot.entity) return { ok: false, reason: 'no_bot' }

  const pos = toBlockVec(targetPos)
  if (!pos) return { ok: false, reason: 'invalid_pos' }

  const existing = bot.blockAt(pos, false)
  if (existing && !isReplaceable(existing)) {
    if (matchesItemQuery({ name: existing.name, count: 1 }, itemNameOrPred)) {
      return { ok: true, placed: existing.name, pos, alreadyPlaced: true, sneaked: false }
    }
    return { ok: false, reason: 'target_occupied' }
  }

  let item = pickInventoryItem(bot, itemNameOrPred)
  if (!item) return { ok: false, reason: 'missing_item' }

  // Walk close enough to target if out of reach
  const eyeDist = () => bot.entity.position.offset(0, 1.62, 0).distanceTo(pos.offset(0.5, 0.5, 0.5))
  if (eyeDist() > (opts.reach ?? 4.0)) {
    if (!nav?.goto) return { ok: false, reason: 'out_of_reach' }
    act?.check?.()
    try {
      await nav.goto(new GoalNear(pos.x, pos.y, pos.z, opts.goalRadius ?? 2.6), {
        timeoutMs: opts.navTimeoutMs ?? 20000
      })
    } catch (err) {
      if (err?.cancelled) throw err
      if (eyeDist() > 4.4) return { ok: false, reason: 'unreachable' }
    }
    act?.check?.()
  }

  // Step aside if bot's own body overlaps target cell (also keeps saplings/torches clear of hitbox)
  const shouldStepAside = opts.allowOverlap === true ? false : (opts.stepAsideForNonSolid !== false || !isNonCollidingItem(item.name))
  if (shouldStepAside && botOverlapsCell(bot.entity.position, pos)) {
    const aside = findStepAsideCell(bot, pos)
    if (aside && nav?.goto) {
      try {
        await nav.goto(new GoalBlock(aside.x, aside.y, aside.z), { timeoutMs: 7000 })
      } catch (err) {
        if (err?.cancelled) throw err
      }
    } else if (aside) {
      const dx = (aside.x + 0.5) - bot.entity.position.x
      const dz = (aside.z + 0.5) - bot.entity.position.z
      const yaw = Math.atan2(-dx, -dz)
      await bot.look?.(yaw, 0, false)
      bot.setControlState?.('forward', true)
      try {
        for (let i = 0; i < 8 && botOverlapsCell(bot.entity.position, pos); i++) {
          if (typeof bot.step === 'function') bot.step()
          else await humanPause(ctx, act, 30, 50, opts)
        }
      } finally {
        bot.setControlState?.('forward', false)
      }
    }
    if (botOverlapsCell(bot.entity.position, pos)) {
      return { ok: false, reason: 'body_overlap' }
    }
  }

  const refPair = findReferenceFace(bot, pos, item.name, opts)
  if (!refPair) return { ok: false, reason: 'no_reference_block' }
  const { refBlock, faceVec } = refPair

  item = pickInventoryItem(bot, itemNameOrPred)
  if (!item) return { ok: false, reason: 'missing_item' }
  if (bot.heldItem !== item && typeof bot.equip === 'function') {
    await bot.equip(item, 'hand')
  }

  // Smoothly look at reference block face + human placement cadence (180-280ms)
  const facePoint = refBlock.position.offset(
    0.5 + faceVec.x * 0.46,
    0.5 + faceVec.y * 0.46,
    0.5 + faceVec.z * 0.46
  )
  await lookSmoothly(ctx, act, facePoint, { ...opts, holdMs: 900 })
  await humanPause(ctx, act, 180, 280, opts)

  // Sneak briefly if reference block is interactive so right-click places instead of opening a UI
  const needInteractiveSneak = isInteractiveBlock(refBlock.name)
  const wasSneaking = isBotCurrentlySneaking(bot)
  let toggledSneak = false
  const prevHeadPaused = nav?.head ? nav.head.paused : false

  try {
    if (needInteractiveSneak && !wasSneaking) {
      bot.setControlState?.('sneak', true)
      toggledSneak = true
      await humanPause(ctx, act, 55, 95, opts)
    }
    if (nav?.head) nav.head.paused = true

    act?.check?.()
    const placedName = item.name
    if (typeof bot.placeBlock === 'function') {
      await bot.placeBlock(refBlock, faceVec)
    } else if (typeof bot._placeBlockWithOptions === 'function') {
      await bot._placeBlockWithOptions(refBlock, faceVec, { forceLook: 'ignore', swingArm: 'right' })
    } else {
      return { ok: false, reason: 'place_unsupported' }
    }

    // Normalize seed/item names to real 1.21.1 block IDs when running on offline FakeWorld
    const mappedBlock = ITEM_TO_BLOCK_MAP[placedName]
    if (mappedBlock && bot.fw?.set instanceof Map && bot.fw.set.get(`${pos.x},${pos.y},${pos.z}`) === placedName) {
      bot.fw.put(pos.x, pos.y, pos.z, mappedBlock)
    }

    return {
      ok: true,
      placed: placedName,
      pos,
      sneaked: needInteractiveSneak || wasSneaking
    }
  } catch (err) {
    if (err?.cancelled) throw err
    return { ok: false, reason: err?.message || 'place_failed' }
  } finally {
    if (nav?.head) {
      nav.head.paused = prevHeadPaused
      if (bot.entity) {
        nav.head.yaw = bot.entity.yaw
        nav.head.pitch = bot.entity.pitch
      }
    }
    if (toggledSneak) {
      try { bot.setControlState?.('sneak', false) } catch (_) {}
    }
  }
}

module.exports = {
  equipBestToolFor,
  isSafeToDig,
  checkDigSafety,
  digBlock,
  placeBlockAt,
  collectDropsNear,
  remainingDurability,
  isNearBreak,
  isInteractiveBlock,
  isSolidSupport,
  isReplaceable,
  INTERACTIVE_BLOCKS,
  AIR_NAMES,
  LAVA_NAMES,
  WATER_NAMES,
  // Shared internal helpers for sibling skills
  getMcData,
  getNav,
  getHuman,
  getMemory,
  getCombat,
  getSkills,
  getDimension,
  isFast,
  humanPause,
  lookSmoothly,
  toBlockVec,
  toExactVec,
  listAllBotItems
}
