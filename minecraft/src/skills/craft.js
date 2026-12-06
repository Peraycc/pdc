'use strict'

const { Vec3 } = require('vec3')
const prismarineRecipe = require('prismarine-recipe')
const { GoalNear } = require('../nav/goals')
const {
  getMcData,
  resolveItem,
  LOG_ITEMS,
  PLANKS_ITEMS,
  BOAT_ITEMS,
  DOOR_ITEMS,
  BED_ITEMS,
  STONE_TOOL_MATERIALS
} = require('./names')

const RECIPE_LIB_CACHE = new Map()
function getRecipeClass (mcData) {
  const mc = getMcData(mcData)
  const ver = mc.version?.minecraftVersion || '1.21.1'
  if (!RECIPE_LIB_CACHE.has(ver)) {
    RECIPE_LIB_CACHE.set(ver, prismarineRecipe(ver).Recipe)
  }
  return RECIPE_LIB_CACHE.get(ver)
}

const INTERACTIVE_BLOCK_RE = /^(chest|trapped_chest|barrel|furnace|smoker|blast_furnace|crafting_table|anvil|chipped_anvil|damaged_anvil|enchanting_table|brewing_stand|.*_bed|.*_door|.*_trapdoor|.*_fence_gate)$/

function getNav (ctx) {
  return ctx?.nav || ctx?.modules?.nav?.api || ctx?.bot?.pur?.nav || ctx?.bot?.nav || null
}

function getHuman (ctx) {
  return ctx?.human || ctx?.modules?.agency?.human || ctx?.modules?.agency?.api?.human || ctx?.bot?.pur?.human || ctx?.bot?.human || ctx?.bot?._purHuman || null
}

function getSkills (ctx) {
  return ctx?.skills || ctx?.modules?.skills?.api || ctx?.bot?.pur?.skills || ctx?.bot?.skills || null
}

function isFastMode (ctx, opts) {
  return Boolean(opts?.fast || ctx?.fastMode || ctx?.cfg?.fastMode)
}

function randInt (min, max) {
  return Math.floor(min + Math.random() * (max - min + 1))
}

async function humanPause (ctx, act, msMin, msMax, opts) {
  act?.check?.()
  if (isFastMode(ctx, opts)) {
    if (act?.sleep) await act.sleep(0)
    return
  }
  const ms = msMax != null ? randInt(msMin, msMax) : msMin
  if (act?.sleep) {
    await act.sleep(ms)
  } else {
    await new Promise(resolve => setTimeout(resolve, ms))
  }
  act?.check?.()
}

async function lookSmoothAtBlock (ctx, act, blockPos, opts = {}) {
  act?.check?.()
  const center = new Vec3(
    Math.floor(blockPos.x) + 0.5,
    Math.floor(blockPos.y) + 0.5,
    Math.floor(blockPos.z) + 0.5
  )
  const holdMs = opts.holdMs ?? 1200
  const human = getHuman(ctx)
  if (human?.lookAtSmooth) {
    await human.lookAtSmooth(center, {
      holdMs,
      maxMs: isFastMode(ctx, opts) ? 0 : 350,
      signal: act?.signal
    })
    act?.check?.()
    return
  }
  if (act?.holdHead) {
    await act.holdHead(center, holdMs)
    act?.check?.()
    return
  }
  const nav = getNav(ctx)
  if (nav?.head) {
    if (typeof nav.head.hold === 'function') nav.head.hold(holdMs / 1000)
    if (typeof nav.head.lookAtPoint === 'function') nav.head.lookAtPoint(center, 'normal')
    await humanPause(ctx, act, 110, 180, opts)
  }
}

function getInventoryCounts (botOrCounts, mcData) {
  const mc = getMcData(mcData)
  const byName = new Map()
  const byId = new Map()

  const add = (name, id, count) => {
    if (!count || count <= 0) return
    if (name) byName.set(name, (byName.get(name) || 0) + count)
    if (id != null) byId.set(id, (byId.get(id) || 0) + count)
  }

  if (!botOrCounts) return { byName, byId }

  // Поддержка bot с inventory.items()
  if (botOrCounts.inventory && typeof botOrCounts.inventory.items === 'function') {
    for (const it of botOrCounts.inventory.items() || []) {
      if (!it || it.count <= 0) continue
      const name = it.name || (it.type != null && mc.items[it.type]?.name) || null
      const id = it.type != null ? it.type : (name && mc.itemsByName[name]?.id)
      add(name, id, it.count)
    }
    return { byName, byId }
  }

  // Поддержка Map или plain object { oak_log: 2, stick: 4 }
  const entries = botOrCounts instanceof Map
    ? [...botOrCounts.entries()]
    : Object.entries(botOrCounts)
  for (const [k, v] of entries) {
    const count = Number(v) || 0
    if (count <= 0) continue
    if (/^\d+$/.test(String(k))) {
      const id = Number(k)
      add(mc.items[id]?.name, id, count)
    } else {
      const item = mc.itemsByName[k]
      add(k, item?.id, count)
    }
  }
  return { byName, byId }
}

function isRedyeBedRecipe (recipe, mc) {
  if (!BED_ITEMS.includes(mc.items[recipe.result.id]?.name)) return false
  return recipe.delta.some(d => d.count < 0 && BED_ITEMS.includes(mc.items[d.id]?.name))
}

function getRecipeInputs (recipe, mc) {
  return recipe.delta
    .filter(d => d.count < 0)
    .map(d => ({
      id: d.id,
      name: mc.items[d.id]?.name || String(d.id),
      need: -d.count,
      metadata: d.metadata
    }))
}

function maxCraftableBatches (recipe, byId) {
  let maxB = Infinity
  for (const d of recipe.delta) {
    if (d.count >= 0) continue
    const have = byId.get(d.id) || 0
    const perBatch = -d.count
    maxB = Math.min(maxB, Math.floor(have / perBatch))
  }
  return maxB === Infinity ? 0 : maxB
}

function tryBuildMixedPlanksRecipe (baseRecipe, byName, mc, neededBatches) {
  if (!baseRecipe.inShape) return null
  const inputs = getRecipeInputs(baseRecipe, mc)
  const plankInput = inputs.find(inp => PLANKS_ITEMS.includes(inp.name))
  if (!plankInput) return null

  // Проверяем остальные ингредиенты (не доски)
  for (const inp of inputs) {
    if (inp.id === plankInput.id) continue
    const have = byName.get(inp.name) || 0
    if (have < inp.need) return null
  }

  // Сколько всего досок разных пород есть в инвентаре
  const plankPool = []
  let totalPlanks = 0
  for (const pName of PLANKS_ITEMS) {
    const c = byName.get(pName) || 0
    if (c > 0 && mc.itemsByName[pName]) {
      plankPool.push({ name: pName, id: mc.itemsByName[pName].id, left: c })
      totalPlanks += c
    }
  }
  if (totalPlanks < plankInput.need) return null

  // Синтезируем рецепт на 1 партию из доступных досок по слотам inShape
  const deltaMap = new Map()
  const newShape = baseRecipe.inShape.map(row => row.map(cell => {
    if (cell.id !== plankInput.id) {
      if (cell.id !== -1) {
        deltaMap.set(cell.id, (deltaMap.get(cell.id) || 0) - 1)
      }
      return { ...cell }
    }
    const src = plankPool.find(p => p.left > 0)
    src.left -= 1
    deltaMap.set(src.id, (deltaMap.get(src.id) || 0) - 1)
    return { id: src.id, metadata: null, count: 1 }
  }))

  const delta = [...deltaMap.entries()].map(([id, count]) => ({ id, metadata: null, count }))
  delta.push({ ...baseRecipe.result })

  return {
    recipe: {
      ...baseRecipe,
      inShape: newShape,
      ingredients: null,
      delta
    },
    availableBatches: Math.min(neededBatches, Math.floor(totalPlanks / plankInput.need))
  }
}

function candidateItemNames (resolved, mc, opts = {}) {
  const allowVariant = opts.strictVariant ? false : (opts.allowVariant !== false)
  const primary = resolved.id
  const list = [primary]
  if (!allowVariant && !resolved.generic) return list

  const pushUnique = (arr) => {
    for (const x of arr) {
      if (mc.itemsByName[x] && !list.includes(x)) list.push(x)
    }
  }

  if (resolved.items && (resolved.generic || allowVariant)) {
    pushUnique(resolved.items)
  }
  if (PLANKS_ITEMS.includes(primary)) pushUnique(PLANKS_ITEMS)
  else if (BED_ITEMS.includes(primary)) pushUnique(BED_ITEMS)
  else if (BOAT_ITEMS.includes(primary)) pushUnique(BOAT_ITEMS)
  else if (DOOR_ITEMS.includes(primary)) pushUnique(DOOR_ITEMS)

  return list
}

function scoreRecipePreference (recipe, mc) {
  let score = 0
  const inputs = getRecipeInputs(recipe, mc)
  // Предпочитаем 2 доски -> 4 палки вместо 2 бамбука -> 1 палка
  if (mc.items[recipe.result.id]?.name === 'stick') {
    if (recipe.result.count >= 4) score += 50
    if (inputs.some(i => i.name === 'bamboo')) score -= 30
  }
  // Для каменных инструментов/печки: cobblestone чуть приоритетнее при равенстве
  if (inputs.some(i => i.name === 'cobblestone')) score += 5
  if (inputs.some(i => i.name === 'oak_planks')) score += 3
  if (!recipe.requiresTable) score += 2
  if (isRedyeBedRecipe(recipe, mc)) score -= 40
  return score
}

function selectCraftRecipe (mcData, botOrInvCounts, targetItemOrQuery, count = 1, opts = {}) {
  const mc = getMcData(mcData)
  const Recipe = getRecipeClass(mc)
  const resolved = typeof targetItemOrQuery === 'object' && targetItemOrQuery?.id
    ? targetItemOrQuery
    : resolveItem(targetItemOrQuery, mc)
  if (!resolved) return null

  const { byName, byId } = getInventoryCounts(botOrInvCounts, mc)
  const candidates = candidateItemNames(resolved, mc, opts)

  let bestFull = null
  let bestPartial = null
  let fallbackTemplate = null

  for (let cIdx = 0; cIdx < candidates.length; cIdx++) {
    const itemName = candidates[cIdx]
    const itemObj = mc.itemsByName[itemName]
    if (!itemObj) continue
    const recipes = Recipe.find(itemObj.id, null) || []

    for (const r of recipes) {
      if (opts.only2x2 && r.requiresTable) continue
      const neededBatches = Math.max(1, Math.ceil(count / r.result.count))
      const availBatches = maxCraftableBatches(r, byId)
      const pref = scoreRecipePreference(r, mc) - (cIdx === 0 ? 0 : 2)

      if (!fallbackTemplate || pref > fallbackTemplate.pref) {
        fallbackTemplate = { recipe: r, itemName, neededBatches, availableBatches: availBatches, pref }
      }

      if (availBatches >= neededBatches) {
        if (!bestFull || pref > bestFull.pref) {
          bestFull = { recipe: r, itemName, neededBatches, availableBatches: availBatches, pref }
        }
      } else if (availBatches >= 1) {
        if (!bestPartial || availBatches > bestPartial.availableBatches || (availBatches === bestPartial.availableBatches && pref > bestPartial.pref)) {
          bestPartial = { recipe: r, itemName, neededBatches, availableBatches: availBatches, pref }
        }
      }
    }

    // Если одного вида досок не хватило, но суммарно разных досок достаточно (mixed planks)
    if (!bestFull && recipes.length > 0 && opts.allowMixedPlanks !== false) {
      for (const r of recipes) {
        if (opts.only2x2 && r.requiresTable) continue
        if (isRedyeBedRecipe(r, mc)) continue
        const neededBatches = Math.max(1, Math.ceil(count / r.result.count))
        const mixed = tryBuildMixedPlanksRecipe(r, byName, mc, neededBatches)
        if (mixed && mixed.availableBatches >= 1) {
          return {
            ok: true,
            itemName,
            recipe: mixed.recipe,
            requiresTable: Boolean(mixed.recipe.requiresTable),
            neededBatches,
            availableBatches: mixed.availableBatches,
            mixedPlanks: true
          }
        }
      }
    }
  }

  const chosen = bestFull || bestPartial
  if (chosen) {
    return {
      ok: true,
      itemName: chosen.itemName,
      recipe: chosen.recipe,
      requiresTable: Boolean(chosen.recipe.requiresTable),
      neededBatches: chosen.neededBatches,
      availableBatches: chosen.availableBatches,
      mixedPlanks: false
    }
  }

  if (fallbackTemplate) {
    return {
      ok: false,
      itemName: fallbackTemplate.itemName,
      recipe: fallbackTemplate.recipe,
      requiresTable: Boolean(fallbackTemplate.recipe.requiresTable),
      neededBatches: fallbackTemplate.neededBatches,
      availableBatches: 0,
      reason: 'missing_ingredients'
    }
  }

  return null
}

function findNearbyTable (bot, maxDist = 16) {
  if (!bot) return null
  const me = bot.entity?.position
  if (typeof bot.findBlocks === 'function') {
    const positions = bot.findBlocks({
      matching: b => b && b.name === 'crafting_table',
      maxDistance: maxDist,
      count: 16
    }) || []
    const valid = positions.filter(p => p && p.x != null && p.y != null && p.z != null)
    if (me) valid.sort((a, b) => a.distanceTo(me) - b.distanceTo(me))
    for (const pos of valid) {
      const blk = bot.blockAt(pos)
      if (blk && blk.name === 'crafting_table') return blk
    }
  }
  if (typeof bot.findBlock === 'function') {
    const blk = bot.findBlock({
      matching: b => b && b.name === 'crafting_table',
      maxDistance: maxDist
    })
    if (blk && blk.name === 'crafting_table') return blk
  }
  // Сканирование небольшого куба для простых FakeBot без findBlocks
  if (me && typeof bot.blockAt === 'function') {
    const r = Math.min(maxDist, 6)
    let best = null
    let bestD = Infinity
    const base = me.floored()
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -2; dy <= 2; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          const p = base.offset(dx, dy, dz)
          const b = bot.blockAt(p)
          if (b && b.name === 'crafting_table') {
            const d = p.distanceTo(me)
            if (d <= maxDist && d < bestD) { best = b; bestD = d }
          }
        }
      }
    }
    return best
  }
  return null
}

async function placeTableFallback (ctx, act, opts = {}) {
  const bot = ctx.bot
  const me = bot?.entity?.position
  if (!bot || !me) return { ok: false, reason: 'no_bot_position' }

  const tableItem = (bot.inventory?.items?.() || []).find(i => i && i.name === 'crafting_table' && i.count > 0)
  if (!tableItem) return { ok: false, reason: 'no_crafting_table_in_inventory' }

  const base = me.floored()
  const offsets = [
    new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1),
    new Vec3(1, 0, 1), new Vec3(-1, 0, 1), new Vec3(1, 0, -1), new Vec3(-1, 0, -1),
    new Vec3(2, 0, 0), new Vec3(-2, 0, 0), new Vec3(0, 0, 2), new Vec3(0, 0, -2)
  ]

  for (const off of offsets) {
    for (const dy of [0, 1, -1]) {
      const targetPos = base.plus(off).offset(0, dy, 0)
      const cur = bot.blockAt(targetPos)
      const below = bot.blockAt(targetPos.offset(0, -1, 0))
      if (!cur || !['air', 'cave_air', 'void_air', 'short_grass', 'tall_grass', 'snow'].includes(cur.name)) continue
      if (!below || ['air', 'cave_air', 'void_air', 'water', 'lava'].includes(below.name)) continue
      if (below.boundingBox && below.boundingBox !== 'block') continue

      // Не перекрывать собственный хитбокс бота
      const overlaps = (
        me.x + 0.32 > targetPos.x && me.x - 0.32 < targetPos.x + 1 &&
        me.z + 0.32 > targetPos.z && me.z - 0.32 < targetPos.z + 1 &&
        me.y + 1.8 > targetPos.y && me.y < targetPos.y + 1
      )
      if (overlaps) continue

      await lookSmoothAtBlock(ctx, act, below.position || targetPos.offset(0, -1, 0), opts)
      await humanPause(ctx, act, 170, 260, opts)
      await bot.equip(tableItem, 'hand')

      const needSneak = INTERACTIVE_BLOCK_RE.test(below.name || '')
      try {
        if (needSneak && typeof bot.setControlState === 'function') {
          bot.setControlState('sneak', true)
        }
        const face = new Vec3(0, 1, 0)
        const refBlock = below.position ? below : { ...below, position: targetPos.offset(0, -1, 0) }
        if (typeof bot.placeBlock === 'function') {
          await bot.placeBlock(refBlock, face)
        } else if (typeof bot._placeBlockWithOptions === 'function') {
          await bot._placeBlockWithOptions(refBlock, face, {})
        } else {
          return { ok: false, reason: 'place_not_supported' }
        }
      } finally {
        if (needSneak && typeof bot.setControlState === 'function') {
          try { bot.setControlState('sneak', false) } catch (_) {}
        }
      }

      const placed = bot.blockAt(targetPos)
      if (placed && placed.name === 'crafting_table') {
        return { ok: true, block: placed, pos: targetPos }
      }
      // На случай мок-бота, где placeBlock не обновил мир сам, но вернул успех
      return { ok: true, block: placed || { name: 'crafting_table', position: targetPos }, pos: targetPos }
    }
  }

  return { ok: false, reason: 'no_space_for_table' }
}

async function ensureCraftingTable (ctx, act, mc, targetNeedPlanks, opts = {}) {
  const bot = ctx.bot
  let tableBlock = findNearbyTable(bot, opts.tableMaxDist ?? 16)
  let placedTable = false

  if (!tableBlock) {
    const { byName } = getInventoryCounts(bot, mc)
    if ((byName.get('crafting_table') || 0) <= 0) {
      // Посчитаем свободные доски; если не хватает из-за резерва под рецепт, скрафтим доски из бревна в 2x2
      let totalPlanks = 0
      for (const p of PLANKS_ITEMS) totalPlanks += (byName.get(p) || 0)

      if (totalPlanks < 4 + targetNeedPlanks) {
        const logInInv = LOG_ITEMS.find(l => (byName.get(l) || 0) > 0)
        if (logInInv) {
          const plankCraft = await craftItem(ctx, act, 'oak_planks', 4, {
            ...opts,
            allowVariant: true,
            only2x2: true,
            _internal2x2: true
          })
          if (!plankCraft.ok) {
            return { ok: false, placedTable: false, reason: 'cannot_craft_planks_for_table' }
          }
        }
      }

      const tableCraft = await craftItem(ctx, act, 'crafting_table', 1, {
        ...opts,
        only2x2: true,
        _internal2x2: true
      })
      if (!tableCraft.ok) {
        return { ok: false, placedTable: false, reason: 'missing_crafting_table' }
      }
    }

    const skills = getSkills(ctx)
    if (skills?.placeWorkstation) {
      const res = await skills.placeWorkstation(ctx, act, 'crafting_table', opts)
      if (res?.ok) {
        placedTable = !res.reused
        tableBlock = res.block || (res.pos && bot.blockAt(res.pos)) || findNearbyTable(bot, 6)
      }
    }
    if (!tableBlock) {
      const localRes = await placeTableFallback(ctx, act, opts)
      if (!localRes.ok) {
        return { ok: false, placedTable: false, reason: localRes.reason || 'cannot_place_table' }
      }
      tableBlock = localRes.block
      placedTable = true
    }
  }

  // Подойти на <= 3.2m и плавно посмотреть на верстак
  const nav = getNav(ctx)
  const me = bot.entity?.position
  const tPos = tableBlock.position
  if (me && tPos && me.distanceTo(tPos.offset(0.5, 0.5, 0.5)) > 3.2 && nav?.goto) {
    await nav.goto(new GoalNear(tPos.x, tPos.y, tPos.z, 2.2), { timeoutMs: opts.navTimeoutMs ?? 20000 })
    act?.check?.()
  }
  if (tPos) {
    await lookSmoothAtBlock(ctx, act, tPos, opts)
  }

  return { ok: true, tableBlock, placedTable }
}

function applyFakeBotCraft (bot, mc, recipe, batchCount, tableBlock) {
  if (recipe.requiresTable) {
    if (!tableBlock || tableBlock.name !== 'crafting_table') {
      throw new Error('Recipe requires crafting_table')
    }
    if (bot.entity?.position && tableBlock.position) {
      const dist = bot.entity.position.distanceTo(tableBlock.position.offset(0.5, 0.5, 0.5))
      if (dist > 4.6) throw new Error('crafting_table too far: ' + dist.toFixed(2))
    }
  }

  // Списываем входные ингредиенты
  for (const d of recipe.delta) {
    if (d.count >= 0) continue
    const ingName = mc.items[d.id]?.name
    let toConsume = (-d.count) * batchCount
    for (const slotItem of bot.items) {
      if (toConsume <= 0) break
      if (slotItem && (slotItem.name === ingName || slotItem.type === d.id) && slotItem.count > 0) {
        const take = Math.min(slotItem.count, toConsume)
        slotItem.count -= take
        toConsume -= take
      }
    }
    if (toConsume > 0) {
      throw new Error(`missing ingredient ${ingName}`)
    }
  }
  bot.items = bot.items.filter(i => i && i.count > 0)

  // Добавляем результат крафта
  const outName = mc.items[recipe.result.id]?.name
  const outCount = recipe.result.count * batchCount
  const existing = bot.items.find(i => i && i.name === outName)
  if (existing) {
    existing.count += outCount
  } else {
    bot.items.push({ name: outName, type: recipe.result.id, count: outCount })
  }
}

async function executeCraftBatch (bot, mc, recipe, batchCount, tableBlock) {
  if (typeof bot.craft === 'function') {
    await bot.craft(recipe, batchCount, recipe.requiresTable ? tableBlock : null)
    return
  }
  if (Array.isArray(bot.items)) {
    applyFakeBotCraft(bot, mc, recipe, batchCount, tableBlock)
    return
  }
  throw new Error('bot.craft is not available')
}

async function reclaimPortableTable (ctx, act, tableBlock, opts = {}) {
  if (!tableBlock?.position) return false
  const bot = ctx.bot
  const pos = tableBlock.position
  const skills = getSkills(ctx)
  await lookSmoothAtBlock(ctx, act, pos, opts)
  if (skills?.digBlock) {
    const res = await skills.digBlock(ctx, act, pos, { ...opts, allowBase: true })
    return Boolean(res?.ok)
  }
  const live = bot.blockAt?.(pos)
  if (live && live.name === 'crafting_table' && typeof bot.dig === 'function') {
    await bot.dig(live)
    return true
  }
  return false
}

async function craftItem (ctx, act, itemName, count = 1, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot) return { ok: false, item: String(itemName || ''), crafted: 0, batches: 0, usedTable: false, placedTable: false, reason: 'no_bot' }

  const mc = getMcData(opts.mcData || bot)
  const wanted = Math.max(1, Math.floor(Number(count) || 1))

  // Начальный выбор рецепта по текущему инвентарю
  let selection = selectCraftRecipe(mc, bot, itemName, wanted, opts)

  // Поддержка автоматического распила 1..N брёвен в доски, если просят базовый деревянный предмет, а в кармане только брёвна
  if ((!selection || !selection.ok) && !opts._internal2x2 && opts.autoConvertLogs !== false) {
    const resolved = resolveItem(itemName, mc)
    if (resolved && selection?.recipe) {
      const inputs = getRecipeInputs(selection.recipe, mc)
      const plankInput = inputs.find(i => PLANKS_ITEMS.includes(i.name))
      const { byName } = getInventoryCounts(bot, mc)
      const haveLog = LOG_ITEMS.find(l => (byName.get(l) || 0) > 0)
      if (plankInput && haveLog) {
        const needPlanks = plankInput.need * selection.neededBatches
        await craftItem(ctx, act, 'oak_planks', needPlanks, {
          ...opts,
          allowVariant: true,
          only2x2: true,
          _internal2x2: true
        })
        selection = selectCraftRecipe(mc, bot, itemName, wanted, opts)
      }
    }
  }

  if (!selection) {
    return {
      ok: false,
      item: String(itemName || ''),
      crafted: 0,
      batches: 0,
      usedTable: false,
      placedTable: false,
      reason: 'unknown_recipe'
    }
  }

  if (!selection.ok || selection.availableBatches <= 0) {
    return {
      ok: false,
      item: selection.itemName,
      crafted: 0,
      batches: 0,
      usedTable: Boolean(selection.requiresTable),
      placedTable: false,
      reason: selection.reason || 'missing_ingredients'
    }
  }

  let tableBlock = null
  let placedTable = false

  try {
    if (selection.requiresTable) {
      const inputs = getRecipeInputs(selection.recipe, mc)
      const plankNeed = inputs
        .filter(i => PLANKS_ITEMS.includes(i.name))
        .reduce((acc, i) => acc + i.need, 0)

      const ensured = await ensureCraftingTable(ctx, act, mc, plankNeed, opts)
      if (!ensured.ok) {
        return {
          ok: false,
          item: selection.itemName,
          crafted: 0,
          batches: 0,
          usedTable: true,
          placedTable: false,
          reason: ensured.reason || 'missing_crafting_table'
        }
      }
      tableBlock = ensured.tableBlock
      placedTable = ensured.placedTable

      // Пересчитываем рецепт на случай, если часть досок ушла на крафт верстака
      selection = selectCraftRecipe(mc, bot, itemName, wanted, opts)
      if (!selection || !selection.ok || selection.availableBatches <= 0) {
        return {
          ok: false,
          item: selection?.itemName || String(itemName),
          crafted: 0,
          batches: 0,
          usedTable: true,
          placedTable,
          reason: 'missing_ingredients_after_table'
        }
      }
    }

    const outItemName = selection.itemName
    const beforeCounts = getInventoryCounts(bot, mc).byName
    const beforeHave = beforeCounts.get(outItemName) || 0

    const totalBatches = opts.allowPartial
      ? Math.min(selection.neededBatches, selection.availableBatches)
      : (selection.availableBatches >= selection.neededBatches ? selection.neededBatches : 0)

    if (totalBatches <= 0) {
      return {
        ok: false,
        item: outItemName,
        crafted: 0,
        batches: 0,
        usedTable: Boolean(selection.requiresTable),
        placedTable,
        reason: 'insufficient_ingredients_for_count'
      }
    }

    act?.setDetail?.(`крафчу ${outItemName} x${wanted}`)

    // Человеческая пауза 200–350 мс перед и между партиями (без мгновенного пакетного бурста)
    const chunkSize = totalBatches > 8 ? Math.ceil(totalBatches / 4) : 1
    let batchesDone = 0

    while (batchesDone < totalBatches) {
      act?.check?.()
      await humanPause(ctx, act, 200, 350, opts)
      const stepBatches = Math.min(chunkSize, totalBatches - batchesDone)

      // Если есть нативный bot.recipesFor, сверяем рецепт с верстаком при одиночной породе
      let activeRecipe = selection.recipe
      if (!selection.mixedPlanks && typeof bot.recipesFor === 'function') {
        const outId = mc.itemsByName[outItemName]?.id
        const mfRecipes = bot.recipesFor(outId, null, 1, selection.requiresTable ? tableBlock : null) || []
        const exactMatch = mfRecipes.find(r =>
          r.delta.length === selection.recipe.delta.length &&
          r.delta.every((d, idx) => d.id === selection.recipe.delta[idx].id && d.count === selection.recipe.delta[idx].count)
        )
        if (exactMatch) activeRecipe = exactMatch
      }

      await executeCraftBatch(bot, mc, activeRecipe, stepBatches, tableBlock)
      batchesDone += stepBatches

      // При смешанных досках пересобираем следующий слот-набор на оставшиеся партии
      if (batchesDone < totalBatches && selection.mixedPlanks) {
        const remCount = (totalBatches - batchesDone) * selection.recipe.result.count
        const nextSel = selectCraftRecipe(mc, bot, outItemName, remCount, { ...opts, strictVariant: true })
        if (!nextSel || !nextSel.ok) break
        selection = nextSel
      }
    }

    const afterCounts = getInventoryCounts(bot, mc).byName
    const afterHave = afterCounts.get(outItemName) || 0
    const crafted = Math.max(0, afterHave - beforeHave)

    if (crafted <= 0) {
      return {
        ok: false,
        item: outItemName,
        crafted: 0,
        batches: batchesDone,
        usedTable: Boolean(selection.requiresTable),
        placedTable,
        reason: 'output_not_in_inventory'
      }
    }

    return {
      ok: crafted >= wanted || Boolean(opts.allowPartial),
      item: outItemName,
      crafted,
      batches: batchesDone,
      usedTable: Boolean(selection.requiresTable),
      placedTable
    }
  } finally {
    // Гарантированно закрыть открытое окно верстака при ошибке или отмене
    try {
      if (bot.currentWindow && bot.currentWindow !== bot.inventory) {
        bot.closeWindow(bot.currentWindow)
      }
    } catch (_) {}

    if (placedTable && tableBlock && opts.pickupTable && !act?.cancelled?.()) {
      try {
        await reclaimPortableTable(ctx, act, tableBlock, opts)
      } catch (_) {}
    }
  }
}

module.exports = {
  craftItem,
  selectCraftRecipe,
  findNearbyTable,
  getInventoryCounts,
  STONE_TOOL_MATERIALS
}
