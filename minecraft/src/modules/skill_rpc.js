'use strict'
// Тонкий RPC-модуль навыков для WS v2 (Core <-> Node): маршрутизирует навыки через agency.run(PRIORITY.COMMAND),
// переиспользуя уже существующие skills.js, survival.js, combat.js и nav.js без дублирования логики.
const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear } = require('../nav/goals')
const { ownerEntity } = require('../core/owner')
const { HOSTILE, PASSIVE } = require('./attention')

const SKILL_NAMES = Object.freeze([
  'goto_pos',
  'approach_entity',
  'follow',
  'stop',
  'scan_area',
  'inspect_container',
  'inspect_furnace',
  'eat_food',
  'flee_threat',
  'gather_block',
  'craft_item',
  'smelt_item',
  'build_structure',
  'sleep_bed'
])
const SKILL_SET = new Set(SKILL_NAMES)

const FURNACE_NAMES = ['furnace', 'blast_furnace', 'smoker']
const FURNACE_SET = new Set(FURNACE_NAMES)
const SCAN_STATIONS = new Set([
  'chest', 'trapped_chest', 'barrel', 'furnace', 'blast_furnace', 'smoker',
  'crafting_table', 'anvil', 'brewing_stand', 'enchanting_table', 'lectern'
])
const STATION_ALIASES = new Map([
  ['torch', 'torch'], ['факел', 'torch'],
  ['crafting_table', 'crafting_table'], ['верстак', 'crafting_table'],
  ['furnace', 'furnace'], ['печка', 'furnace'], ['печь', 'furnace'], ['печку', 'furnace'],
  ['smoker', 'smoker'], ['коптильня', 'smoker'],
  ['blast_furnace', 'blast_furnace'], ['плавильня', 'blast_furnace'],
  ['chest', 'chest'], ['сундук', 'chest'],
  ['bed', 'bed'], ['кровать', 'bed'], ['white_bed', 'bed']
])

function isPreemptionError (err) {
  const msg = String((err && (err.reason || err.message)) || '')
  return /^Preempted by /i.test(msg)
}

function isPassable (b) {
  if (!b) return false
  if (b.name === 'air' || b.name === 'cave_air' || b.name === 'void_air') return true
  return !b.boundingBox || b.boundingBox === 'empty'
}

function isHazardName (name) {
  return name === 'lava' || name === 'fire' || name === 'soul_fire' || name === 'magma_block' || name === 'cactus'
}

function clearMoveControls (bot) {
  if (!bot || typeof bot.setControlState !== 'function') return
  for (const k of ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']) {
    try { bot.setControlState(k, false) } catch (_) {}
  }
}

function posToArr (pos) {
  if (!pos) return null
  if (Array.isArray(pos) && pos.length >= 3) {
    return [Math.round(pos[0]), Math.round(pos[1]), Math.round(pos[2])]
  }
  if (typeof pos === 'object' && pos.x != null && pos.y != null && pos.z != null) {
    return [Math.round(pos.x), Math.round(pos.y), Math.round(pos.z)]
  }
  return null
}

function buildFallbackObs (bot) {
  if (!bot || !bot.entity || !bot.entity.position) return {}
  const p = bot.entity.position
  return {
    hp: Math.round(bot.health ?? 20),
    health: Math.round(bot.health ?? 20),
    food: Math.round(bot.food ?? 20),
    oxygen: Math.round(bot.oxygenLevel ?? 20),
    pos: [Math.round(p.x), Math.round(p.y), Math.round(p.z)]
  }
}

module.exports = {
  name: 'skill_rpc',
  deps: ['nav', 'agency', 'skills', 'survival', 'combat'],
  SKILL_NAMES,

  init (ctx) {
    const { bot, cfg = {}, log = () => {}, modules = {} } = ctx
    const nav = ctx.nav || (modules.nav && modules.nav.api) || (bot && bot.pur && bot.pur.nav) || (bot && bot.nav) || null
    const agencyMod = modules.agency || {}
    const agency = ctx.agency || agencyMod.api || (bot && bot.pur && bot.pur.agency) || (bot && bot.agency) || null
    const PRIORITY = agencyMod.PRIORITY || (agency && agency.PRIORITY) || { REFLEX: 100, COMBAT: 80, COMMAND: 50, NEED: 30, IDLE: 10 }
    const human = ctx.human || agencyMod.human || (agency && agency.human) || (bot && bot.pur && bot.pur.human) || null
    const memory = ctx.memory || agencyMod.memory || (agency && agency.memory) || (bot && bot.pur && bot.pur.memory) || null
    const survival = ctx.survival || (modules.survival && modules.survival.api) || (bot && bot.pur && bot.pur.survival) || null
    const combat = ctx.combat || (modules.combat && modules.combat.api) || (bot && bot.pur && bot.pur.combat) || null
    const skills = ctx.skills || (modules.skills && modules.skills.api) || (bot && bot.pur && bot.pur.skills) || null
    const getExplore = () => (modules.explore && modules.explore.api) || (bot && bot.explore) || null
    const getBridge = () => ctx.bridge || (bot && bot.bridge) || null

    const skillCtx = {
      ...ctx,
      nav,
      agency,
      human,
      memory,
      survival,
      combat,
      skills
    }

    let activeState = null // { id, name, taskId, startedAt, timer, settled, timedOut, cancelledExplicitly, died }
    let stopped = false

    const makeObs = (extra = null) => {
      const br = getBridge()
      const base = (br && typeof br.snapshot === 'function') ? br.snapshot() : buildFallbackObs(bot)
      if (extra && typeof extra === 'object') {
        return { ...base, ...extra }
      }
      return base
    }

    const emitResult = (payload) => {
      const msg = {
        id: String(payload.id || ''),
        ok: !!payload.ok,
        status: payload.status || (payload.ok ? 'done' : 'failed'),
        summary: String(payload.summary || ''),
        obs: payload.obs || makeObs()
      }
      if (bot && typeof bot.emit === 'function') {
        bot.emit('pur_skill_result', msg)
      }
      const br = getBridge()
      // Если мост не подписан на pur_skill_result (например, в изолированном тесте), отправляем напрямую
      if (br && typeof br.sendSkillResult === 'function' && (!bot || !bot.listenerCount || bot.listenerCount('pur_skill_result') === 0)) {
        br.sendSkillResult(msg)
      }
      return msg
    }

    const lookSmooth = async (act, point, holdMs = 1200) => {
      if (!point) return
      if (human && typeof human.lookAtSmooth === 'function') {
        await human.lookAtSmooth(point, {
          speed: 'normal',
          holdMs,
          maxMs: (ctx.fastMode || cfg.fastMode) ? 15 : 350,
          act
        })
        return
      }
      if (nav && nav.head) {
        if (typeof nav.head.hold === 'function') nav.head.hold(holdMs / 1000)
        if (typeof nav.head.lookAtPoint === 'function') nav.head.lookAtPoint(point, 'normal')
      }
    }

    const lookDirHorizontal = () => {
      const yaw = (bot && bot.entity && typeof bot.entity.yaw === 'number') ? bot.entity.yaw : 0
      const dx = -Math.sin(yaw)
      const dz = -Math.cos(yaw)
      if (Math.abs(dx) >= Math.abs(dz)) return new Vec3(dx >= 0 ? 1 : -1, 0, 0)
      return new Vec3(0, 0, dz >= 0 ? 1 : -1)
    }

    function findTargetEntity (params = {}) {
      if (!bot || !bot.entity || !bot.entity.position) return null
      const me = bot.entity.position
      const maxDist = Math.max(2, Math.min(64, Number(params.max_dist) || 32))

      if (params.entity_id != null) {
        const direct = bot.entities && bot.entities[params.entity_id]
        if (direct && direct.isValid !== false && direct.position) return direct
        for (const e of Object.values(bot.entities || {})) {
          if (e && e.isValid !== false && e.id === params.entity_id && e.position) return e
        }
        return null
      }

      const rawTarget = String(params.target || params.name || '').trim()
      const lower = rawTarget.toLowerCase()
      if (!lower || lower === 'owner' || lower === 'хозяин') {
        const own = ownerEntity(bot, cfg)
        if (own && own.isValid !== false && own.position && own.position.distanceTo(me) <= maxDist) return own
        if (!lower) return null
      }

      // Проверяем игроков по нику
      for (const [uname, pl] of Object.entries(bot.players || {})) {
        if (!pl || !pl.entity || pl.entity === bot.entity || pl.entity.isValid === false || !pl.entity.position) continue
        if (uname.toLowerCase() === lower || String(pl.username || '').toLowerCase() === lower) {
          if (pl.entity.position.distanceTo(me) <= maxDist) return pl.entity
        }
      }

      // Проверяем сущности по имени (включая русские алиасы через skills.resolveMob)
      let mobId = lower
      if (skills && typeof skills.resolveMob === 'function') {
        const resolved = skills.resolveMob(rawTarget)
        if (resolved && resolved.id) mobId = resolved.id.toLowerCase()
      }

      let best = null
      let bestDist = Infinity
      for (const e of Object.values(bot.entities || {})) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        const eName = String(e.name || '').toLowerCase()
        const eUser = String(e.username || '').toLowerCase()
        if (eName === mobId || eName === lower || eUser === lower) {
          const d = e.position.distanceTo(me)
          if (d <= maxDist && d < bestDist) {
            best = e
            bestDist = d
          }
        }
      }
      return best
    }

    function findSafeGroundAt (x, approxY, z, dyRange = 4) {
      if (!bot || typeof bot.blockAt !== 'function') return null
      for (let dy = dyRange; dy >= -dyRange; dy--) {
        const y = approxY + dy
        const below = bot.blockAt(new Vec3(x, y - 1, z), false)
        const at = bot.blockAt(new Vec3(x, y, z), false)
        const above = bot.blockAt(new Vec3(x, y + 1, z), false)
        if (!below || !at || !above) continue
        if (below.boundingBox !== 'block' || isHazardName(below.name)) continue
        if (!isPassable(at) || !isPassable(above)) continue
        if (isHazardName(at.name) || isHazardName(above.name)) continue
        return y
      }
      return null
    }

    function scanArea (params = {}) {
      const radius = Math.max(4, Math.min(32, Number(params.radius) || 16))
      const customBlocks = Array.isArray(params.blocks) && params.blocks.length
        ? new Set(params.blocks.map(b => String(b).trim().toLowerCase()))
        : null
      const me = bot && bot.entity && bot.entity.position
      if (!me) return { ok: false, summary: 'нет позиции бота' }

      const blocksFound = {}
      const addBlock = (name, pos) => {
        if (!blocksFound[name]) blocksFound[name] = []
        if (blocksFound[name].length < 6) {
          blocksFound[name].push([Math.round(pos.x), Math.round(pos.y), Math.round(pos.z)])
        }
      }

      const matchBlock = (b) => {
        if (!b || !b.name || b.name === 'air') return false
        if (customBlocks) return customBlocks.has(b.name)
        if (SCAN_STATIONS.has(b.name)) return true
        if (b.name.endsWith('_bed') || b.name.endsWith('_ore') || b.name.endsWith('_log')) return true
        if (b.name === 'lava' || b.name === 'water') return true
        return false
      }

      if (typeof bot.findBlocks === 'function') {
        const positions = bot.findBlocks({ matching: matchBlock, maxDistance: radius, count: 48 }) || []
        for (const p of positions) {
          if (!p || p.x == null) continue
          const b = bot.blockAt(p, false)
          if (b && matchBlock(b)) addBlock(b.name, p)
        }
      } else if (typeof bot.blockAt === 'function') {
        const r = Math.min(radius, 12)
        const base = me.floored()
        for (let dx = -r; dx <= r; dx++) {
          for (let dy = -3; dy <= 5; dy++) {
            for (let dz = -r; dz <= r; dz++) {
              if (dx * dx + dy * dy + dz * dz > radius * radius) continue
              const p = base.offset(dx, dy, dz)
              const b = bot.blockAt(p, false)
              if (b && matchBlock(b)) addBlock(b.name, p)
            }
          }
        }
      }

      const players = []
      const hostiles = []
      const passives = []
      for (const [uname, pl] of Object.entries(bot.players || {})) {
        if (uname === bot.username || !pl || !pl.entity || !pl.entity.position) continue
        const d = pl.entity.position.distanceTo(me)
        if (d <= radius) players.push({ name: uname, dist: Math.round(d * 10) / 10, pos: posToArr(pl.entity.position) })
      }
      for (const e of Object.values(bot.entities || {})) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        const d = e.position.distanceTo(me)
        if (d > radius) continue
        if (HOSTILE.has(e.name)) hostiles.push({ name: e.name, id: e.id, dist: Math.round(d * 10) / 10, pos: posToArr(e.position) })
        else if (PASSIVE.has(e.name)) passives.push({ name: e.name, id: e.id, dist: Math.round(d * 10) / 10 })
      }
      hostiles.sort((a, b) => a.dist - b.dist)
      passives.sort((a, b) => a.dist - b.dist)

      const places = (memory && typeof memory.listPlaces === 'function')
        ? (memory.listPlaces() || []).slice(0, 10).map(pl => ({ name: pl.name || pl.key, pos: posToArr(pl) }))
        : []
      const chests = (memory && typeof memory.listChests === 'function')
        ? (memory.listChests((bot.game && bot.game.dimension) || 'overworld') || []).slice(0, 8)
        : []

      const blockKeys = Object.keys(blocksFound)
      const parts = []
      if (blockKeys.length) parts.push('блоки: ' + blockKeys.slice(0, 6).map(k => `${k}(${blocksFound[k].length})`).join(', '))
      if (hostiles.length) parts.push('угрозы: ' + hostiles.slice(0, 4).map(h => `${h.name} ${h.dist}м`).join(', '))
      if (passives.length) parts.push('мобы: ' + passives.slice(0, 4).map(m => `${m.name} ${m.dist}м`).join(', '))
      if (players.length) parts.push('игроки: ' + players.map(p => `${p.name} ${p.dist}м`).join(', '))
      const summary = parts.length ? parts.join('; ') : `осмотрелась в радиусе ${radius}м — ничего примечательного`

      return {
        ok: true,
        summary,
        extraObs: {
          scan: {
            radius,
            blocks: blocksFound,
            players: players.slice(0, 8),
            hostiles: hostiles.slice(0, 8),
            passives: passives.slice(0, 8),
            places,
            chestsCount: chests.length
          }
        }
      }
    }

    async function inspectFurnaceSkill (act, params = {}, timeoutMs = 20000) {
      act.check()
      if (!bot || !bot.entity) return { ok: false, summary: 'бот не в мире' }
      const maxDist = Math.max(4, Math.min(32, Number(params.max_distance) || 16))

      let blk = null
      if (params.x != null && params.y != null && params.z != null) {
        const p = new Vec3(Math.floor(Number(params.x)), Math.floor(Number(params.y)), Math.floor(Number(params.z)))
        const cand = bot.blockAt(p, false)
        if (cand && FURNACE_SET.has(cand.name)) blk = cand
      }
      if (!blk && skills && typeof skills.findNearbyFurnace === 'function') {
        blk = skills.findNearbyFurnace(bot, FURNACE_NAMES, maxDist)
      }
      if (!blk && typeof bot.findBlocks === 'function') {
        const list = bot.findBlocks({ matching: b => b && FURNACE_SET.has(b.name), maxDistance: maxDist, count: 8 }) || []
        if (list.length) blk = bot.blockAt(list[0], false)
      }
      if (!blk) return { ok: false, summary: 'печка поблизости не найдена' }

      const sPos = blk.position
      if (sPos && bot.entity.position.distanceTo(sPos.offset(0.5, 0.5, 0.5)) > 3.2 && nav && typeof nav.goto === 'function') {
        await nav.goto(new GoalNear(sPos.x, sPos.y, sPos.z, 2.2), { timeoutMs: Math.min(timeoutMs, 20000) })
        act.check()
      }
      if (sPos) await lookSmooth(act, sPos.offset(0.5, 0.5, 0.5), 1400)
      act.check()

      if (typeof bot.openFurnace !== 'function') {
        return { ok: false, summary: 'openFurnace не поддерживается' }
      }

      const f = await bot.openFurnace(blk)
      try {
        await act.sleep((ctx.fastMode || cfg.fastMode) ? 10 : 250)
        const inp = typeof f.inputItem === 'function' ? f.inputItem() : null
        const fuel = typeof f.fuelItem === 'function' ? f.fuelItem() : null
        const out = typeof f.outputItem === 'function' ? f.outputItem() : null
        const info = {
          station: blk.name,
          pos: posToArr(sPos),
          input: inp && inp.count > 0 ? { name: inp.name, count: inp.count } : null,
          fuel: fuel && fuel.count > 0 ? { name: fuel.name, count: fuel.count } : null,
          output: out && out.count > 0 ? { name: out.name, count: out.count } : null,
          burning: (f.fuel || 0) > 0,
          progress: Number(f.progress || 0)
        }
        let summary = 'печка пуста'
        if (info.output) summary = `в печке готово: ${info.output.name} x${info.output.count}`
        else if (info.input) summary = `в печке плавится: ${info.input.name} x${info.input.count}`
        else if (info.fuel) summary = `в печке только топливо (${info.fuel.name} x${info.fuel.count})`
        return { ok: true, summary, extraObs: { furnace: info } }
      } finally {
        try { f.close() } catch (_) {}
      }
    }

    async function fleeThreatSkill (act, params = {}, timeoutMs = 15000) {
      act.check()
      if (!bot || !bot.entity || !bot.entity.position) return { ok: false, summary: 'бот не в мире' }
      const me = bot.entity.position
      const maxScan = Math.max(6, Math.min(32, Number(params.max_dist) || 20))
      const wantDist = Math.max(6, Math.min(20, Number(params.distance) || 10))
      const filterName = params.target ? String(params.target).trim().toLowerCase() : null

      let nearest = null
      let nearestDist = Infinity
      for (const e of Object.values(bot.entities || {})) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        if (filterName ? String(e.name || '').toLowerCase() !== filterName : !HOSTILE.has(e.name)) continue
        const d = e.position.distanceTo(me)
        if (d <= maxScan && d < nearestDist) {
          nearest = e
          nearestDist = d
        }
      }

      if (!nearest) {
        return { ok: true, summary: 'угроз рядом нет', extraObs: { fled: false } }
      }

      const awayX = me.x - nearest.position.x
      const awayZ = me.z - nearest.position.z
      const len = Math.hypot(awayX, awayZ) || 1
      const baseAngle = Math.atan2(awayZ / len, awayX / len)

      let dest = null
      const angles = [0, 0.45, -0.45, 0.9, -0.9, 1.35, -1.35]
      for (const dAng of angles) {
        const ang = baseAngle + dAng
        for (const r of [wantDist, Math.max(5, wantDist * 0.7), 5]) {
          const tx = Math.floor(me.x + Math.cos(ang) * r)
          const tz = Math.floor(me.z + Math.sin(ang) * r)
          const gy = findSafeGroundAt(tx, Math.floor(me.y), tz, 4)
          if (gy !== null) {
            dest = new Vec3(tx, gy, tz)
            break
          }
        }
        if (dest) break
      }

      if (dest && nav && typeof nav.goto === 'function') {
        act.setDetail(`отступаю от ${nearest.name}`)
        await nav.goto(new GoalNear(dest.x + 0.5, dest.y + 0.6, dest.z + 0.5, 1.8), {
          hurry: true,
          timeoutMs: Math.min(timeoutMs, 15000)
        })
        act.check()
        const newDist = nearest.isValid !== false && nearest.position
          ? Math.round(bot.entity.position.distanceTo(nearest.position) * 10) / 10
          : null
        return {
          ok: true,
          summary: `отступила от ${nearest.name}` + (newDist != null ? ` (теперь ${newDist}м)` : ''),
          extraObs: { fled: true, threat: nearest.name, new_dist: newDist }
        }
      }

      // Фоллбек без доступного маршрута: короткий рывок прочь
      try {
        const runYaw = Math.atan2(-(awayX / len), -(awayZ / len))
        if (nav && nav.head && typeof nav.head.aim === 'function') nav.head.aim(runYaw, 0, 'fast')
        bot.setControlState('forward', true)
        bot.setControlState('sprint', true)
        await act.sleep((ctx.fastMode || cfg.fastMode) ? 40 : Math.min(1200, timeoutMs))
      } finally {
        clearMoveControls(bot)
      }
      return { ok: true, summary: `отбежала от ${nearest.name}`, extraObs: { fled: true, threat: nearest.name } }
    }

    async function runSkillBody (act, name, params, timeoutMs) {
      act.check()
      switch (name) {
        case 'goto_pos': {
          const x = Number(params.x)
          const y = Number(params.y)
          const z = Number(params.z)
          if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
            return { ok: false, summary: 'неверные координаты goto_pos' }
          }
          if (!nav || typeof nav.goto !== 'function') return { ok: false, summary: 'навигация недоступна' }
          act.setDetail(`иду к (${Math.round(x)}, ${Math.round(y)}, ${Math.round(z)})`)
          const radius = params.radius != null ? Number(params.radius) : null
          const goal = (radius && Number.isFinite(radius) && radius > 0)
            ? new GoalNear(x, y, z, radius)
            : new GoalBlock(Math.round(x), Math.round(y), Math.round(z))
          await nav.goto(goal, { hurry: !!params.hurry, timeoutMs })
          act.check()
          return { ok: true, summary: `пришла к (${Math.round(x)}, ${Math.round(y)}, ${Math.round(z)})` }
        }

        case 'approach_entity': {
          const ent = findTargetEntity(params)
          if (!ent || !ent.position) {
            return { ok: false, summary: `сущность ${params.target || params.name || ''} не найдена` }
          }
          const r = Math.max(1.0, Math.min(6.0, Number(params.radius) || 2.2))
          if (bot.entity.position.distanceTo(ent.position) > r && nav && typeof nav.goto === 'function') {
            act.setDetail(`подхожу к ${ent.username || ent.name || 'цели'}`)
            await nav.goto(new GoalNear(ent.position.x, ent.position.y + 0.5, ent.position.z, r), {
              hurry: !!params.hurry,
              timeoutMs
            })
            act.check()
          }
          const eyeY = ent.name === 'enderman' ? 0.8 : 1.4
          await lookSmooth(act, ent.position.offset(0, eyeY, 0), 1200)
          const dist = Math.round(bot.entity.position.distanceTo(ent.position) * 10) / 10
          return {
            ok: true,
            summary: `подошла к ${ent.username || ent.name} (${dist}м)`,
            extraObs: { target: ent.username || ent.name, dist }
          }
        }

        case 'follow': {
          const ent = findTargetEntity({ target: params.target || 'owner', max_dist: 64 })
          if (!ent) return { ok: false, summary: 'не вижу за кем идти' }
          const dist = Math.max(1.5, Math.min(8.0, Number(params.distance) || 2.5))
          if (agency && typeof agency.setMode === 'function') agency.setMode('follow')
          const resolveFn = (!params.target || params.target === 'owner')
            ? () => ownerEntity(bot, cfg)
            : () => findTargetEntity({ target: params.target, max_dist: 64 })
          if (nav && typeof nav.follow === 'function') {
            nav.follow(ent, dist, { resolve: resolveFn })
          }
          if (params.duration_ms && Number(params.duration_ms) > 0) {
            await act.sleep(Math.min(timeoutMs, Number(params.duration_ms)))
          }
          return { ok: true, summary: `иду за ${ent.username || ent.name}` }
        }

        case 'scan_area': {
          return scanArea(params)
        }

        case 'inspect_container': {
          if (!skills || typeof skills.inspectChest !== 'function') {
            return { ok: false, summary: 'навык inspectChest недоступен' }
          }
          let explicitPos = null
          if (params.x != null && params.y != null && params.z != null) {
            explicitPos = new Vec3(Math.floor(Number(params.x)), Math.floor(Number(params.y)), Math.floor(Number(params.z)))
          }
          const res = await skills.inspectChest(skillCtx, act, explicitPos, {
            maxDistance: Number(params.max_distance) || 24,
            navTimeoutMs: Math.min(timeoutMs, 25000)
          })
          if (!res || !res.ok) {
            return { ok: false, summary: `не удалось осмотреть контейнер: ${(res && res.reason) || 'не найден'}` }
          }
          const items = res.items || []
          const preview = items.slice(0, 6).map(i => `${i.name} x${i.count}`).join(', ')
          return {
            ok: true,
            summary: items.length ? `в сундуке: ${preview}` : 'сундук пуст',
            extraObs: { container: { pos: posToArr(res.pos), items } }
          }
        }

        case 'inspect_furnace': {
          return inspectFurnaceSkill(act, params, timeoutMs)
        }

        case 'eat_food': {
          if (!survival || typeof survival.eatNow !== 'function') {
            return { ok: false, summary: 'модуль survival недоступен' }
          }
          const res = await survival.eatNow(act)
          if (res && res.ok !== false) {
            return { ok: true, summary: `перекусила${res.eaten ? ' (' + res.eaten + ')' : ''}`, extraObs: { eaten: res.eaten || null } }
          }
          return { ok: false, summary: `не удалось поесть: ${(res && res.reason) || 'нет еды'}` }
        }

        case 'flee_threat': {
          return fleeThreatSkill(act, params, timeoutMs)
        }

        case 'gather_block': {
          if (!skills || typeof skills.gatherResource !== 'function') {
            return { ok: false, summary: 'навык gatherResource недоступен' }
          }
          const key = params.block || params.item || params.resource || 'log'
          const count = Math.max(1, Math.min(64, Number(params.count) || 4))
          const res = await skills.gatherResource(skillCtx, act, key, count, {
            maxDistance: Number(params.max_distance) || 40
          })
          if (res && res.ok) {
            return {
              ok: true,
              summary: `добыла ${res.item || key} x${res.gathered || count}`,
              extraObs: { gathered: res.gathered || count, item: res.item || key }
            }
          }
          return {
            ok: false,
            summary: `не удалось добыть ${key}: ${(res && res.reason) || 'не найдено'}${res && res.neededTool ? ' (нужен ' + res.neededTool + ')' : ''}`,
            extraObs: { reason: res && res.reason, neededTool: res && res.neededTool }
          }
        }

        case 'craft_item': {
          const item = params.item || params.target
          if (!item) return { ok: false, summary: 'не указан предмет для крафта' }
          const count = Math.max(1, Math.min(64, Number(params.count) || 1))
          const fn = (params.direct || !skills.achieveItem) ? skills.craftItem : skills.achieveItem
          if (typeof fn !== 'function') return { ok: false, summary: 'навык крафта недоступен' }
          const res = await fn(skillCtx, act, item, count)
          if (res && res.ok) {
            return {
              ok: true,
              summary: `скрафтила ${res.item || item} x${count}`,
              extraObs: { crafted: res.item || item, count }
            }
          }
          return { ok: false, summary: `не удалось скрафтить ${item}: ${(res && res.reason) || 'не хватает ресурсов'}` }
        }

        case 'smelt_item': {
          const item = params.item || params.target
          if (!item) return { ok: false, summary: 'не указан предмет для плавки' }
          if (!skills || typeof skills.smeltItem !== 'function') {
            return { ok: false, summary: 'навык smeltItem недоступен' }
          }
          const count = Math.max(1, Math.min(64, Number(params.count) || 1))
          const res = await skills.smeltItem(skillCtx, act, item, count, {
            autoFurnace: params.auto_furnace !== false,
            timeoutMs
          })
          if (res && res.ok) {
            return {
              ok: true,
              summary: `переплавила ${res.item || item} x${res.smelted || count}`,
              extraObs: { smelted: res.smelted || count, item: res.item || item }
            }
          }
          return { ok: false, summary: `не удалось переплавить ${item}: ${(res && res.reason) || 'ошибка плавки'}` }
        }

        case 'build_structure': {
          const raw = String(params.structure || params.kind || params.name || 'shelter').trim().toLowerCase()
          const count = Math.max(1, Math.min(32, Number(params.count || params.length) || 5))
          const height = Math.max(1, Math.min(12, Number(params.height) || 3))
          let res = null
          if (raw === 'shelter' || raw === 'укрытие' || raw === 'домик') {
            res = await skills.buildShelter(skillCtx, act)
          } else if (raw === 'bridge' || raw === 'мост') {
            res = await skills.buildBridge(skillCtx, act, count, lookDirHorizontal())
          } else if (raw === 'stairs' || raw === 'лестница') {
            res = await skills.buildStairs(skillCtx, act, count, lookDirHorizontal())
          } else if (raw === 'wall' || raw === 'стена') {
            res = await skills.buildWall(skillCtx, act, count, height, lookDirHorizontal())
          } else if (STATION_ALIASES.has(raw)) {
            const st = STATION_ALIASES.get(raw)
            if (st === 'torch') res = await skills.placeTorchHere(skillCtx, act)
            else res = await skills.placeWorkstation(skillCtx, act, st)
          } else {
            return { ok: false, summary: `неизвестная постройка: ${raw}` }
          }
          if (res && res.ok) {
            return { ok: true, summary: `построила ${raw}`, extraObs: { structure: raw, placed: res.placed || 1 } }
          }
          return { ok: false, summary: `не удалось построить ${raw}: ${(res && res.reason) || 'нет блоков'}` }
        }

        case 'sleep_bed': {
          if (!survival || typeof survival.sleepNow !== 'function') {
            return { ok: false, summary: 'модуль survival недоступен' }
          }
          const res = await survival.sleepNow(act, { force: !!params.force })
          if (res && res.ok) {
            return { ok: true, summary: 'легла спать', extraObs: { bed: res.bed || null } }
          }
          return { ok: false, summary: `не удалось лечь спать: ${(res && res.reason) || 'нет кровати или ещё день'}` }
        }

        default:
          return { ok: false, summary: `неизвестный навык: ${name}` }
      }
    }

    function cancelRunning (reason = 'cancelled', explicit = true) {
      const cur = activeState
      if (cur && !cur.settled) {
        if (explicit) cur.cancelledExplicitly = true
        if (cur.timer) {
          clearTimeout(cur.timer)
          cur.timer = null
        }
        if (agency) {
          try { agency.cancel(cur.taskId) } catch (_) {}
        }
      }
      if (nav && typeof nav.stop === 'function') {
        try { nav.stop() } catch (_) {}
      }
    }

    async function handleSkill (msg) {
      if (stopped || !msg || typeof msg !== 'object') return null
      const id = String(msg.id || '')
      const name = String(msg.name || '').trim().toLowerCase()
      const params = (msg.params && typeof msg.params === 'object') ? msg.params : {}
      const rawTimeout = Number(msg.timeout_ms)
      const timeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0
        ? Math.max(50, Math.min(120000, rawTimeout))
        : 25000

      if (!SKILL_SET.has(name)) {
        return emitResult({
          id,
          ok: false,
          status: 'failed',
          summary: `неизвестный навык: ${name || '(пусто)'}`,
          obs: makeObs()
        })
      }

      // Навык stop выполняется мгновенно, отменяя активную задачу и переводя в stay
      if (name === 'stop') {
        cancelRunning('rpc_stop', true)
        const exp = getExplore()
        if (exp && typeof exp.stop === 'function' && exp.isActive && exp.isActive()) exp.stop('rpc_stop')
        if (combat && typeof combat.stopCombat === 'function') {
          try { combat.stopCombat('stop') } catch (_) {}
        }
        if (agency) {
          try { agency.cancelAll('rpc_stop') } catch (_) {}
          try { if (typeof agency.setMode === 'function') agency.setMode('stay') } catch (_) {}
        }
        return emitResult({ id, ok: true, status: 'done', summary: 'остановилась', obs: makeObs() })
      }

      if (!bot || !bot.entity) {
        return emitResult({ id, ok: false, status: 'failed', summary: 'бот не в мире', obs: makeObs() })
      }

      // Если уже выполняется другой RPC-навык, аккуратно вытесняем его
      if (activeState && !activeState.settled) {
        cancelRunning('replaced_by_new_skill', true)
      }

      const taskId = `rpc:${id || Date.now()}`
      const st = {
        id,
        name,
        taskId,
        startedAt: Date.now(),
        timer: null,
        settled: false,
        timedOut: false,
        cancelledExplicitly: false,
        died: false
      }
      activeState = st

      const finishOnce = (ok, status, summary, extraObs = null) => {
        if (st.settled) return null
        st.settled = true
        if (st.timer) {
          clearTimeout(st.timer)
          st.timer = null
        }
        if (activeState === st) activeState = null
        return emitResult({
          id,
          ok,
          status,
          summary,
          obs: makeObs(extraObs)
        })
      }

      st.timer = setTimeout(() => {
        if (st.settled) return
        st.timedOut = true
        if (agency) {
          try { agency.cancel(taskId) } catch (_) {}
        }
        if (nav && typeof nav.stop === 'function') {
          try { nav.stop() } catch (_) {}
        }
        finishOnce(false, 'timeout', `таймаут навыка ${name} (${timeoutMs}мс)`)
      }, timeoutMs)
      if (st.timer.unref) st.timer.unref()

      log('skill_rpc', `запуск [${name}] id=${id}`)

      const execFn = async (act) => {
        const res = await runSkillBody(act, name, params, timeoutMs)
        return res
      }

      try {
        let res
        if (agency && typeof agency.run === 'function') {
          res = await agency.run({
            id: taskId,
            name: `rpc:${name}`,
            priority: PRIORITY.COMMAND,
            replace: true,
            resumable: false,
            preemptible: true,
            meta: { rpcId: id, skill: name },
            fn: execFn
          })
        } else {
          const fallbackAct = {
            id: taskId,
            name: `rpc:${name}`,
            priority: PRIORITY.COMMAND,
            meta: {},
            cancelled: () => st.settled || st.timedOut || st.cancelledExplicitly,
            check () {
              if (this.cancelled()) {
                const e = new Error('Task cancelled')
                e.cancelled = true
                throw e
              }
            },
            sleep: (ms) => new Promise(r => setTimeout(r, ms)),
            setDetail () {},
            holdHead: () => false
          }
          res = await execFn(fallbackAct)
        }
        if (st.settled) return null
        const ok = !!(res && res.ok)
        return finishOnce(ok, ok ? 'done' : 'failed', (res && res.summary) || (ok ? 'выполнено' : 'не удалось'), res && res.extraObs)
      } catch (err) {
        if (st.settled) return null
        if (st.timedOut) {
          return finishOnce(false, 'timeout', `таймаут навыка ${name}`)
        }
        if (st.died) {
          return finishOnce(false, 'cancelled', `погибла во время ${name}`)
        }
        if (st.cancelledExplicitly) {
          return finishOnce(false, 'cancelled', `навык ${name} отменён`)
        }
        if (err && err.cancelled) {
          if (isPreemptionError(err)) {
            return finishOnce(false, 'failed', `прервано приоритетной задачей: ${err.message || ''}`.trim())
          }
          return finishOnce(false, 'cancelled', `отменено: ${err.reason || err.message || 'stop'}`)
        }
        log('ошибка', `skill_rpc ${name}: ${(err && (err.stack || err.message)) || err}`)
        return finishOnce(false, 'failed', `ошибка ${name}: ${(err && err.message) || String(err)}`)
      }
    }

    function handleCancel (msg = {}) {
      const targetId = msg && msg.id ? String(msg.id) : ''
      if (activeState && !activeState.settled && (!targetId || activeState.id === targetId)) {
        const cur = activeState
        cur.cancelledExplicitly = true
        if (cur.timer) {
          clearTimeout(cur.timer)
          cur.timer = null
        }
        if (agency) {
          try { agency.cancel(cur.taskId) } catch (_) {}
        }
        if (nav && typeof nav.stop === 'function') {
          try { nav.stop() } catch (_) {}
        }
        return true
      }
      if (!targetId && agency) {
        try { agency.cancelAll('core_cancel') } catch (_) {}
        return true
      }
      return false
    }

    const onCoreSkill = (msg) => {
      handleSkill(msg).catch((e) => log('ошибка', 'core_skill: ' + (e && e.message)))
    }
    const onCoreCancel = (msg) => {
      handleCancel(msg)
    }
    const onDeath = () => {
      if (activeState && !activeState.settled) {
        activeState.died = true
        cancelRunning('death', false)
      }
    }

    if (bot && typeof bot.on === 'function') {
      bot.on('core_skill', onCoreSkill)
      bot.on('core_cancel', onCoreCancel)
      bot.on('death', onDeath)
    }

    const api = {
      SKILL_NAMES,
      handleSkill,
      handleCancel,
      listSkills: () => [...SKILL_NAMES],
      activeSkill: () => activeState && !activeState.settled
        ? { id: activeState.id, name: activeState.name, startedAt: activeState.startedAt }
        : null
    }

    ctx.skillRpc = api
    if (bot) {
      bot.skillRpc = api
      bot.pur = Object.assign(bot.pur || {}, { skillRpc: api })
    }

    return {
      api,
      stop () {
        stopped = true
        cancelRunning('module_stop', true)
        if (bot && typeof bot.removeListener === 'function') {
          bot.removeListener('core_skill', onCoreSkill)
          bot.removeListener('core_cancel', onCoreCancel)
          bot.removeListener('death', onDeath)
        }
      }
    }
  }
}
