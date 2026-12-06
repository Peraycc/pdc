'use strict'

const { Vec3 } = require('vec3')
const { GoalNear } = require('../nav/goals')
const {
  equipBestToolFor,
  isSafeToDig,
  digBlock,
  placeBlockAt,
  collectDropsNear,
  isNearBreak,
  getMcData,
  getNav,
  getCombat,
  getSkills,
  humanPause,
  lookSmoothly,
  toBlockVec,
  listAllBotItems,
  AIR_NAMES
} = require('./dig')

const NATURAL_LOGS = [
  'oak_log',
  'spruce_log',
  'birch_log',
  'jungle_log',
  'acacia_log',
  'dark_oak_log',
  'cherry_log',
  'mangrove_log',
  'crimson_stem',
  'warped_stem'
]
const NATURAL_LOG_SET = new Set(NATURAL_LOGS)

const LOG_TO_SAPLING = {
  oak_log: 'oak_sapling',
  spruce_log: 'spruce_sapling',
  birch_log: 'birch_sapling',
  jungle_log: 'jungle_sapling',
  acacia_log: 'acacia_sapling',
  dark_oak_log: 'dark_oak_sapling',
  cherry_log: 'cherry_sapling',
  mangrove_log: 'mangrove_propagule'
}

const SAPLING_SOIL = new Set([
  'dirt',
  'grass_block',
  'podzol',
  'coarse_dirt',
  'rooted_dirt',
  'moss_block',
  'mud',
  'muddy_mangrove_roots',
  'farmland',
  'mycelium'
])

const LEAF_SUFFIXES = ['_leaves', '_wart_block']

function isLeafBlock (name) {
  if (!name) return false
  if (name === 'azalea_leaves' || name === 'flowering_azalea_leaves' || name === 'mangrove_leaves' || name === 'cherry_leaves') return true
  return LEAF_SUFFIXES.some((s) => name.endsWith(s))
}

const ORE_SPECS = {
  cobblestone: {
    kind: 'stone',
    item: 'cobblestone',
    blocks: ['cobblestone', 'stone', 'cobbled_deepslate', 'deepslate', 'andesite', 'diorite', 'granite'],
    representative: 'stone',
    neededTool: 'wooden_pickaxe',
    vein: false
  },
  stone: {
    kind: 'stone',
    item: 'cobblestone',
    blocks: ['stone', 'cobblestone', 'cobbled_deepslate', 'deepslate'],
    representative: 'stone',
    neededTool: 'wooden_pickaxe',
    vein: false
  },
  coal: {
    kind: 'ore',
    item: 'coal',
    blocks: ['coal_ore', 'deepslate_coal_ore'],
    representative: 'coal_ore',
    neededTool: 'wooden_pickaxe',
    vein: true
  },
  raw_copper: {
    kind: 'ore',
    item: 'raw_copper',
    blocks: ['copper_ore', 'deepslate_copper_ore'],
    representative: 'copper_ore',
    neededTool: 'stone_pickaxe',
    vein: true
  },
  raw_iron: {
    kind: 'ore',
    item: 'raw_iron',
    blocks: ['iron_ore', 'deepslate_iron_ore'],
    representative: 'iron_ore',
    neededTool: 'stone_pickaxe',
    vein: true
  },
  lapis_lazuli: {
    kind: 'ore',
    item: 'lapis_lazuli',
    blocks: ['lapis_ore', 'deepslate_lapis_ore'],
    representative: 'lapis_ore',
    neededTool: 'stone_pickaxe',
    vein: true
  },
  raw_gold: {
    kind: 'ore',
    item: 'raw_gold',
    blocks: ['gold_ore', 'deepslate_gold_ore'],
    representative: 'gold_ore',
    neededTool: 'iron_pickaxe',
    vein: true
  },
  redstone: {
    kind: 'ore',
    item: 'redstone',
    blocks: ['redstone_ore', 'deepslate_redstone_ore'],
    representative: 'redstone_ore',
    neededTool: 'iron_pickaxe',
    vein: true
  },
  diamond: {
    kind: 'ore',
    item: 'diamond',
    blocks: ['diamond_ore', 'deepslate_diamond_ore'],
    representative: 'diamond_ore',
    neededTool: 'iron_pickaxe',
    vein: true
  },
  emerald: {
    kind: 'ore',
    item: 'emerald',
    blocks: ['emerald_ore', 'deepslate_emerald_ore'],
    representative: 'emerald_ore',
    neededTool: 'iron_pickaxe',
    vein: true
  }
}

const CROP_SPECS = {
  wheat: { block: 'wheat', item: 'wheat', seed: 'wheat_seeds', maxAge: 7 },
  carrot: { block: 'carrots', item: 'carrot', seed: 'carrot', maxAge: 7 },
  potato: { block: 'potatoes', item: 'potato', seed: 'potato', maxAge: 7 },
  beetroot: { block: 'beetroots', item: 'beetroot', seed: 'beetroot_seeds', maxAge: 3 }
}

const KEY_ALIASES = new Map([
  // Logs / wood
  ['log', 'log'], ['logs', 'log'], ['wood', 'log'], ['tree', 'log'],
  ['дерево', 'log'], ['дерева', 'log'], ['древесина', 'log'], ['бревно', 'log'], ['брёвна', 'log'], ['бревна', 'log'],
  ['дуб', 'oak_log'], ['берёза', 'birch_log'], ['береза', 'birch_log'], ['ель', 'spruce_log'], ['сосна', 'spruce_log'],
  // Stone & ores
  ['cobble', 'cobblestone'], ['булыжник', 'cobblestone'], ['булыжника', 'cobblestone'],
  ['камень', 'stone'], ['камня', 'stone'],
  ['coal_ore', 'coal'], ['deepslate_coal_ore', 'coal'], ['уголь', 'coal'], ['угля', 'coal'],
  ['iron', 'raw_iron'], ['iron_ore', 'raw_iron'], ['deepslate_iron_ore', 'raw_iron'], ['железо', 'raw_iron'], ['железная руда', 'raw_iron'], ['сырое железо', 'raw_iron'],
  ['copper', 'raw_copper'], ['copper_ore', 'raw_copper'], ['deepslate_copper_ore', 'raw_copper'], ['медь', 'raw_copper'], ['сырая медь', 'raw_copper'],
  ['gold', 'raw_gold'], ['gold_ore', 'raw_gold'], ['deepslate_gold_ore', 'raw_gold'], ['золото', 'raw_gold'], ['сырое золото', 'raw_gold'],
  ['diamond_ore', 'diamond'], ['deepslate_diamond_ore', 'diamond'], ['diamonds', 'diamond'], ['алмаз', 'diamond'], ['алмазы', 'diamond'], ['алмазов', 'diamond'],
  ['redstone_ore', 'redstone'], ['deepslate_redstone_ore', 'redstone'], ['редстоун', 'redstone'], ['красная пыль', 'redstone'],
  ['lapis', 'lapis_lazuli'], ['lapis_ore', 'lapis_lazuli'], ['deepslate_lapis_ore', 'lapis_lazuli'], ['лазурит', 'lapis_lazuli'],
  ['emerald_ore', 'emerald'], ['deepslate_emerald_ore', 'emerald'], ['изумруд', 'emerald'], ['изумруды', 'emerald'],
  // Surface & farm
  ['земля', 'dirt'], ['земли', 'dirt'], ['грунт', 'dirt'],
  ['песок', 'sand'], ['песка', 'sand'],
  ['гравий', 'gravel'], ['гравия', 'gravel'],
  ['кремень', 'flint'], ['кремня', 'flint'],
  ['clay', 'clay_ball'], ['глина', 'clay_ball'], ['глины', 'clay_ball'],
  ['reeds', 'sugar_cane'], ['тростник', 'sugar_cane'], ['сахарный тростник', 'sugar_cane'],
  ['пшеница', 'wheat'], ['пшеницы', 'wheat'],
  ['carrots', 'carrot'], ['морковь', 'carrot'], ['моркови', 'carrot'],
  ['potatoes', 'potato'], ['картофель', 'potato'], ['картошка', 'potato'],
  ['beetroots', 'beetroot'], ['свёкла', 'beetroot'], ['свекла', 'beetroot'],
  ['шерсть', 'wool'], ['шерсти', 'wool']
])

function normalizeResourceKey (ctx, rawKey) {
  if (!rawKey) return ''
  const clean = String(rawKey).trim().toLowerCase().replace(/^minecraft:/, '')
  if (KEY_ALIASES.has(clean)) return KEY_ALIASES.get(clean)
  if (NATURAL_LOG_SET.has(clean)) return clean
  if (clean.endsWith('_wool')) return 'wool'
  if (ORE_SPECS[clean] || CROP_SPECS[clean]) return clean
  if (['dirt', 'sand', 'gravel', 'flint', 'clay_ball', 'sugar_cane', 'wool'].includes(clean)) return clean

  // Consult names.js resolver if loaded on ctx.skills
  const skills = getSkills(ctx)
  if (skills?.resolveItem) {
    const resolved = skills.resolveItem(clean, getMcData(ctx))
    if (resolved) {
      if (resolved.category === 'log' || resolved.generic === 'log') return 'log'
      if (resolved.category === 'wool' || resolved.generic === 'wool') return 'wool'
      const rid = resolved.id || resolved.name
      if (rid && KEY_ALIASES.has(rid)) return KEY_ALIASES.get(rid)
      if (rid && (ORE_SPECS[rid] || CROP_SPECS[rid] || NATURAL_LOG_SET.has(rid))) return rid
      if (rid) return rid
    }
  }
  return clean
}

function countInventoryMatching (bot, pred) {
  return listAllBotItems(bot)
    .filter((i) => pred(i))
    .reduce((sum, i) => sum + (i.count || 0), 0)
}

function totalInventoryUnits (bot) {
  return listAllBotItems(bot).reduce((sum, i) => sum + (i.count || 0), 0)
}

function findMatchingBlocks (bot, predicate, maxDistance = 32, maxCount = 64) {
  const origin = bot?.entity?.position
  if (!bot || !origin) return []

  if (typeof bot.findBlocks === 'function') {
    const raw = bot.findBlocks({
      matching: (b) => Boolean(b && predicate(b)),
      maxDistance,
      count: maxCount
    }) || []
    const valid = []
    for (const p of raw) {
      if (!p || p.x == null || p.y == null || p.z == null) continue
      const pos = new Vec3(Math.floor(p.x), Math.floor(p.y), Math.floor(p.z))
      const blk = bot.blockAt(pos, false)
      if (blk && predicate(blk)) valid.push(pos)
    }
    valid.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin))
    return valid.slice(0, maxCount)
  }

  // Fast offline fallback for FakeBot / custom mock worlds without bot.findBlocks
  const seen = new Set()
  const found = []
  const tryCell = (x, y, z) => {
    const key = `${x},${y},${z}`
    if (seen.has(key)) return
    seen.add(key)
    const pos = new Vec3(x, y, z)
    if (pos.distanceTo(origin) > maxDistance) return
    const blk = bot.blockAt(pos, false)
    if (blk && predicate(blk)) found.push(pos)
  }

  if (bot.fw?.set instanceof Map) {
    for (const key of bot.fw.set.keys()) {
      const [xs, ys, zs] = key.split(',')
      tryCell(Number(xs), Number(ys), Number(zs))
    }
  }

  const r = Math.min(Math.ceil(maxDistance), 14)
  const vy = Math.min(Math.ceil(maxDistance), 8)
  const bx = Math.floor(origin.x)
  const by = Math.floor(origin.y)
  const bz = Math.floor(origin.z)
  for (let dx = -r; dx <= r; dx++) {
    for (let dz = -r; dz <= r; dz++) {
      for (let dy = -vy; dy <= vy; dy++) {
        tryCell(bx + dx, by + dy, bz + dz)
      }
    }
  }

  found.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin))
  return found.slice(0, maxCount)
}

// ---------- Tree Felling & Considerate Sapling Replanting ----------

function scanConnectedTree (bot, startPos, logName, opts = {}) {
  const maxLogs = opts.maxTreeLogs ?? 28
  const maxHoriz = opts.maxBranchRadius ?? 3
  const queue = [startPos]
  const visited = new Set([`${startPos.x},${startPos.y},${startPos.z}`])
  const logs = []
  let hasLeaves = false
  let hasSoilStump = false

  while (queue.length > 0 && logs.length < maxLogs) {
    const cur = queue.shift()
    const blk = bot.blockAt(cur, false)
    if (!blk || blk.name !== logName) continue
    logs.push(cur)

    const below = bot.blockAt(cur.offset(0, -1, 0), false)
    if (below && SAPLING_SOIL.has(below.name)) hasSoilStump = true

    for (let dx = -1; dx <= 1; dx++) {
      for (let dy = -1; dy <= 1; dy++) {
        for (let dz = -1; dz <= 1; dz++) {
          if (dx === 0 && dy === 0 && dz === 0) continue
          const nx = cur.x + dx
          const ny = cur.y + dy
          const nz = cur.z + dz
          if (Math.abs(nx - startPos.x) > maxHoriz || Math.abs(nz - startPos.z) > maxHoriz) continue
          const nb = bot.blockAt(new Vec3(nx, ny, nz), false)
          if (!nb) continue
          if (isLeafBlock(nb.name)) {
            hasLeaves = true
            continue
          }
          if (nb.name === logName && ny >= startPos.y - 2) {
            const k = `${nx},${ny},${nz}`
            if (!visited.has(k)) {
              visited.add(k)
              queue.push(new Vec3(nx, ny, nz))
            }
          }
        }
      }
    }
  }

  logs.sort((a, b) => a.y - b.y || (Math.hypot(a.x - startPos.x, a.z - startPos.z) - Math.hypot(b.x - startPos.x, b.z - startPos.z)))
  const stumps = logs.filter((p) => {
    const below = bot.blockAt(p.offset(0, -1, 0), false)
    return Boolean(below && SAPLING_SOIL.has(below.name))
  })

  return { logs, stumps, hasLeaves, hasSoilStump }
}

async function fellTree (ctx, act, startBlockOrPos, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, logsBroken: 0, replanted: false, reason: 'no_bot' }

  const startPos = toBlockVec(startBlockOrPos)
  if (!startPos) return { ok: false, logsBroken: 0, replanted: false, reason: 'invalid_pos' }

  // Walk down to the base of the trunk first if startPos is mid-trunk
  let basePos = startPos.clone()
  const firstBlk = bot.blockAt(basePos, false)
  if (!firstBlk || !NATURAL_LOG_SET.has(firstBlk.name)) {
    return { ok: false, logsBroken: 0, replanted: false, reason: 'not_a_log' }
  }
  const logName = firstBlk.name
  while (true) {
    const down = basePos.offset(0, -1, 0)
    const db = bot.blockAt(down, false)
    if (db && db.name === logName) basePos = down
    else break
  }

  const tree = scanConnectedTree(bot, basePos, logName, opts)
  if (!tree.logs.length) {
    return { ok: false, logsBroken: 0, replanted: false, logName, reason: 'empty_tree' }
  }

  const maxLogsToBreak = opts.maxLogs ?? tree.logs.length
  const baseGroundY = tree.logs[0].y
  let logsBroken = 0

  for (const logPos of tree.logs) {
    act?.check?.()
    if (logsBroken >= maxLogsToBreak) break
    // Only attempt logs within human overhead reach (~5.5 blocks above stump ground)
    if (logPos.y - baseGroundY > 5) continue
    if (!isSafeToDig(ctx, logPos, opts)) continue

    const res = await digBlock(ctx, act, logPos, {
      ...opts,
      collectDrops: false
    })
    if (res.ok && !res.alreadyAir) {
      logsBroken++
      await humanPause(ctx, act, 70, 140, opts)
    }
  }

  // Collect dropped logs, saplings, sticks, and apples around the stump
  await collectDropsNear(ctx, act, basePos.offset(0.5, 0.5, 0.5), {
    ...opts,
    collectRadius: 6.0,
    maxDrops: 10
  })

  // Replant matching sapling on stump dirt/grass/podzol!
  let replanted = false
  const saplingName = LOG_TO_SAPLING[logName]
  const candidateStumps = tree.stumps.length ? tree.stumps : [basePos]
  if (saplingName && opts.replant !== false) {
    for (const stumpPos of candidateStumps) {
      act?.check?.()
      const soil = bot.blockAt(stumpPos.offset(0, -1, 0), false)
      const atStump = bot.blockAt(stumpPos, false)
      if (!soil || !SAPLING_SOIL.has(soil.name)) continue
      if (atStump && !AIR_NAMES.has(atStump.name) && atStump.name !== 'short_grass' && atStump.name !== 'grass') continue

      const hasSapling = countInventoryMatching(bot, (i) => i.name === saplingName) > 0
      if (!hasSapling) break

      const placed = await placeBlockAt(ctx, act, stumpPos, saplingName, {
        ...opts,
        topOnly: true
      })
      if (placed.ok) {
        replanted = true
      }
    }
  }

  return {
    ok: logsBroken > 0,
    logsBroken,
    replanted,
    logName
  }
}

// ---------- Connected Ore Vein Mining ----------

async function mineVein (ctx, act, startBlockOrPos, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, broken: 0, reason: 'no_bot' }

  const startPos = toBlockVec(startBlockOrPos)
  const startBlk = startPos && bot.blockAt(startPos, false)
  if (!startBlk || AIR_NAMES.has(startBlk.name)) {
    return { ok: false, broken: 0, reason: 'no_ore' }
  }

  const allowedNames = opts.oreBlocks
    ? new Set(opts.oreBlocks)
    : new Set([startBlk.name, startBlk.name.startsWith('deepslate_') ? startBlk.name.slice(10) : `deepslate_${startBlk.name}`])

  // Check required harvest tool first!
  const toolCheck = await equipBestToolFor(ctx, startBlk, opts)
  if (!toolCheck.ok) {
    return {
      ok: false,
      broken: 0,
      reason: 'missing_tool',
      neededTool: toolCheck.missingTier
    }
  }

  const maxVein = opts.maxVein ?? 20
  const queue = [startPos]
  const visited = new Set([`${startPos.x},${startPos.y},${startPos.z}`])
  let broken = 0
  let skippedUnsafe = false

  while (queue.length > 0 && broken < maxVein) {
    act?.check?.()
    // Mine nearest queued vein block first
    queue.sort((a, b) => a.distanceTo(bot.entity.position) - b.distanceTo(bot.entity.position))
    const cur = queue.shift()
    const live = bot.blockAt(cur, false)
    if (!live || !allowedNames.has(live.name)) continue

    // Enqueue connected neighbors before digging
    for (let dx = -1; dx <= 1; dx++) {
      for (let dy = -1; dy <= 1; dy++) {
        for (let dz = -1; dz <= 1; dz++) {
          if (Math.abs(dx) + Math.abs(dy) + Math.abs(dz) === 0) continue
          if (Math.abs(dx) + Math.abs(dy) + Math.abs(dz) > 2) continue
          const np = cur.offset(dx, dy, dz)
          const k = `${np.x},${np.y},${np.z}`
          if (visited.has(k)) continue
          const nb = bot.blockAt(np, false)
          if (nb && allowedNames.has(nb.name)) {
            visited.add(k)
            queue.push(np)
          }
        }
      }
    }

    if (!isSafeToDig(ctx, cur, opts)) {
      skippedUnsafe = true
      continue
    }

    const res = await digBlock(ctx, act, cur, { ...opts, collectDrops: false })
    if (!res.ok) {
      if (res.missingTier || res.reason === 'missing_tool' || res.reason === 'tool_low_durability') {
        return {
          ok: broken > 0,
          broken,
          reason: 'missing_tool',
          neededTool: res.missingTier
        }
      }
      continue
    }
    if (!res.alreadyAir) broken++
  }

  if (broken > 0) {
    await collectDropsNear(ctx, act, startPos.offset(0.5, 0.5, 0.5), { ...opts, collectRadius: 5.5 })
  }

  return {
    ok: broken > 0,
    broken,
    reason: broken === 0 && skippedUnsafe ? 'lava_neighbor' : undefined
  }
}

// ---------- Surface, Farm, Sugar Cane & Wool Handlers ----------

function topOfColumn (bot, pos, blockSet) {
  let cur = pos.clone()
  for (let i = 0; i < 16; i++) {
    const up = cur.offset(0, 1, 0)
    const ub = bot.blockAt(up, false)
    if (ub && blockSet.has(ub.name)) cur = up
    else break
  }
  return cur
}

function isCropMature (block, maxAge) {
  if (!block) return false
  const props = typeof block.getProperties === 'function' ? block.getProperties() : block._properties
  if (props && props.age !== undefined) return Number(props.age) === maxAge
  if (typeof block.metadata === 'number') return block.metadata === maxAge
  return false
}

async function gatherSugarCane (ctx, act, count, opts) {
  const bot = ctx.bot
  const beforeInv = countInventoryMatching(bot, (i) => i.name === 'sugar_cane')
  const beforeTotal = totalInventoryUnits(bot)
  const maxDistance = opts.maxDistance ?? 36

  // Find all upper sugar_cane segments (whose block directly below IS sugar_cane!)
  const upperSegments = findMatchingBlocks(
    bot,
    (b) => {
      if (b.name !== 'sugar_cane' || !b.position) return false
      const below = bot.blockAt(b.position.offset(0, -1, 0), false)
      return Boolean(below && below.name === 'sugar_cane')
    },
    maxDistance,
    64
  )

  if (!upperSegments.length) {
    return { ok: false, gathered: 0, item: 'sugar_cane', reason: 'not_found' }
  }

  // Group by (x, z) reed column and break upper segments top-down, NEVER breaking the bottom root!
  const byCol = new Map()
  for (const p of upperSegments) {
    const k = `${p.x},${p.z}`
    if (!byCol.has(k)) byCol.set(k, [])
    byCol.get(k).push(p)
  }
  for (const list of byCol.values()) {
    list.sort((a, b) => b.y - a.y)
  }

  let broken = 0
  for (const segments of byCol.values()) {
    for (const segPos of segments) {
      act?.check?.()
      const curGain = countInventoryMatching(bot, (i) => i.name === 'sugar_cane') - beforeInv
      if ((curGain > 0 ? curGain : broken) >= count) {
        break
      }
      // Double-check root preservation right before digging!
      const live = bot.blockAt(segPos, false)
      const below = bot.blockAt(segPos.offset(0, -1, 0), false)
      if (!live || live.name !== 'sugar_cane' || !below || below.name !== 'sugar_cane') continue

      const res = await digBlock(ctx, act, segPos, { ...opts, allowWater: true })
      if (res.ok && !res.alreadyAir) broken++
    }
    const curGain = countInventoryMatching(bot, (i) => i.name === 'sugar_cane') - beforeInv
    if ((curGain > 0 ? curGain : broken) >= count) break
  }

  const invGain = countInventoryMatching(bot, (i) => i.name === 'sugar_cane') - beforeInv
  const gathered = invGain > 0 ? invGain : broken
  return {
    ok: gathered > 0,
    gathered,
    item: 'sugar_cane',
    reason: gathered > 0 ? undefined : 'not_found'
  }
}

async function gatherCrop (ctx, act, spec, count, opts) {
  const bot = ctx.bot
  const beforeInv = countInventoryMatching(bot, (i) => i.name === spec.item)
  const beforeTotal = totalInventoryUnits(bot)
  const maturePositions = findMatchingBlocks(
    bot,
    (b) => b.name === spec.block && isCropMature(b, spec.maxAge),
    opts.maxDistance ?? 32,
    64
  )

  if (!maturePositions.length) {
    return { ok: false, gathered: 0, item: spec.item, reason: 'no_mature_crops' }
  }

  let broken = 0
  for (const pos of maturePositions) {
    act?.check?.()
    const live = bot.blockAt(pos, false)
    if (!live || live.name !== spec.block || !isCropMature(live, spec.maxAge)) continue

    const res = await digBlock(ctx, act, pos, { ...opts, allowBase: opts.allowBase ?? true })
    if (res.ok && !res.alreadyAir) {
      broken++
      // Replant seed on farmland immediately after harvesting!
      const soil = bot.blockAt(pos.offset(0, -1, 0), false)
      if (soil && (soil.name === 'farmland' || SAPLING_SOIL.has(soil.name))) {
        const hasSeed = countInventoryMatching(bot, (i) => i.name === spec.seed) > 0
        if (hasSeed) {
          await placeBlockAt(ctx, act, pos, spec.seed, { ...opts, topOnly: true })
        }
      }
    }

    const invGain = countInventoryMatching(bot, (i) => i.name === spec.item) - beforeInv
    const eff = invGain > 0 ? invGain : broken
    if (eff >= count) break
  }

  const invGain = countInventoryMatching(bot, (i) => i.name === spec.item) - beforeInv
  const gathered = invGain > 0 ? invGain : broken
  return {
    ok: gathered > 0,
    gathered,
    item: spec.item,
    reason: gathered > 0 ? undefined : 'no_mature_crops'
  }
}

function isUnshearedSheep (e) {
  if (!e || e.isValid === false || e._purSheared) return false
  if (String(e.name || '').toLowerCase() !== 'sheep') return false
  if (e.isSheared === true || e.sheared === true) return false
  if (e.baby === true || e.isBaby === true) return false
  return true
}

async function gatherWool (ctx, act, count, opts) {
  act?.check?.()
  const bot = ctx.bot
  const nav = getNav(ctx)
  const mcData = getMcData(ctx)
  const isWool = (i) => Boolean(i?.name && i.name.endsWith('_wool'))
  const beforeWool = countInventoryMatching(bot, isWool)
  const beforeTotal = totalInventoryUnits(bot)

  const shears = listAllBotItems(bot).find((i) => i.name === 'shears' && !isNearBreak(i, mcData, 2))
  let shearedCount = 0

  if (shears) {
    const sheepList = Object.values(bot.entities || {})
      .filter((e) => isUnshearedSheep(e) && e.position && e.position.distanceTo(bot.entity.position) <= (opts.maxDistance ?? 36))
      .sort((a, b) => a.position.distanceTo(bot.entity.position) - b.position.distanceTo(bot.entity.position))

    for (const sheep of sheepList) {
      act?.check?.()
      const curGain = countInventoryMatching(bot, isWool) - beforeWool
      if (curGain >= count || (!curGain && shearedCount * 2 >= count && totalInventoryUnits(bot) === beforeTotal)) break
      if (isNearBreak(shears, mcData, 2)) break

      if (sheep.position.distanceTo(bot.entity.position) > 2.6 && nav?.goto) {
        try {
          await nav.goto(new GoalNear(sheep.position.x, sheep.position.y + 0.5, sheep.position.z, 2.0), { timeoutMs: 12000 })
        } catch (err) {
          if (err?.cancelled) throw err
          continue
        }
      }

      if (bot.heldItem !== shears && typeof bot.equip === 'function') {
        await bot.equip(shears, 'hand')
      }
      await lookSmoothly(ctx, act, sheep.position.offset(0, 0.9, 0), opts)
      await humanPause(ctx, act, 140, 240, opts)

      if (typeof bot.useOn === 'function') await bot.useOn(sheep)
      else if (typeof bot.activateEntity === 'function') await bot.activateEntity(sheep)

      sheep._purSheared = true
      shearedCount++
      await collectDropsNear(ctx, act, sheep.position, { ...opts, collectRadius: 4.5 })
    }
  }

  let invGain = countInventoryMatching(bot, isWool) - beforeWool
  let gathered = invGain > 0 ? invGain : shearedCount

  if (gathered < count) {
    const combat = getCombat(ctx)
    if (combat?.hunt) {
      const huntRes = await combat.hunt('wool', count - gathered, { ...opts, act })
      const afterGain = countInventoryMatching(bot, isWool) - beforeWool
      gathered = Math.max(gathered + (huntRes?.gained || 0), afterGain)
      const matchedWool = listAllBotItems(bot).find(isWool)?.name || 'white_wool'
      return {
        ok: gathered > 0 || Boolean(huntRes?.ok),
        gathered,
        item: matchedWool,
        reason: gathered > 0 || huntRes?.ok ? undefined : (huntRes?.reason || 'no_sheep')
      }
    }
    if (!shears) {
      return { ok: false, gathered, item: 'white_wool', reason: 'no_combat_or_shears' }
    }
  }

  const matchedWool = listAllBotItems(bot).find(isWool)?.name || 'white_wool'
  return {
    ok: gathered > 0,
    gathered,
    item: matchedWool,
    reason: gathered > 0 ? undefined : 'no_sheep'
  }
}

// ---------- Main Entry: gatherResource ----------

async function gatherResource (ctx, act, resourceKey, count = 1, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) {
    return { ok: false, gathered: 0, item: String(resourceKey || ''), reason: 'no_bot' }
  }

  const wantCount = Math.max(1, Number(count) || 1)
  const norm = normalizeResourceKey(ctx, resourceKey)
  const maxDistance = opts.maxDistance ?? 40

  // 1. Trees / Logs
  if (norm === 'log' || NATURAL_LOG_SET.has(norm)) {
    const specificLog = NATURAL_LOG_SET.has(norm) ? norm : null
    const isWantedLog = (name) => specificLog ? name === specificLog : NATURAL_LOG_SET.has(name)
    const beforeLogs = countInventoryMatching(bot, (i) => isWantedLog(i.name))
    const beforeTotal = totalInventoryUnits(bot)
    let totalBroken = 0
    let lastLogName = specificLog || 'oak_log'
    const visitedTrees = new Set()

    for (let treeIdx = 0; treeIdx < 12; treeIdx++) {
      act?.check?.()
      const candidates = findMatchingBlocks(
        bot,
        (b) => isWantedLog(b.name) && isSafeToDig(ctx, b.position, opts),
        maxDistance,
        48
      ).filter((p) => !visitedTrees.has(`${p.x},${p.z}`))

      if (!candidates.length) break

      // Prefer natural trees standing on soil or bearing leaves
      let chosen = candidates[0]
      for (const c of candidates) {
        const blk = bot.blockAt(c, false)
        const scan = blk ? scanConnectedTree(bot, c, blk.name, opts) : null
        if (scan && (scan.hasLeaves || scan.hasSoilStump)) {
          chosen = c
          break
        }
      }

      visitedTrees.add(`${chosen.x},${chosen.z}`)
      const chosenBlk = bot.blockAt(chosen, false)
      if (chosenBlk) lastLogName = chosenBlk.name

      const res = await fellTree(ctx, act, chosen, opts)
      totalBroken += res.logsBroken || 0

      const invGain = countInventoryMatching(bot, (i) => isWantedLog(i.name)) - beforeLogs
      const eff = invGain > 0 ? invGain : totalBroken
      if (eff >= wantCount) break
    }

    const invGain = countInventoryMatching(bot, (i) => isWantedLog(i.name)) - beforeLogs
    const gathered = invGain > 0 ? invGain : totalBroken
    return {
      ok: gathered > 0,
      gathered,
      item: lastLogName,
      reason: gathered > 0 ? undefined : 'not_found'
    }
  }

  // 2. Stone & Ores (with strict pickaxe tier check!)
  if (ORE_SPECS[norm]) {
    const spec = ORE_SPECS[norm]
    const mcData = getMcData(ctx)
    const repBlock = mcData.blocksByName?.[spec.representative] || { name: spec.representative }
    const tierCheck = await equipBestToolFor(ctx, repBlock, opts)
    if (!tierCheck.ok) {
      return {
        ok: false,
        gathered: 0,
        item: spec.item,
        reason: 'missing_tool',
        neededTool: tierCheck.missingTier || spec.neededTool
      }
    }

    const blockSet = new Set(spec.blocks)
    const beforeCount = countInventoryMatching(bot, (i) => i.name === spec.item || (norm === 'stone' && i.name === 'stone'))
    const beforeTotal = totalInventoryUnits(bot)
    let totalBroken = 0
    const tried = new Set()

    const maxLoops = Math.max(16, wantCount * 4)
    for (let step = 0; step < maxLoops; step++) {
      act?.check?.()
      const candidates = findMatchingBlocks(
        bot,
        (b) => blockSet.has(b.name) && b.position && !tried.has(`${b.position.x},${b.position.y},${b.position.z}`) && isSafeToDig(ctx, b.position, opts),
        maxDistance,
        48
      )
      if (!candidates.length) break
      const targetPos = candidates[0]
      tried.add(`${targetPos.x},${targetPos.y},${targetPos.z}`)

      if (spec.vein) {
        const veinRes = await mineVein(ctx, act, targetPos, { ...opts, oreBlocks: spec.blocks })
        if (!veinRes.ok && veinRes.reason === 'missing_tool') {
          const invGain = countInventoryMatching(bot, (i) => i.name === spec.item) - beforeCount
          return {
            ok: false,
            gathered: Math.max(0, invGain),
            item: spec.item,
            reason: 'missing_tool',
            neededTool: veinRes.neededTool || spec.neededTool
          }
        }
        totalBroken += veinRes.broken || 0
      } else {
        const digRes = await digBlock(ctx, act, targetPos, opts)
        if (!digRes.ok) {
          if (digRes.missingTier || digRes.reason === 'missing_tool' || digRes.reason === 'tool_low_durability') {
            const invGain = countInventoryMatching(bot, (i) => i.name === spec.item) - beforeCount
            return {
              ok: false,
              gathered: Math.max(0, invGain),
              item: spec.item,
              reason: 'missing_tool',
              neededTool: digRes.missingTier || spec.neededTool
            }
          }
          continue
        }
        if (!digRes.alreadyAir) totalBroken++
      }

      const invGain = countInventoryMatching(bot, (i) => i.name === spec.item || (norm === 'stone' && i.name === 'stone')) - beforeCount
      const eff = invGain > 0 ? invGain : totalBroken
      if (eff >= wantCount) break
    }

    const invGain = countInventoryMatching(bot, (i) => i.name === spec.item || (norm === 'stone' && i.name === 'stone')) - beforeCount
    const gathered = invGain > 0 ? invGain : totalBroken
    return {
      ok: gathered > 0,
      gathered,
      item: spec.item,
      reason: gathered > 0 ? undefined : 'not_found'
    }
  }

  // 3. Flint (mine gravel repeatedly until flint actually drops!)
  if (norm === 'flint') {
    const beforeFlint = countInventoryMatching(bot, (i) => i.name === 'flint')
    const gravelSet = new Set(['gravel'])
    const maxAttempts = opts.maxGravelAttempts ?? Math.max(24, wantCount * 18)

    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      act?.check?.()
      const gained = countInventoryMatching(bot, (i) => i.name === 'flint') - beforeFlint
      if (gained >= wantCount) break

      const candidates = findMatchingBlocks(bot, (b) => b.name === 'gravel', maxDistance, 32)
      if (!candidates.length) {
        // If we picked up gravel blocks earlier and none remain in world, can place & re-mine gravel!
        const hasGravelItem = countInventoryMatching(bot, (i) => i.name === 'gravel') > 0
        if (!hasGravelItem) break
        const placePos = bot.entity.position.floored().offset(1, 0, 0)
        const placed = await placeBlockAt(ctx, act, placePos, 'gravel', opts)
        if (!placed.ok) break
        await digBlock(ctx, act, placePos, opts)
        continue
      }

      const topPos = topOfColumn(bot, candidates[0], gravelSet)
      if (!isSafeToDig(ctx, topPos, opts)) continue
      await digBlock(ctx, act, topPos, opts)
    }

    const gathered = Math.max(0, countInventoryMatching(bot, (i) => i.name === 'flint') - beforeFlint)
    return {
      ok: gathered >= wantCount || gathered > 0,
      gathered,
      item: 'flint',
      reason: gathered > 0 ? undefined : 'not_found'
    }
  }

  // 4. Sugar cane (upper segments only, leaving bottom root intact!)
  if (norm === 'sugar_cane') {
    return gatherSugarCane(ctx, act, wantCount, opts)
  }

  // 5. Mature crops + seed replanting
  if (CROP_SPECS[norm]) {
    return gatherCrop(ctx, act, CROP_SPECS[norm], wantCount, opts)
  }

  // 6. Wool (shears on sheep if owned, otherwise combat.hunt)
  if (norm === 'wool') {
    return gatherWool(ctx, act, wantCount, opts)
  }

  // 7. Surface blocks: dirt, sand, gravel, clay_ball, or generic diggable block name
  const surfaceMap = {
    dirt: { blocks: ['dirt', 'grass_block', 'coarse_dirt', 'podzol', 'rooted_dirt'], item: 'dirt', columnTop: false, allowWater: false },
    sand: { blocks: ['sand', 'red_sand'], item: 'sand', columnTop: true, allowWater: false },
    gravel: { blocks: ['gravel'], item: 'gravel', columnTop: true, allowWater: false },
    clay_ball: { blocks: ['clay'], item: 'clay_ball', columnTop: false, allowWater: true }
  }

  const surf = surfaceMap[norm] || {
    blocks: [norm],
    item: norm,
    columnTop: false,
    allowWater: false
  }

  const mcData = getMcData(ctx)
  const repBlk = mcData.blocksByName?.[surf.blocks[0]]
  if (!repBlk) {
    return { ok: false, gathered: 0, item: surf.item, reason: 'unknown_resource' }
  }
  const toolPre = await equipBestToolFor(ctx, repBlk, opts)
  if (!toolPre.ok) {
    return {
      ok: false,
      gathered: 0,
      item: surf.item,
      reason: 'missing_tool',
      neededTool: toolPre.missingTier || undefined
    }
  }

  const surfSet = new Set(surf.blocks)
  const beforeInv = countInventoryMatching(bot, (i) => i.name === surf.item)
  const beforeTotal = totalInventoryUnits(bot)
  const skipped = new Set()
  let broken = 0

  for (let i = 0; i < Math.max(16, wantCount * 3); i++) {
    act?.check?.()
    const list = findMatchingBlocks(
      bot,
      (b) => surfSet.has(b.name) && b.position && !skipped.has(`${b.position.x},${b.position.y},${b.position.z}`),
      maxDistance,
      48
    )
    if (!list.length) break

    const candidate = surf.columnTop ? topOfColumn(bot, list[0], surfSet) : list[0]
    const key = `${candidate.x},${candidate.y},${candidate.z}`
    skipped.add(key)

    const digOpts = { ...opts, allowWater: surf.allowWater || opts.allowWater, forbidUnderfoot: true }
    if (!isSafeToDig(ctx, candidate, digOpts)) continue

    const res = await digBlock(ctx, act, candidate, digOpts)
    if (res.ok && !res.alreadyAir) broken++

    const invGain = countInventoryMatching(bot, (it) => it.name === surf.item) - beforeInv
    const eff = invGain > 0 ? invGain : broken
    if (eff >= wantCount) break
  }

  const invGain = countInventoryMatching(bot, (it) => it.name === surf.item) - beforeInv
  const gathered = invGain > 0 ? invGain : broken
  return {
    ok: gathered > 0,
    gathered,
    item: surf.item,
    reason: gathered > 0 ? undefined : 'not_found'
  }
}

module.exports = {
  gatherResource,
  fellTree,
  mineVein,
  NATURAL_LOGS,
  LOG_TO_SAPLING,
  ORE_SPECS,
  CROP_SPECS,
  findMatchingBlocks,
  countInventoryMatching
}
