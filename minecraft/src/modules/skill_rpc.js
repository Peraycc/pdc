'use strict'
// Тонкий RPC-модуль навыков для WS v2 (Core <-> Node) поверх nav и interact (Слой 1).
const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear, GoalInteract } = require('../nav/goals')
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
const LAYER2_4_SKILLS = new Set(['craft_item', 'smelt_item', 'build_structure', 'eat_food', 'flee_threat', 'sleep_bed'])

const SCAN_STATIONS = new Set([
  'chest', 'trapped_chest', 'barrel', 'furnace', 'blast_furnace', 'smoker',
  'crafting_table', 'anvil', 'brewing_stand', 'enchanting_table', 'lectern'
])
const FURNACE_SET = new Set(['furnace', 'blast_furnace', 'smoker'])

function posToArr (pos) {
  if (!pos) return null
  if (Array.isArray(pos) && pos.length >= 3) return [Math.round(pos[0]), Math.round(pos[1]), Math.round(pos[2])]
  if (typeof pos === 'object' && pos.x != null && pos.y != null && pos.z != null) {
    return [Math.round(pos.x), Math.round(pos.y), Math.round(pos.z)]
  }
  return null
}

function buildFallbackObs (bot) {
  if (!bot?.entity?.position) return {}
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
  deps: ['nav', 'interact'],
  SKILL_NAMES,

  init (ctx) {
    const { bot, cfg = {}, bus, log = () => {}, modules = {} } = ctx
    const nav = ctx.nav || modules.nav?.api || bot?.nav || null
    const interact = ctx.interact || modules.interact?.api || bot?.interact || null
    const getExplore = () => modules.explore?.api || bot?.explore || null
    const getBridge = () => ctx.bridge || bot?.bridge || null

    let activeState = null // { id, name, startedAt, timer, settled, timedOut, cancelledExplicitly, died }
    let stopped = false

    const makeObs = (extra = null) => {
      const br = getBridge()
      const base = (br && typeof br.snapshot === 'function') ? br.snapshot() : buildFallbackObs(bot)
      return extra ? { ...base, ...extra } : base
    }

    const emitResult = (res) => {
      if (bot && typeof bot.emit === 'function') bot.emit('pur_skill_result', res)
      const br = getBridge()
      if (br && typeof br.sendSkillResult === 'function' && (!bot?.listenerCount || bot.listenerCount('pur_skill_result') === 0)) {
        br.sendSkillResult(res)
      }
      return res
    }

    function cancelRunning (reason = 'replaced', explicit = false) {
      if (!activeState || activeState.settled) return false
      const cur = activeState
      if (explicit) cur.cancelledExplicitly = true
      if (cur.timer) { clearTimeout(cur.timer); cur.timer = null }
      if (interact && typeof interact.cancel === 'function') interact.cancel(reason)
      if (nav && typeof nav.stop === 'function') nav.stop()
      return true
    }

    async function lookAtPointSmooth (point, holdMs = 1500) {
      if (!nav?.head || !point) return
      if (typeof nav.head.hold === 'function') nav.head.hold(holdMs / 1000, { precise: true })
      nav.head.lookAtPoint(point, 'normal')
      await new Promise(r => setTimeout(r, ctx.fastMode ? 10 : 180))
    }

    function findTargetBlock (params, allowedSet, fallbackNames) {
      const pos = params.pos || (params.x != null && params.y != null && params.z != null ? [params.x, params.y, params.z] : null)
      if (Array.isArray(pos) && pos.length >= 3) {
        const v = new Vec3(Math.floor(pos[0]), Math.floor(pos[1]), Math.floor(pos[2]))
        const b = bot.blockAt(v, false)
        return (b && (!allowedSet || allowedSet.has(b.name))) ? { pos: v, block: b } : null
      }
      if (typeof bot.findBlocks === 'function') {
        const list = bot.findBlocks({
          matching: b => b && (allowedSet ? allowedSet.has(b.name) : fallbackNames.includes(b.name)),
          maxDistance: params.radius ?? 16,
          count: 16
        }) || []
        const me = bot.entity?.position
        list.sort((a, b) => (me ? a.distanceTo(me) - b.distanceTo(me) : 0))
        if (list[0]) return { pos: list[0], block: bot.blockAt(list[0], false) }
      }
      return null
    }

    async function runSkill (name, params, st) {
      const checkAlive = () => {
        if (stopped || st.settled || st.timedOut || st.cancelledExplicitly || st.died) {
          const e = new Error('cancelled')
          e.cancelled = true
          throw e
        }
      }

      if (LAYER2_4_SKILLS.has(name)) {
        return { ok: false, summary: `навык ${name} ещё не реализован (следующий слой)` }
      }

      if (name === 'stop') {
        const exp = getExplore()
        if (exp && typeof exp.isActive === 'function' && exp.isActive()) exp.stop('skill stop')
        if (interact) interact.cancel('skill stop')
        if (nav) nav.stop()
        return { ok: true, summary: 'остановилась' }
      }

      if (name === 'goto_pos') {
        const arr = posToArr(params.pos || [params.x, params.y, params.z])
        if (!arr || !nav?.goto) return { ok: false, summary: 'неверные координаты' }
        const goal = (params.radius ?? 1.5) <= 0.8
          ? new GoalBlock(arr[0], arr[1], arr[2])
          : new GoalNear(arr[0], arr[1], arr[2], params.radius ?? 1.5)
        await nav.goto(goal, { hurry: Boolean(params.hurry), timeoutMs: params.timeout_ms || 30000 })
        checkAlive()
        return { ok: true, summary: `дошла до ${arr.join(' ')}` }
      }

      if (name === 'approach_entity') {
        const targetName = String(params.target || params.name || '').toLowerCase()
        let ent = null
        if (!targetName || targetName === 'owner') ent = ownerEntity(bot, cfg)
        if (!ent) {
          for (const e of Object.values(bot.entities || {})) {
            if (!e || e === bot.entity || e.isValid === false) continue
            const en = String(e.username || e.name || '').toLowerCase()
            if (en === targetName || en.includes(targetName)) { ent = e; break }
          }
        }
        if (!ent?.position || !nav?.goto) return { ok: false, summary: 'цель не найдена' }
        await nav.goto(new GoalNear(ent.position.x, ent.position.y + 0.5, ent.position.z, params.radius ?? 2.2), {
          hurry: Boolean(params.hurry),
          timeoutMs: 25000
        })
        checkAlive()
        await lookAtPointSmooth(ent.position.offset(0, ent.name === 'enderman' ? 0.8 : 1.5, 0), 1400)
        return { ok: true, summary: `подошла к ${ent.username || ent.name || 'цели'}` }
      }

      if (name === 'follow') {
        const ent = ownerEntity(bot, cfg)
        if (!ent || !nav?.follow) return { ok: false, summary: 'хозяин не виден' }
        nav.follow(ent, params.radius ?? 2.5, { resolve: () => ownerEntity(bot, cfg) })
        if (params.duration_ms && Number(params.duration_ms) > 0) {
          const until = Date.now() + Math.min(60000, Number(params.duration_ms))
          while (Date.now() < until) {
            checkAlive()
            await new Promise(r => setTimeout(r, 20))
          }
        }
        return { ok: true, summary: 'иду за хозяином' }
      }

      if (name === 'scan_area') {
        const me = bot.entity?.position
        if (!me) return { ok: false, summary: 'нет позиции' }
        const radius = Math.min(32, Math.max(4, Number(params.radius) || 16))
        const stations = []
        if (typeof bot.findBlocks === 'function') {
          const raw = bot.findBlocks({ matching: b => b && SCAN_STATIONS.has(b.name), maxDistance: radius, count: 24 }) || []
          for (const p of raw) {
            if (!p) continue
            const b = bot.blockAt(p, false)
            if (b) stations.push({ name: b.name, pos: [p.x, p.y, p.z], dist: Math.round(p.distanceTo(me)) })
          }
        }
        const entities = []
        for (const e of Object.values(bot.entities || {})) {
          if (!e || e === bot.entity || e.isValid === false || !e.position) continue
          const d = e.position.distanceTo(me)
          if (d > radius) continue
          if (HOSTILE.has(e.name) || PASSIVE.has(e.name) || e.type === 'player') {
            entities.push({ name: e.username || e.name, kind: HOSTILE.has(e.name) ? 'hostile' : 'other', dist: Math.round(d) })
          }
        }
        return {
          ok: true,
          summary: `рядом станций: ${stations.length}, существ: ${entities.length}`,
          extraObs: { scan: { radius, stations: stations.slice(0, 12), entities: entities.slice(0, 12) } }
        }
      }

      if (name === 'inspect_container') {
        const found = findTargetBlock(params, new Set(['chest', 'trapped_chest', 'barrel']), ['chest', 'barrel'])
        if (!found) return { ok: false, summary: 'сундук рядом не найден' }
        if (nav?.goto) {
          await nav.goto(new GoalInteract(bot, found.pos.x, found.pos.y, found.pos.z, 3.0, interact?.sight?.hasLineOfSightToBlock), { timeoutMs: 25000 })
        }
        checkAlive()
        await lookAtPointSmooth(found.pos.offset(0.5, 0.5, 0.5), 1800)
        if (typeof bot.openContainer !== 'function') return { ok: false, summary: 'openContainer недоступен' }
        const c = await bot.openContainer(found.block)
        let items = []
        try {
          items = (c.items() || []).map(it => ({ name: it.name, count: it.count }))
        } finally {
          try { c.close() } catch (_) {}
        }
        return {
          ok: true,
          summary: items.length ? `в ${found.block.name} предметов: ${items.length}` : `${found.block.name} пуст`,
          extraObs: { container: { name: found.block.name, pos: [found.pos.x, found.pos.y, found.pos.z], items: items.slice(0, 20) } }
        }
      }

      if (name === 'inspect_furnace') {
        const found = findTargetBlock(params, FURNACE_SET, ['furnace'])
        if (!found) return { ok: false, summary: 'печка рядом не найдена' }
        if (nav?.goto) {
          await nav.goto(new GoalInteract(bot, found.pos.x, found.pos.y, found.pos.z, 3.0, interact?.sight?.hasLineOfSightToBlock), { timeoutMs: 25000 })
        }
        checkAlive()
        await lookAtPointSmooth(found.pos.offset(0.5, 0.5, 0.5), 1800)
        if (typeof bot.openFurnace !== 'function') return { ok: false, summary: 'openFurnace недоступен' }
        const f = await bot.openFurnace(found.block)
        let meta = {}
        try {
          const inp = f.inputItem?.()
          const fuel = f.fuelItem?.()
          const out = f.outputItem?.()
          meta = {
            input: inp && inp.count > 0 ? { name: inp.name, count: inp.count } : null,
            fuel: fuel && fuel.count > 0 ? { name: fuel.name, count: fuel.count } : null,
            output: out && out.count > 0 ? { name: out.name, count: out.count } : null
          }
        } finally {
          try { f.close() } catch (_) {}
        }
        return {
          ok: true,
          summary: meta.output ? `готово: ${meta.output.name} x${meta.output.count}` : 'осмотрела печку',
          extraObs: { furnace: { name: found.block.name, pos: [found.pos.x, found.pos.y, found.pos.z], ...meta } }
        }
      }

      if (name === 'gather_block') {
        if (!interact?.digBlock) return { ok: false, summary: 'модуль interact не загружен' }
        let pos = posToArr(params.pos || (params.x != null ? [params.x, params.y, params.z] : null))
        if (!pos) {
          const blockNames = interact.hands.resolveQueryNames(params.block || params.item || params.target || 'stone')
          const found = findTargetBlock(params, new Set(blockNames), blockNames)
          if (!found) return { ok: false, summary: 'подходящий блок не найден' }
          pos = [found.pos.x, found.pos.y, found.pos.z]
        }
        const res = await interact.digBlock(new Vec3(pos[0], pos[1], pos[2]), { fast: ctx.fastMode })
        checkAlive()
        return {
          ok: Boolean(res?.ok),
          summary: res?.ok ? `сломала ${res.block}` : `не вышло сломать: ${res?.reason || 'ошибка'}`
        }
      }

      return { ok: false, summary: `неизвестный навык: ${name}` }
    }

    async function handleSkill (msg) {
      if (stopped || !msg || typeof msg !== 'object') return null
      const id = String(msg.id || '')
      const name = String(msg.name || '').trim()
      const params = (msg.params && typeof msg.params === 'object') ? msg.params : {}
      const timeoutMs = Math.max(100, Math.min(180000, Number(msg.timeout_ms) || 30000))

      if (!SKILL_SET.has(name)) {
        return emitResult({ id, ok: false, status: 'failed', summary: `неизвестный навык: ${name}`, obs: makeObs() })
      }

      if (activeState && !activeState.settled) cancelRunning('replaced', false)

      const st = { id, name, startedAt: Date.now(), timer: null, settled: false, timedOut: false, cancelledExplicitly: false, died: false }
      activeState = st

      const finishOnce = (ok, status, summary, extraObs = null) => {
        if (st.settled) return null
        st.settled = true
        if (st.timer) { clearTimeout(st.timer); st.timer = null }
        if (activeState === st) activeState = null
        return emitResult({ id, ok, status, summary, obs: makeObs(extraObs) })
      }

      st.timer = setTimeout(() => {
        if (st.settled) return
        st.timedOut = true
        if (interact) interact.cancel('timeout')
        if (nav) nav.stop()
        finishOnce(false, 'timeout', `таймаут навыка ${name} (${timeoutMs}мс)`)
      }, timeoutMs)
      if (st.timer.unref) st.timer.unref()

      log('skill_rpc', `запуск [${name}] id=${id}`)
      try {
        const res = await runSkill(name, params, st)
        if (st.settled) return null
        const ok = Boolean(res?.ok)
        return finishOnce(ok, ok ? 'done' : 'failed', res?.summary || (ok ? 'выполнено' : 'не удалось'), res?.extraObs)
      } catch (err) {
        if (st.settled) return null
        if (st.timedOut) return finishOnce(false, 'timeout', `таймаут навыка ${name}`)
        if (st.died) return finishOnce(false, 'cancelled', `погибла во время ${name}`)
        if (st.cancelledExplicitly || err?.cancelled) return finishOnce(false, 'cancelled', `навык ${name} отменён`)
        return finishOnce(false, 'failed', `ошибка ${name}: ${err?.message || String(err)}`)
      }
    }

    function handleCancel (msg = {}) {
      const targetId = msg?.id ? String(msg.id) : ''
      if (activeState && !activeState.settled && (!targetId || activeState.id === targetId)) {
        const cur = activeState
        cancelRunning('core_cancel', true)
        if (!cur.settled) {
          cur.settled = true
          if (activeState === cur) activeState = null
          emitResult({ id: cur.id, ok: false, status: 'cancelled', summary: `навык ${cur.name} отменён`, obs: makeObs() })
        }
        return true
      }
      if (!targetId) {
        if (interact) interact.cancel('core_cancel')
        if (nav) nav.stop()
        return true
      }
      return false
    }

    const onCoreSkill = (msg) => { handleSkill(msg).catch(e => log('ошибка', 'core_skill: ' + (e && e.message))) }
    const onCoreCancel = (msg) => { handleCancel(msg) }
    const onDeath = () => {
      if (activeState && !activeState.settled) {
        activeState.died = true
        cancelRunning('death', false)
      }
    }
    const onOwnerMsg = ({ text }) => {
      const t = String(text || '').toLowerCase().replace(/[.!,]/g, '').trim()
      if (/^(стой|стоп|стоять|отмена|отмени|хватит|прекрати|отбой)$/.test(t)) {
        bot?.emit('pur_event', { kind: 'owner_stop', text: t })
        if (activeState && !activeState.settled) {
          const cur = activeState
          cancelRunning('owner_stop', true)
          if (!cur.settled) {
            cur.settled = true
            if (activeState === cur) activeState = null
            emitResult({ id: cur.id, ok: false, status: 'cancelled', summary: `остановлено хозяином (${t})`, obs: makeObs() })
          }
        }
      }
    }

    if (bot?.on) {
      bot.on('core_skill', onCoreSkill)
      bot.on('core_cancel', onCoreCancel)
      bot.on('death', onDeath)
    }
    if (bus?.on) {
      bus.on('owner_message', onOwnerMsg)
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
        if (bot?.removeListener) {
          bot.removeListener('core_skill', onCoreSkill)
          bot.removeListener('core_cancel', onCoreCancel)
          bot.removeListener('death', onDeath)
        }
        if (bus?.removeListener) {
          bus.removeListener('owner_message', onOwnerMsg)
        }
      }
    }
  }
}
