'use strict'

const fs = require('fs')
const path = require('path')
const { Vec3 } = require('vec3')
const { GoalNear, GoalBlock, GoalInteract } = require('../nav/goals')
const {
  REACH,
  isAirOrFluid,
  isSoftObstacle,
  raycastBlocks,
  eyePosFor,
  dirFromYawPitch,
  findVisibleFace,
  findVantagePoints,
  findVisiblePlaceAnchor
} = require('./sight')
const {
  getMcData,
  equipItemHuman,
  equipBareHandHuman,
  selectBestToolFor,
  findItemByQuery
} = require('./hands')

const LAVA_NAMES = new Set(['lava', 'flowing_lava'])

const SIX_DIRS = [
  new Vec3(1, 0, 0), new Vec3(-1, 0, 0),
  new Vec3(0, 1, 0), new Vec3(0, -1, 0),
  new Vec3(0, 0, 1), new Vec3(0, 0, -1)
]

const INTERACTIVE_EXACT = new Set([
  'chest', 'trapped_chest', 'ender_chest', 'barrel',
  'furnace', 'smoker', 'blast_furnace', 'crafting_table',
  'anvil', 'chipped_anvil', 'damaged_anvil',
  'enchanting_table', 'brewing_stand', 'grindstone', 'stonecutter',
  'loom', 'cartography_table', 'smithing_table', 'lectern',
  'beacon', 'hopper', 'dispenser', 'dropper', 'lever',
  'note_block', 'bell'
])

function isInteractiveBlock (name) {
  if (!name) return false
  if (INTERACTIVE_EXACT.has(name)) return true
  return (
    name.endsWith('_bed') ||
    name.endsWith('_door') ||
    name.endsWith('_trapdoor') ||
    name.endsWith('_fence_gate') ||
    name.endsWith('_button') ||
    name.endsWith('shulker_box')
  )
}

function toBlockVec (p) {
  if (!p) return null
  if (p instanceof Vec3) return p.floored()
  if (Array.isArray(p)) return new Vec3(Math.floor(p[0]), Math.floor(p[1]), Math.floor(p[2]))
  if (p.position) return toBlockVec(p.position)
  return new Vec3(Math.floor(p.x), Math.floor(p.y), Math.floor(p.z))
}

function randInt (min, max) {
  return Math.floor(min + Math.random() * (max - min + 1))
}

function isFast (ctx, opts) {
  return Boolean(opts?.fast || ctx?.fastMode || ctx?.cfg?.fastMode)
}

function wrapAngle (a) {
  while (a > Math.PI) a -= 2 * Math.PI
  while (a < -Math.PI) a += 2 * Math.PI
  return a
}

function boxIntersectsBot (botPos, dest) {
  if (!botPos || !dest) return false
  return (
    botPos.x + 0.3 > dest.x && botPos.x - 0.3 < dest.x + 1 &&
    botPos.z + 0.3 > dest.z && botPos.z - 0.3 < dest.z + 1 &&
    botPos.y + 1.8 > dest.y && botPos.y < dest.y + 1
  )
}

function checkSelfPreservation (bot, pos) {
  if (!bot || !pos) return { safe: false, reason: 'invalid_pos' }
  for (const d of SIX_DIRS) {
    const nb = bot.blockAt(pos.plus(d), false)
    if (nb && LAVA_NAMES.has(nb.name)) {
      return { safe: false, reason: 'adjacent_lava' }
    }
  }
  const feet = bot.entity?.position?.floored()
  if (feet && feet.x === pos.x && feet.z === pos.z && feet.y - 1 === pos.y) {
    for (let dy = 2; dy <= 5; dy++) {
      const below = bot.blockAt(new Vec3(pos.x, pos.y - dy + 1, pos.z), false)
      if (!below) continue
      if (LAVA_NAMES.has(below.name)) return { safe: false, reason: 'underfoot_hazard' }
      if (below.boundingBox === 'block') {
        if (dy >= 4) return { safe: false, reason: 'underfoot_hazard' }
        return { safe: true, reason: null }
      }
    }
    return { safe: false, reason: 'underfoot_hazard' }
  }
  return { safe: true, reason: null }
}

function saveInteractCase (bot, meta = {}, casesDir = null) {
  if (!bot?.entity?.position) return null
  const dir = casesDir || path.join(__dirname, '..', '..', 'data', 'interact-cases')
  const radius = meta.radius ?? 6
  const center = (meta.targetPos ? toBlockVec(meta.targetPos) : null) || bot.entity.position.floored()
  const blocks = []
  for (let dx = -radius; dx <= radius; dx++) {
    for (let dy = -radius; dy <= radius; dy++) {
      for (let dz = -radius; dz <= radius; dz++) {
        const b = bot.blockAt(center.offset(dx, dy, dz), false)
        if (b && b.name !== 'air') {
          blocks.push([dx, dy, dz, b.name])
        }
      }
    }
  }
  const snap = {
    at: new Date().toISOString(),
    action: meta.action || 'unknown',
    reason: meta.reason || 'manual',
    blocker: meta.blocker || null,
    center: [center.x, center.y, center.z],
    botPos: [bot.entity.position.x, bot.entity.position.y, bot.entity.position.z],
    botYaw: bot.entity.yaw || 0,
    botPitch: bot.entity.pitch || 0,
    sneak: Boolean(bot.controls?.sneak || bot.controlState?.sneak),
    targetPos: meta.targetPos ? [meta.targetPos.x, meta.targetPos.y, meta.targetPos.z] : null,
    destPos: meta.destPos ? [meta.destPos.x, meta.destPos.y, meta.destPos.z] : null,
    radius,
    blocks
  }
  try {
    fs.mkdirSync(dir, { recursive: true })
    const file = path.join(dir, `case-${Date.now()}.json`)
    fs.writeFileSync(file, JSON.stringify(snap, null, 2))
    return file
  } catch (_) {
    return null
  }
}

function createActions (ctx) {
  const { bot, bus, log = () => {}, modules = {} } = ctx
  const nav = ctx.nav || modules.nav?.api || bot.nav
  const mcData = getMcData(ctx)
  const casesDir = ctx.casesDir || path.join(__dirname, '..', '..', 'data', 'interact-cases')

  let active = null // { name, detail, token, cancel }
  let seq = 0

  const getExplore = () => modules.explore?.api || bot.explore || null

  const sleepToken = async (ms, token) => {
    if (token?.cancelled()) return false
    if (ms <= 0) {
      await new Promise(r => setTimeout(r, 0))
      return !token?.cancelled()
    }
    await new Promise(r => setTimeout(r, ms))
    return !token?.cancelled()
  }

  const pause = (minMs, maxMs, token, opts) => {
    if (isFast(ctx, opts)) return sleepToken(0, token)
    const ms = maxMs != null ? randInt(minMs, maxMs) : minMs
    return sleepToken(ms, token)
  }

  const cancel = (reason = 'отмена') => {
    if (!active) return false
    const cur = active
    cur.cancel(reason)
    if (nav && typeof nav.stop === 'function') {
      try { nav.stop() } catch (_) {}
    }
    return true
  }

  const runExclusive = async (name, detail, fn) => {
    if (active) cancel('новая задача')
    const exp = getExplore()
    if (exp && typeof exp.isActive === 'function' && exp.isActive()) {
      try { exp.stop('команда хозяина') } catch (_) {}
    }

    const tokenId = ++seq
    let isCancelled = false
    let cancelReason = null
    const abortListeners = new Set()

    const token = {
      id: tokenId,
      cancelled: () => isCancelled,
      reason: () => cancelReason,
      onCancel: (cb) => { abortListeners.add(cb); return () => abortListeners.delete(cb) },
      cancel: (why = 'отмена') => {
        if (isCancelled) return
        isCancelled = true
        cancelReason = why
        for (const cb of abortListeners) {
          try { cb(why) } catch (_) {}
        }
      }
    }

    active = { name, detail, token, cancel: token.cancel }
    bus?.emit('explore_state', { active: true, busy: true })

    try {
      return await fn(token)
    } finally {
      if (active && active.token === token) {
        active = null
        bus?.emit('explore_state', { active: false, busy: false })
      }
    }
  }

  async function aimHeadAndWait (point, token, opts = {}) {
    if (!nav?.head || !bot?.entity?.position || token?.cancelled()) return
    const holdSec = opts.holdSec ?? 2.0
    const maxAimMs = isFast(ctx, opts) ? 450 : (opts.maxAimMs ?? 900)
    if (typeof nav.head.hold === 'function') nav.head.hold(holdSec, { precise: true })
    nav.head.lookAtPoint(point, opts.speed || 'normal')

    const t0 = Date.now()
    while (!token?.cancelled() && Date.now() - t0 < maxAimMs) {
      const eye = eyePosFor(bot)
      const dx = point.x - eye.x
      const dy = point.y - eye.y
      const dz = point.z - eye.z
      const wantYaw = Math.atan2(-dx, -dz)
      const wantPitch = Math.atan2(dy, Math.hypot(dx, dz))
      const errYaw = Math.abs(wrapAngle(wantYaw - nav.head.yaw))
      const errPitch = Math.abs(wantPitch - nav.head.pitch)
      if (errYaw < 0.025 && errPitch < 0.025) break
      if (isFast(ctx, opts) && typeof nav.head.tick === 'function' && !nav.moving) {
        nav.head.tick()
      }
      await sleepToken(isFast(ctx, opts) ? 5 : 40, token)
    }
  }

  async function pickupNearby (centerPos, opts = {}) {
    return runExclusive('подбор', 'собираю вещи', (token) => pickupInternal(centerPos, token, opts))
  }

  async function pickupInternal (centerPos, token, opts = {}) {
    if (!bot?.entity?.position) return { ok: false, picked: 0 }
    const center = centerPos ? (centerPos instanceof Vec3 ? centerPos : new Vec3(centerPos.x, centerPos.y, centerPos.z)) : bot.entity.position
    const radius = opts.radius ?? 5.5

    const drops = Object.values(bot.entities || {}).filter((e) => {
      if (!e || e === bot.entity || e.isValid === false || !e.position) return false
      const n = String(e.name || e.displayName || '').toLowerCase()
      const isDrop = n === 'item' || e.objectType === 'Item' || e.kind === 'Drops' || e.kind === 'drops'
      if (!isDrop) return false
      if (e.position.distanceTo(center) > radius) return false
      const b = bot.blockAt(e.position.floored(), false)
      return !b || !LAVA_NAMES.has(b.name)
    })

    if (!drops.length) return { ok: true, picked: 0 }
    drops.sort((a, b) => a.position.distanceTo(bot.entity.position) - b.position.distanceTo(bot.entity.position))

    let picked = 0
    for (const d of drops.slice(0, opts.maxDrops ?? 6)) {
      if (token?.cancelled() || d.isValid === false) break
      const dist = d.position.distanceTo(bot.entity.position)
      if (dist <= 1.35) {
        picked++
        continue
      }
      if (!nav?.goto) break
      try {
        await nav.goto(new GoalNear(d.position.x, d.position.y + 0.4, d.position.z, 1.0), { timeoutMs: 4000 })
        await pause(70, 140, token, opts)
        picked++
      } catch (_) {}
    }
    return { ok: true, picked }
  }

  async function runDigAttempt (pos, hit, block, token, opts = {}) {
    const digMsRaw = typeof bot.digTime === 'function' ? bot.digTime(block) : 600
    if (digMsRaw === Infinity) return { ok: false, reason: 'unbreakable' }

    const digMs = isFast(ctx, opts) ? Math.min(40, digMsRaw) : digMsRaw
    const hasClient = Boolean(bot._client && typeof bot._client.write === 'function')

    return new Promise((resolve) => {
      let settled = false
      let swingTimer = null
      let finishTimer = null
      let sentStart = false

      const cleanup = (sendCancel) => {
        if (swingTimer) { clearInterval(swingTimer); swingTimer = null }
        if (finishTimer) { clearTimeout(finishTimer); finishTimer = null }
        bot.removeListener('physicsTick', onTick)
        bot.removeListener(`blockUpdate:${pos}`, onBlockUpdate)
        unsubAbort()
        if (sendCancel && sentStart && hasClient) {
          try { bot._client.write('block_dig', { status: 1, location: pos, face: 0, sequence: 0 }) } catch (_) {}
        }
      }

      const done = (res, sendCancel = false) => {
        if (settled) return
        settled = true
        cleanup(sendCancel)
        resolve(res)
      }

      const unsubAbort = token.onCancel((why) => done({ ok: false, reason: why || 'cancelled', cancelled: true }, true))

      const onBlockUpdate = (_oldB, newB) => {
        if (!newB || isAirOrFluid(newB)) {
          done({ ok: true, block: block.name }, false)
        }
      }

      const checkSightTick = () => {
        if (token.cancelled()) {
          done({ ok: false, reason: token.reason() || 'cancelled', cancelled: true }, true)
          return false
        }
        const live = bot.blockAt(pos, false)
        if (!live || isAirOrFluid(live)) {
          done({ ok: true, block: block.name }, false)
          return false
        }
        if (nav?.head) {
          if (typeof nav.head.hold === 'function') nav.head.hold(0.8, { precise: true })
          nav.head.lookAtPoint(hit.intersect, 'fast')
        }
        const eye = eyePosFor(bot)
        const dir = nav?.head
          ? dirFromYawPitch(nav.head.yaw, nav.head.pitch)
          : dirFromYawPitch(bot.entity.yaw || 0, bot.entity.pitch || 0)
        const liveHit = raycastBlocks(bot, eye, dir, REACH + 0.15)
        const hitTarget = liveHit && Math.floor(liveHit.pos.x) === pos.x && Math.floor(liveHit.pos.y) === pos.y && Math.floor(liveHit.pos.z) === pos.z
        if (!hitTarget) {
          const visNow = findVisibleFace(bot, pos, eye, { maxReach: REACH + 0.15 })
          if (!visNow.visible) {
            done({ ok: false, reason: 'lost_sight', blocker: liveHit?.block?.name || visNow.blocker?.name || 'out_of_reach' }, true)
            return false
          }
          // Цель всё ещё видна, просто голова чуть сдвинулась — подправляем прицел
          if (nav?.head && visNow.hit) nav.head.lookAtPoint(visNow.hit.intersect, 'fast')
        }
        return true
      }

      let mockTicks = 0
      const onTick = () => {
        if (!checkSightTick()) return
        if (!hasClient) {
          mockTicks++
          const needTicks = isFast(ctx, opts) ? 2 : Math.max(2, Math.ceil(digMs / 50))
          if (mockTicks >= needTicks) {
            if (typeof bot._mockDig === 'function') bot._mockDig(pos, hit)
            else if (bot.fw && typeof bot.fw.put === 'function') bot.fw.put(pos.x, pos.y, pos.z, 'air')
            done({ ok: true, block: block.name }, false)
          }
        }
      }

      bot.on('physicsTick', onTick)
      bot.on(`blockUpdate:${pos}`, onBlockUpdate)

      if (hasClient) {
        sentStart = true
        bot._client.write('block_dig', { status: 0, location: pos, face: hit.faceId, sequence: 0 })
        bot.swingArm?.()
        if (digMs === 0) {
          // Мгновенно ломаемый блок (трава/листва/факел) — ждём подтверждения сервера
          finishTimer = setTimeout(() => {
            const live = bot.blockAt(pos, false)
            if (!live || isAirOrFluid(live)) done({ ok: true, block: block.name }, false)
            else done({ ok: false, reason: 'server_rejected' }, true)
          }, isFast(ctx, opts) ? 80 : 600)
        } else {
          swingTimer = setInterval(() => {
            if (!settled) bot.swingArm?.()
          }, 300)
          const waitBuffer = isFast(ctx, opts) ? 0 : randInt(35, 70)
          finishTimer = setTimeout(() => {
            if (settled || !checkSightTick()) return
            bot._client.write('block_dig', { status: 2, location: pos, face: hit.faceId, sequence: 0 })
            finishTimer = setTimeout(() => {
              const live = bot.blockAt(pos, false)
              if (!live || isAirOrFluid(live)) done({ ok: true, block: block.name }, false)
              else done({ ok: false, reason: 'server_rejected' }, false)
            }, isFast(ctx, opts) ? 60 : 1200)
          }, digMs + waitBuffer)
        }
      } else {
        // Fallback для FakeBot без _client: страховка на случай если step() не вызывают вручную
        finishTimer = setInterval(() => {
          if (!settled) onTick()
        }, isFast(ctx, opts) ? 10 : 50)
      }
    })
  }

  async function digInternal (targetPos, token, opts = {}) {
    const pos = toBlockVec(targetPos)
    if (!pos) return { ok: false, reason: 'invalid_pos' }
    if (token.cancelled()) return { ok: false, reason: token.reason() || 'cancelled', cancelled: true }

    let block = bot.blockAt(pos, false)
    if (!block || isAirOrFluid(block)) return { ok: true, block: 'air', alreadyAir: true }

    const safe = checkSelfPreservation(bot, pos)
    if (!safe.safe) return { ok: false, reason: safe.reason }

    const toolChoice = selectBestToolFor(bot, block, mcData, opts.durabilityFloor ?? 2)
    if (!toolChoice.ok) {
      return { ok: false, reason: toolChoice.reason, missingTier: toolChoice.missingTier }
    }

    // Проверяем видимость с текущей позиции, но не стоя прямо на ломаемом блоке
    const feet = bot.entity?.position?.floored()
    const standingOnTarget = feet && feet.x === pos.x && feet.z === pos.z && feet.y === pos.y + 1
    let vis = !standingOnTarget ? findVisibleFace(bot, pos) : { visible: false }
    let needSneak = false

    if (!vis.visible) {
      const vantages = findVantagePoints(bot, pos, { avoidTop: true })
      if (vantages.clear.length === 0) {
        if (vantages.softBlocked.length > 0 && (opts.softDepth || 0) < 2) {
          const sb = vantages.softBlocked[0]
          log('руки', `сбиваю мягкую преграду ${sb.softBlocker.block.name}`)
          const cleared = await digInternal(sb.softBlocker.pos, token, {
            ...opts,
            softDepth: (opts.softDepth || 0) + 1,
            collectDrops: false
          })
          if (!cleared.ok) return cleared
          return digInternal(pos, token, { ...opts, softDepth: (opts.softDepth || 0) + 1 })
        }
        const blocker = vantages.nearestBlocker?.name || vis.blocker?.name || 'unknown'
        saveInteractCase(bot, { action: 'dig', reason: 'occluded', blocker, targetPos: pos }, casesDir)
        return { ok: false, reason: 'occluded', blocker }
      }

      const best = vantages.clear[0]
      needSneak = best.sneak
      const alreadyAtBest = feet && feet.x === best.x && feet.y === best.y && feet.z === best.z
      if (!alreadyAtBest) {
        if (!nav?.goto) return { ok: false, reason: 'out_of_reach' }
        const vantageSet = new Set(vantages.clear.map(v => `${v.x},${v.y},${v.z}`))
        try {
          await nav.goto(new GoalInteract(bot, pos.x, pos.y, pos.z, REACH, null, { vantageSet, avoidTop: true }), {
            timeoutMs: opts.navTimeoutMs ?? 20000
          })
        } catch (err) {
          if (err?.cancelled || token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }
        }
        if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }
      }

      if (needSneak) {
        bot.setControlState?.('sneak', true)
        await pause(90, 140, token, opts)
      }
      vis = findVisibleFace(bot, pos)
      if (!vis.visible && vis.softBlocker && (opts.softDepth || 0) < 2) {
        if (needSneak) bot.setControlState?.('sneak', false)
        const cleared = await digInternal(vis.softBlocker.pos, token, {
          ...opts,
          softDepth: (opts.softDepth || 0) + 1,
          collectDrops: false
        })
        if (!cleared.ok) return cleared
        return digInternal(pos, token, { ...opts, softDepth: (opts.softDepth || 0) + 1 })
      }
      if (!vis.visible) {
        if (needSneak) bot.setControlState?.('sneak', false)
        const blocker = vis.blocker?.name || 'unknown'
        saveInteractCase(bot, { action: 'dig', reason: 'occluded', blocker, targetPos: pos }, casesDir)
        return { ok: false, reason: 'occluded', blocker }
      }
    }

    try {
      block = bot.blockAt(pos, false)
      if (!block || isAirOrFluid(block)) return { ok: true, block: 'air', alreadyAir: true }

      const eqOpts = { ...opts, checkCancel: () => { if (token.cancelled()) throw new Error('cancelled') } }
      if (toolChoice.useBareHand) {
        await equipBareHandHuman(ctx, eqOpts)
      } else if (toolChoice.tool) {
        await equipItemHuman(ctx, toolChoice.tool, eqOpts)
      }

      await pause(80, 160, token, opts)
      if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }

      await aimHeadAndWait(vis.hit.intersect, token, opts)
      if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }

      const digRes = await runDigAttempt(pos, vis.hit, block, token, opts)
      if (!digRes.ok) {
        if (digRes.reason === 'lost_sight' && !opts._retried && !token.cancelled()) {
          await pause(150, 250, token, opts)
          return digInternal(pos, token, { ...opts, _retried: true })
        }
        if (digRes.reason === 'lost_sight' || digRes.reason === 'server_rejected') {
          saveInteractCase(bot, { action: 'dig', reason: digRes.reason, blocker: digRes.blocker, targetPos: pos }, casesDir)
        }
        return digRes
      }

      await pause(100, 220, token, opts)
      if (opts.collectDrops !== false && !token.cancelled()) {
        await pickupInternal(pos.offset(0.5, 0.5, 0.5), token, opts)
      }
      return { ok: true, block: block.name, faceId: vis.hit.faceId }
    } finally {
      if (needSneak) bot.setControlState?.('sneak', false)
    }
  }

  async function digBlock (targetPos, opts = {}) {
    const pos = toBlockVec(targetPos)
    return runExclusive('копаю', pos ? `${pos.x} ${pos.y} ${pos.z}` : 'блок', (token) => digInternal(pos, token, opts))
  }

  function findAdjacentStandSpot (dest) {
    const botPos = bot.entity?.position
    const cands = []
    for (let dx = -2; dx <= 2; dx++) {
      for (let dz = -2; dz <= 2; dz++) {
        for (let dy = -1; dy <= 1; dy++) {
          const p = dest.offset(dx, dy, dz)
          if (p.x === dest.x && p.z === dest.z && (p.y === dest.y || p.y + 1 === dest.y)) continue
          const below = bot.blockAt(p.offset(0, -1, 0), false)
          const at = bot.blockAt(p, false)
          const head = bot.blockAt(p.offset(0, 1, 0), false)
          if (below?.boundingBox === 'block' && at?.name === 'air' && head?.name === 'air') {
            const safeClear = Math.max(Math.abs(dx), Math.abs(dz)) >= 2 || dy !== 0
            const d = (botPos ? p.distanceTo(botPos) : 0) + (safeClear ? 0 : 10)
            cands.push({ p, d })
          }
        }
      }
    }
    cands.sort((a, b) => a.d - b.d)
    return cands[0]?.p || null
  }

  async function placeInternal (destPos, itemQuery, token, opts = {}) {
    const dest = toBlockVec(destPos)
    if (!dest) return { ok: false, reason: 'invalid_pos' }
    if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }

    const cur = bot.blockAt(dest, false)
    if (cur && !isAirOrFluid(cur) && !isSoftObstacle(cur)) {
      return { ok: false, reason: 'occupied', blocker: cur.name }
    }

    const item = typeof itemQuery === 'object' && itemQuery?.name
      ? itemQuery
      : findItemByQuery(bot, itemQuery, mcData)
    if (!item) return { ok: false, reason: 'missing_item' }

    // 1. Если тело бота мешает клетке установки — отходим
    if (boxIntersectsBot(bot.entity?.position, dest)) {
      const side = findAdjacentStandSpot(dest)
      if (!side || !nav?.goto) return { ok: false, reason: 'body_in_way' }
      try {
        await nav.goto(new GoalBlock(side.x, side.y, side.z), { timeoutMs: 8000 })
      } catch (err) {
        if (err?.cancelled || token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }
      }
      if (boxIntersectsBot(bot.entity?.position, dest)) return { ok: false, reason: 'body_in_way' }
    }

    // 2. Ищем видимую опорную грань
    let anchor = findVisiblePlaceAnchor(bot, dest)
    if (!anchor) {
      // Ищем точку вокруг dest, с которой видна хоть одна опора
      const spots = []
      const botPos = bot.entity?.position
      for (let dx = -3; dx <= 3; dx++) {
        for (let dz = -3; dz <= 3; dz++) {
          for (let dy = -2; dy <= 2; dy++) {
            const p = dest.offset(dx, dy, dz)
            if (p.x === dest.x && p.z === dest.z && (p.y === dest.y || p.y + 1 === dest.y)) continue
            const below = bot.blockAt(p.offset(0, -1, 0), false)
            const at = bot.blockAt(p, false)
            const head = bot.blockAt(p.offset(0, 1, 0), false)
            if (below?.boundingBox === 'block' && at?.name === 'air' && head?.name === 'air') {
              const a = findVisiblePlaceAnchor(bot, dest, p.offset(0.5, 1.62, 0.5))
              if (a) spots.push({ p, d: botPos ? p.distanceTo(botPos) : 0 })
            }
          }
        }
      }
      spots.sort((a, b) => a.d - b.d)
      if (!spots.length || !nav?.goto) {
        saveInteractCase(bot, { action: 'place', reason: 'no_visible_anchor', destPos: dest }, casesDir)
        return { ok: false, reason: 'no_visible_anchor' }
      }
      try {
        await nav.goto(new GoalBlock(spots[0].p.x, spots[0].p.y, spots[0].p.z), { timeoutMs: 12000 })
      } catch (err) {
        if (err?.cancelled || token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }
      }
      anchor = findVisiblePlaceAnchor(bot, dest)
      if (!anchor) {
        saveInteractCase(bot, { action: 'place', reason: 'no_visible_anchor', destPos: dest }, casesDir)
        return { ok: false, reason: 'no_visible_anchor' }
      }
    }

    // 3. Экипируем блок живыми руками и плавно смотрим на грань опоры
    await equipItemHuman(ctx, item, { ...opts, checkCancel: () => { if (token.cancelled()) throw new Error('cancelled') } })
    await aimHeadAndWait(anchor.hit.intersect, token, opts)
    if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }

    const sneaked = isInteractiveBlock(anchor.refBlock.name)
    try {
      if (sneaked) {
        bot.setControlState?.('sneak', true)
        await pause(110, 180, token, opts)
      }
      if (token.cancelled()) return { ok: false, reason: 'cancelled', cancelled: true }

      if (typeof bot._placeBlockWithOptions === 'function') {
        await bot._placeBlockWithOptions(anchor.refBlock, anchor.faceVec, {
          forceLook: 'ignore',
          delta: anchor.hit.localDelta,
          swingArm: 'right'
        })
      } else if (typeof bot.placeBlock === 'function') {
        await bot.placeBlock(anchor.refBlock, anchor.faceVec)
      } else {
        return { ok: false, reason: 'place_unsupported' }
      }

      if (sneaked) await pause(80, 140, token, opts)
      await pause(100, 180, token, opts)
      return { ok: true, placed: item.name, pos: dest, sneaked, faceId: anchor.faceId }
    } catch (err) {
      saveInteractCase(bot, { action: 'place', reason: err?.message || 'place_failed', destPos: dest }, casesDir)
      return { ok: false, reason: err?.message || 'place_failed' }
    } finally {
      if (sneaked) bot.setControlState?.('sneak', false)
    }
  }

  async function placeBlock (destPos, itemQuery, opts = {}) {
    const dest = toBlockVec(destPos)
    return runExclusive('ставлю', String(itemQuery || 'блок'), (token) => placeInternal(dest, itemQuery, token, opts))
  }

  async function equipByQuery (query, opts = {}) {
    return runExclusive('беру', String(query || ''), async (token) => {
      const item = findItemByQuery(bot, query, mcData)
      if (!item) return { ok: false, reason: 'missing_item' }
      const res = await equipItemHuman(ctx, item, { ...opts, checkCancel: () => { if (token.cancelled()) throw new Error('cancelled') } })
      return { ...res, item: item.name }
    })
  }

  return {
    digBlock,
    placeBlock,
    pickupNearby,
    equipByQuery,
    cancel,
    busy: () => Boolean(active),
    status: () => active ? { busy: true, name: active.name, detail: active.detail } : { busy: false },
    saveCase: (meta) => saveInteractCase(bot, meta, casesDir)
  }
}

module.exports = {
  createActions,
  checkSelfPreservation,
  isInteractiveBlock,
  saveInteractCase
}
