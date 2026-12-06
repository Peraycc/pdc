'use strict'

const { Vec3 } = require('vec3')
const { GoalNear } = require('../nav/goals')
const {
  remainingDurability,
  isNearBreak,
  getMcData,
  getNav,
  getMemory,
  getSkills,
  getDimension,
  humanPause,
  lookSmoothly,
  toBlockVec,
  listAllBotItems
} = require('./dig')
const { isBuildMaterial } = require('./build')
const { findMatchingBlocks } = require('./gather')

const CONTAINER_BLOCKS = new Set([
  'chest',
  'trapped_chest',
  'barrel',
  'shulker_box'
])

function isContainerBlock (block) {
  if (!block || !block.name) return false
  if (CONTAINER_BLOCKS.has(block.name)) return true
  return block.name.endsWith('_shulker_box')
}

const BAD_FOODS = new Set([
  'rotten_flesh',
  'spider_eye',
  'pufferfish',
  'poisonous_potato',
  'chicken',
  'chorus_fruit'
])

const GOOD_FOOD_ORDER = [
  'golden_carrot',
  'cooked_beef',
  'cooked_porkchop',
  'cooked_mutton',
  'cooked_salmon',
  'baked_potato',
  'bread',
  'cooked_chicken',
  'cooked_cod',
  'cooked_rabbit',
  'rabbit_stew',
  'mushroom_stew',
  'beetroot_soup',
  'golden_apple',
  'carrot',
  'apple',
  'melon_slice',
  'sweet_berries',
  'glow_berries',
  'dried_kelp'
]

const TIER_RANK = {
  netherite: 6,
  diamond: 5,
  iron: 4,
  stone: 3,
  wooden: 2,
  golden: 1
}

function scoreToolTier (item, suffix, mcData) {
  if (!item?.name || !item.name.endsWith(suffix)) return -1
  if (isNearBreak(item, mcData, 2)) return -1
  const prefix = item.name.slice(0, -suffix.length)
  const rank = TIER_RANK[prefix] || 1
  const rem = remainingDurability(item, mcData)
  return rank * 1000 + (Number.isFinite(rem) ? Math.min(500, rem) : 0)
}

function pickBestMatching (items, scorer) {
  let best = null
  let bestScore = -1
  for (const it of items) {
    const s = scorer(it)
    if (s > bestScore) {
      bestScore = s
      best = it
    }
  }
  return best
}

function computeProtectedSet (ctx, items) {
  const mcData = getMcData(ctx)
  const keep = new Set()

  // 1. Best pickaxe, axe, sword, shovel, bow
  const bestPick = pickBestMatching(items, (i) => scoreToolTier(i, '_pickaxe', mcData))
  const bestAxe = pickBestMatching(items, (i) => scoreToolTier(i, '_axe', mcData))
  const bestSword = pickBestMatching(items, (i) => scoreToolTier(i, '_sword', mcData))
  const bestShovel = pickBestMatching(items, (i) => scoreToolTier(i, '_shovel', mcData))
  const bestBow = items.find((i) => i.name === 'bow' && !isNearBreak(i, mcData, 2))

  for (const t of [bestPick, bestAxe, bestSword, bestShovel, bestBow]) {
    if (t) keep.add(t)
  }

  // 2. Shield / totem + best armor per slot (in case unequipped in inventory)
  const shield = items.find((i) => i.name === 'shield' && !isNearBreak(i, mcData, 2))
  const totem = items.find((i) => i.name === 'totem_of_undying')
  if (shield) keep.add(shield)
  if (totem) keep.add(totem)

  for (const armorSuffix of ['_helmet', '_chestplate', '_leggings', '_boots']) {
    const bestPiece = pickBestMatching(items, (i) => scoreToolTier(i, armorSuffix, mcData))
    if (bestPiece) keep.add(bestPiece)
  }

  // 3. Best food stack
  let bestFood = null
  let bestFoodRank = Infinity
  for (const it of items) {
    if (!it?.name || BAD_FOODS.has(it.name)) continue
    const idx = GOOD_FOOD_ORDER.indexOf(it.name)
    if (idx !== -1 && idx < bestFoodRank) {
      bestFoodRank = idx
      bestFood = it
    } else if (bestFoodRank === Infinity && mcData.foodsByName?.[it.name]) {
      bestFood = it
    }
  }
  if (bestFood) keep.add(bestFood)

  // 4. Torches stack
  const torchStack = items.find((i) => i.name === 'torch' || i.name === 'soul_torch' || i.name === 'lantern')
  if (torchStack) keep.add(torchStack)

  // 5. Water bucket (or empty bucket fallback)
  const waterBucket = items.find((i) => i.name === 'water_bucket') || items.find((i) => i.name === 'bucket')
  if (waterBucket) keep.add(waterBucket)

  // 6. One stack of building/clutch blocks
  const blockStack = items.find((i) => isBuildMaterial(i))
  if (blockStack) keep.add(blockStack)

  return keep
}

function buildItemPredicate (ctx, queryOrPred) {
  if (typeof queryOrPred === 'function') return queryOrPred
  if (Array.isArray(queryOrPred)) {
    const subPreds = queryOrPred.map((q) => buildItemPredicate(ctx, q))
    return (it) => subPreds.some((fn) => fn(it))
  }
  if (queryOrPred instanceof Set) {
    return (it) => Boolean(it?.name && queryOrPred.has(it.name))
  }

  const raw = String(queryOrPred || '').trim().toLowerCase().replace(/^minecraft:/, '')
  if (!raw || raw === 'all' || raw === 'всё' || raw === 'все' || raw === 'лишнее') {
    return null
  }

  const skills = getSkills(ctx)
  if (skills?.resolveItem) {
    const resolved = skills.resolveItem(raw, getMcData(ctx))
    if (resolved) {
      if (Array.isArray(resolved.items) && resolved.items.length) {
        const set = new Set(resolved.items)
        return (it) => Boolean(it?.name && set.has(it.name))
      }
      const rid = resolved.id || resolved.name
      if (rid) return (it) => it?.name === rid || it?.name === raw
    }
  }

  if (raw === 'log' || raw === 'logs' || raw === 'wood') {
    return (it) => Boolean(it?.name && (it.name.endsWith('_log') || it.name.endsWith('_stem')))
  }
  if (raw === 'planks') {
    return (it) => Boolean(it?.name && it.name.endsWith('_planks'))
  }
  if (raw === 'wool') {
    return (it) => Boolean(it?.name && it.name.endsWith('_wool'))
  }

  return (it) => it?.name === raw
}

function readContainerItems (container) {
  if (!container) return []
  if (typeof container.containerItems === 'function') {
    return (container.containerItems() || []).filter((i) => i && i.count > 0)
  }
  if (typeof container.items === 'function') {
    return (container.items() || []).filter((i) => i && i.count > 0)
  }
  if (Array.isArray(container.slots)) {
    const end = typeof container.inventoryStart === 'number' ? container.inventoryStart : container.slots.length
    return container.slots.slice(0, end).filter((i) => i && i.count > 0)
  }
  return []
}

function summarizeItems (items) {
  const totals = new Map()
  for (const it of items) {
    if (!it || !it.name || it.count <= 0) continue
    totals.set(it.name, (totals.get(it.name) || 0) + it.count)
  }
  return [...totals.entries()].map(([name, count]) => ({ name, count }))
}

async function safeCloseContainer (bot, container) {
  if (!container) return
  try {
    if (typeof container.close === 'function') {
      await container.close()
      return
    }
  } catch (_) {}
  try {
    if (bot?.currentWindow && typeof bot.closeWindow === 'function') {
      bot.closeWindow(bot.currentWindow)
    }
  } catch (_) {}
}

async function approachAndOpenContainer (ctx, act, targetPos, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  const memory = getMemory(ctx)
  const dim = getDimension(bot)
  const pos = toBlockVec(targetPos)
  if (!bot || !bot.entity || !pos) return { ok: false, reason: 'invalid_pos' }

  const eyeDist = () => bot.entity.position.offset(0, 1.62, 0).distanceTo(pos.offset(0.5, 0.5, 0.5))
  if (eyeDist() > (opts.reach ?? 3.6)) {
    if (!nav?.goto) return { ok: false, reason: 'out_of_reach' }
    act?.check?.()
    try {
      await nav.goto(new GoalNear(pos.x, pos.y, pos.z, opts.goalRadius ?? 2.2), {
        timeoutMs: opts.navTimeoutMs ?? 30000
      })
    } catch (err) {
      if (err?.cancelled) throw err
      if (eyeDist() > 4.4) return { ok: false, reason: 'unreachable' }
    }
    act?.check?.()
  }

  const liveBlock = bot.blockAt(pos, false)
  if (!isContainerBlock(liveBlock)) {
    memory?.forgetChest?.(pos, dim)
    return { ok: false, reason: 'not_a_chest' }
  }

  // Must NOT be sneaking when opening a chest!
  try { bot.setControlState?.('sneak', false) } catch (_) {}

  await lookSmoothly(ctx, act, pos.offset(0.5, 0.5, 0.5), { ...opts, holdMs: 2000 })
  await humanPause(ctx, act, 'ui', null, opts)

  const openFn = bot.openContainer || bot.openChest
  if (typeof openFn !== 'function') {
    return { ok: false, reason: 'open_unsupported' }
  }

  const container = await openFn.call(bot, liveBlock)
  return { ok: true, container, block: liveBlock, pos }
}

function findTargetChestPos (ctx, explicitChest, opts = {}) {
  const bot = ctx?.bot
  if (explicitChest) return toBlockVec(explicitChest)

  const nearby = findMatchingBlocks(bot, isContainerBlock, opts.maxDistance ?? 24, 16)
  if (nearby.length) return nearby[0]

  const memory = getMemory(ctx)
  const dim = getDimension(bot)
  const remembered = memory?.listChests?.(dim) || []
  if (remembered.length && bot?.entity?.position) {
    const sorted = [...remembered].sort((a, b) => {
      const da = Math.hypot((a.x ?? a.pos?.x) - bot.entity.position.x, (a.y ?? a.pos?.y) - bot.entity.position.y, (a.z ?? a.pos?.z) - bot.entity.position.z)
      const db = Math.hypot((b.x ?? b.pos?.x) - bot.entity.position.x, (b.y ?? b.pos?.y) - bot.entity.position.y, (b.z ?? b.pos?.z) - bot.entity.position.z)
      return da - db
    })
    const best = sorted[0]
    return toBlockVec(best.pos || best)
  }
  return null
}

// ---------- 1. Inspect Chest ----------

async function inspectChest (ctx, act, chestBlock = null, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, items: [], reason: 'no_bot' }

  const pos = findTargetChestPos(ctx, chestBlock, opts)
  if (!pos) return { ok: false, items: [], reason: 'no_chest_found' }

  const opened = await approachAndOpenContainer(ctx, act, pos, opts)
  if (!opened.ok) return { ok: false, items: [], pos, reason: opened.reason }

  const { container } = opened
  try {
    await humanPause(ctx, act, 180, 320, opts)
    const items = summarizeItems(readContainerItems(container))
    const memory = getMemory(ctx)
    memory?.recordChest?.(pos, getDimension(bot), items)
    return { ok: true, items, pos }
  } finally {
    await safeCloseContainer(bot, container)
  }
}

// ---------- 2. Deposit Items ----------

async function depositItems (ctx, act, filterOrNames = null, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, deposited: [], total: 0, reason: 'no_bot' }

  const pos = findTargetChestPos(ctx, opts.chestBlock || opts.chest, opts)
  if (!pos) return { ok: false, deposited: [], total: 0, reason: 'no_chest_found' }

  const explicitPred = filterOrNames != null ? buildItemPredicate(ctx, filterOrNames) : null
  const invItems = listAllBotItems(bot)
  const protectedSet = explicitPred ? new Set() : computeProtectedSet(ctx, invItems)

  const candidates = invItems.filter((it) => {
    if (!it || it.count <= 0) return false
    if (explicitPred) return explicitPred(it)
    return !protectedSet.has(it)
  })

  if (!candidates.length) {
    return { ok: true, deposited: [], total: 0, pos, reason: 'nothing_to_deposit' }
  }

  const opened = await approachAndOpenContainer(ctx, act, pos, opts)
  if (!opened.ok) return { ok: false, deposited: [], total: 0, pos, reason: opened.reason }

  const { container } = opened
  const mcData = getMcData(ctx)
  const depositedMap = new Map()
  let total = 0
  const maxToDeposit = opts.count != null ? Math.max(1, Number(opts.count)) : Infinity

  try {
    await humanPause(ctx, act, 150, 260, opts)

    for (const item of candidates) {
      act?.check?.()
      if (total >= maxToDeposit) break
      const amount = Math.min(item.count, maxToDeposit - total)
      if (amount <= 0) continue

      const itemType = item.type ?? mcData.itemsByName?.[item.name]?.id ?? item.name
      try {
        await container.deposit(itemType, null, amount)
        depositedMap.set(item.name, (depositedMap.get(item.name) || 0) + amount)
        total += amount
        await humanPause(ctx, act, 120, 220, opts)
      } catch (err) {
        if (err?.cancelled) throw err
        // Destination chest may be full; stop depositing cleanly
        if (/full/i.test(err?.message || '')) break
      }
    }

    const updatedSummary = summarizeItems(readContainerItems(container))
    const memory = getMemory(ctx)
    memory?.recordChest?.(pos, getDimension(bot), updatedSummary)
  } finally {
    await safeCloseContainer(bot, container)
  }

  const deposited = [...depositedMap.entries()].map(([name, count]) => ({ name, count }))
  return {
    ok: total > 0,
    deposited,
    total,
    pos,
    reason: total > 0 ? undefined : 'deposit_failed'
  }
}

// ---------- 3. Withdraw Items ----------

async function withdrawItems (ctx, act, itemNameOrPred, count = 1, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, withdrawn: 0, items: [], reason: 'no_bot' }

  const wantCount = Math.max(1, Number(count) || 1)
  const pred = buildItemPredicate(ctx, itemNameOrPred)
  if (!pred) return { ok: false, withdrawn: 0, items: [], reason: 'invalid_query' }

  const memory = getMemory(ctx)
  const dim = getDimension(bot)
  const candidatePositions = []
  const seenKeys = new Set()

  const pushPos = (p) => {
    const v = toBlockVec(p)
    if (!v) return
    const k = `${v.x},${v.y},${v.z}`
    if (!seenKeys.has(k)) {
      seenKeys.add(k)
      candidatePositions.push(v)
    }
  }

  // 1. Explicit chest if provided
  if (opts.chestBlock || opts.chest) pushPos(opts.chestBlock || opts.chest)

  // 2. Remembered chests known to contain matching items (nearest first)
  if (memory?.findChestsWithItem) {
    const memHits = memory.findChestsWithItem(pred, bot.entity.position, dim, opts.maxDist ?? 96) || []
    for (const hit of memHits) {
      pushPos(hit.pos || hit)
    }
  }

  // 3. Nearby world chests not yet excluded by fresh empty memory
  const knownEmptyKeys = new Set()
  if (memory?.listChests) {
    for (const entry of (memory.listChests(dim) || [])) {
      const ep = toBlockVec(entry.pos || entry)
      if (!ep || !Array.isArray(entry.items)) continue
      const hasMatch = entry.items.some((it) => pred(it) && it.count > 0)
      if (!hasMatch) knownEmptyKeys.add(`${ep.x},${ep.y},${ep.z}`)
    }
  }

  const nearbyWorldChests = findMatchingBlocks(bot, isContainerBlock, opts.scanRadius ?? 24, 16)
  for (const np of nearbyWorldChests) {
    const k = `${np.x},${np.y},${np.z}`
    if (!knownEmptyKeys.has(k) || opts.rescanNearby) pushPos(np)
  }

  if (!candidatePositions.length) {
    return { ok: false, withdrawn: 0, items: [], reason: 'no_chest_found' }
  }

  const mcData = getMcData(ctx)
  const withdrawnMap = new Map()
  let withdrawn = 0
  let lastPos = null

  for (const pos of candidatePositions) {
    act?.check?.()
    if (withdrawn >= wantCount) break

    const opened = await approachAndOpenContainer(ctx, act, pos, opts)
    if (!opened.ok) continue

    const { container } = opened
    lastPos = pos

    try {
      await humanPause(ctx, act, 140, 240, opts)
      const chestItems = readContainerItems(container)

      // Group matching chest items by item type/name
      const byName = new Map()
      for (const it of chestItems) {
        if (!pred(it)) continue
        const cur = byName.get(it.name) || { name: it.name, type: it.type, count: 0 }
        cur.count += it.count
        if (cur.type == null && it.type != null) cur.type = it.type
        byName.set(it.name, cur)
      }

      for (const group of byName.values()) {
        act?.check?.()
        if (withdrawn >= wantCount) break
        const toTake = Math.min(group.count, wantCount - withdrawn)
        if (toTake <= 0) continue

        const itemType = group.type ?? mcData.itemsByName?.[group.name]?.id ?? group.name
        try {
          await container.withdraw(itemType, null, toTake)
          withdrawnMap.set(group.name, (withdrawnMap.get(group.name) || 0) + toTake)
          withdrawn += toTake
          await humanPause(ctx, act, 120, 220, opts)
        } catch (err) {
          if (err?.cancelled) throw err
        }
      }

      // Sync updated chest inventory back to WorldMemory!
      const remainingSummary = summarizeItems(readContainerItems(container))
      memory?.recordChest?.(pos, dim, remainingSummary)
    } finally {
      await safeCloseContainer(bot, container)
    }
  }

  const items = [...withdrawnMap.entries()].map(([name, count]) => ({ name, count }))
  return {
    ok: withdrawn > 0,
    withdrawn,
    items,
    pos: lastPos || undefined,
    reason: withdrawn > 0 ? undefined : 'not_found_in_chests'
  }
}

module.exports = {
  inspectChest,
  depositItems,
  withdrawItems,
  isContainerBlock,
  computeProtectedSet
}
