'use strict'

const prismarineRecipe = require('prismarine-recipe')
const {
  getMcData,
  resolveItem,
  LOG_ITEMS,
  PLANKS_ITEMS,
  WOOL_ITEMS,
  BED_ITEMS,
  BOAT_ITEMS,
  DOOR_ITEMS,
  FOOD_ITEMS
} = require('./names')
const {
  craftItem,
  findNearbyTable,
  getInventoryCounts
} = require('./craft')
const {
  SMELT_BY_OUTPUT,
  selectBestFuel,
  findNearbyFurnace,
  smeltItem
} = require('./smelt')

const MAX_DEPTH = 10

const PICKAXE_RANK = {
  wooden_pickaxe: 1,
  golden_pickaxe: 1,
  stone_pickaxe: 2,
  iron_pickaxe: 3,
  diamond_pickaxe: 4,
  netherite_pickaxe: 5
}

// Источники охоты на мобов (дроп -> моб)
const HUNT_SOURCES = {
  white_wool: { target: 'sheep', drop: 'wool' },
  string: { target: 'spider', drop: 'string' },
  feather: { target: 'chicken', drop: 'feather' },
  leather: { target: 'cow', drop: 'leather' },
  bone: { target: 'skeleton', drop: 'bone' },
  gunpowder: { target: 'creeper', drop: 'gunpowder' },
  ender_pearl: { target: 'enderman', drop: 'ender_pearl' },
  blaze_rod: { target: 'blaze', drop: 'blaze_rod' },
  slime_ball: { target: 'slime', drop: 'slime_ball' },
  rotten_flesh: { target: 'zombie', drop: 'rotten_flesh' },
  spider_eye: { target: 'spider', drop: 'spider_eye' },
  beef: { target: 'cow', drop: 'beef' },
  porkchop: { target: 'pig', drop: 'porkchop' },
  mutton: { target: 'sheep', drop: 'mutton' },
  chicken: { target: 'chicken', drop: 'chicken' },
  rabbit: { target: 'rabbit', drop: 'rabbit' },
  cod: { target: 'cod', drop: 'cod' },
  salmon: { target: 'salmon', drop: 'salmon' }
}

for (const w of WOOL_ITEMS) {
  if (!HUNT_SOURCES[w]) HUNT_SOURCES[w] = { target: 'sheep', drop: w }
}

// Источники добычи в мире и минимальная требуемая кирка
const RAW_WORLD_SOURCES = {
  // Добываются рукой
  dirt: { mode: 'gather', neededTool: null },
  sand: { mode: 'gather', neededTool: null },
  red_sand: { mode: 'gather', neededTool: null },
  gravel: { mode: 'gather', neededTool: null },
  flint: { mode: 'gather', neededTool: null },
  clay_ball: { mode: 'gather', neededTool: null },
  sugar_cane: { mode: 'gather', neededTool: null },
  wheat: { mode: 'gather', neededTool: null },
  wheat_seeds: { mode: 'gather', neededTool: null },
  carrot: { mode: 'gather', neededTool: null },
  potato: { mode: 'gather', neededTool: null },
  beetroot: { mode: 'gather', neededTool: null },
  kelp: { mode: 'gather', neededTool: null },
  apple: { mode: 'gather', neededTool: null },
  bamboo: { mode: 'gather', neededTool: null },

  // Требуют деревянную кирку
  cobblestone: { mode: 'gather', neededTool: 'wooden_pickaxe' },
  cobbled_deepslate: { mode: 'gather', neededTool: 'wooden_pickaxe' },
  blackstone: { mode: 'gather', neededTool: 'wooden_pickaxe' },
  coal: { mode: 'gather', ore: 'coal', neededTool: 'wooden_pickaxe' },
  quartz: { mode: 'gather', neededTool: 'wooden_pickaxe' },

  // Требуют каменную кирку
  raw_iron: { mode: 'mine', ore: 'iron', neededTool: 'stone_pickaxe' },
  iron_ore: { mode: 'mine', ore: 'iron', neededTool: 'stone_pickaxe' },
  deepslate_iron_ore: { mode: 'mine', ore: 'iron', neededTool: 'stone_pickaxe' },
  raw_copper: { mode: 'mine', ore: 'copper', neededTool: 'stone_pickaxe' },
  copper_ore: { mode: 'mine', ore: 'copper', neededTool: 'stone_pickaxe' },
  deepslate_copper_ore: { mode: 'mine', ore: 'copper', neededTool: 'stone_pickaxe' },
  lapis_lazuli: { mode: 'mine', ore: 'lapis', neededTool: 'stone_pickaxe' },

  // Требуют железную кирку
  raw_gold: { mode: 'mine', ore: 'gold', neededTool: 'iron_pickaxe' },
  gold_ore: { mode: 'mine', ore: 'gold', neededTool: 'iron_pickaxe' },
  deepslate_gold_ore: { mode: 'mine', ore: 'gold', neededTool: 'iron_pickaxe' },
  diamond: { mode: 'mine', ore: 'diamond', neededTool: 'iron_pickaxe' },
  diamond_ore: { mode: 'mine', ore: 'diamond', neededTool: 'iron_pickaxe' },
  deepslate_diamond_ore: { mode: 'mine', ore: 'diamond', neededTool: 'iron_pickaxe' },
  redstone: { mode: 'mine', ore: 'redstone', neededTool: 'iron_pickaxe' },
  emerald: { mode: 'mine', ore: 'emerald', neededTool: 'iron_pickaxe' },

  // Требуют алмазную кирку
  obsidian: { mode: 'gather', neededTool: 'diamond_pickaxe' },
  crying_obsidian: { mode: 'gather', neededTool: 'diamond_pickaxe' },
  ancient_debris: { mode: 'mine', ore: 'ancient_debris', neededTool: 'diamond_pickaxe' }
}

for (const logName of LOG_ITEMS) {
  RAW_WORLD_SOURCES[logName] = { mode: 'gather', neededTool: null }
}

// Блоки хранения / самородки, которые НЕ надо крафтить с нуля ради распаковки
const UNPACK_BLOCKS = new Set([
  'iron_block', 'gold_block', 'copper_block', 'diamond_block', 'emerald_block',
  'coal_block', 'lapis_block', 'redstone_block', 'netherite_block',
  'raw_iron_block', 'raw_gold_block', 'raw_copper_block',
  'hay_block', 'dried_kelp_block', 'slime_block', 'bone_block', 'bamboo_block',
  'iron_nugget', 'gold_nugget'
])

const RECIPE_CACHE = new Map()
function getRecipeClass (mcData) {
  const mc = getMcData(mcData)
  const ver = mc.version?.minecraftVersion || '1.21.1'
  if (!RECIPE_CACHE.has(ver)) {
    RECIPE_CACHE.set(ver, prismarineRecipe(ver).Recipe)
  }
  return RECIPE_CACHE.get(ver)
}

function getSkills (ctx) {
  return ctx?.skills || ctx?.modules?.skills?.api || ctx?.bot?.pur?.skills || ctx?.bot?.skills || null
}

function getCombat (ctx) {
  return ctx?.combat || ctx?.modules?.combat?.api || ctx?.bot?.pur?.combat || ctx?.bot?.combat || ctx?.bot?._purCombat || null
}

function getMemory (ctx) {
  return ctx?.memory || ctx?.modules?.agency?.memory || ctx?.modules?.agency?.api?.memory || ctx?.bot?.pur?.memory || ctx?.bot?.memory || null
}

function hasPickaxeTier (byName, minPickaxeName) {
  if (!minPickaxeName) return true
  const needRank = PICKAXE_RANK[minPickaxeName] || 1
  for (const [pickName, rank] of Object.entries(PICKAXE_RANK)) {
    if (rank >= needRank && (byName.get(pickName) || 0) > 0) return true
  }
  return false
}

function extractChestCounts (opts = {}, ctx = null) {
  const map = new Map()
  const add = (name, count) => {
    if (!name || !count || count <= 0) return
    map.set(name, (map.get(name) || 0) + Number(count))
  }

  if (opts.chestCounts) {
    const entries = opts.chestCounts instanceof Map
      ? [...opts.chestCounts.entries()]
      : Object.entries(opts.chestCounts)
    for (const [k, v] of entries) add(k, v)
  }

  if (Array.isArray(opts.chests)) {
    for (const ch of opts.chests) {
      for (const it of (ch?.items || [])) add(it.name, it.count)
    }
  }

  const mem = opts.memory || getMemory(ctx)
  if (mem && typeof mem.listChests === 'function' && opts.useChests !== false) {
    const dim = ctx?.bot?.game?.dimension || opts.dimension || 'overworld'
    for (const ch of (mem.listChests(dim) || [])) {
      for (const it of (ch?.items || [])) add(it.name, it.count)
    }
  }

  return map
}

function countMatchingInMap (map, names) {
  let total = 0
  for (const n of names) total += (map.get(n) || 0)
  return total
}

function matchingNamesForResolved (resolved, strictVariant = false) {
  if (!resolved) return []
  if (!strictVariant && resolved.generic && Array.isArray(resolved.items) && resolved.items.length > 0) {
    return resolved.items
  }
  return [resolved.id]
}

function woodPrefixOfPlanks (plankName) {
  if (!plankName || !plankName.endsWith('_planks')) return null
  const prefix = plankName.slice(0, -'_planks'.length)
  if (prefix === 'crimson') return 'crimson_stem'
  if (prefix === 'warped') return 'warped_stem'
  if (prefix === 'bamboo') return 'bamboo_block'
  return `${prefix}_log`
}

// Умный выбор рецепта крафта для планировщика с учётом имеющихся пород дерева/шерсти/камня
function chooseBestPlanRecipe (mc, simInv, simChests, resolved, wantedCount, ancestors, opts = {}) {
  const Recipe = getRecipeClass(mc)
  const allowVariant = opts.strictVariant ? false : (opts.allowVariant !== false)

  const candidates = [resolved.id]
  if (allowVariant || resolved.generic) {
    const extra = resolved.items || (
      PLANKS_ITEMS.includes(resolved.id) ? PLANKS_ITEMS
        : BED_ITEMS.includes(resolved.id) ? BED_ITEMS
          : BOAT_ITEMS.includes(resolved.id) ? BOAT_ITEMS
            : DOOR_ITEMS.includes(resolved.id) ? DOOR_ITEMS
              : []
    )
    for (const x of extra) {
      if (mc.itemsByName[x] && !candidates.includes(x)) candidates.push(x)
    }
  }

  let best = null

  for (let cIdx = 0; cIdx < candidates.length; cIdx++) {
    const outName = candidates[cIdx]
    if (ancestors.has(outName) && outName !== resolved.id) continue
    const itemObj = mc.itemsByName[outName]
    if (!itemObj) continue
    const recipes = Recipe.find(itemObj.id, null) || []

    for (const r of recipes) {
      const inputs = r.delta
        .filter(d => d.count < 0)
        .map(d => ({
          id: d.id,
          name: mc.items[d.id]?.name,
          need: -d.count
        }))

      if (inputs.some(inp => !inp.name || ancestors.has(inp.name))) continue
      if (r.requiresTable && ancestors.has('crafting_table')) continue

      const batches = Math.max(1, Math.ceil(wantedCount / r.result.count))

      // Не крафтить блок бамбука из 9 бамбуков вместо рубки дерева, если его явно не просили
      if (outName === 'bamboo_block' && resolved.id !== 'bamboo_block') {
        const haveBamboo = (simInv.get('bamboo') || 0) + (simChests.get('bamboo') || 0)
        if (haveBamboo < 9 * batches) continue
      }

      // Запрет распаковки блоков хранения / самородков, если их нет прямо сейчас
      const usesMissingUnpack = inputs.some(inp =>
        UNPACK_BLOCKS.has(inp.name) && ((simInv.get(inp.name) || 0) + (simChests.get(inp.name) || 0)) < inp.need * batches
      )
      if (usesMissingUnpack) continue

      // Запрет перекраски кровати или шерсти с нуля, если нет красителя и исходной кровати/шерсти
      const isBedRedye = BED_ITEMS.includes(outName) && inputs.some(i => BED_ITEMS.includes(i.name))
      if (isBedRedye) {
        const haveAll = inputs.every(i => (simInv.get(i.name) || 0) >= i.need * batches)
        if (!haveAll) continue
      }
      const isWoolRedye = WOOL_ITEMS.includes(outName) && inputs.some(i => WOOL_ITEMS.includes(i.name) || i.name.endsWith('_dye'))
      if (isWoolRedye) {
        const haveAll = inputs.every(i => (simInv.get(i.name) || 0) >= i.need * batches)
        if (!haveAll) continue
      }

      // Не крафтить шерсть из 4 ниток при планировании с нуля, если ниток нет на руках
      if (outName === 'white_wool' && inputs.some(i => i.name === 'string')) {
        const haveStrings = (simInv.get('string') || 0) >= 4 * batches
        if (!haveStrings) continue
      }

      // Не крафтить палки из бамбука с нуля, если бамбука нет в инвентаре
      if (outName === 'stick' && inputs.some(i => i.name === 'bamboo')) {
        const haveBamboo = (simInv.get('bamboo') || 0) >= 2 * batches
        if (!haveBamboo) continue
      }

      let score = 0
      if (cIdx === 0) score += 8

      for (const inp of inputs) {
        const totalNeed = inp.need * batches
        const haveNow = (simInv.get(inp.name) || 0) + (simChests.get(inp.name) || 0)
        if (haveNow >= totalNeed) {
          score += 80
        } else if (haveNow > 0) {
          score += 35 * (haveNow / totalNeed)
        }

        // Если ингредиент — доски, проверяем есть ли соответствующее бревно в инвентаре!
        const srcLog = woodPrefixOfPlanks(inp.name)
        if (srcLog && ((simInv.get(srcLog) || 0) + (simChests.get(srcLog) || 0)) > 0) {
          score += 45
        }

        // Дефолтные предпочтения при пустом инвентаре
        if (inp.name === 'oak_planks' || inp.name === 'oak_log') score += 12
        if (inp.name === 'cobblestone') score += 14
        if (inp.name === 'coal') score += 10
        if (inp.name === 'white_wool') score += 6
        if (inp.name === 'crimson_planks' || inp.name === 'warped_planks' || inp.name === 'bamboo_planks') score -= 15
      }

      if (outName === 'stick' && r.result.count >= 4) score += 30
      if (!r.requiresTable) score += 4

      if (!best || score > best.score) {
        best = { outName, recipe: r, inputs, batches, score }
      }
    }
  }

  return best
}

function attachPlanMeta (steps, meta) {
  Object.defineProperties(steps, {
    ok: { value: Boolean(meta.ok), enumerable: false, writable: true },
    steps: { value: steps, enumerable: false, writable: false },
    target: { value: meta.target || null, enumerable: false, writable: true },
    count: { value: meta.count || 1, enumerable: false, writable: true },
    reason: { value: meta.reason || null, enumerable: false, writable: true }
  })
  return steps
}

// Чистый детерминированный планировщик (dry-run) без побочных эффектов
function planSteps (mcData, invCounts = {}, targetQuery, count = 1, opts = {}) {
  const mc = getMcData(mcData)
  const wanted = Math.max(1, Math.floor(Number(count) || 1))
  const maxDepth = opts.maxDepth ?? MAX_DEPTH

  const resolved = resolveItem(targetQuery, mc)
  if (!resolved) {
    return attachPlanMeta([], { ok: false, target: String(targetQuery || ''), count: wanted, reason: 'unknown_item' })
  }

  const simInv = new Map(getInventoryCounts(invCounts, mc).byName)
  const simChests = extractChestCounts(opts)
  const steps = []

  const worldState = {
    hasTableNearby: Boolean(opts.hasTableNearby),
    hasFurnaceNearby: Boolean(opts.hasFurnaceNearby)
  }

  const addInv = (name, n) => {
    if (n <= 0) return
    simInv.set(name, (simInv.get(name) || 0) + n)
  }

  const consumeInv = (name, n) => {
    const cur = simInv.get(name) || 0
    simInv.set(name, Math.max(0, cur - n))
  }

  function planSingle (queryOrId, needCount, depth, ancestors, localOpts = {}) {
    if (depth > maxDepth) {
      return { ok: false, reason: 'max_depth_exceeded' }
    }

    const res = typeof queryOrId === 'object' && queryOrId?.id ? queryOrId : resolveItem(queryOrId, mc)
    if (!res) return { ok: false, reason: 'unknown_item' }

    const strict = Boolean(localOpts.strictVariant)
    const acceptNames = matchingNamesForResolved(res, strict)

    // 1. Уже есть в инвентаре?
    let have = countMatchingInMap(simInv, acceptNames)
    if (have >= needCount) return { ok: true, item: res.id }

    if (ancestors.has(res.id)) {
      return { ok: false, reason: 'cycle_detected' }
    }
    const nextAncestors = new Set(ancestors)
    nextAncestors.add(res.id)

    // 2. Попробовать забрать недостающее из известных сундуков
    let missing = needCount - have
    for (const candName of acceptNames) {
      if (missing <= 0) break
      const inChest = simChests.get(candName) || 0
      if (inChest > 0) {
        const take = Math.min(missing, inChest)
        simChests.set(candName, inChest - take)
        addInv(candName, take)
        steps.push({ action: 'withdraw', item: candName, count: take })
        missing -= take
      }
    }
    if (missing <= 0) return { ok: true, item: res.id }

    // Особый случай: water_bucket -> сначала получить bucket, затем зачерпнуть воду
    if (res.id === 'water_bucket') {
      const bRes = planSingle('bucket', missing, depth + 1, nextAncestors, { strictVariant: true })
      if (!bRes.ok) return bRes
      consumeInv('bucket', missing)
      addInv('water_bucket', missing)
      steps.push({ action: 'gather', item: 'water_bucket', count: missing })
      return { ok: true, item: 'water_bucket' }
    }

    // 3. Плавка / готовка в печке (для слитков, стекла, жареной еды, кирпича, древесного угля)
    const smeltRec = SMELT_BY_OUTPUT.get(res.id)
    // Для угля/алмаза/изумруда/лазурита/редстоуна приоритет у прямой добычи, а не плавки шелковой руды
    const preferDirectGatherOverSmelt = RAW_WORLD_SOURCES[res.id] && !res.id.endsWith('_ingot') && res.id !== 'netherite_scrap'
    if (smeltRec && !preferDirectGatherOverSmelt) {
      // Выбрать входное сырьё: то, что уже есть в инвентаре/сундуках, или основное (smeltRec.input)
      let chosenInput = smeltRec.inputs.find(i => ((simInv.get(i) || 0) + (simChests.get(i) || 0)) > 0) || smeltRec.input
      if (nextAncestors.has(chosenInput)) chosenInput = null

      if (chosenInput) {
        const rawPlan = planSingle(chosenInput, missing, depth + 1, nextAncestors, { strictVariant: true })
        if (rawPlan.ok) {
          // Сразу резервируем сырьё, чтобы подзадачи топлива/печки его не потратили
          consumeInv(chosenInput, missing)

          // Проверить выделенное топливо (уголь/древесный уголь/огненный стержень), чтобы не сжигать нужные доски под землёй
          const DEDICATED_FUELS = new Set(['coal', 'charcoal', 'coal_block', 'blaze_rod', 'dried_kelp_block'])
          const simItems = [...simInv.entries()]
            .filter(([name]) => DEDICATED_FUELS.has(name))
            .map(([name, c]) => ({ name, count: c }))
          const fuelNow = selectBestFuel(simItems, missing)
          if (!fuelNow || !fuelNow.coversAll) {
            const neededCoal = Math.max(1, Math.ceil(missing / 8))
            if (!nextAncestors.has('coal')) {
              const fuelPlan = planSingle('coal', neededCoal, depth + 1, nextAncestors, { strictVariant: true })
              if (!fuelPlan.ok) {
                addInv(chosenInput, missing)
                return fuelPlan
              }
            }
          }

          // Проверить наличие печки/коптильни/плавильни
          const hasStation = worldState.hasFurnaceNearby || smeltRec.stations.some(s => (simInv.get(s) || 0) > 0)
          if (!hasStation) {
            const furPlan = planSingle('furnace', 1, depth + 1, nextAncestors, { strictVariant: true })
            if (!furPlan.ok) {
              addInv(chosenInput, missing)
              return furPlan
            }
            worldState.hasFurnaceNearby = true
          }

          // Списываем топливо из виртуального инвентаря и добавляем готовый продукт
          const postFuelItems = [...simInv.entries()].map(([name, c]) => ({ name, count: c }))
          const usedFuel = selectBestFuel(postFuelItems, missing)
          if (usedFuel) consumeInv(usedFuel.name, usedFuel.count)
          addInv(res.id, missing)

          steps.push({
            action: 'smelt',
            item: res.id,
            input: chosenInput,
            count: missing,
            station: smeltRec.stations.find(s => (simInv.get(s) || 0) > 0) || 'furnace'
          })
          return { ok: true, item: res.id }
        }
      }
    }

    // 4. Крафт по рецептам 1.21.1 (не запускаем для базового природного сырья вроде брёвен/руд, если нет блока для распаковки)
    const skipCraftForRaw = Boolean(RAW_WORLD_SOURCES[res.id]) && res.id !== 'bamboo_block'
    const craftChoice = skipCraftForRaw
      ? null
      : chooseBestPlanRecipe(mc, simInv, simChests, res, missing, nextAncestors, {
        strictVariant: strict,
        allowVariant: !strict
      })

    if (craftChoice) {
      const { outName, recipe, inputs, batches } = craftChoice

      // Если требуется верстак 3x3 — сначала обеспечиваем верстак!
      if (recipe.requiresTable && !worldState.hasTableNearby && (simInv.get('crafting_table') || 0) <= 0) {
        const tblRes = planSingle('crafting_table', 1, depth + 1, nextAncestors, { strictVariant: true })
        if (!tblRes.ok) return tblRes
        worldState.hasTableNearby = true
      }

      // Рекурсивно планируем все недостающие ингредиенты, резервируя каждый собранный слот
      let allIngredientsOk = true
      let failReason = null
      const reserved = []
      for (const inp of inputs) {
        const totalNeed = inp.need * batches
        const subStrict = !PLANKS_ITEMS.includes(inp.name)
        const ingRes = planSingle(inp.name, totalNeed, depth + 1, nextAncestors, { strictVariant: true, _planksHint: !subStrict })
        if (!ingRes.ok) {
          allIngredientsOk = false
          failReason = ingRes.reason
          break
        }
        consumeInv(inp.name, totalNeed)
        reserved.push({ name: inp.name, count: totalNeed })
      }

      if (allIngredientsOk) {
        const produced = recipe.result.count * batches
        addInv(outName, produced)
        steps.push({
          action: 'craft',
          item: outName,
          count: produced,
          batches,
          requiresTable: Boolean(recipe.requiresTable)
        })
        return { ok: true, item: outName }
      }
      for (const r of reserved) addInv(r.name, r.count)
      if (failReason === 'cycle_detected' || failReason === 'max_depth_exceeded') {
        if (!RAW_WORLD_SOURCES[res.id] && !HUNT_SOURCES[res.id]) {
          return { ok: false, reason: failReason }
        }
      }
    }

    // 5. Добыча в мире / шахте (с автоматическим получением нужного уровня кирки!)
    const worldSrc = RAW_WORLD_SOURCES[res.id]
    if (worldSrc) {
      if (worldSrc.neededTool && !hasPickaxeTier(simInv, worldSrc.neededTool)) {
        const toolRes = planSingle(worldSrc.neededTool, 1, depth + 1, nextAncestors, { strictVariant: true })
        if (!toolRes.ok) return toolRes
      }
      addInv(res.id, missing)
      const step = {
        action: worldSrc.mode,
        item: res.id,
        count: missing
      }
      if (worldSrc.ore) step.ore = worldSrc.ore
      if (worldSrc.neededTool) step.neededTool = worldSrc.neededTool
      steps.push(step)
      return { ok: true, item: res.id }
    }

    // 6. Охота на мобов (шерсть, нитки, перья, кожа, кости, сырое мясо)
    const huntSrc = HUNT_SOURCES[res.id]
    if (huntSrc) {
      addInv(res.id, missing)
      steps.push({
        action: 'hunt',
        item: res.id,
        target: huntSrc.target,
        count: missing
      })
      return { ok: true, item: res.id }
    }

    return { ok: false, reason: `unobtainable:${res.id}` }
  }

  // Поддержка полного сета брони (4 предмета подряд)
  if (resolved.category === 'armor_set' && Array.isArray(resolved.items)) {
    for (const piece of resolved.items) {
      const sub = planSingle(piece, wanted, 0, new Set(), { strictVariant: true })
      if (!sub.ok) {
        return attachPlanMeta(steps, { ok: false, target: resolved.id, count: wanted, reason: sub.reason })
      }
    }
    return attachPlanMeta(steps, { ok: true, target: resolved.id, count: wanted, reason: null })
  }

  const finalRes = planSingle(resolved, wanted, 0, new Set(), { strictVariant: Boolean(opts.strictVariant) })
  return attachPlanMeta(steps, {
    ok: finalRes.ok,
    target: finalRes.item || resolved.id,
    count: wanted,
    reason: finalRes.ok ? null : finalRes.reason
  })
}

async function callWithdrawHook (ctx, act, hooks, itemName, count, opts) {
  const fn = hooks.withdrawItems || getSkills(ctx)?.withdrawItems
  if (!fn || opts.useChests === false) return { ok: false, withdrawn: 0 }

  // Если не передан явный тестовый хук, проверяем есть ли вообще сундуки в памяти или поблизости
  if (!hooks.withdrawItems) {
    const mem = getMemory(ctx)
    const bot = ctx?.bot
    const pos = bot?.entity?.position
    const dim = bot?.game?.dimension || 'overworld'
    const knownInMem = mem?.findChestsWithItem ? mem.findChestsWithItem(itemName, pos, dim, 96) : []
    let nearbyChest = null
    if ((!knownInMem || knownInMem.length === 0) && typeof bot?.findBlock === 'function') {
      nearbyChest = bot.findBlock({
        matching: b => b && (b.name === 'chest' || b.name === 'barrel' || b.name === 'trapped_chest'),
        maxDistance: 12
      })
    }
    if ((!knownInMem || knownInMem.length === 0) && !nearbyChest) {
      return { ok: false, withdrawn: 0 }
    }
  }

  return (await fn(ctx, act, itemName, count, opts)) || { ok: false, withdrawn: 0 }
}

async function callGatherHook (ctx, act, hooks, itemName, count, opts) {
  const fn = hooks.gatherResource || getSkills(ctx)?.gatherResource
  if (!fn) return { ok: false, gathered: 0, reason: 'no_gather_hook' }
  return (await fn(ctx, act, itemName, count, opts)) || { ok: false, gathered: 0 }
}

async function callMineHook (ctx, act, hooks, oreName, itemName, count, opts) {
  const fn = hooks.mineSession || getSkills(ctx)?.mineSession
  if (!fn) return null
  return (await fn(ctx, act, {
    targetOre: oreName || itemName,
    item: itemName,
    count,
    maxSteps: opts.maxMineSteps ?? 60,
    returnToStart: opts.returnToStart !== false
  })) || { ok: false, gathered: 0 }
}

async function callHuntHook (ctx, act, hooks, itemName, huntSrc, count, opts) {
  if (hooks.hunt) {
    if (hooks.hunt.length >= 4) {
      return (await hooks.hunt(ctx, act, itemName, count, { ...opts, target: huntSrc.target, drop: huntSrc.drop, act })) || { ok: false, gained: 0 }
    }
    return (await hooks.hunt(itemName, count, { ...opts, ctx, act, target: huntSrc.target, drop: huntSrc.drop })) || { ok: false, gained: 0 }
  }
  const combat = getCombat(ctx)
  if (combat?.hunt) {
    return (await combat.hunt(huntSrc.drop || itemName, count, { ...opts, act })) || { ok: false, gained: 0 }
  }
  return { ok: false, gained: 0, reason: 'no_hunt_hook' }
}

// Живой рекурсивный исполнитель целей выживания и крафта
async function achieveItem (ctx, act, targetQuery, count = 1, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot) {
    return { ok: false, item: String(targetQuery || ''), count, have: 0, stepsExecuted: [], reason: 'no_bot' }
  }

  const mc = getMcData(opts.mcData || bot)
  const wanted = Math.max(1, Math.floor(Number(count) || 1))
  const maxDepth = opts.maxDepth ?? MAX_DEPTH
  const hooks = opts.hooks || {}
  const stepsExecuted = []

  const resolved = resolveItem(targetQuery, mc)
  if (!resolved) {
    return { ok: false, item: String(targetQuery || ''), count: wanted, have: 0, stepsExecuted, reason: 'unknown_item' }
  }

  const readInvMap = () => getInventoryCounts(bot, mc).byName

  async function achieveSingle (queryOrObj, needCount, depth, ancestors, localOpts = {}) {
    act?.check?.()
    if (depth > maxDepth) {
      return { ok: false, reason: 'max_depth_exceeded' }
    }

    const res = typeof queryOrObj === 'object' && queryOrObj?.id ? queryOrObj : resolveItem(queryOrObj, mc)
    if (!res) return { ok: false, reason: 'unknown_item' }

    const strict = Boolean(localOpts.strictVariant)
    const acceptNames = matchingNamesForResolved(res, strict)
    const getHave = () => countMatchingInMap(readInvMap(), acceptNames)

    // 1. Уже в инвентаре?
    let have = getHave()
    if (have >= needCount) {
      return { ok: true, item: res.id, have }
    }

    if (ancestors.has(res.id)) {
      return { ok: false, reason: 'cycle_detected', have }
    }
    const nextAncestors = new Set(ancestors)
    nextAncestors.add(res.id)

    // 2. Попробовать взять из запомненных/ближайших сундуков
    for (const candName of acceptNames) {
      const rem = needCount - getHave()
      if (rem <= 0) break
      const wRes = await callWithdrawHook(ctx, act, hooks, candName, rem, opts)
      if (wRes && (wRes.withdrawn > 0 || wRes.ok)) {
        stepsExecuted.push({ action: 'withdraw', item: candName, count: wRes.withdrawn || rem })
      }
      if (getHave() >= needCount) {
        return { ok: true, item: candName, have: getHave() }
      }
    }

    // Особый случай: ведро воды
    if (res.id === 'water_bucket') {
      const rem = needCount - getHave()
      const bRes = await achieveSingle('bucket', rem, depth + 1, nextAncestors, { strictVariant: true })
      if (!bRes.ok) return bRes
      const gRes = await callGatherHook(ctx, act, hooks, 'water_bucket', rem, opts)
      stepsExecuted.push({ action: 'gather', item: 'water_bucket', count: rem })
      have = getHave()
      return { ok: have >= needCount || Boolean(gRes?.ok), item: 'water_bucket', have }
    }

    // 3. Плавка / готовка в печке или коптильне
    const smeltRec = SMELT_BY_OUTPUT.get(res.id)
    const preferDirectGatherOverSmelt = RAW_WORLD_SOURCES[res.id] && !res.id.endsWith('_ingot') && res.id !== 'netherite_scrap'
    if (smeltRec && !preferDirectGatherOverSmelt) {
      const rem = needCount - getHave()
      const invNow = readInvMap()
      const chestsNow = extractChestCounts(opts, ctx)
      const chosenInput = smeltRec.inputs.find(i => ((invNow.get(i) || 0) + (chestsNow.get(i) || 0)) > 0) || smeltRec.input

      if (chosenInput && !nextAncestors.has(chosenInput)) {
        const rawRes = await achieveSingle(chosenInput, rem, depth + 1, nextAncestors, { strictVariant: true })
        if (rawRes.ok) {
          // Обеспечиваем выделенное топливо (уголь/древесный уголь; доски — резервный фолбэк если угля нет в мире)
          const DEDICATED_FUELS = new Set(['coal', 'charcoal', 'coal_block', 'blaze_rod', 'dried_kelp_block'])
          const dedicatedFuelItems = (bot.inventory?.items?.() || []).filter(it => it && DEDICATED_FUELS.has(it.name))
          const fuelNow = selectBestFuel(dedicatedFuelItems, rem)
          if (!fuelNow || !fuelNow.coversAll) {
            const needCoal = Math.max(1, Math.ceil(rem / 8))
            if (!nextAncestors.has('coal')) {
              const coalRes = await achieveSingle('coal', needCoal, depth + 1, nextAncestors, { strictVariant: true })
              if (!coalRes.ok && !nextAncestors.has('oak_planks')) {
                const anyFuel = selectBestFuel(bot.inventory?.items?.() || [], rem, {
                  excludeItem: chosenInput,
                  reserveExclude: rem
                })
                if (!anyFuel || !anyFuel.coversAll) {
                  await achieveSingle('oak_planks', Math.ceil(rem / 1.5), depth + 1, nextAncestors, { strictVariant: false })
                }
              }
            }
          }

          // Обеспечиваем печку (или коптильню/плавильню поблизости)
          const nearbyStation = findNearbyFurnace(bot, smeltRec.stations, opts.maxDistance ?? 16)
          const invBeforeSmelt = readInvMap()
          const hasStationInv = smeltRec.stations.some(s => (invBeforeSmelt.get(s) || 0) > 0)
          if (!nearbyStation && !hasStationInv) {
            const furRes = await achieveSingle('furnace', 1, depth + 1, nextAncestors, { strictVariant: true })
            if (!furRes.ok) return furRes
          }

          const doSmelt = hooks.smeltItem || smeltItem
          const sRes = await doSmelt(ctx, act, res.id, rem, { ...opts, autoFurnace: true })
          if (sRes?.ok || sRes?.smelted > 0) {
            stepsExecuted.push({ action: 'smelt', item: res.id, input: chosenInput, count: sRes.smelted || rem })
          }
          if (getHave() >= needCount) {
            return { ok: true, item: res.id, have: getHave() }
          }
        }
      }
    }

    // 4. Крафт (рекурсивно получает верстак 3x3 и все подинградиенты; не запускаем для природного сырья вроде брёвен/руд)
    const invBeforeCraft = readInvMap()
    const chestsBeforeCraft = extractChestCounts(opts, ctx)
    const skipCraftForRaw = Boolean(RAW_WORLD_SOURCES[res.id]) && res.id !== 'bamboo_block'
    const craftChoice = skipCraftForRaw
      ? null
      : chooseBestPlanRecipe(mc, invBeforeCraft, chestsBeforeCraft, res, needCount - getHave(), nextAncestors, {
        strictVariant: strict,
        allowVariant: !strict
      })

    if (craftChoice) {
      const { outName, recipe, inputs } = craftChoice
      const rem = needCount - getHave()
      const batches = Math.max(1, Math.ceil(rem / recipe.result.count))

      if (recipe.requiresTable) {
        const nearbyTbl = findNearbyTable(bot, opts.tableMaxDist ?? 16)
        if (!nearbyTbl && (readInvMap().get('crafting_table') || 0) <= 0) {
          const tblRes = await achieveSingle('crafting_table', 1, depth + 1, nextAncestors, { strictVariant: true })
          if (!tblRes.ok) return tblRes
        }
      }

      let ingredientsReady = true
      let ingFailReason = null
      // Проходим до 3 раундов, чтобы если подкрафт (например палок или кирки) потратил общие доски, они добрались до полного комплекта
      for (let round = 0; round < 3; round++) {
        let allSimultaneouslyPresent = true
        for (const inp of inputs) {
          const needIng = inp.need * batches
          const isGenericPlankSlot = PLANKS_ITEMS.includes(inp.name) && (!strict || res.generic || !outName.startsWith('oak_'))
          const isGenericLogSlot = LOG_ITEMS.includes(inp.name) && !strict && res.generic && res.category === 'planks'
          const isGenericWoolSlot = WOOL_ITEMS.includes(inp.name) && !strict && res.generic && res.category === 'bed'

          if (isGenericWoolSlot) {
            const hasAnySingleWool = () => WOOL_ITEMS.some(w => (readInvMap().get(w) || 0) >= needIng)
            if (hasAnySingleWool()) continue
            allSimultaneouslyPresent = false
            let attempts = 0
            while (!hasAnySingleWool() && attempts < 4) {
              attempts++
              const woolRes = await achieveSingle('шерсть', needIng * attempts, depth + 1, nextAncestors, { strictVariant: false })
              if (!woolRes.ok) {
                ingredientsReady = false
                ingFailReason = woolRes.reason
                break
              }
            }
            if (!hasAnySingleWool()) {
              ingredientsReady = false
              ingFailReason = ingFailReason || 'insufficient_matching_wool'
              break
            }
            continue
          }

          const checkNames = isGenericPlankSlot ? PLANKS_ITEMS : (isGenericLogSlot ? LOG_ITEMS : [inp.name])
          if (countMatchingInMap(readInvMap(), checkNames) >= needIng) continue

          allSimultaneouslyPresent = false
          const allowAny = isGenericPlankSlot || isGenericLogSlot
          const subQuery = isGenericPlankSlot ? 'доски' : (isGenericLogSlot ? 'бревно' : inp.name)
          const ingRes = await achieveSingle(subQuery, needIng, depth + 1, nextAncestors, {
            strictVariant: !allowAny
          })
          if (!ingRes.ok) {
            ingredientsReady = false
            ingFailReason = ingRes.reason
            break
          }
        }
        if (!ingredientsReady || allSimultaneouslyPresent) break
      }

      if (ingredientsReady) {
        const doCraft = hooks.craftItem || craftItem
        const targetToCraft = (!strict && res.generic) ? res : outName
        const cRes = await doCraft(ctx, act, targetToCraft, rem, {
          ...opts,
          allowVariant: !strict
        })
        if (cRes?.ok || cRes?.crafted > 0) {
          stepsExecuted.push({
            action: 'craft',
            item: cRes.item || outName,
            count: cRes.crafted || rem,
            usedTable: Boolean(cRes.usedTable)
          })
        }
        if (getHave() >= needCount || (cRes?.ok && !strict && cRes.crafted >= rem)) {
          return { ok: true, item: cRes?.item || outName, have: Math.max(getHave(), cRes?.crafted || 0) }
        }
      } else if (!RAW_WORLD_SOURCES[res.id] && !HUNT_SOURCES[res.id]) {
        return { ok: false, reason: ingFailReason || 'missing_craft_ingredients', have: getHave() }
      }
    }

    // 5. Добыча / шахта (с проактивным + реактивным получением нужной кирки!)
    const worldSrc = RAW_WORLD_SOURCES[res.id]
    if (worldSrc) {
      if (worldSrc.neededTool && !hasPickaxeTier(readInvMap(), worldSrc.neededTool)) {
        const pickRes = await achieveSingle(worldSrc.neededTool, 1, depth + 1, nextAncestors, { strictVariant: true })
        if (!pickRes.ok) return pickRes
      }

      const rem = needCount - getHave()
      const acquireWorld = async (qty) => {
        if (worldSrc.mode === 'mine') {
          const mRes = await callMineHook(ctx, act, hooks, worldSrc.ore, res.id, qty, opts)
          if (mRes) {
            if (mRes.reason === 'missing_tool' && mRes.neededTool && !nextAncestors.has(mRes.neededTool)) {
              const pRes = await achieveSingle(mRes.neededTool, 1, depth + 1, nextAncestors, { strictVariant: true })
              if (pRes.ok) return callMineHook(ctx, act, hooks, worldSrc.ore, res.id, qty, opts)
            }
            if (mRes.ok || mRes.gathered > 0) {
              stepsExecuted.push({ action: 'mine', item: res.id, ore: worldSrc.ore, count: mRes.gathered || qty })
              return mRes
            }
          }
          // Фолбэк на поверхностную добычу, если руда открыта рядом или mineSession не задан
          const gFallback = await callGatherHook(ctx, act, hooks, res.id, qty, opts)
          if (gFallback?.ok || gFallback?.gathered > 0) {
            stepsExecuted.push({ action: 'gather', item: res.id, count: gFallback.gathered || qty })
          }
          return gFallback
        } else {
          // Для generic бревна передаём 'log', если разрешена любая порода
          const gatherKey = (!strict && res.category === 'log') ? 'log' : res.id
          let gRes = await callGatherHook(ctx, act, hooks, gatherKey, qty, opts)
          if (gRes?.reason === 'missing_tool' && gRes.neededTool && !nextAncestors.has(gRes.neededTool)) {
            const pRes = await achieveSingle(gRes.neededTool, 1, depth + 1, nextAncestors, { strictVariant: true })
            if (pRes.ok) gRes = await callGatherHook(ctx, act, hooks, gatherKey, qty, opts)
          }
          if (gRes?.ok || gRes?.gathered > 0) {
            stepsExecuted.push({ action: 'gather', item: gRes.item || res.id, count: gRes.gathered || qty })
            return gRes
          }
          if (worldSrc.ore) {
            const mFallback = await callMineHook(ctx, act, hooks, worldSrc.ore, res.id, qty, opts)
            if (mFallback?.ok || mFallback?.gathered > 0) {
              stepsExecuted.push({ action: 'mine', item: res.id, ore: worldSrc.ore, count: mFallback.gathered || qty })
            }
            return mFallback
          }
          return gRes
        }
      }

      await acquireWorld(rem)
      if (getHave() >= needCount) {
        return { ok: true, item: res.id, have: getHave() }
      }
      return { ok: false, reason: `cannot_${worldSrc.mode}_${res.id}`, have: getHave() }
    }

    // 6. Охота на мобов (шерсть, нитки, перья, кожа, кости, сырое мясо)
    const huntSrc = HUNT_SOURCES[res.id]
    if (huntSrc) {
      const rem = needCount - getHave()
      // Если для шерсти есть ножницы и gatherResource — сначала пробуем гуманно подстричь овцу
      if (res.category === 'wool' && (readInvMap().get('shears') || 0) > 0 && (hooks.gatherResource || getSkills(ctx)?.gatherResource)) {
        const shearRes = await callGatherHook(ctx, act, hooks, 'wool', rem, opts)
        if (shearRes?.ok || shearRes?.gathered > 0) {
          stepsExecuted.push({ action: 'gather', item: shearRes.item || 'white_wool', count: shearRes.gathered || rem })
        }
      }
      const stillNeed = needCount - getHave()
      if (stillNeed > 0) {
        const huntKey = (!strict && res.category === 'wool') ? 'wool' : res.id
        const hRes = await callHuntHook(ctx, act, hooks, huntKey, huntSrc, stillNeed, opts)
        if (hRes?.ok || hRes?.gained > 0) {
          stepsExecuted.push({ action: 'hunt', item: hRes.dropItem || res.id, target: huntSrc.target, count: hRes.gained || stillNeed })
        }
      }
      if (getHave() >= needCount) {
        return { ok: true, item: res.id, have: getHave() }
      }
      return { ok: false, reason: `cannot_hunt_${res.id}`, have: getHave() }
    }

    return { ok: false, reason: `unobtainable:${res.id}`, have: getHave() }
  }

  // Полный сет брони (4 предмета)
  if (resolved.category === 'armor_set' && Array.isArray(resolved.items)) {
    const completed = []
    for (const piece of resolved.items) {
      const sub = await achieveSingle(piece, wanted, 0, new Set(), { strictVariant: true })
      if (!sub.ok) {
        return {
          ok: false,
          item: resolved.id,
          items: resolved.items,
          count: wanted,
          have: completed.length,
          stepsExecuted,
          reason: sub.reason
        }
      }
      completed.push(piece)
    }
    return {
      ok: true,
      item: resolved.id,
      items: resolved.items,
      count: wanted,
      have: completed.length,
      stepsExecuted
    }
  }

  const out = await achieveSingle(resolved, wanted, 0, new Set(), {
    strictVariant: Boolean(opts.strictVariant)
  })

  return {
    ok: Boolean(out.ok),
    item: out.item || resolved.id,
    count: wanted,
    have: out.have ?? countMatchingInMap(readInvMap(), matchingNamesForResolved(resolved, Boolean(opts.strictVariant))),
    stepsExecuted,
    reason: out.ok ? undefined : out.reason
  }
}

// Утилита для еды, чтобы модуль survival/commands мог легко добыть любую еду через planner
async function achieveFood (ctx, act, count = 4, opts = {}) {
  const bot = ctx?.bot
  const mc = getMcData(opts.mcData || bot)
  const inv = getInventoryCounts(bot, mc).byName
  let haveFood = 0
  for (const f of FOOD_ITEMS) haveFood += (inv.get(f) || 0)
  if (haveFood >= count) return { ok: true, item: 'cooked_beef', count, have: haveFood, stepsExecuted: [] }
  return achieveItem(ctx, act, 'cooked_beef', count - haveFood, opts)
}

module.exports = {
  MAX_DEPTH,
  PICKAXE_RANK,
  HUNT_SOURCES,
  RAW_WORLD_SOURCES,
  planSteps,
  achieveItem,
  achieveFood
}
