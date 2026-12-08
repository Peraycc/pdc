'use strict'

const minecraftData = require('minecraft-data')

const QUICK_BAR_START = 36
const QUICK_BAR_COUNT = 9
const BACKPACK_START = 9
const BACKPACK_END = 35

let cachedMcData = null
function getMcData (ctx) {
  if (ctx?.mcData) return ctx.mcData
  if (!cachedMcData) cachedMcData = minecraftData('1.21.1')
  return cachedMcData
}

function randInt (min, max) {
  return Math.floor(min + Math.random() * (max - min + 1))
}

function isFast (ctx, opts) {
  return Boolean(opts?.fast || ctx?.fastMode || ctx?.cfg?.fastMode)
}

async function pause (ctx, minMs, maxMs, opts = {}) {
  opts.checkCancel?.()
  if (isFast(ctx, opts)) {
    await new Promise(r => setTimeout(r, 0))
    opts.checkCancel?.()
    return
  }
  const ms = maxMs != null ? randInt(minMs, maxMs) : minMs
  await new Promise(r => setTimeout(r, ms))
  opts.checkCancel?.()
}

// ---------- Прочность 1.21.1 (durabilityUsed + components damage/max_damage) ----------

function readComponentNum (item, keys) {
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
      if (keys.includes(c.type || c.name)) {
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
  const compMax = readComponentNum(item, ['max_damage', 'minecraft:max_damage'])
  const maxDur = compMax ?? item.maxDurability ?? meta?.maxDurability ?? null
  if (maxDur == null || maxDur <= 0) return Infinity

  const compDamage = readComponentNum(item, ['damage', 'minecraft:damage'])
  const nbtDamage = item.nbt?.value?.Damage?.value
  let used = 0
  for (const cand of [item.durabilityUsed, item.damage, compDamage, nbtDamage]) {
    if (typeof cand === 'number' && cand > used) used = cand
  }
  return Math.max(0, maxDur - used)
}

function isDamageableItem (item, mcData) {
  return Boolean(item && Number.isFinite(remainingDurability(item, mcData)))
}

function isNearBreak (item, mcData, floor = 2) {
  if (!item) return false
  const rem = remainingDurability(item, mcData)
  return Number.isFinite(rem) && rem <= floor
}

// ---------- Инвентарь, хотбар и рюкзак ----------

function listAllItems (bot) {
  const seen = new Set()
  const out = []
  for (const it of (bot?.inventory?.items?.() || [])) {
    if (it && it.count > 0 && !seen.has(it)) {
      seen.add(it)
      out.push(it)
    }
  }
  if (bot?.heldItem && bot.heldItem.count > 0 && !seen.has(bot.heldItem)) {
    out.push(bot.heldItem)
  }
  return out
}

function getHotbarIndex (item) {
  if (typeof item?.slot === 'number' && item.slot >= QUICK_BAR_START && item.slot < QUICK_BAR_START + QUICK_BAR_COUNT) {
    return item.slot - QUICK_BAR_START
  }
  return -1
}

function isInBackpack (item) {
  return typeof item?.slot === 'number' && item.slot >= BACKPACK_START && item.slot <= BACKPACK_END
}

async function switchHotbarHuman (ctx, targetIdx, opts = {}) {
  const bot = ctx?.bot
  if (!bot || typeof bot.setQuickBarSlot !== 'function') return false
  const target = ((targetIdx % QUICK_BAR_COUNT) + QUICK_BAR_COUNT) % QUICK_BAR_COUNT
  let cur = typeof bot.quickBarSlot === 'number' ? bot.quickBarSlot : 0
  if (cur === target) return true

  // Кратчайший шаг по кругу (-4..+4)
  let delta = ((target - cur + 13) % 9) - 4
  if (Math.abs(delta) <= 2) {
    const dir = Math.sign(delta)
    while (cur !== target) {
      await pause(ctx, 60, 90, opts)
      cur = (cur + dir + 9) % 9
      bot.setQuickBarSlot(cur)
    }
  } else {
    await pause(ctx, 130, 240, opts)
    bot.setQuickBarSlot(target)
  }
  return true
}

const KEEP_IN_HOTBAR_RE = /(sword|pickaxe|axe|shovel|bow|shield|water_bucket|torch|bread|cooked_|golden_apple)/

function pickHotbarDestSlot (bot) {
  const slots = bot?.inventory?.slots
  if (!Array.isArray(slots)) return QUICK_BAR_START + (bot.quickBarSlot ?? 0)
  for (let s = QUICK_BAR_START; s < QUICK_BAR_START + QUICK_BAR_COUNT; s++) {
    if (!slots[s]) return s
  }
  for (let s = QUICK_BAR_START; s < QUICK_BAR_START + QUICK_BAR_COUNT; s++) {
    const it = slots[s]
    if (it && !KEEP_IN_HOTBAR_RE.test(it.name || '')) return s
  }
  return QUICK_BAR_START + (bot.quickBarSlot ?? 0)
}

function sameHeldItem (bot, item) {
  const h = bot?.heldItem
  if (!h || !item) return false
  if (h === item) return true
  if (typeof h.slot === 'number' && typeof item.slot === 'number' && h.slot === item.slot && h.name === item.name) return true
  return h.name === item.name && item.slot == null
}

async function equipItemHuman (ctx, item, opts = {}) {
  const bot = ctx?.bot
  if (!bot || !item) return { ok: false, reason: 'no_item' }
  opts.checkCancel?.()

  if (sameHeldItem(bot, item)) return { ok: true, method: 'already_held' }

  const hbIdx = getHotbarIndex(item)
  if (hbIdx >= 0 && typeof bot.setQuickBarSlot === 'function') {
    await switchHotbarHuman(ctx, hbIdx, opts)
    return { ok: true, method: 'hotbar' }
  }

  if (isInBackpack(item) && typeof bot.moveSlotItem === 'function') {
    // Достаём из рюкзака — останавливаемся, как игрок с открытым инвентарём (E)
    let stoppedMoving = false
    if (!opts.keepMoving && ctx?.nav?.moving && typeof ctx.nav.stop === 'function') {
      ctx.nav.stop()
      stoppedMoving = true
    }
    await pause(ctx, 450, 850, opts)
    const destSlot = pickHotbarDestSlot(bot)
    await bot.moveSlotItem(item.slot, destSlot)
    await switchHotbarHuman(ctx, destSlot - QUICK_BAR_START, opts)
    await pause(ctx, 150, 250, opts)
    return { ok: true, method: 'backpack', stoppedMoving }
  }

  // Fallback для простых моков (FakeBot) или нестандартного инвентаря
  await pause(ctx, 130, 240, opts)
  if (typeof bot.equip === 'function') {
    await bot.equip(item, 'hand')
    return { ok: true, method: 'fallback' }
  }
  return { ok: false, reason: 'equip_unsupported' }
}

async function equipBareHandHuman (ctx, opts = {}) {
  const bot = ctx?.bot
  const mc = getMcData(ctx)
  if (!bot || !bot.heldItem || !isDamageableItem(bot.heldItem, mc)) return { ok: true }

  const slots = bot.inventory?.slots
  if (Array.isArray(slots) && typeof bot.setQuickBarSlot === 'function') {
    for (let s = QUICK_BAR_START; s < QUICK_BAR_START + QUICK_BAR_COUNT; s++) {
      if (!slots[s]) {
        await switchHotbarHuman(ctx, s - QUICK_BAR_START, opts)
        return { ok: true }
      }
    }
    for (let s = QUICK_BAR_START; s < QUICK_BAR_START + QUICK_BAR_COUNT; s++) {
      if (slots[s] && !isDamageableItem(slots[s], mc)) {
        await switchHotbarHuman(ctx, s - QUICK_BAR_START, opts)
        return { ok: true }
      }
    }
  }
  await pause(ctx, 100, 180, opts)
  if (typeof bot.unequip === 'function') {
    try { await bot.unequip('hand'); return { ok: true } } catch (_) {}
  }
  if ('heldItem' in bot) bot.heldItem = null
  return { ok: true }
}

// ---------- Выбор инструмента 1.21.1 ----------

const HARVEST_TIER_ORDER = [
  'wooden_pickaxe', 'stone_pickaxe', 'iron_pickaxe', 'diamond_pickaxe', 'netherite_pickaxe',
  'wooden_shovel', 'stone_shovel', 'iron_shovel', 'diamond_shovel', 'netherite_shovel',
  'wooden_axe', 'stone_axe', 'iron_axe', 'diamond_axe', 'netherite_axe',
  'wooden_sword', 'shears'
]

function inferMissingTier (harvestTools, mcData) {
  if (!harvestTools) return null
  const names = new Set(
    Object.keys(harvestTools)
      .filter(k => harvestTools[k])
      .map(id => mcData.items?.[Number(id)]?.name)
      .filter(Boolean)
  )
  for (const tier of HARVEST_TIER_ORDER) {
    if (names.has(tier)) return tier
  }
  return [...names][0] || null
}

function materialMultiplier (itemId, material, mcData) {
  if (!material || !itemId || !mcData?.materials) return 1
  let best = 1
  for (const part of String(material).split(';')) {
    const m = mcData.materials[part.trim()]?.[itemId] ?? mcData.materials[part.trim()]?.[String(itemId)]
    if (typeof m === 'number' && m > best) best = m
  }
  return best
}

function selectBestToolFor (bot, block, mcData, floor = 2) {
  const mc = mcData || getMcData()
  if (!bot || !block) return { ok: false, tool: null, missingTier: null, reason: 'no_block' }

  const blockInfo = mc.blocksByName?.[block.name] || (block.type != null ? mc.blocks?.[block.type] : null) || block
  if (block.diggable === false || blockInfo?.diggable === false || (typeof blockInfo?.hardness === 'number' && blockInfo.hardness < 0)) {
    return { ok: false, tool: null, missingTier: null, reason: 'unbreakable' }
  }

  const harvestTools = block.harvestTools !== undefined ? block.harvestTools : blockInfo?.harvestTools
  const items = listAllItems(bot).filter(it => !isNearBreak(it, mc, floor))

  const getId = (it) => (it.type != null ? it.type : mc.itemsByName?.[it.name]?.id)

  if (harvestTools && Object.keys(harvestTools).length > 0) {
    const valid = items.filter((it) => {
      const id = getId(it)
      return id != null && Boolean(harvestTools[id] || harvestTools[String(id)])
    })
    if (!valid.length) {
      return {
        ok: false,
        tool: null,
        missingTier: inferMissingTier(harvestTools, mc),
        reason: 'missing_tool'
      }
    }
    valid.sort((a, b) => {
      const ma = materialMultiplier(getId(a), blockInfo?.material, mc)
      const mb = materialMultiplier(getId(b), blockInfo?.material, mc)
      if (mb !== ma) return mb - ma
      return (getHotbarIndex(b) >= 0 ? 1 : 0) - (getHotbarIndex(a) >= 0 ? 1 : 0)
    })
    return { ok: true, tool: valid[0], useBareHand: false, missingTier: null }
  }

  // Блок добывается рукой — ищем только то, что реально ускоряет (не бьём землю мечом)
  let bestTool = null
  let bestMult = 1.05
  for (const it of items) {
    const mult = materialMultiplier(getId(it), blockInfo?.material, mc)
    if (mult > bestMult) {
      bestMult = mult
      bestTool = it
    }
  }
  return { ok: true, tool: bestTool, useBareHand: !bestTool, missingTier: null }
}

// ---------- Поиск предмета/блока по-русски и по-английски для команд Слой 1 ----------

const RU_ALIASES = new Map([
  ['земля', ['dirt', 'grass_block']], ['землю', ['dirt', 'grass_block']],
  ['дерн', ['grass_block']], ['дёрн', ['grass_block']],
  ['камень', ['stone', 'cobblestone']], ['камня', ['stone', 'cobblestone']],
  ['булыжник', ['cobblestone']], ['булыжника', ['cobblestone']],
  ['песок', ['sand']], ['песка', ['sand']],
  ['гравий', ['gravel']], ['гравия', ['gravel']],
  ['дерево', ['oak_log', 'birch_log', 'spruce_log', 'jungle_log', 'acacia_log', 'dark_oak_log', 'cherry_log']],
  ['бревно', ['oak_log', 'birch_log', 'spruce_log']],
  ['дуб', ['oak_log', 'oak_planks']], ['береза', ['birch_log']], ['берёза', ['birch_log']], ['ель', ['spruce_log']],
  ['доски', ['oak_planks', 'spruce_planks', 'birch_planks', 'dark_oak_planks']],
  ['верстак', ['crafting_table']],
  ['печка', ['furnace']], ['печку', ['furnace']], ['печь', ['furnace']],
  ['сундук', ['chest']],
  ['факел', ['torch']], ['факела', ['torch']],
  ['уголь', ['coal', 'coal_ore']], ['угля', ['coal', 'coal_ore']],
  ['железо', ['iron_ore', 'deepslate_iron_ore', 'raw_iron', 'iron_ingot']],
  ['руда', ['iron_ore', 'coal_ore', 'copper_ore', 'gold_ore', 'diamond_ore']],
  ['кирка', ['diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'wooden_pickaxe']],
  ['кирку', ['diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'wooden_pickaxe']],
  ['топор', ['diamond_axe', 'iron_axe', 'stone_axe', 'wooden_axe']],
  ['лопата', ['diamond_shovel', 'iron_shovel', 'stone_shovel', 'wooden_shovel']],
  ['лопату', ['diamond_shovel', 'iron_shovel', 'stone_shovel', 'wooden_shovel']],
  ['меч', ['diamond_sword', 'iron_sword', 'stone_sword', 'wooden_sword']],
  ['ведро', ['water_bucket', 'bucket']],
  ['хлеб', ['bread']]
])

function resolveQueryNames (query, mcData) {
  const mc = mcData || getMcData()
  const q = String(query || '').trim().toLowerCase().replace(/^minecraft:/, '').replace(/ё/g, 'е')
  if (!q) return []
  if (RU_ALIASES.has(q)) return RU_ALIASES.get(q)
  if (mc.itemsByName?.[q] || mc.blocksByName?.[q]) return [q]
  return [q]
}

function findItemByQuery (bot, query, mcData) {
  const names = resolveQueryNames(query, mcData)
  const items = listAllItems(bot)
  for (const name of names) {
    const hit = items.find(it => it.name === name)
    if (hit) return hit
  }
  return null
}

module.exports = {
  QUICK_BAR_START,
  QUICK_BAR_COUNT,
  BACKPACK_START,
  BACKPACK_END,
  getMcData,
  remainingDurability,
  isDamageableItem,
  isNearBreak,
  listAllItems,
  getHotbarIndex,
  isInBackpack,
  switchHotbarHuman,
  equipItemHuman,
  equipBareHandHuman,
  selectBestToolFor,
  resolveQueryNames,
  findItemByQuery
}
