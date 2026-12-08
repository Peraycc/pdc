'use strict'

const { Vec3 } = require('vec3')

const REACH = 4.5
const EYE_STAND = 1.62
const EYE_SNEAK = 1.27

// Соответствие BlockFace из prismarine-world / протокола Minecraft
const FACES = [
  { id: 0, name: 'bottom', vec: new Vec3(0, -1, 0), axis: 'y', sign: -1 },
  { id: 1, name: 'top', vec: new Vec3(0, 1, 0), axis: 'y', sign: 1 },
  { id: 2, name: 'north', vec: new Vec3(0, 0, -1), axis: 'z', sign: -1 },
  { id: 3, name: 'south', vec: new Vec3(0, 0, 1), axis: 'z', sign: 1 },
  { id: 4, name: 'west', vec: new Vec3(-1, 0, 0), axis: 'x', sign: -1 },
  { id: 5, name: 'east', vec: new Vec3(1, 0, 0), axis: 'x', sign: 1 }
]

const AIR_FLUID_NAMES = new Set([
  'air', 'cave_air', 'void_air',
  'water', 'flowing_water',
  'lava', 'flowing_lava'
])

const SOFT_EXACT = new Set([
  'short_grass', 'grass', 'tall_grass', 'fern', 'large_fern',
  'dead_bush', 'vine', 'glow_lichen', 'snow', 'cobweb',
  'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet',
  'red_tulip', 'orange_tulip', 'white_tulip', 'pink_tulip',
  'oxeye_daisy', 'cornflower', 'lily_of_the_valley', 'wither_rose',
  'sunflower', 'lilac', 'rose_bush', 'peony', 'pink_petals',
  'sweet_berry_bush', 'sugar_cane', 'bamboo_sapling', 'seagrass', 'tall_seagrass'
])

function isAirOrFluid (block) {
  if (!block) return true
  return AIR_FLUID_NAMES.has(block.name)
}

function isSoftObstacle (block) {
  if (!block || isAirOrFluid(block)) return false
  const n = block.name || ''
  if (SOFT_EXACT.has(n)) return true
  if (n.endsWith('_leaves') || n.endsWith('_sapling') || n.endsWith('_vines') || n.endsWith('_vines_plant')) return true
  if (n === 'azalea_leaves' || n === 'flowering_azalea_leaves' || n === 'mangrove_propagule') return true
  return false
}

function getBlockSelectionBoxes (block) {
  if (!block || isAirOrFluid(block)) return []
  if (Array.isArray(block.shapes) && block.shapes.length > 0) return block.shapes
  if (block.diggable === false) return []
  const n = block.name || ''
  if (n === 'torch' || n === 'soul_torch' || n === 'redstone_torch') {
    return [[0.4, 0, 0.4, 0.6, 0.625, 0.6]]
  }
  if (n === 'snow' || n.endsWith('_carpet')) {
    return [[0, 0, 0, 1, 0.125, 1]]
  }
  return [[0.125, 0, 0.125, 0.875, 0.8, 0.875]]
}

function intersectRayAABB (origin, dir, boxMin, boxMax, maxT) {
  let tMin = 0
  let tMax = maxT
  let hitAxis = -1
  let hitSign = 0

  const axes = [
    ['x', origin.x, dir.x, boxMin.x, boxMax.x],
    ['y', origin.y, dir.y, boxMin.y, boxMax.y],
    ['z', origin.z, dir.z, boxMin.z, boxMax.z]
  ]

  for (let i = 0; i < 3; i++) {
    const [, o, d, bMin, bMax] = axes[i]
    if (Math.abs(d) < 1e-9) {
      if (o < bMin || o > bMax) return null
    } else {
      let t1 = (bMin - o) / d
      let t2 = (bMax - o) / d
      let sign = -1
      if (t1 > t2) {
        const tmp = t1; t1 = t2; t2 = tmp
        sign = 1
      }
      if (t1 > tMin) {
        tMin = t1
        hitAxis = i
        hitSign = sign
      }
      if (t2 < tMax) tMax = t2
      if (tMin > tMax) return null
    }
  }

  if (hitAxis === -1 || tMin < 0 || tMin > maxT) return null

  let faceId = 1
  if (hitAxis === 0) faceId = hitSign < 0 ? 4 : 5
  else if (hitAxis === 1) faceId = hitSign < 0 ? 0 : 1
  else faceId = hitSign < 0 ? 2 : 3

  return {
    t: tMin,
    faceId,
    faceVec: FACES[faceId].vec.clone()
  }
}

function sameBlockPos (a, b) {
  return a && b && Math.floor(a.x) === Math.floor(b.x) && Math.floor(a.y) === Math.floor(b.y) && Math.floor(a.z) === Math.floor(b.z)
}

function raycastBlocks (bot, origin, dir, maxDist = REACH, opts = {}) {
  if (!bot || !origin || !dir) return null
  const len = Math.hypot(dir.x, dir.y, dir.z)
  if (len < 1e-8) return null
  const dx = dir.x / len
  const dy = dir.y / len
  const dz = dir.z / len
  const normDir = new Vec3(dx, dy, dz)

  let cx = Math.floor(origin.x)
  let cy = Math.floor(origin.y)
  let cz = Math.floor(origin.z)

  const stepX = dx > 0 ? 1 : (dx < 0 ? -1 : 0)
  const stepY = dy > 0 ? 1 : (dy < 0 ? -1 : 0)
  const stepZ = dz > 0 ? 1 : (dz < 0 ? -1 : 0)

  const tDeltaX = stepX !== 0 ? Math.abs(1 / dx) : Infinity
  const tDeltaY = stepY !== 0 ? Math.abs(1 / dy) : Infinity
  const tDeltaZ = stepZ !== 0 ? Math.abs(1 / dz) : Infinity

  let tMaxX = stepX > 0 ? (cx + 1 - origin.x) * tDeltaX : (stepX < 0 ? (origin.x - cx) * tDeltaX : Infinity)
  let tMaxY = stepY > 0 ? (cy + 1 - origin.y) * tDeltaY : (stepY < 0 ? (origin.y - cy) * tDeltaY : Infinity)
  let tMaxZ = stepZ > 0 ? (cz + 1 - origin.z) * tDeltaZ : (stepZ < 0 ? (origin.z - cz) * tDeltaZ : Infinity)

  let tCurrent = 0
  const maxSteps = Math.ceil(maxDist * 3) + 6

  for (let step = 0; step < maxSteps && tCurrent <= maxDist + 1e-6; step++) {
    const pos = new Vec3(cx, cy, cz)
    if (!opts.ignorePos || !sameBlockPos(pos, opts.ignorePos)) {
      const b = bot.blockAt(pos, false)
      if (b && !isAirOrFluid(b) && !(opts.ignoreSoft && isSoftObstacle(b))) {
        const boxes = getBlockSelectionBoxes(b)
        let best = null
        for (const box of boxes) {
          const bMin = new Vec3(cx + box[0], cy + box[1], cz + box[2])
          const bMax = new Vec3(cx + box[3], cy + box[4], cz + box[5])
          const hit = intersectRayAABB(origin, normDir, bMin, bMax, maxDist)
          if (hit && (!best || hit.t < best.t)) {
            best = hit
          }
        }
        if (best) {
          const intersect = origin.plus(normDir.scaled(best.t))
          const localDelta = new Vec3(
            Math.max(0, Math.min(1, intersect.x - cx)),
            Math.max(0, Math.min(1, intersect.y - cy)),
            Math.max(0, Math.min(1, intersect.z - cz))
          )
          return {
            block: b,
            pos,
            faceId: best.faceId,
            faceVec: best.faceVec,
            intersect,
            localDelta,
            distance: best.t,
            soft: isSoftObstacle(b)
          }
        }
      }
    }

    if (tMaxX < tMaxY) {
      if (tMaxX < tMaxZ) {
        tCurrent = tMaxX
        tMaxX += tDeltaX
        cx += stepX
      } else {
        tCurrent = tMaxZ
        tMaxZ += tDeltaZ
        cz += stepZ
      }
    } else {
      if (tMaxY < tMaxZ) {
        tCurrent = tMaxY
        tMaxY += tDeltaY
        cy += stepY
      } else {
        tCurrent = tMaxZ
        tMaxZ += tDeltaZ
        cz += stepZ
      }
    }
  }
  return null
}

function isBotSneaking (bot) {
  if (!bot) return false
  if (bot.controlState?.sneak || bot.controls?.sneak) return true
  const e = bot.entity
  return Boolean(e && (e.crouching || e.pose === 5))
}

function eyePosFor (bot, sneaking = null) {
  if (!bot?.entity?.position) return null
  const sneak = sneaking === null ? isBotSneaking(bot) : Boolean(sneaking)
  return bot.entity.position.offset(0, sneak ? EYE_SNEAK : EYE_STAND, 0)
}

function dirFromYawPitch (yaw, pitch) {
  const cp = Math.cos(pitch)
  return new Vec3(-Math.sin(yaw) * cp, Math.sin(pitch), -Math.cos(yaw) * cp)
}

function raycastFromGaze (bot, maxDist = REACH, opts = {}) {
  if (!bot?.entity?.position) return null
  const eye = opts.eyePos || eyePosFor(bot, opts.sneaking ?? null)
  const yaw = opts.yaw != null ? opts.yaw : (bot.entity.headYaw != null ? bot.entity.headYaw : bot.entity.yaw || 0)
  const pitch = opts.pitch != null ? opts.pitch : (bot.entity.pitch || 0)
  return raycastBlocks(bot, eye, dirFromYawPitch(yaw, pitch), maxDist, opts)
}

function ownerLookTarget (bot, ownerEnt, maxDist = 8.0) {
  if (!bot || !ownerEnt?.position) return null
  const yaw = ownerEnt.headYaw != null ? ownerEnt.headYaw : (ownerEnt.yaw || 0)
  const pitch = ownerEnt.pitch || 0
  const sneak = Boolean(ownerEnt.crouching || ownerEnt.pose === 5)
  const eye = ownerEnt.position.offset(0, sneak ? EYE_SNEAK : EYE_STAND, 0)
  return raycastBlocks(bot, eye, dirFromYawPitch(yaw, pitch), maxDist)
}

function getUnionBounds (boxes) {
  if (!boxes || !boxes.length) return [0, 0, 0, 1, 1, 1]
  let x0 = Infinity, y0 = Infinity, z0 = Infinity
  let x1 = -Infinity, y1 = -Infinity, z1 = -Infinity
  for (const b of boxes) {
    if (b[0] < x0) x0 = b[0]
    if (b[1] < y0) y0 = b[1]
    if (b[2] < z0) z0 = b[2]
    if (b[3] > x1) x1 = b[3]
    if (b[4] > y1) y1 = b[4]
    if (b[5] > z1) z1 = b[5]
  }
  return [x0, y0, z0, x1, y1, z1]
}

function faceSamplePoints (pos, bounds, face) {
  const [x0, y0, z0, x1, y1, z1] = bounds
  const span = (a, b) => [a + (b - a) * 0.5, a + (b - a) * 0.22, a + (b - a) * 0.78]
  const pts = []

  const eps = 0.002
  if (face.axis === 'y') {
    const fy = pos.y + (face.sign > 0 ? y1 - eps : y0 + eps)
    const xs = span(pos.x + x0, pos.x + x1)
    const zs = span(pos.z + z0, pos.z + z1)
    pts.push({ pt: new Vec3(xs[0], fy, zs[0]), center: true })
    for (let xi = 1; xi <= 2; xi++) {
      for (let zi = 1; zi <= 2; zi++) {
        pts.push({ pt: new Vec3(xs[xi], fy, zs[zi]), center: false })
      }
    }
  } else if (face.axis === 'z') {
    const fz = pos.z + (face.sign > 0 ? z1 - eps : z0 + eps)
    const xs = span(pos.x + x0, pos.x + x1)
    const ys = span(pos.y + y0, pos.y + y1)
    pts.push({ pt: new Vec3(xs[0], ys[0], fz), center: true })
    for (let xi = 1; xi <= 2; xi++) {
      for (let yi = 1; yi <= 2; yi++) {
        pts.push({ pt: new Vec3(xs[xi], ys[yi], fz), center: false })
      }
    }
  } else {
    const fx = pos.x + (face.sign > 0 ? x1 - eps : x0 + eps)
    const ys = span(pos.y + y0, pos.y + y1)
    const zs = span(pos.z + z0, pos.z + z1)
    pts.push({ pt: new Vec3(fx, ys[0], zs[0]), center: true })
    for (let yi = 1; yi <= 2; yi++) {
      for (let zi = 1; zi <= 2; zi++) {
        pts.push({ pt: new Vec3(fx, ys[yi], zs[zi]), center: false })
      }
    }
  }
  return pts
}

function findVisibleFace (bot, targetPos, eyePos = null, opts = {}) {
  const pos = targetPos instanceof Vec3
    ? targetPos.floored()
    : new Vec3(Math.floor(targetPos.x), Math.floor(targetPos.y), Math.floor(targetPos.z))
  const eye = eyePos || eyePosFor(bot)
  if (!bot || !eye) return { visible: false, blocker: null, softBlocker: null }

  const maxReach = opts.maxReach ?? REACH
  const block = bot.blockAt(pos, false)
  if (!block || isAirOrFluid(block)) return { visible: false, blocker: null, softBlocker: null }

  const boxes = getBlockSelectionBoxes(block)
  if (!boxes.length) return { visible: false, blocker: null, softBlocker: null }
  const bounds = getUnionBounds(boxes)
  const softTarget = isSoftObstacle(block)

  let bestClear = null
  let bestSoft = null
  let nearestBlocker = null
  let nearestBlockerDist = Infinity

  for (const face of FACES) {
    if (opts.requiredFaceId != null && face.id !== opts.requiredFaceId) continue

    const faceCenter = new Vec3(
      pos.x + (face.axis === 'x' ? (face.sign > 0 ? bounds[3] : bounds[0]) : (bounds[0] + bounds[3]) * 0.5),
      pos.y + (face.axis === 'y' ? (face.sign > 0 ? bounds[4] : bounds[1]) : (bounds[1] + bounds[4]) * 0.5),
      pos.z + (face.axis === 'z' ? (face.sign > 0 ? bounds[5] : bounds[2]) : (bounds[2] + bounds[5]) * 0.5)
    )
    const toEye = eye.minus(faceCenter)
    if (!softTarget && toEye.dot(face.vec) <= 0.01) continue

    for (const sample of faceSamplePoints(pos, bounds, face)) {
      const dir = sample.pt.minus(eye)
      const dist = dir.norm()
      if (dist > maxReach) continue

      const hit = raycastBlocks(bot, eye, dir, maxReach)
      if (!hit) continue

      if (sameBlockPos(hit.pos, pos)) {
        if (opts.requiredFaceId != null && hit.faceId !== opts.requiredFaceId) continue
        const score = hit.distance - (sample.center ? 0.25 : 0)
        if (!bestClear || score < bestClear.score) {
          bestClear = { hit, score }
        }
        continue
      }

      if (hit.soft) {
        const through = raycastBlocks(bot, eye, dir, maxReach, { ignoreSoft: true })
        if (through && sameBlockPos(through.pos, pos)) {
          if (opts.requiredFaceId == null || through.faceId === opts.requiredFaceId) {
            const score = through.distance - (sample.center ? 0.25 : 0)
            if (!bestSoft || score < bestSoft.score) {
              bestSoft = { softBlocker: hit, targetHit: through, score }
            }
          }
        }
      } else if (hit.distance < nearestBlockerDist) {
        nearestBlockerDist = hit.distance
        nearestBlocker = hit.block
      }
    }
  }

  if (bestClear) {
    return { visible: true, hit: bestClear.hit, softBlocker: null, blocker: null }
  }
  if (bestSoft) {
    return {
      visible: false,
      hit: null,
      softBlocker: bestSoft.softBlocker,
      targetHit: bestSoft.targetHit,
      blocker: bestSoft.softBlocker.block
    }
  }
  return { visible: false, hit: null, softBlocker: null, blocker: nearestBlocker }
}

function hasLineOfSightToBlock (bot, targetPos, eyePos = null, maxReach = REACH) {
  return findVisibleFace(bot, targetPos, eyePos, { maxReach }).visible === true
}

function isStandableVantage (bot, x, y, z) {
  const below = bot.blockAt(new Vec3(x, y - 1, z), false)
  if (!below || below.boundingBox !== 'block') return false
  const at = bot.blockAt(new Vec3(x, y, z), false)
  const head = bot.blockAt(new Vec3(x, y + 1, z), false)
  const pass = (b) => {
    if (!b) return false
    if (b.name === 'lava' || b.name === 'flowing_lava' || b.name === 'fire' || b.name === 'soul_fire' || b.name === 'cactus') return false
    return b.name === 'air' || b.boundingBox === 'empty'
  }
  return pass(at) && pass(head)
}

function findVantagePoints (bot, targetPos, opts = {}) {
  const pos = targetPos instanceof Vec3
    ? targetPos.floored()
    : new Vec3(Math.floor(targetPos.x), Math.floor(targetPos.y), Math.floor(targetPos.z))
  const botPos = bot?.entity?.position
  const avoidTop = opts.avoidTop !== false
  const clear = []
  const softBlocked = []
  let nearestBlocker = null

  for (let dx = -4; dx <= 4; dx++) {
    for (let dz = -4; dz <= 4; dz++) {
      for (let dy = -4; dy <= 4; dy++) {
        const x = pos.x + dx
        const y = pos.y + dy
        const z = pos.z + dz
        if (x === pos.x && z === pos.z && (y === pos.y || y + 1 === pos.y)) continue
        if (avoidTop && x === pos.x && z === pos.z && y === pos.y + 1) continue
        if (!isStandableVantage(bot, x, y, z)) continue

        const standDist = botPos ? Math.hypot(x + 0.5 - botPos.x, (y - botPos.y) * 1.2, z + 0.5 - botPos.z) : 0
        let vis = findVisibleFace(bot, pos, new Vec3(x + 0.5, y + EYE_STAND, z + 0.5), opts)
        let sneak = false
        if (!vis.visible) {
          const sneakVis = findVisibleFace(bot, pos, new Vec3(x + 0.5, y + EYE_SNEAK, z + 0.5), opts)
          if (sneakVis.visible || (!vis.softBlocker && sneakVis.softBlocker)) {
            vis = sneakVis
            sneak = true
          }
        }
        if (vis.visible) {
          clear.push({ x, y, z, sneak, hit: vis.hit, dist: standDist })
        } else if (vis.softBlocker) {
          softBlocked.push({ x, y, z, sneak, softBlocker: vis.softBlocker, targetHit: vis.targetHit, dist: standDist })
        } else if (vis.blocker && !nearestBlocker) {
          nearestBlocker = vis.blocker
        }
      }
    }
  }

  clear.sort((a, b) => a.dist - b.dist)
  softBlocked.sort((a, b) => a.dist - b.dist)
  return { clear, softBlocked, nearestBlocker }
}

function findVisiblePlaceAnchor (bot, destPos, eyePos = null, opts = {}) {
  const dest = destPos instanceof Vec3
    ? destPos.floored()
    : new Vec3(Math.floor(destPos.x), Math.floor(destPos.y), Math.floor(destPos.z))
  const eye = eyePos || eyePosFor(bot)
  if (!bot || !eye) return null

  let best = null
  for (const face of FACES) {
    // Сосед refPos = dest - face.vec, чтобы face.vec смотрел из refPos в dest
    const refPos = dest.minus(face.vec)
    const refBlock = bot.blockAt(refPos, false)
    if (!refBlock || isAirOrFluid(refBlock) || !refBlock.shapes?.length) continue
    const vis = findVisibleFace(bot, refPos, eye, {
      maxReach: opts.maxReach ?? REACH,
      requiredFaceId: face.id
    })
    if (vis.visible && vis.hit) {
      if (!best || vis.hit.distance < best.hit.distance) {
        best = {
          refBlock,
          refPos,
          faceVec: face.vec.clone(),
          faceId: face.id,
          hit: vis.hit
        }
      }
    }
  }
  return best
}

module.exports = {
  REACH,
  EYE_STAND,
  EYE_SNEAK,
  FACES,
  isAirOrFluid,
  isSoftObstacle,
  getBlockSelectionBoxes,
  intersectRayAABB,
  raycastBlocks,
  eyePosFor,
  dirFromYawPitch,
  raycastFromGaze,
  ownerLookTarget,
  findVisibleFace,
  hasLineOfSightToBlock,
  findVantagePoints,
  findVisiblePlaceAnchor
}
