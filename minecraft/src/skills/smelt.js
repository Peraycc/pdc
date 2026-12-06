'use strict'

const { Vec3 } = require('vec3')
const { GoalNear } = require('../nav/goals')
const { getMcData, resolveItem } = require('./names')
const { craftItem, getInventoryCounts } = require('./craft')

const OVERWORLD_LOG_INPUTS = [
  'oak_log', 'birch_log', 'spruce_log', 'jungle_log',
  'acacia_log', 'dark_oak_log', 'mangrove_log', 'cherry_log',
  'stripped_oak_log', 'stripped_birch_log', 'stripped_spruce_log', 'stripped_jungle_log',
  'stripped_acacia_log', 'stripped_dark_oak_log', 'stripped_mangrove_log', 'stripped_cherry_log'
]

const OVERWORLD_WOOD_PLANKS = [
  'oak_planks', 'spruce_planks', 'birch_planks', 'jungle_planks',
  'acacia_planks', 'dark_oak_planks', 'mangrove_planks', 'cherry_planks', 'bamboo_planks'
]

// Все рецепты плавки и готовки для Minecraft 1.21.1
const SMELT_RECIPES = [
  // Руды (печка + плавильня)
  { output: 'iron_ingot', input: 'raw_iron', inputs: ['raw_iron', 'iron_ore', 'deepslate_iron_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'copper_ingot', input: 'raw_copper', inputs: ['raw_copper', 'copper_ore', 'deepslate_copper_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'gold_ingot', input: 'raw_gold', inputs: ['raw_gold', 'gold_ore', 'deepslate_gold_ore', 'nether_gold_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'netherite_scrap', input: 'ancient_debris', inputs: ['ancient_debris'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'coal', input: 'coal_ore', inputs: ['coal_ore', 'deepslate_coal_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'diamond', input: 'diamond_ore', inputs: ['diamond_ore', 'deepslate_diamond_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'emerald', input: 'emerald_ore', inputs: ['emerald_ore', 'deepslate_emerald_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'lapis_lazuli', input: 'lapis_ore', inputs: ['lapis_ore', 'deepslate_lapis_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'redstone', input: 'redstone_ore', inputs: ['redstone_ore', 'deepslate_redstone_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },
  { output: 'quartz', input: 'nether_quartz_ore', inputs: ['nether_quartz_ore'], category: 'ore', stations: ['blast_furnace', 'furnace'] },

  // Еда (коптильня + печка)
  { output: 'cooked_beef', input: 'beef', inputs: ['beef'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_porkchop', input: 'porkchop', inputs: ['porkchop'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_mutton', input: 'mutton', inputs: ['mutton'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_chicken', input: 'chicken', inputs: ['chicken'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_cod', input: 'cod', inputs: ['cod'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_salmon', input: 'salmon', inputs: ['salmon'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'cooked_rabbit', input: 'rabbit', inputs: ['rabbit'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'baked_potato', input: 'potato', inputs: ['potato'], category: 'food', stations: ['smoker', 'furnace'] },
  { output: 'dried_kelp', input: 'kelp', inputs: ['kelp'], category: 'food', stations: ['smoker', 'furnace'] },

  // Материалы (только обычная печка)
  { output: 'glass', input: 'sand', inputs: ['sand', 'red_sand'], category: 'material', stations: ['furnace'] },
  { output: 'stone', input: 'cobblestone', inputs: ['cobblestone'], category: 'material', stations: ['furnace'] },
  { output: 'smooth_stone', input: 'stone', inputs: ['stone'], category: 'material', stations: ['furnace'] },
  { output: 'deepslate', input: 'cobbled_deepslate', inputs: ['cobbled_deepslate'], category: 'material', stations: ['furnace'] },
  { output: 'brick', input: 'clay_ball', inputs: ['clay_ball'], category: 'material', stations: ['furnace'] },
  { output: 'charcoal', input: 'oak_log', inputs: OVERWORLD_LOG_INPUTS, category: 'material', stations: ['furnace'] }
]

const SMELT_BY_OUTPUT = new Map()
const SMELT_BY_INPUT = new Map()
for (const rec of SMELT_RECIPES) {
  SMELT_BY_OUTPUT.set(rec.output, rec)
  if (!Object.prototype.hasOwnProperty.call(SMELT_RECIPES, rec.output)) {
    Object.defineProperty(SMELT_RECIPES, rec.output, { value: rec, enumerable: false })
  }
  for (const inp of rec.inputs) {
    // Не перезаписываем stone -> smooth_stone поверх более приоритетных, если вдруг пересечется
    if (!SMELT_BY_INPUT.has(inp)) SMELT_BY_INPUT.set(inp, rec)
    if (!Object.prototype.hasOwnProperty.call(SMELT_RECIPES, inp)) {
      Object.defineProperty(SMELT_RECIPES, inp, { value: rec, enumerable: false })
    }
  }
}

// Запрещённые к сжиганию ценные предметы: инструменты, оружие, броня, щиты, кровати, сундуки, станции
const FORBIDDEN_FUEL_EXACT = new Set([
  'shield', 'totem_of_undying', 'bow', 'crossbow', 'fishing_rod',
  'carrot_on_a_stick', 'warped_fungus_on_a_stick', 'trident', 'mace',
  'shears', 'flint_and_steel', 'brush', 'elytra',
  'chest', 'trapped_chest', 'barrel', 'crafting_table', 'cartography_table',
  'fletching_table', 'smithing_table', 'loom', 'composter', 'lectern',
  'bookshelf', 'chiseled_bookshelf', 'jukebox', 'note_block', 'ladder', 'scaffolding',
  // Незер-дерево вообще не горит в печке в 1.21.1
  'crimson_stem', 'warped_stem', 'crimson_planks', 'warped_planks',
  'stripped_crimson_stem', 'stripped_warped_stem'
])

const FORBIDDEN_FUEL_RE = /(_pickaxe|_axe|_sword|_shovel|_hoe|_helmet|_chestplate|_leggings|_boots|_bed|_boat|_chest_boat|_raft|_door|_trapdoor|_sign)$/

function isForbiddenFuel (itemName) {
  if (!itemName) return true
  const n = String(itemName).toLowerCase()
  if (FORBIDDEN_FUEL_EXACT.has(n)) return true
  if (FORBIDDEN_FUEL_RE.test(n)) return true
  return false
}

function getFuelSpec (itemName) {
  if (!itemName || isForbiddenFuel(itemName)) return null
  if (itemName === 'coal') return { smeltsPerItem: 8, tier: 1 }
  if (itemName === 'charcoal') return { smeltsPerItem: 8, tier: 1 }
  if (itemName === 'blaze_rod') return { smeltsPerItem: 12, tier: 2 }
  if (itemName === 'dried_kelp_block') return { smeltsPerItem: 20, tier: 2 }
  if (itemName === 'coal_block') return { smeltsPerItem: 80, tier: 3 }
  if (OVERWORLD_WOOD_PLANKS.includes(itemName)) return { smeltsPerItem: 1.5, tier: 4 }
  if (OVERWORLD_LOG_INPUTS.includes(itemName) || itemName === 'bamboo_block') return { smeltsPerItem: 1.5, tier: 5 }
  if (itemName === 'stick') return { smeltsPerItem: 0.5, tier: 6 }
  if (itemName === 'bamboo') return { smeltsPerItem: 0.25, tier: 7 }
  if (itemName === 'lava_bucket') return { smeltsPerItem: 100, tier: 8 }
  return null
}

function selectBestFuel (inventoryItems, neededSmelts = 1, opts = {}) {
  const needed = Math.max(1, Number(neededSmelts) || 1)
  const items = Array.isArray(inventoryItems)
    ? inventoryItems
    : (inventoryItems?.inventory?.items?.() || [])

  // Группируем одинаковые предметы по имени, чтобы корректно учитывать несколько стаков
  const grouped = new Map()
  for (const it of items) {
    if (!it || !it.name || it.count <= 0) continue
    if (isForbiddenFuel(it.name)) continue
    if (it.name === 'lava_bucket' && !opts.allowLavaBucket && needed < 48) continue
    const spec = getFuelSpec(it.name)
    if (!spec) continue
    const prev = grouped.get(it.name)
    if (prev) {
      prev.totalCount += it.count
    } else {
      grouped.set(it.name, { item: it, name: it.name, totalCount: it.count, spec })
    }
  }

  // Если вход плавки сам горючий (например, oak_log -> charcoal), резервируем нужные единицы сырья
  if (opts.excludeItem && grouped.has(opts.excludeItem)) {
    const g = grouped.get(opts.excludeItem)
    const reserve = opts.reserveExclude != null ? Number(opts.reserveExclude) : 0
    g.totalCount -= reserve
    if (g.totalCount <= 0) grouped.delete(opts.excludeItem)
  }

  let best = null
  for (const cand of grouped.values()) {
    const { smeltsPerItem, tier } = cand.spec
    const idealCount = Math.max(1, Math.ceil(needed / smeltsPerItem))
    const useCount = Math.min(cand.totalCount, 64, idealCount)
    if (useCount <= 0) continue

    const totalSmelts = useCount * smeltsPerItem
    const coversAll = totalSmelts >= needed
    const waste = Math.max(0, totalSmelts - needed)

    // Оценка качества: покрытие всей партии, приоритет угля/древесного угля, минимум перерасхода (например не тратить coal_block на 2 слитка)
    let score = 0
    if (coversAll) score += 500
    else score += (totalSmelts / needed) * 200

    score -= tier * 35
    if (cand.name === 'coal_block' && needed < 32) score -= 180
    score -= Math.min(120, waste * 2)

    if (!best || score > best.score) {
      best = {
        item: cand.item,
        name: cand.name,
        count: useCount,
        smeltsPerItem,
        totalSmelts,
        coversAll,
        score
      }
    }
  }

  if (!best) return null
  const { score: _s, ...clean } = best
  return clean
}

function resolveSmeltRecipe (outputOrInputName, mcData, invCounts = null) {
  if (!outputOrInputName) return null
  const mc = getMcData(mcData)
  const raw = String(outputOrInputName).trim().toLowerCase().replace(/^minecraft:/, '')

  // Специальные синонимы сырого мяса ("raw_beef" -> "beef") и "камень" при плавке ("cobblestone" -> "stone")
  let rec = null
  if (SMELT_BY_OUTPUT.has(raw)) {
    rec = SMELT_BY_OUTPUT.get(raw)
  } else if (SMELT_BY_INPUT.has(raw)) {
    rec = SMELT_BY_INPUT.get(raw)
  } else if (raw === 'камень' || raw === 'обожженный камень') {
    rec = SMELT_BY_OUTPUT.get('stone')
  } else {
    const resolved = resolveItem(outputOrInputName, mc)
    if (resolved) {
      if (SMELT_BY_OUTPUT.has(resolved.id)) {
        rec = SMELT_BY_OUTPUT.get(resolved.id)
      } else if (SMELT_BY_INPUT.has(resolved.id)) {
        rec = SMELT_BY_INPUT.get(resolved.id)
      }
    }
  }

  if (!rec) return null

  let chosenInput = rec.input
  if (invCounts) {
    const byName = invCounts.byName || invCounts
    const getC = (n) => (byName instanceof Map ? (byName.get(n) || 0) : (Number(byName[n]) || 0))
    // Если запрос указывал конкретное сырьё и оно есть — берём его; иначе берём сырьё с максимальным количеством
    const resolved = resolveItem(outputOrInputName, mc)
    if (resolved && rec.inputs.includes(resolved.id) && getC(resolved.id) > 0) {
      chosenInput = resolved.id
    } else {
      let bestCount = -1
      for (const inp of rec.inputs) {
        const c = getC(inp)
        if (c > bestCount) {
          bestCount = c
          if (c > 0) chosenInput = inp
        }
      }
    }
  }

  return {
    output: rec.output,
    input: rec.input,
    inputs: [...rec.inputs],
    chosenInput,
    category: rec.category,
    stations: [...rec.stations]
  }
}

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
  if (act?.sleep) await act.sleep(ms)
  else await new Promise(resolve => setTimeout(resolve, ms))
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

function findNearbyFurnace (bot, allowedStations, maxDist = 16) {
  if (!bot) return null
  const allowed = new Set(allowedStations || ['furnace'])
  const me = bot.entity?.position
  const candidates = []

  if (typeof bot.findBlocks === 'function') {
    const positions = bot.findBlocks({
      matching: b => b && allowed.has(b.name),
      maxDistance: maxDist,
      count: 24
    }) || []
    for (const p of positions) {
      if (!p || p.x == null || p.y == null || p.z == null) continue
      const b = bot.blockAt(p)
      if (b && allowed.has(b.name)) candidates.push(b)
    }
  } else if (typeof bot.findBlock === 'function') {
    const b = bot.findBlock({ matching: blk => blk && allowed.has(blk.name), maxDistance: maxDist })
    if (b && allowed.has(b.name)) candidates.push(b)
  } else if (me && typeof bot.blockAt === 'function') {
    const r = Math.min(maxDist, 6)
    const base = me.floored()
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -2; dy <= 2; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          const p = base.offset(dx, dy, dz)
          const b = bot.blockAt(p)
          if (b && allowed.has(b.name) && p.distanceTo(me) <= maxDist) {
            candidates.push(b)
          }
        }
      }
    }
  }

  if (!candidates.length) return null

  // Приоритет специализированной станции (smoker для еды, blast_furnace для руды), затем расстояние
  candidates.sort((a, b) => {
    const priA = allowedStations.indexOf(a.name)
    const priB = allowedStations.indexOf(b.name)
    if (priA !== priB) return priA - priB
    if (!me) return 0
    return a.position.distanceTo(me) - b.position.distanceTo(me)
  })
  return candidates[0]
}

const INTERACTIVE_BLOCK_RE = /^(chest|trapped_chest|barrel|furnace|smoker|blast_furnace|crafting_table|anvil|chipped_anvil|damaged_anvil|enchanting_table|brewing_stand|.*_bed|.*_door|.*_trapdoor|.*_fence_gate)$/

async function placeFurnaceFallback (ctx, act, stationName = 'furnace', opts = {}) {
  const bot = ctx.bot
  const me = bot?.entity?.position
  if (!bot || !me) return { ok: false, reason: 'no_bot_position' }

  const item = (bot.inventory?.items?.() || []).find(i => i && i.name === stationName && i.count > 0)
  if (!item) return { ok: false, reason: `no_${stationName}_in_inventory` }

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

      const overlaps = (
        me.x + 0.32 > targetPos.x && me.x - 0.32 < targetPos.x + 1 &&
        me.z + 0.32 > targetPos.z && me.z - 0.32 < targetPos.z + 1 &&
        me.y + 1.8 > targetPos.y && me.y < targetPos.y + 1
      )
      if (overlaps) continue

      await lookSmoothAtBlock(ctx, act, below.position || targetPos.offset(0, -1, 0), opts)
      await humanPause(ctx, act, 170, 260, opts)
      await bot.equip(item, 'hand')

      const needSneak = INTERACTIVE_BLOCK_RE.test(below.name || '')
      try {
        if (needSneak && typeof bot.setControlState === 'function') bot.setControlState('sneak', true)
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
      return {
        ok: true,
        block: (placed && placed.name === stationName) ? placed : { name: stationName, position: targetPos },
        pos: targetPos
      }
    }
  }

  return { ok: false, reason: 'no_space_for_furnace' }
}

async function smeltItem (ctx, act, outputOrInputName, count = 1, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot) return { ok: false, item: String(outputOrInputName || ''), smelted: 0, placedFurnace: false, reason: 'no_bot' }

  const mc = getMcData(opts.mcData || bot)
  const wanted = Math.max(1, Math.floor(Number(count) || 1))
  const invCounts = getInventoryCounts(bot, mc)
  const smeltRec = resolveSmeltRecipe(outputOrInputName, mc, invCounts)

  if (!smeltRec) {
    return { ok: false, item: String(outputOrInputName || ''), smelted: 0, placedFurnace: false, reason: 'unknown_smelt_recipe' }
  }

  const inputName = smeltRec.chosenInput
  const availableInput = invCounts.byName.get(inputName) || 0
  if (availableInput <= 0) {
    return {
      ok: false,
      item: smeltRec.output,
      inputUsed: inputName,
      smelted: 0,
      placedFurnace: false,
      reason: 'missing_input'
    }
  }

  const targetCount = opts.allowPartial ? Math.min(wanted, availableInput) : wanted
  if (availableInput < targetCount) {
    return {
      ok: false,
      item: smeltRec.output,
      inputUsed: inputName,
      smelted: 0,
      placedFurnace: false,
      reason: 'insufficient_input'
    }
  }

  // Найти печку/коптильню/плавильню в радиусе 16m или автоматически скрафтить и поставить печку при opts.autoFurnace
  let stationBlock = findNearbyFurnace(bot, smeltRec.stations, opts.maxDistance ?? 16)
  let placedFurnace = false

  if (!stationBlock && opts.autoFurnace) {
    const haveStationInInv = smeltRec.stations.find(s => (invCounts.byName.get(s) || 0) > 0)
    const stationToPlace = haveStationInInv || 'furnace'

    if (!haveStationInInv) {
      const craftRes = await craftItem(ctx, act, 'furnace', 1, opts)
      if (!craftRes.ok) {
        return {
          ok: false,
          item: smeltRec.output,
          inputUsed: inputName,
          smelted: 0,
          placedFurnace: false,
          reason: craftRes.reason || 'cannot_craft_furnace'
        }
      }
    }

    const skills = getSkills(ctx)
    if (skills?.placeWorkstation) {
      const placed = await skills.placeWorkstation(ctx, act, stationToPlace, opts)
      if (placed?.ok) {
        placedFurnace = !placed.reused
        stationBlock = placed.block || (placed.pos && bot.blockAt(placed.pos)) || findNearbyFurnace(bot, smeltRec.stations, 8)
      }
    }
    if (!stationBlock) {
      const localPlaced = await placeFurnaceFallback(ctx, act, stationToPlace, opts)
      if (!localPlaced.ok) {
        return {
          ok: false,
          item: smeltRec.output,
          inputUsed: inputName,
          smelted: 0,
          placedFurnace: false,
          reason: localPlaced.reason || 'cannot_place_furnace'
        }
      }
      stationBlock = localPlaced.block
      placedFurnace = true
    }
  }

  if (!stationBlock) {
    return {
      ok: false,
      item: smeltRec.output,
      inputUsed: inputName,
      smelted: 0,
      placedFurnace: false,
      reason: 'no_furnace_nearby'
    }
  }

  // Подойти и плавно посмотреть на печку
  const nav = getNav(ctx)
  const me = bot.entity?.position
  const sPos = stationBlock.position
  if (me && sPos && me.distanceTo(sPos.offset(0.5, 0.5, 0.5)) > 3.2 && nav?.goto) {
    await nav.goto(new GoalNear(sPos.x, sPos.y, sPos.z, 2.2), { timeoutMs: opts.navTimeoutMs ?? 20000 })
    act?.check?.()
  }
  if (sPos) {
    await lookSmoothAtBlock(ctx, act, sPos, opts)
  }

  if (typeof bot.openFurnace !== 'function') {
    return {
      ok: false,
      item: smeltRec.output,
      inputUsed: inputName,
      smelted: 0,
      usedStation: stationBlock.name,
      placedFurnace,
      reason: 'open_furnace_not_supported'
    }
  }

  act?.setDetail?.(`плавлю ${smeltRec.output} x${targetCount}`)

  let furnace = null
  let smelted = 0

  try {
    furnace = await bot.openFurnace(stationBlock)
    await humanPause(ctx, act, 150, 260, opts)

    // Если в выходном слоте остался старый результат — забираем, чтобы не блокировал плавку
    const initOut = furnace.outputItem?.()
    if (initOut && initOut.count > 0) {
      await furnace.takeOutput()
      await humanPause(ctx, act, 130, 220, opts)
    }

    // Если во входном слоте лежит чужой предмет — освобождаем слот
    const initIn = furnace.inputItem?.()
    if (initIn && initIn.count > 0 && initIn.name !== inputName) {
      await furnace.takeInput()
      await humanPause(ctx, act, 130, 220, opts)
    }

    const curInCount = furnace.inputItem?.()?.name === inputName ? (furnace.inputItem().count || 0) : 0
    const needInsert = Math.max(0, Math.min(64 - curInCount, targetCount - curInCount))

    if (needInsert > 0) {
      const inputId = mc.itemsByName[inputName]?.id
      await furnace.putInput(inputId, null, needInsert)
      await humanPause(ctx, act, 160, 280, opts)
    }

    // Положить топливо (резервируем ещё не вложенное сырьё, если сырьё горючее)
    const ensureFuelLoaded = async (remainingSmelts) => {
      const fItem = furnace.fuelItem?.()
      const burning = (furnace.fuel || 0) > 0
      if (fItem && fItem.count > 0) {
        const spec = getFuelSpec(fItem.name)
        const estSmelts = (spec ? spec.smeltsPerItem * fItem.count : fItem.count) + (burning ? 1 : 0)
        if (estSmelts >= remainingSmelts) return true
      } else if (burning && remainingSmelts <= 0.5) {
        return true
      }

      const fuelSel = selectBestFuel(bot.inventory?.items?.() || [], remainingSmelts, {
        ...opts,
        excludeItem: inputName,
        reserveExclude: 0
      })
      if (!fuelSel) return Boolean(burning || (fItem && fItem.count > 0))

      // Если в слоте топлива лежит другой вид топлива, не конфликтуем — дождёмся пока догорит
      if (fItem && fItem.count > 0 && fItem.name !== fuelSel.name) {
        return true
      }

      const fuelId = mc.itemsByName[fuelSel.name]?.id
      await furnace.putFuel(fuelId, null, fuelSel.count)
      await humanPause(ctx, act, 140, 240, opts)
      return true
    }

    const hasInitialFuel = await ensureFuelLoaded(targetCount)
    if (!hasInitialFuel) {
      // Возвращаем наше сырьё перед уходом, чтобы не потерять его в пустой печке
      if (furnace.inputItem?.()?.count > 0) {
        try { await furnace.takeInput() } catch (_) {}
      }
      return {
        ok: false,
        item: smeltRec.output,
        inputUsed: inputName,
        smelted: 0,
        usedStation: stationBlock.name,
        placedFurnace,
        reason: 'no_fuel'
      }
    }

    const pollMs = opts.pollMs ?? (isFastMode(ctx, opts) ? 10 : 450)
    const isSmokerOrBlast = stationBlock.name === 'smoker' || stationBlock.name === 'blast_furnace'
    const perItemMs = isSmokerOrBlast ? 5500 : 11000
    const maxWaitMs = opts.timeoutMs ?? (isFastMode(ctx, opts) ? Math.max(500, targetCount * 120) : Math.max(20000, targetCount * perItemMs + 10000))
    const stuckLimitMs = opts.stuckTimeoutMs ?? (isFastMode(ctx, opts) ? 250 : 15000)

    const startedAt = Date.now()
    let lastActivityAt = startedAt
    let lastSnap = ''

    while (smelted < targetCount) {
      act?.check?.()

      const out = furnace.outputItem?.()
      if (out && out.count > 0 && (!out.name || out.name === smeltRec.output)) {
        const outCount = out.count
        // Забираем готовое сразу, когда накопилась нужная партия или полный стак, либо сырьё кончилось
        const inpNow = furnace.inputItem?.()
        if (smelted + outCount >= targetCount || !inpNow || inpNow.count === 0 || outCount >= 16) {
          await furnace.takeOutput()
          smelted += outCount
          lastActivityAt = Date.now()
          if (smelted >= targetCount) break
        }
      }

      const inp = furnace.inputItem?.()
      const fuelSlot = furnace.fuelItem?.()
      const burning = (furnace.fuel || 0) > 0
      const prog = Number(furnace.progress || 0).toFixed(3)
      const snap = `${inp?.count || 0}:${fuelSlot?.count || 0}:${out?.count || 0}:${burning ? 1 : 0}:${prog}`
      if (snap !== lastSnap) {
        lastSnap = snap
        lastActivityAt = Date.now()
      }

      // Если сырьё во входе закончилось и в выходе пусто — больше плавить нечего
      if ((!inp || inp.count <= 0) && (!out || out.count <= 0)) {
        break
      }

      // Дозаправка топливом, если погасла печь посреди плавки
      if (inp && inp.count > 0 && !burning && (!fuelSlot || fuelSlot.count <= 0)) {
        const refueled = await ensureFuelLoaded(targetCount - smelted)
        if (!refueled) {
          if (furnace.outputItem?.()?.count > 0) {
            const c = furnace.outputItem().count
            await furnace.takeOutput()
            smelted += c
          }
          return {
            ok: smelted >= targetCount,
            item: smeltRec.output,
            inputUsed: inputName,
            smelted,
            usedStation: stationBlock.name,
            placedFurnace,
            reason: 'out_of_fuel'
          }
        }
        lastActivityAt = Date.now()
      }

      const now = Date.now()
      if (now - startedAt > maxWaitMs || now - lastActivityAt > stuckLimitMs) {
        if (furnace.outputItem?.()?.count > 0) {
          const c = furnace.outputItem().count
          await furnace.takeOutput()
          smelted += c
        }
        if (smelted >= targetCount) break
        return {
          ok: false,
          item: smeltRec.output,
          inputUsed: inputName,
          smelted,
          usedStation: stationBlock.name,
          placedFurnace,
          reason: (now - lastActivityAt > stuckLimitMs) ? 'smelt_stuck' : 'smelt_timeout'
        }
      }

      if (act?.sleep) await act.sleep(pollMs)
      else await new Promise(resolve => setTimeout(resolve, pollMs))
    }

    // Если наплавили всё нужное, забираем остаток из выходного слота
    const finalOut = furnace.outputItem?.()
    if (finalOut && finalOut.count > 0 && (!finalOut.name || finalOut.name === smeltRec.output)) {
      const c = finalOut.count
      await furnace.takeOutput()
      smelted += c
    }

    return {
      ok: smelted >= targetCount || (Boolean(opts.allowPartial) && smelted > 0),
      item: smeltRec.output,
      inputUsed: inputName,
      smelted,
      usedStation: stationBlock.name,
      placedFurnace
    }
  } finally {
    if (furnace) {
      try {
        furnace.close()
      } catch (_) {
        try {
          if (bot.currentWindow === furnace && typeof bot.closeWindow === 'function') {
            bot.closeWindow(furnace)
          }
        } catch (_) {}
      }
    }
  }
}

module.exports = {
  SMELT_RECIPES,
  SMELT_BY_OUTPUT,
  SMELT_BY_INPUT,
  isForbiddenFuel,
  selectBestFuel,
  resolveSmeltRecipe,
  findNearbyFurnace,
  smeltItem
}
