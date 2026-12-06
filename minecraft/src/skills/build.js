'use strict'

const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear } = require('../nav/goals')
const {
  isSafeToDig,
  digBlock,
  placeBlockAt,
  isSolidSupport,
  isReplaceable,
  getNav,
  getMemory,
  getDimension,
  humanPause,
  lookSmoothly,
  listAllBotItems,
  AIR_NAMES
} = require('./dig')

const STRUCTURAL_BLOCKS = new Set([
  'cobblestone',
  'cobbled_deepslate',
  'dirt',
  'coarse_dirt',
  'stone',
  'deepslate',
  'andesite',
  'diorite',
  'granite',
  'tuff',
  'sandstone',
  'red_sandstone',
  'stone_bricks',
  'bricks',
  'mud_bricks',
  'netherrack',
  'blackstone'
])

function isBuildMaterial (item) {
  if (!item || !item.name || item.count <= 0) return false
  if (STRUCTURAL_BLOCKS.has(item.name)) return true
  if (item.name.endsWith('_planks') || item.name.endsWith('_bricks')) return true
  return false
}

function countBuildMaterials (bot) {
  return listAllBotItems(bot)
    .filter(isBuildMaterial)
    .reduce((s, i) => s + (i.count || 0), 0)
}

function isWoodenDoorItem (item) {
  return Boolean(item?.name && item.name.endsWith('_door') && item.name !== 'iron_door' && item.count > 0)
}

function isTorchLikeItem (item) {
  return Boolean(item?.name && ['torch', 'soul_torch', 'lantern', 'soul_lantern'].includes(item.name) && item.count > 0)
}

function cardinalDirection (bot, dirVec) {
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

function botOverlaps (botPos, cellPos) {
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

function clearMovementControls (bot) {
  if (!bot || typeof bot.setControlState !== 'function') return
  for (const k of ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']) {
    try { bot.setControlState(k, false) } catch (_) {}
  }
}

// ---------- 1. Emergency 5x5 Shelter (3x3 interior, 3 high) ----------

async function buildShelter (ctx, act, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  if (!bot || !bot.entity) {
    return { ok: false, placed: 0, doorPlaced: false, torchPlaced: false, reason: 'no_bot' }
  }

  const available = countBuildMaterials(bot)
  if (available <= 0) {
    return { ok: false, placed: 0, doorPlaced: false, torchPlaced: false, reason: 'missing_blocks' }
  }

  const center = opts.center
    ? new Vec3(Math.floor(opts.center.x), Math.floor(opts.center.y), Math.floor(opts.center.z))
    : bot.entity.position.floored()

  const { dx: fdx, dz: fdz } = cardinalDirection(bot, opts.dirVec)
  const doorX = center.x + fdx * 2
  const doorZ = center.z + fdz * 2

  let placed = 0

  // Move to center interior first if outside
  if (nav?.goto && bot.entity.position.distanceTo(center.offset(0.5, 0, 0.5)) > 1.6) {
    try {
      await nav.goto(new GoalNear(center.x, center.y, center.z, 1.0), { timeoutMs: 10000 })
    } catch (err) {
      if (err?.cancelled) throw err
    }
  }

  // Ensure solid floor under 5x5 footprint
  for (let ox = -2; ox <= 2; ox++) {
    for (let oz = -2; oz <= 2; oz++) {
      act?.check?.()
      if (countBuildMaterials(bot) <= 0) break
      const fp = new Vec3(center.x + ox, center.y - 1, center.z + oz)
      const fb = bot.blockAt(fp, false)
      if (!isSolidSupport(fb) && isReplaceable(fb)) {
        const res = await placeBlockAt(ctx, act, fp, isBuildMaterial, opts)
        if (res.ok && !res.alreadyPlaced) placed++
      }
    }
  }

  // Build 5x5 perimeter walls (3 blocks high: dy = 0, 1, 2), leaving 1x2 doorway at (doorX, center.y..center.y+1, doorZ)
  for (let dy = 0; dy < 3; dy++) {
    for (let ox = -2; ox <= 2; ox++) {
      for (let oz = -2; oz <= 2; oz++) {
        act?.check?.()
        if (Math.abs(ox) !== 2 && Math.abs(oz) !== 2) continue
        const wx = center.x + ox
        const wy = center.y + dy
        const wz = center.z + oz
        if (wx === doorX && wz === doorZ && dy < 2) continue
        if (countBuildMaterials(bot) <= 0) break

        const wp = new Vec3(wx, wy, wz)
        const cur = bot.blockAt(wp, false)
        if (!isReplaceable(cur)) continue

        const res = await placeBlockAt(ctx, act, wp, isBuildMaterial, opts)
        if (res.ok && !res.alreadyPlaced) placed++
      }
    }
  }

  // Build roof at dy = 3 across 5x5 (perimeter first so center ceiling tiles have adjacent reference blocks!)
  const roofOffsets = []
  for (let ox = -2; ox <= 2; ox++) {
    for (let oz = -2; oz <= 2; oz++) {
      roofOffsets.push([ox, oz, Math.max(Math.abs(ox), Math.abs(oz))])
    }
  }
  // Ring 2 sits on top of dy=2 walls -> Ring 1 attaches to Ring 2 -> Center (0,0) attaches to Ring 1
  roofOffsets.sort((a, b) => b[2] - a[2])

  for (const [ox, oz] of roofOffsets) {
    act?.check?.()
    if (countBuildMaterials(bot) <= 0) break
    const rp = new Vec3(center.x + ox, center.y + 3, center.z + oz)
    const cur = bot.blockAt(rp, false)
    if (!isReplaceable(cur)) continue
    const res = await placeBlockAt(ctx, act, rp, isBuildMaterial, opts)
    if (res.ok && !res.alreadyPlaced) placed++
  }

  // Place door in doorway if owned; else optionally plug entry if opts.plugEntry === true
  let doorPlaced = false
  const doorPos = new Vec3(doorX, center.y, doorZ)
  const doorItem = listAllBotItems(bot).find(isWoodenDoorItem)
  if (doorItem) {
    const dRes = await placeBlockAt(ctx, act, doorPos, doorItem.name, { ...opts, topOnly: true })
    if (dRes.ok) {
      doorPlaced = true
      placed++
    }
  } else if (opts.plugEntry && countBuildMaterials(bot) >= 2) {
    for (const dy of [0, 1]) {
      const pRes = await placeBlockAt(ctx, act, new Vec3(doorX, center.y + dy, doorZ), isBuildMaterial, opts)
      if (pRes.ok && !pRes.alreadyPlaced) placed++
    }
  }

  // Place interior torch if owned
  let torchPlaced = false
  const torchItem = listAllBotItems(bot).find(isTorchLikeItem)
  if (torchItem) {
    const torchCandidates = [
      new Vec3(center.x - fdx, center.y + 1, center.z - fdz),
      new Vec3(center.x + 1, center.y, center.z),
      new Vec3(center.x - 1, center.y, center.z),
      new Vec3(center.x, center.y, center.z)
    ]
    for (const tp of torchCandidates) {
      if (!isReplaceable(bot.blockAt(tp, false))) continue
      const tRes = await placeBlockAt(ctx, act, tp, torchItem.name, { ...opts, allowOverlap: true })
      if (tRes.ok) {
        torchPlaced = true
        break
      }
    }
  }

  return {
    ok: placed > 0,
    placed,
    doorPlaced,
    torchPlaced,
    center
  }
}

// ---------- 2. Sneak Bridge Across Gaps / Water / Ravines ----------

async function buildBridge (ctx, act, length = 4, dirVec = null, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  if (!bot || !bot.entity) return { ok: false, placed: 0, reason: 'no_bot' }

  const stepsWanted = Math.max(1, Number(length) || 4)
  if (countBuildMaterials(bot) <= 0) {
    return { ok: false, placed: 0, reason: 'missing_blocks' }
  }

  const { dx, dz } = cardinalDirection(bot, dirVec)
  const floorY = Math.floor(bot.entity.position.y - 0.05)
  let curX = Math.floor(bot.entity.position.x)
  let curZ = Math.floor(bot.entity.position.z)
  let placed = 0

  try {
    // Hold sneak at block edge like a real player so Pur never slips off!
    bot.setControlState?.('sneak', true)
    await humanPause(ctx, act, 70, 120, opts)

    for (let i = 0; i < stepsWanted; i++) {
      act?.check?.()
      bot.setControlState?.('sneak', true)

      const nextX = curX + dx
      const nextZ = curZ + dz
      const bridgePos = new Vec3(nextX, floorY, nextZ)
      const curBlock = bot.blockAt(bridgePos, false)

      if (!isSolidSupport(curBlock)) {
        if (countBuildMaterials(bot) <= 0) {
          return { ok: placed > 0, placed, reason: 'out_of_blocks' }
        }

        // Creep gently toward edge of current block while sneaking so side face is in crisp view
        const edgePoint = new Vec3(curX + 0.5 + dx * 0.48, floorY + 0.5, curZ + 0.5 + dz * 0.48)
        await lookSmoothly(ctx, act, edgePoint, { ...opts, holdMs: 900 })

        const res = await placeBlockAt(ctx, act, bridgePos, isBuildMaterial, {
          ...opts,
          allowOverlap: true
        })
        bot.setControlState?.('sneak', true)

        if (!res.ok) {
          return { ok: placed > 0, placed, reason: res.reason || 'place_failed' }
        }
        if (!res.alreadyPlaced) placed++
      }

      // Advance cautiously onto the newly placed bridge block while maintaining sneak
      curX = nextX
      curZ = nextZ
      if (nav?.goto) {
        try {
          await nav.goto(new GoalBlock(curX, floorY + 1, curZ), { timeoutMs: 8000 })
        } catch (err) {
          if (err?.cancelled) throw err
        }
      } else {
        const yaw = Math.atan2(-dx, -dz)
        await bot.look?.(yaw, -0.7, false)
        bot.setControlState?.('forward', true)
        for (let t = 0; t < 8; t++) {
          const dist = Math.hypot(bot.entity.position.x - (curX + 0.5), bot.entity.position.z - (curZ + 0.5))
          if (dist < 0.25) break
          if (typeof bot.step === 'function') bot.step()
          else await humanPause(ctx, act, 25, 40, opts)
        }
        bot.setControlState?.('forward', false)
      }
      bot.setControlState?.('sneak', true)
      await humanPause(ctx, act, 60, 110, opts)
    }

    return { ok: placed > 0, placed }
  } finally {
    clearMovementControls(bot)
  }
}

// ---------- 3. Ascending Stairs ----------

async function buildStairs (ctx, act, height = 4, dirVec = null, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  const nav = getNav(ctx)
  if (!bot || !bot.entity) return { ok: false, placed: 0, cleared: 0, reason: 'no_bot' }

  const stepsWanted = Math.max(1, Number(height) || 4)
  if (countBuildMaterials(bot) <= 0) {
    return { ok: false, placed: 0, cleared: 0, reason: 'missing_blocks' }
  }

  const { dx, dz } = cardinalDirection(bot, dirVec)
  let curX = Math.floor(bot.entity.position.x)
  let curY = Math.floor(bot.entity.position.y)
  let curZ = Math.floor(bot.entity.position.z)
  let placed = 0
  let cleared = 0

  for (let i = 0; i < stepsWanted; i++) {
    act?.check?.()
    const nextX = curX + dx
    const nextZ = curZ + dz
    const stepBlockPos = new Vec3(nextX, curY, nextZ)
    const supportPos = new Vec3(nextX, curY - 1, nextZ)

    // Clear overhead obstructions so Pur can jump up onto the new stair step
    const headroomCells = [
      new Vec3(curX, curY + 2, curZ),
      new Vec3(nextX, curY + 1, nextZ),
      new Vec3(nextX, curY + 2, nextZ)
    ]
    for (const hp of headroomCells) {
      const hb = bot.blockAt(hp, false)
      if (hb && !AIR_NAMES.has(hb.name) && !isReplaceable(hb)) {
        if (!isSafeToDig(ctx, hp, opts)) return { ok: placed > 0, placed, cleared, reason: 'unsafe_headroom' }
        const dRes = await digBlock(ctx, act, hp, { ...opts, collectDrops: false })
        if (!dRes.ok) return { ok: placed > 0, placed, cleared, reason: dRes.reason }
        cleared++
      }
    }

    // Place support block underneath step if building stairs into open air
    const curStepBlk = bot.blockAt(stepBlockPos, false)
    if (!isSolidSupport(curStepBlk)) {
      const supBlk = bot.blockAt(supportPos, false)
      const adjBack = bot.blockAt(new Vec3(curX, curY, curZ), false)
      if (!isSolidSupport(supBlk) && !isSolidSupport(adjBack) && isReplaceable(supBlk)) {
        if (countBuildMaterials(bot) <= 0) break
        const sRes = await placeBlockAt(ctx, act, supportPos, isBuildMaterial, opts)
        if (sRes.ok && !sRes.alreadyPlaced) placed++
      }

      if (countBuildMaterials(bot) <= 0) break
      const pRes = await placeBlockAt(ctx, act, stepBlockPos, isBuildMaterial, opts)
      if (!pRes.ok) return { ok: placed > 0, placed, cleared, reason: pRes.reason }
      if (!pRes.alreadyPlaced) placed++
    }

    curX = nextX
    curY = curY + 1
    curZ = nextZ
    if (nav?.goto) {
      try {
        await nav.goto(new GoalBlock(curX, curY, curZ), { timeoutMs: 8000 })
      } catch (err) {
        if (err?.cancelled) throw err
      }
    }
  }

  return { ok: placed > 0, placed, cleared }
}

// ---------- 4. Wall ----------

async function buildWall (ctx, act, length = 5, height = 3, dirVec = null, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, placed: 0, reason: 'no_bot' }

  const wLen = Math.max(1, Number(length) || 5)
  const wHeight = Math.max(1, Number(height) || 3)
  if (countBuildMaterials(bot) <= 0) {
    return { ok: false, placed: 0, reason: 'missing_blocks' }
  }

  const { dx, dz } = cardinalDirection(bot, dirVec)
  // Build wall perpendicular in front of bot (2 blocks ahead, spanning left-to-right), or along dirVec if opts.alongDir
  const base = bot.entity.position.floored()
  const startX = opts.alongDir ? base.x + dx : base.x + dx * 2 - dz * Math.floor(wLen / 2)
  const startZ = opts.alongDir ? base.z + dz : base.z + dz * 2 + dx * Math.floor(wLen / 2)
  const stepX = opts.alongDir ? dx : dz
  const stepZ = opts.alongDir ? dz : -dx

  let placed = 0
  for (let yOff = 0; yOff < wHeight; yOff++) {
    for (let i = 0; i < wLen; i++) {
      act?.check?.()
      if (countBuildMaterials(bot) <= 0) return { ok: placed > 0, placed, reason: 'out_of_blocks' }
      const target = new Vec3(startX + stepX * i, base.y + yOff, startZ + stepZ * i)
      const cur = bot.blockAt(target, false)
      if (!isReplaceable(cur)) continue
      const res = await placeBlockAt(ctx, act, target, isBuildMaterial, opts)
      if (res.ok && !res.alreadyPlaced) placed++
    }
  }

  return { ok: placed > 0, placed }
}

// ---------- 5. Place Torch Here ----------

async function placeTorchHere (ctx, act, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, reason: 'no_bot' }

  const torchItem = listAllBotItems(bot).find(isTorchLikeItem)
  if (!torchItem) return { ok: false, reason: 'missing_torch' }

  const origin = bot.entity.position.floored()
  const candidates = [
    origin,
    origin.offset(1, 0, 0),
    origin.offset(-1, 0, 0),
    origin.offset(0, 0, 1),
    origin.offset(0, 0, -1),
    origin.offset(1, 1, 0),
    origin.offset(-1, 1, 0),
    origin.offset(0, 1, 1),
    origin.offset(0, 1, -1)
  ]

  for (const pos of candidates) {
    act?.check?.()
    if (!isReplaceable(bot.blockAt(pos, false))) continue
    const res = await placeBlockAt(ctx, act, pos, torchItem.name, {
      ...opts,
      allowOverlap: true
    })
    if (res.ok) return { ok: true, pos }
  }

  return { ok: false, reason: 'no_valid_spot' }
}

// ---------- 6. Place Workstation (crafting_table, furnace, smoker, chest, bed) ----------

const WORKSTATION_CONTAINERS = new Set(['chest', 'trapped_chest', 'barrel'])

function resolveWorkstationItem (bot, itemName) {
  const clean = String(itemName || '').trim().toLowerCase().replace(/^minecraft:/, '')
  const all = listAllBotItems(bot)
  if (clean === 'bed' || clean === 'кровать') {
    return all.find((i) => i.name?.endsWith('_bed')) || null
  }
  return all.find((i) => i.name === clean) || null
}

function findBedSecondHalfDir (bot, pos) {
  const dirs = [[1, 0], [-1, 0], [0, 1], [0, -1]]
  for (const [dx, dz] of dirs) {
    const headPos = pos.offset(dx, 0, dz)
    const floor = bot.blockAt(headPos.offset(0, -1, 0), false)
    const at = bot.blockAt(headPos, false)
    const up = bot.blockAt(headPos.offset(0, 1, 0), false)
    if (isSolidSupport(floor) && isReplaceable(at) && isReplaceable(up)) {
      return { dx, dz }
    }
  }
  return null
}

async function placeWorkstation (ctx, act, itemName, opts = {}) {
  act?.check?.()
  const bot = ctx?.bot
  if (!bot || !bot.entity) return { ok: false, reason: 'no_bot' }

  const item = resolveWorkstationItem(bot, itemName)
  if (!item) return { ok: false, reason: 'missing_item' }

  const isBed = item.name.endsWith('_bed')
  const origin = bot.entity.position.floored()
  const candidates = []

  for (let r = 1; r <= 3; r++) {
    for (let dx = -r; dx <= r; dx++) {
      for (let dz = -r; dz <= r; dz++) {
        if (Math.max(Math.abs(dx), Math.abs(dz)) !== r) continue
        if (Math.hypot(dx, dz) > 3.1) continue
        for (const dy of [0, -1, 1]) {
          const p = origin.offset(dx, dy, dz)
          if (botOverlaps(bot.entity.position, p)) continue
          const floor = bot.blockAt(p.offset(0, -1, 0), false)
          const at = bot.blockAt(p, false)
          const above = bot.blockAt(p.offset(0, 1, 0), false)
          if (!isSolidSupport(floor) || !isReplaceable(at) || !isReplaceable(above)) continue
          if (isBed && !findBedSecondHalfDir(bot, p)) continue
          candidates.push(p)
        }
      }
    }
  }

  if (!candidates.length) {
    return { ok: false, reason: 'no_clear_spot' }
  }

  candidates.sort((a, b) => a.distanceTo(bot.entity.position) - b.distanceTo(bot.entity.position))

  for (const spot of candidates) {
    act?.check?.()
    if (isBed) {
      const dir = findBedSecondHalfDir(bot, spot)
      if (!dir) continue
      const yaw = Math.atan2(-dir.dx, -dir.dz)
      await bot.look?.(yaw, -0.35, false)
    }

    const res = await placeBlockAt(ctx, act, spot, item.name, {
      ...opts,
      topOnly: true
    })
    if (res.ok) {
      // Record placed chest/barrel immediately in persistent WorldMemory!
      if (WORKSTATION_CONTAINERS.has(item.name)) {
        const memory = getMemory(ctx)
        memory?.recordChest?.(spot, getDimension(bot), [])
      }
      const liveBlock = bot.blockAt(spot, false) || { name: item.name, position: spot }
      return {
        ok: true,
        block: liveBlock,
        pos: spot
      }
    }
  }

  return { ok: false, reason: 'place_failed' }
}

module.exports = {
  buildShelter,
  buildBridge,
  buildStairs,
  buildWall,
  placeTorchHere,
  placeWorkstation,
  isBuildMaterial
}
