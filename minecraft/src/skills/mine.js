'use strict'

const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear } = require('../nav/goals')
const {
  equipBestToolFor,
  checkDigSafety,
  isSafeToDig,
  digBlock,
  placeBlockAt,
  isNearBreak,
  isSolidSupport,
  isReplaceable,
  getMcData,
  getNav,
  humanPause,
  listAllBotItems,
  AIR_NAMES,
  LAVA_NAMES,
  WATER_NAMES
} = require('./dig')
const { mineVein, countInventoryMatching } = require('./gather')

function makeProfile (y, blocks, item, neededTool) {
  return {
    y,
    targetY: y,
    blocks,
    item,
    neededTool,
    valueOf () { return y }
  }
}

// Minecraft 1.21.1 optimal ore distribution Y-levels
const ORE_PROFILES = {
  coal: makeProfile(48, ['coal_ore', 'deepslate_coal_ore'], 'coal', 'wooden_pickaxe'),
  copper: makeProfile(48, ['copper_ore', 'deepslate_copper_ore'], 'raw_copper', 'stone_pickaxe'),
  iron: makeProfile(16, ['iron_ore', 'deepslate_iron_ore'], 'raw_iron', 'stone_pickaxe'),
  lapis: makeProfile(0, ['lapis_ore', 'deepslate_lapis_ore'], 'lapis_lazuli', 'stone_pickaxe'),
  gold: makeProfile(-16, ['gold_ore', 'deepslate_gold_ore'], 'raw_gold', 'iron_pickaxe'),
  redstone: makeProfile(-54, ['redstone_ore', 'deepslate_redstone_ore'], 'redstone', 'iron_pickaxe'),
  diamond: makeProfile(-54, ['diamond_ore', 'deepslate_diamond_ore'], 'diamond', 'iron_pickaxe'),
  emerald: makeProfile(32, ['emerald_ore', 'deepslate_emerald_ore'], 'emerald', 'iron_pickaxe')
}

const ORE_ALIASES = new Map([
  ['coal', 'coal'], ['coal_ore', 'coal'], ['уголь', 'coal'], ['угля', 'coal'],
  ['copper', 'copper'], ['raw_copper', 'copper'], ['copper_ore', 'copper'], ['медь', 'copper'], ['меди', 'copper'],
  ['iron', 'iron'], ['raw_iron', 'iron'], ['iron_ore', 'iron'], ['железо', 'iron'], ['железа', 'iron'],
  ['lapis', 'lapis'], ['lapis_lazuli', 'lapis'], ['lapis_ore', 'lapis'], ['лазурит', 'lapis'],
  ['gold', 'gold'], ['raw_gold', 'gold'], ['gold_ore', 'gold'], ['золото', 'gold'], ['золота', 'gold'],
  ['redstone', 'redstone'], ['redstone_ore', 'redstone'], ['редстоун', 'redstone'],
  ['diamond', 'diamond'], ['diamonds', 'diamond'], ['diamond_ore', 'diamond'], ['алмаз', 'diamond'], ['алмазы', 'diamond'], ['алмазов', 'diamond'],
  ['emerald', 'emerald'], ['emerald_ore', 'emerald'], ['изумруд', 'emerald'], ['изумруды', 'emerald']
])

const THROWAWAY_FLOOR_BLOCKS = [
  'cobblestone', 'cobbled_deepslate', 'dirt', 'stone', 'andesite', 'diorite', 'granite', 'tuff', 'netherrack'
]

const TORCH_BLOCK_NAMES = new Set(['torch', 'wall_torch', 'soul_torch', 'soul_wall_torch', 'lantern', 'soul_lantern'])

function resolveOreProfile (targetOre) {
  const clean = String(targetOre || 'iron').trim().toLowerCase().replace(/^minecraft:/, '')
  const key = ORE_ALIASES.get(clean) || clean
  return ORE_PROFILES[key] || ORE_PROFILES.iron
}

function cardinalFromBot (bot, dirVec) {
  if (dirVec && (dirVec.x || dirVec.z)) {
    if (Math.abs(dirVec.x) >= Math.abs(dirVec.z)) return { dx: Math.sign(dirVec.x), dz: 0 }
    return { dx: 0, dz: Math.sign(dirVec.z) }
  }
  const yaw = bot?.entity?.yaw || 0
  const fx = -Math.sin(yaw)
  const fz = -Math.cos(yaw)
  if (Math.abs(fx) >= Math.abs(fz)) return { dx: fx >= 0 ? 1 : -1, dz: 0 }
  return { dx: 0, dz: fz >= 0 ? 1 : -1 }
}

function hasUsablePickaxe (ctx, opts = {}) {
  const bot = ctx?.bot
  const mcData = getMcData(ctx)
  const floor = opts.durabilityFloor ?? 2
  return listAllBotItems(bot).some((it) => it.name?.endsWith('_pickaxe') && !isNearBreak(it, mcData, floor))
}

function hasInventoryRoom (bot, targetItemName) {
  const items = bot?.inventory?.items?.() || []
  const maxSlots = 36
  if (items.length < maxSlots) return true
  return items.some((i) => i.name === targetItemName && i.count < (i.stackSize || 64))
}

function hasLavaOrHazardAtOrAdjacent (bot, pos) {
  const b = bot.blockAt(pos, false)
  if (!b) return false
  if (LAVA_NAMES.has(b.name) || b.name === 'bedrock' || b.name === 'void_air') return true
  const dirs = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]
  for (const [ox, oy, oz] of dirs) {
    const nb = bot.blockAt(pos.offset(ox, oy, oz), false)
    if (nb && LAVA_NAMES.has(nb.name)) return true
  }
  return false
}

function hasNearbyTorch (bot, pos, radius = 7) {
  for (let dx = -radius; dx <= radius; dx++) {
    for (let dy = -3; dy <= 3; dy++) {
      for (let dz = -radius; dz <= radius; dz++) {
        if (Math.abs(dx) + Math.abs(dz) > radius + 1) continue
        const b = bot.blockAt(pos.offset(dx, dy, dz), false)
        if (b && TORCH_BLOCK_NAMES.has(b.name)) return true
      }
    }
  }
  return false
}

function shouldPlaceTorchHere (bot, pos, stepsSinceTorch, interval = 9) {
  if (stepsSinceTorch >= interval) return true
  const at = bot.blockAt(pos, false)
  if (at && typeof at.light === 'number' && at.light < 8 && !hasNearbyTorch(bot, pos, 7)) {
    return true
  }
  return false
}

async function tryPlaceTunnelTorch (ctx, act, feetPos, prevPos, opts) {
  const bot = ctx.bot
  const hasTorch = countInventoryMatching(bot, (i) => i.name === 'torch' || i.name === 'soul_torch') > 0
  if (!hasTorch) return false
  const torchItem = countInventoryMatching(bot, (i) => i.name === 'torch') > 0 ? 'torch' : 'soul_torch'

  // Prefer previous tunnel cell behind Pur (never overlaps bot body!), then adjacent tunnel cells
  const candidates = []
  if (prevPos && !prevPos.equals(feetPos)) {
    candidates.push(prevPos.offset(0, 1, 0), prevPos)
  }
  candidates.push(feetPos.offset(0, 1, 0), feetPos)

  for (const spot of candidates) {
    const cur = bot.blockAt(spot, false)
    if (!isReplaceable(cur)) continue
    const placed = await placeBlockAt(ctx, act, spot, torchItem, {
      ...opts,
      allowOverlap: true
    })
    if (placed.ok) return true
  }
  return false
}

async function extractNearbyOres (ctx, act, centerPos, targetBlockSet, opts) {
  const bot = ctx.bot
  let brokenTotal = 0
  for (let dx = -2; dx <= 2; dx++) {
    for (let dy = -1; dy <= 2; dy++) {
      for (let dz = -2; dz <= 2; dz++) {
        act?.check?.()
        const p = centerPos.offset(dx, dy, dz)
        const b = bot.blockAt(p, false)
        if (!b || !targetBlockSet.has(b.name)) continue
        if (!isSafeToDig(ctx, p, opts)) continue
        const vRes = await mineVein(ctx, act, p, { ...opts, oreBlocks: [...targetBlockSet] })
        if (vRes.ok) brokenTotal += vRes.broken || 0
      }
    }
  }
  return brokenTotal
}

async function advanceStep (ctx, act, nextCell, opts) {
  act?.check?.()
  const nav = getNav(ctx)
  if (nav?.goto) {
    try {
      await nav.goto(new GoalBlock(nextCell.x, nextCell.y, nextCell.z), {
        timeoutMs: opts.stepTimeoutMs ?? 8000
      })
    } catch (err) {
      if (err?.cancelled) throw err
    }
  }
  await humanPause(ctx, act, 50, 110, opts)
}

async function mineSession (ctx, act, sessionOpts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) {
    return { ok: false, gathered: 0, item: 'raw_iron', torchesPlaced: 0, steps: 0, returned: false, reason: 'no_bot' }
  }

  const {
    targetOre = 'iron',
    count = 8,
    maxSteps = 60,
    returnToStart = true
  } = sessionOpts

  const wantCount = Math.max(1, Number(count) || 8)
  const profile = resolveOreProfile(targetOre)
  const mcData = getMcData(ctx)

  // Verify minimum pickaxe tier for the target ore upfront
  const repOre = mcData.blocksByName?.[profile.blocks[0]] || { name: profile.blocks[0] }
  const tierCheck = await equipBestToolFor(ctx, repOre, sessionOpts)
  if (!tierCheck.ok) {
    return {
      ok: false,
      gathered: 0,
      item: profile.item,
      torchesPlaced: 0,
      steps: 0,
      returned: true,
      reason: 'missing_tool',
      neededTool: tierCheck.missingTier || profile.neededTool
    }
  }

  const startPos = bot.entity.position.floored()
  const { dx, dz } = cardinalFromBot(bot, sessionOpts.dirVec)
  const targetY = sessionOpts.targetY ?? profile.y
  const targetBlockSet = new Set(profile.blocks)
  const beforeOre = countInventoryMatching(bot, (i) => i.name === profile.item)
  const beforeTotal = listAllBotItems(bot).reduce((s, i) => s + (i.count || 0), 0)

  let cur = startPos.clone()
  let steps = 0
  let stepsSinceTorch = 0
  let torchesPlaced = 0
  let veinBlocksBroken = 0
  let stopReason = null
  const breadcrumbs = [startPos.clone()]

  // Extract any exposed target ore right at the start before digging tunnel
  veinBlocksBroken += await extractNearbyOres(ctx, act, cur, targetBlockSet, sessionOpts)

  while (steps < maxSteps) {
    act?.check?.()

    const invGain = countInventoryMatching(bot, (i) => i.name === profile.item) - beforeOre
    const currentGathered = invGain > 0 ? invGain : veinBlocksBroken
    if (currentGathered >= wantCount) break

    if (!hasUsablePickaxe(ctx, sessionOpts)) {
      stopReason = 'low_durability'
      break
    }
    if (!hasInventoryRoom(bot, profile.item)) {
      stopReason = 'inventory_full'
      break
    }

    const descending = cur.y > targetY && cur.y - 1 > -62
    const ascending = cur.y < targetY && cur.y + 1 < 318
    const nx = cur.x + dx
    const nz = cur.z + dz
    let ny = cur.y
    let cellsToClear = []

    if (descending) {
      ny = cur.y - 1
      const floorBelow = bot.blockAt(new Vec3(nx, ny - 1, nz), false)
      // If bedrock at floor or below, level out into horizontal branch tunnel at cur.y!
      if (!floorBelow || floorBelow.name === 'bedrock' || floorBelow.name === 'void_air') {
        ny = cur.y
        cellsToClear = [new Vec3(nx, ny + 1, nz), new Vec3(nx, ny, nz)]
      } else {
        // 1x3 human staircase: clear upper headroom, middle, and lower step
        cellsToClear = [
          new Vec3(nx, cur.y + 1, nz),
          new Vec3(nx, cur.y, nz),
          new Vec3(nx, ny, nz)
        ]
      }
    } else if (ascending) {
      ny = cur.y + 1
      // 1x3 ascending staircase: clear overhead above cur, head at ny+1, feet at ny
      cellsToClear = [
        new Vec3(cur.x, cur.y + 2, cur.z),
        new Vec3(nx, ny + 1, nz),
        new Vec3(nx, ny, nz)
      ]
    } else {
      // 1x2 horizontal branch tunnel
      ny = cur.y
      cellsToClear = [
        new Vec3(nx, ny + 1, nz),
        new Vec3(nx, ny, nz)
      ]
    }

    // Safety scan on all cells to dig AND new floor block before breaking anything!
    const nextFloorPos = new Vec3(nx, ny - 1, nz)
    const nextFloor = bot.blockAt(nextFloorPos, false)
    if (!nextFloor || LAVA_NAMES.has(nextFloor.name) || nextFloor.name === 'void_air') {
      stopReason = 'hazard_ahead'
      break
    }

    let unsafeStep = false
    for (const cPos of cellsToClear) {
      if (hasLavaOrHazardAtOrAdjacent(bot, cPos)) {
        unsafeStep = true
        break
      }
      const b = bot.blockAt(cPos, false)
      if (b && !AIR_NAMES.has(b.name)) {
        const safety = checkDigSafety(ctx, cPos, sessionOpts)
        if (!safety.safe) {
          unsafeStep = true
          break
        }
        if (WATER_NAMES.has(b.name)) {
          unsafeStep = true
          break
        }
      }
    }
    if (unsafeStep) {
      stopReason = 'hazard_ahead'
      break
    }

    // Dig cells top-down
    let digFailed = false
    for (const cPos of cellsToClear) {
      act?.check?.()
      const b = bot.blockAt(cPos, false)
      if (!b || AIR_NAMES.has(b.name)) continue
      if (targetBlockSet.has(b.name)) veinBlocksBroken++
      const res = await digBlock(ctx, act, cPos, { ...sessionOpts, collectDrops: false })
      if (!res.ok) {
        stopReason = res.reason || 'dig_failed'
        digFailed = true
        break
      }
    }
    if (digFailed) break

    // Ensure solid floor under (nx, ny, nz); bridge single-block air gap if we carry cobble/dirt
    const floorNow = bot.blockAt(nextFloorPos, false)
    if (!isSolidSupport(floorNow)) {
      const placedFloor = await placeBlockAt(ctx, act, nextFloorPos, THROWAWAY_FLOOR_BLOCKS, sessionOpts)
      if (!placedFloor.ok) {
        stopReason = 'drop_ahead'
        break
      }
    }

    const nextCell = new Vec3(nx, ny, nz)
    await advanceStep(ctx, act, nextCell, sessionOpts)
    cur = nextCell
    breadcrumbs.push(cur.clone())
    steps++
    stepsSinceTorch++

    // Extract any exposed target ore veins along walls/ceiling/floor
    veinBlocksBroken += await extractNearbyOres(ctx, act, cur, targetBlockSet, sessionOpts)

    // Place torch every ~9 blocks or when tunnel light < 8
    const torchInterval = sessionOpts.torchInterval ?? 9
    if (shouldPlaceTorchHere(bot, cur, stepsSinceTorch, torchInterval)) {
      const prevCell = breadcrumbs.length >= 2 ? breadcrumbs[breadcrumbs.length - 2] : null
      const lit = await tryPlaceTunnelTorch(ctx, act, cur, prevCell, sessionOpts)
      if (lit) {
        torchesPlaced++
        stepsSinceTorch = 0
      }
    }
  }

  // Navigate back to tunnel entrance if returnToStart
  let returned = !returnToStart
  if (returnToStart) {
    act?.check?.()
    const nav = getNav(ctx)
    if (cur.equals(startPos)) {
      returned = true
    } else if (nav?.goto) {
      try {
        await nav.goto(new GoalNear(startPos.x, startPos.y, startPos.z, 1.5), {
          timeoutMs: sessionOpts.returnTimeoutMs ?? 40000
        })
        returned = true
      } catch (err) {
        if (err?.cancelled) throw err
        // Try stepping back via breadcrumbs if single long plan failed
        try {
          for (let i = breadcrumbs.length - 2; i >= 0; i -= 4) {
            act?.check?.()
            const wp = breadcrumbs[i]
            await nav.goto(new GoalNear(wp.x, wp.y, wp.z, 1.8), { timeoutMs: 8000 })
          }
          await nav.goto(new GoalNear(startPos.x, startPos.y, startPos.z, 1.8), { timeoutMs: 8000 })
          returned = true
        } catch (err2) {
          if (err2?.cancelled) throw err2
        }
      }
    }
  }

  const finalGain = countInventoryMatching(bot, (i) => i.name === profile.item) - beforeOre
  const gathered = finalGain > 0 ? finalGain : veinBlocksBroken

  return {
    ok: gathered > 0 || (steps > 0 && !stopReason),
    gathered,
    item: profile.item,
    torchesPlaced,
    steps,
    returned,
    reason: stopReason || undefined
  }
}

module.exports = {
  ORE_PROFILES,
  mineSession
}
