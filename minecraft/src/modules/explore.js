// Команда «гуляй [N]»: режим изучения окрестностей радиуса N (по умолчанию 30) от места старта.
// pur2 сама выбирает точки внутри круга, идёт по ним, по дороге осматривает станции (печки, сундуки,
// верстаки, бочки, коптильни, варочные стойки, наковальни) и мобов (подходит на 3-5,
// кружит вокруг, иногда вприседе). Команды движения хозяина прерывают режим.
// Логи: [изучение] - старт/финиши станции/мобов, [nav] - планы/приходы.
const { Vec3 } = require('vec3')
const { GoalNear } = require('../nav/goals')

const rand = (a, b) => a + Math.random() * (b - a)

// Станции с взаимодействием: имя блока -> как называется по-русски
const NAMES = new Map([
  ['furnace', 'печка'], ['blast_furnace', 'доменная печь'], ['smoker', 'коптильня'],
  ['chest', 'сундук'], ['trapped_chest', 'сундук'], ['barrel', 'бочка'],
  ['crafting_table', 'верстак'], ['brewing_stand', 'варочная стойка'],
  ['anvil', 'наковальня'], ['lectern', 'кафедра'], ['bookshelf', 'книжные полки']
])
// «в печке», «в сундуке» — для реплик об открытых станциях
const PREP = new Map([
  ['furnace', 'в печке'], ['blast_furnace', 'в доменной печи'], ['smoker', 'в коптильне'],
  ['chest', 'в сундуке'], ['trapped_chest', 'в сундуке'], ['barrel', 'в бочке']
])
const FURNACES = new Set(['furnace', 'blast_furnace', 'smoker'])
const CHESTS = new Set(['chest', 'trapped_chest', 'barrel'])
// мобы по-русски: [именительный, винительный] (кто гуляет / на кого посмотреть)
const RU = new Map([
  ['zombie', ['зомби', 'зомби']], ['skeleton', ['скелет', 'скелета']], ['creeper', ['крипер', 'крипера']],
  ['spider', ['паук', 'паука']], ['cave_spider', ['пещерный паук', 'пещерного паука']],
  ['enderman', ['эндермен', 'эндермена']], ['drowned', ['утопленник', 'утопленника']],
  ['husk', ['хаск', 'хаска']], ['witch', ['ведьма', 'ведьму']], ['slime', ['слизень', 'слизня']],
  ['cow', ['корова', 'корову']], ['mooshroom', ['грибная корова', 'грибную корову']],
  ['sheep', ['овца', 'овцу']], ['pig', ['свинья', 'свинью']], ['chicken', ['курица', 'курицу']],
  ['villager', ['житель', 'жителя']], ['horse', ['лошадь', 'лошадь']], ['wolf', ['волк', 'волка']],
  ['cat', ['кошка', 'кошку']], ['fox', ['лиса', 'лису']], ['rabbit', ['кролик', 'кролика']],
  ['goat', ['коза', 'козу']], ['iron_golem', ['железный голем', 'железного голема']],
  ['bee', ['пчела', 'пчелу']], ['llama', ['лама', 'ламу']], ['panda', ['панда', 'панду']]
])
// 1 предмет / 2 предмета / 5 предметов
const plural = (n, one, few, many) => (n % 10 === 1 && n % 100 !== 11) ? one : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 10 || n % 100 >= 20)) ? few : many

module.exports = {
  name: 'explore',
  deps: ['nav'],
  init (ctx) {
    const { bot, cfg, bus, log, modules } = ctx
    const nav = modules.nav.api
    const head = nav.head
    const { HOSTILE, PASSIVE } = require('./attention')

    const getAgency = () => ctx.agency || (modules && modules.agency && modules.agency.api) || (bot && bot.pur && bot.pur.agency) || (bot && bot.agency) || null
    const getMemory = () => {
      const ag = getAgency()
      return ctx.memory || (modules && modules.agency && modules.agency.memory) || (ag && ag.memory) || (bot && bot.pur && bot.pur.memory) || (bot && bot.memory) || null
    }
    const agencyBusy = () => {
      const ag = getAgency()
      return !!(ag && typeof ag.busy === 'function' && ag.busy())
    }

    let active = false // режим «гуляй» включён
    let suppressed = false // «стой» — режим запрещён до нового поручения
    let anchor = null // центр изучения (Vec3)
    let radius = 30
    let busy = false // выполняется шаг (прогулка/станция/моб)
    let runId = 0 // поколение режима: защищает от гонки при перезапуске/остановке
    let nextWanderAt = 0
    let nextStationAt = 0
    let nextMobAt = 0
    let nextTalkAt = 0 // реплики в чат — не спамим
    let seen = new Set() // станции «x,y,z», которые уже осмотрели
    let ticks = 0

    const me = () => bot.entity && bot.entity.position
    const sleep = (ms) => new Promise(r => setTimeout(r, ms))
    const emitState = () => bus.emit('explore_state', { active, busy })

    const closeWin = () => {
      try { if (bot.currentWindow && bot.currentWindow !== bot.inventory) bot.closeWindow(bot.currentWindow) } catch (_) {}
    }

    const isCoreConnected = () => {
      const br = ctx.bridge || (bot && bot.bridge) || null
      if (!br) return false
      if (typeof br.isConnected === 'function') return br.isConnected()
      return Boolean(br.connected || (br.ws && br.ws.readyState === 1))
    }

    const say = (text) => {
      if (Date.now() < nextTalkAt) return
      nextTalkAt = Date.now() + rand(9000, 16000)
      log('изучение', text)
      bot.chat(text)
    }

    const stopAll = (why) => {
      if (!active && !busy) return
      runId++
      active = false
      busy = false
      closeWin()
      if (bot.entity) { try { bot.setControlState('sneak', false) } catch (_) {} }
      emitState()
      log('изучение', 'закончила: ' + why)
    }

    const startExplore = (rawRadius) => {
      const pos = me()
      if (!pos) return false
      radius = Math.min(80, Math.max(8, rawRadius ? +rawRadius : 30))
      anchor = pos.clone()
      seen = new Set()
      runId++
      if (busy || nav.moving) nav.stop()
      active = true
      suppressed = false
      busy = false
      closeWin()
      if (bot.entity) { try { bot.setControlState('sneak', false) } catch (_) {} }
      nextWanderAt = 0
      nextStationAt = 0
      nextMobAt = Date.now() + rand(2000, 6000)
      emitState()
      log('изучение', 'гуляю и осматриваюсь в радиусе ' + radius)
      return true
    }

    const pauseStepForAgency = () => {
      if (!active || !busy) return
      runId++
      busy = false
      closeWin()
      if (bot.entity) { try { bot.setControlState('sneak', false) } catch (_) {} }
      emitState()
      log('изучение', 'пауза шага — перехватила более важная задача')
    }

    const onAgencyBusy = (isBusy) => {
      if (isBusy) pauseStepForAgency()
      else if (active) emitState()
    }
    bot.on('agency_busy', onAgencyBusy)

    bus.on('owner_message', ({ text }) => {
      const t = String(text).toLowerCase().replace(/[.!,]/g, '').trim()
      let m
      if ((m = /^гуляй(?:\s+(\d+))?$/.exec(t))) {
        startExplore(m[1] ? +m[1] : 30)
        return
      }
      if (/^(стой|стоп|стоять|отмена|отмени|хватит|прекрати|отбой)$/.test(t)) {
        suppressed = /^(стой|стоп|стоять)$/.test(t)
        stopAll('хозяин остановил')
      } else if (active && /^(ко мне|иди|сюда|беги|за мной|следуй|домой|на базу|наруби|сруби|поруби|добудь|собери|накопай|копай|сделай|скрафти|переплавь|пожарь|приготовь|построй|поставь|убей|атакуй|бей|охоться|поохоться|защищай|охраняй|ложись|спи|дай|скинь|выброси|сложи|возьми|достань|забери|верни)/.test(t)) {
        stopAll('новое поручение хозяина')
        suppressed = false
      } else if (!active) {
        suppressed = false
      }
    })

    // верх твёрдой земли в столбе (как в loiter): годная точка для прогулки
    function findGround (v, range) {
      for (let dy = range; dy >= -range; dy--) {
        const y = v.y + dy
        const below = bot.blockAt(new Vec3(v.x, y - 1, v.z), false)
        const at = bot.blockAt(new Vec3(v.x, y, v.z), false)
        const head = bot.blockAt(new Vec3(v.x, y + 1, v.z), false)
        if (below && at && head &&
            below.boundingBox === 'block' && (at.name === 'air' || !at.boundingBox || at.boundingBox === 'empty') &&
            (head.name === 'air' || !head.boundingBox || head.boundingBox === 'empty')) return y
      }
      return null
    }

    // выбрать станцию: ещё не осмотренная, до 40 бл от anchor; findBlocks отдаёт позиции (Vec3), не блоки
    function findStation () {
      const p = me()
      const a = anchor
      if (!p || !a) return null
      const list = bot.findBlocks({ matching: b => b && NAMES.has(b.name), maxDistance: 40, count: 64 }) || []
      const ok = []
      for (const pos of list) {
        if (!pos || pos.x == null || pos.y == null || pos.z == null) continue
        const key = keyOf(pos)
        if (seen.has(key)) continue
        if (Math.hypot(pos.x - a.x, pos.z - a.z) > radius + 10) continue
        ok.push(pos)
      }
      if (!ok.length) return null
      ok.sort((x, y) => x.distanceTo(p) - y.distanceTo(p))
      return ok[Math.floor(Math.random() * Math.min(3, ok.length))] // из трёх ближайших случайно
    }

    // ближайший моб для изучения: мирный или враждебный, до 20 бл; близких опасных — пропускаем
    function findMob () {
      const p = me()
      let best = null
      for (const e of Object.values(bot.entities)) {
        if (e === bot.entity || e.isValid === false) continue
        if (!HOSTILE.has(e.name) && !PASSIVE.has(e.name)) continue
        const d = e.position.distanceTo(p)
        if (d > 20) continue
        if (e.name === 'creeper' && d < 6) continue // не подходить вплотную к криперу
        if (HOSTILE.has(e.name) && d < 4) continue // враждебных не трогаем вплотную
        if (!best || d < best.d) best = { e, d, hostile: HOSTILE.has(e.name) }
      }
      return best
    }

    // точка рядом с мобом на расстоянии 3-5 бл: годная земля
    function spotNear (e) {
      const base = e.position
      for (let i = 0; i < 16; i++) {
        const yaw = Math.random() * Math.PI * 2
        const r = rand(3, 5)
        const x = Math.floor(base.x - Math.sin(yaw) * r)
        const z = Math.floor(base.z - Math.cos(yaw) * r)
        const g = findGround(new Vec3(x, Math.floor(base.y) + 2, z), 4)
        if (g === null) continue
        return new GoalNear(x + 0.5, g + 0.6, z + 0.5, 1.2)
      }
      return null
    }

    // осмотр станции: подойти, открыть, посмотреть, закрыть, поглядеть по сторонам
    async function inspectStation (pos) {
      if (!pos || pos.x == null) return
      const b = bot.blockAt(pos, false)
      if (!b || !NAMES.has(b.name)) { seen.add(keyOf(pos)); return }
      const name = NAMES.get(b.name)
      const prep = PREP.get(b.name) || ('в ' + name)
      const myRun = runId
      const alive = () => active && runId === myRun && !!bot.entity && !agencyBusy()
      const waitMs = (a, bMs) => sleep(ctx.fastMode ? 15 : rand(a, bMs))
      busy = true
      emitState()
      try {
        const g = findGround(new Vec3(pos.x, Math.floor(me().y) + 2, pos.z), 4)
        if (g === null) { seen.add(keyOf(pos)); return }
        await nav.goto(new GoalNear(pos.x + 0.5, g + 0.6, pos.z + 0.5, 1.6), { timeoutMs: 45000 })
        if (!alive()) return
        if (head.hold) head.hold(4.5)
        head.lookAtPoint(new Vec3(pos.x + 0.5, pos.y + 0.5, pos.z + 0.5), 'calm')
        await waitMs(600, 1100)
        if (!alive()) return
        let msg = null
        let stationMeta = null
        const live = bot.blockAt(pos, false)
        if (!live || !NAMES.has(live.name)) return // пока шли, блок могли сломать
        if (FURNACES.has(live.name)) {
          const f = await bot.openFurnace(live)
          try {
            await waitMs(900, 1600)
            const inp = f.inputItem()
            const fuel = f.fuelItem()
            const out = f.outputItem()
            stationMeta = {
              input: inp && inp.count > 0 ? { name: inp.name, count: inp.count } : null,
              fuel: fuel && fuel.count > 0 ? { name: fuel.name, count: fuel.count } : null,
              output: out && out.count > 0 ? { name: out.name, count: out.count } : null
            }
            if (out && out.count > 0) msg = 'а ' + prep + ' что-то приготовилось (' + out.name.replace(/_/g, ' ') + ')'
            else if (inp && inp.count > 0) msg = prep + ' что-то готовит (' + inp.name.replace(/_/g, ' ') + ')'
            else if (fuel && fuel.count > 0) msg = prep + ' есть топливо, но пусто'
            else msg = 'пусто, печку можно затопить'
          } finally {
            try { f.close() } catch (_) {}
          }
        } else if (CHESTS.has(live.name)) {
          const c = await bot.openContainer(live)
          try {
            await waitMs(1200, 2200)
            const items = c.items() || []
            const mem = getMemory()
            if (mem && typeof mem.recordChest === 'function') {
              const dim = (bot.game && bot.game.dimension) || 'overworld'
              mem.recordChest(live.position || pos, dim, items.map(it => ({ name: it.name, count: it.count })))
            }
            stationMeta = {
              items: items.slice(0, 16).map(it => ({ name: it.name, count: it.count }))
            }
            msg = items.length
              ? (items.length + ' ' + plural(items.length, 'предмет', 'предмета', 'предметов') + ' ' + prep)
              : 'пусто ' + prep
          } finally {
            try { c.close() } catch (_) {}
          }
        } else {
          // верстак/наковальня/кафедра/полки: просто поглядеть и пойти дальше
          await waitMs(800, 1500)
        }
        if (!alive()) return
        if (msg) {
          if (isCoreConnected()) {
            bot.emit('pur_event', {
              kind: 'station_inspected',
              station: live.name,
              pos: [Math.round(pos.x), Math.round(pos.y), Math.round(pos.z)],
              summary: msg,
              ...(stationMeta || {})
            })
          } else {
            say(msg)
          }
        }
        await waitMs(500, 1200)
        if (!alive()) return
        head.aim(head.yaw + (Math.random() < 0.5 ? -1 : 1) * rand(0.6, 1.3), rand(-0.2, 0.4), 'calm')
      } catch (e) {
        if (!e.cancelled) log('изучение', 'не получилось осмотреть ' + name + ': ' + (e.message || e))
        closeWin()
      } finally {
        seen.add(keyOf(pos))
        if (runId === myRun) {
          busy = false
          emitState()
        }
      }
    }

    const keyOf = (pos) => Math.floor(pos.x) + ',' + Math.floor(pos.y) + ',' + Math.floor(pos.z)

    // изучение моба: подойти, поглядеть, 50% кружение вокруг, 40% присед
    async function inspectMob (m) {
      const e = m.e
      const ru = RU.get(e.name)
      const who = ru ? ru[0] : e.name.replace(/_/g, ' ')
      const whom = ru ? ru[1] : ('на ' + e.name.replace(/_/g, ' '))
      const gazeY = e.name === 'enderman' ? 0.8 : 1.4
      const sneakGazeY = e.name === 'enderman' ? 0.8 : 1.2
      const myRun = runId
      const alive = () => active && runId === myRun && !!bot.entity && !agencyBusy()
      busy = true
      emitState()
      try {
        const g = spotNear(e)
        if (!g) return
        await nav.goto(g, { timeoutMs: 25000 })
        if (!alive() || !e.isValid) return
        if (head.hold) head.hold(3)
        head.lookAtPoint(e.position.offset(0, gazeY, 0), 'calm')
        await sleep(rand(1200, 2400))
        if (!alive() || !e.isValid) return
        if (Math.random() < 0.5 && !m.hostile) {
          // кружение: 1–2 круга по 4 точки вокруг моба
          const laps = Math.random() < 0.4 ? 2 : 1
          say('дай-ка погляжу на ' + whom + ' поближе')
          for (let i = 0; i < laps * 4 && alive() && e.isValid; i++) {
            const base = e.position
            const ang = (i / 4) * Math.PI * 2 + rand(-0.4, 0.4)
            const r = rand(3, 4.5)
            const x = Math.floor(base.x - Math.sin(ang) * r)
            const z = Math.floor(base.z - Math.cos(ang) * r)
            if (e.name === 'creeper' && Math.hypot(x + 0.5 - base.x, z + 0.5 - base.z) < 5) continue // крипер: не ближе 5
            const gr = findGround(new Vec3(x, Math.floor(base.y) + 2, z), 3)
            if (gr === null) continue
            await nav.goto(new GoalNear(x + 0.5, gr + 0.6, z + 0.5, 1.4), { timeoutMs: 15000 })
            if (!alive() || !e.isValid) return
            if (head.hold) head.hold(1.5)
            head.lookAtPoint(e.position.offset(0, gazeY, 0), 'calm')
            await sleep(rand(500, 1000))
          }
        } else if (Math.random() < 0.4) {
          // присед: постоять вприседе рядом (крипер/враждебный — не вплотную)
          bot.setControlState('sneak', true)
          if (head.hold) head.hold(4.5)
          head.lookAtPoint(e.position.offset(0, sneakGazeY, 0), 'calm')
          await sleep(rand(2000, 4000))
          bot.setControlState('sneak', false)
        } else {
          if (head.hold) head.hold(2.5)
          head.lookAtPoint(e.position.offset(0, gazeY, 0), 'calm')
          await sleep(rand(1000, 2000))
        }
        if (alive()) say(who + ' тут ходит, наблюдаю')
      } catch (err) {
        if (!err.cancelled) log('изучение', 'не вышло изучить моба: ' + (err.message || err))
      } finally {
        if (bot.entity && !nav.moving) { try { bot.setControlState('sneak', false) } catch (_) {} }
        if (runId === myRun) {
          busy = false
          emitState()
        }
      }
    }

    // шаг прогулки: случайная точка в радиусе от anchor
    function wander () {
      const p = me()
      const a = anchor
      if (!p || !a) return false
      for (let i = 0; i < 24; i++) {
        const yaw = Math.random() * Math.PI * 2
        const r = rand(radius * 0.35, radius)
        const x = Math.floor(a.x - Math.sin(yaw) * r)
        const z = Math.floor(a.z - Math.cos(yaw) * r)
        if (Math.hypot(x + 0.5 - p.x, z + 0.5 - p.z) > radius + 12) continue
        const g = findGround(new Vec3(x, Math.floor(p.y) + 6, z), 6)
        if (g === null) continue
        log('изучение', 'иду осмотреться у ' + x + ' ' + g + ' ' + z)
        nav.goto(new GoalNear(x + 0.5, g + 0.6, z + 0.5, 2), { timeoutMs: 60000 }).catch(() => {})
        return true
      }
      return false
    }

    bot.on('death', () => stopAll('умерла'))

    const onTick = () => {
      if (!bot.entity) return
      if (!active || busy) return
      if (++ticks % 10 !== 0) return // раз в полсекунды
      if (suppressed) return
      if (agencyBusy()) return // приоритетная задача (бой/рефлекс/работа) заняла управление
      if (nav.moving) return // nav сам доведёт до точки
      try {
        const now = Date.now()
        if (now >= nextMobAt) {
          nextMobAt = now + (ctx.fastMode ? 250 : rand(20000, 40000))
          const m = findMob()
          if (m) { inspectMob(m).catch(() => {}); return }
        }
        if (now >= nextStationAt) {
          nextStationAt = now + (ctx.fastMode ? 60 : rand(12000, 25000))
          const pos = findStation()
          if (pos) { inspectStation(pos).catch(() => {}); return }
        }
        if (now >= nextWanderAt) {
          nextWanderAt = now + (ctx.fastMode ? 300 : rand(25000, 50000))
          if (!wander()) nextWanderAt = now + (ctx.fastMode ? 120 : rand(6000, 12000)) // вокруг не нашлось точки — скоро снова
        }
      } catch (e) {
        log('ошибка', 'изучение: ' + (e.stack || e.message))
      }
    }

    bot.on('physicsTick', onTick)
    const api = {
      start: startExplore,
      stop: stopAll,
      isActive: () => active,
      isBusy: () => busy
    }
    if (bot) bot.explore = api
    return {
      api,
      stop: () => {
        stopAll('модуль остановлен')
        bot.removeListener('physicsTick', onTick)
        bot.removeListener('agency_busy', onAgencyBusy)
      }
    }
  }
}
