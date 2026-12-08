// Мелкое занятие «как у человека»: в простое бот иногда постукивает по соседнему блоку,
// как игрок, который ждёт и «пробует» блок рукой. Только рука пустая, только блоки из белого
// списка — те, что не разрушаются с первого тычка (digTime пустой рукой > 250 мс: земля 750,
// камень 1500, доски 3000; трава и цветы — мгновенно, мимо списка). Рядом моб (≤ 7) — не тапаем:
// внимание в этот момент уходит на него. Сам тычок — сырой пакет block_dig (start → cancel)
// + взмах руки, как ванильный клиент, без bot.dig (чтобы ничего не сломать).
const { HOSTILE, PASSIVE } = require('./attention')
const { findVisibleFace } = require('../interact/sight')

const rand = (a, b) => a + Math.random() * (b - a)
const MIN_TAP_MS = 250 // белый список: «с первого тычка не сломается»

module.exports = {
  name: 'fidget',
  deps: ['nav'],
  init ({ bot, cfg, bus, log, modules }) {
    const nav = modules.nav.api
    const head = nav.head

    let nextTapAt = Date.now() + rand(12000, 30000) // первый раз через 12–30 с после старта
    let tapping = false // идёт серия тычков
    let suppressed = false // «стой» — не тапаем
    let exploreBusy = false // осмотр в explore — не тапаем
    const timers = new Set()
    let lastLogAt = 0
    let ticks = 0

    bus.on('explore_state', ({ busy }) => { exploreBusy = !!busy })

    bus.on('owner_message', ({ text }) => {
      const t = String(text).toLowerCase().replace(/[.!,]/g, '').trim()
      if (/^(стой|стоп|стоять)$/.test(t)) suppressed = true
      else if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне|за мной|следуй|иди за мной|иди \d|беги \d|сломай|поставь|возьми|подбери)/.test(t)) suppressed = false
    })

    const later = (fn, ms) => {
      const id = setTimeout(() => {
        timers.delete(id)
        fn()
      }, ms)
      timers.add(id)
      return id
    }

    // моб рядом — не до постукиваний
    function mobNear () {
      const me = bot.entity.position
      for (const e of Object.values(bot.entities)) {
        if (e === bot.entity || e.isValid === false) continue
        if (!e.name || e.name === 'item') continue
        if (!HOSTILE.has(e.name) && !PASSIVE.has(e.name)) continue
        if (e.position.distanceTo(me) <= 7) return true
      }
      return false
    }

    // соседний блок из белого списка: в пределах руки (≤ 4.5 от глаз), чаще в поле зрения
    function findTapBlock () {
      const eye = bot.entity.position.offset(0, 1.62, 0)
      const base = bot.entity.position.floored()
      const cands = []
      for (let dx = -3; dx <= 3; dx++) {
        for (let dy = -1; dy <= 2; dy++) {
          for (let dz = -3; dz <= 3; dz++) {
            const p = base.offset(dx, dy, dz)
            const b = bot.blockAt(p)
            if (!b || b.boundingBox !== 'block' || b.diggable !== true) continue
            let t
            try { t = bot.digTime(b) } catch (_) { continue }
            if (t < MIN_TAP_MS) continue
            const vis = findVisibleFace(bot, p, eye)
            if (!vis.visible || !vis.hit) continue
            cands.push({ center: vis.hit.intersect, loc: p, faceId: vis.hit.faceId })
          }
        }
      }
      if (!cands.length) return null
      const inView = cands.filter(c => {
        const dx = c.center.x - eye.x
        const dz = c.center.z - eye.z
        let dyaw = Math.abs(Math.atan2(-dx, -dz) - head.yaw)
        while (dyaw > Math.PI) dyaw = 2 * Math.PI - dyaw
        return dyaw < 1.6
      })
      const pool = (inView.length && Math.random() < 0.75) ? inView : cands
      return pool[Math.floor(Math.random() * pool.length)]
    }

    // куда должна смотреть голова, чтобы тапнуть по блоку
    function aimTo (center) {
      const e = bot.entity.position
      const dx = center.x - e.x; const dz = center.z - e.z; const dy = center.y - (e.y + 1.62)
      return { yaw: Math.atan2(-dx, -dz), pitch: Math.atan2(dy, Math.hypot(dx, dz)) }
    }

    function offFrom (t) {
      let dy = Math.abs(t.yaw - head.yaw)
      while (dy > Math.PI) dy = 2 * Math.PI - dy
      return Math.hypot(dy, t.pitch - head.pitch)
    }

    function abortSeries () {
      tapping = false
      nextTapAt = Date.now() + rand(12000, 30000)
    }

    const blocked = () => nav.moving || suppressed || exploreBusy || !!(bot.currentWindow && bot.currentWindow !== bot.inventory)

    function tapOnce (target, left) {
      if (blocked()) { abortSeries(); return }
      head.glanceAt(target.center, rand(1.0, 1.8)) // взгляд держим, пока тапаем
      if (bot._client && typeof bot._client.write === 'function') {
        bot._client.write('block_dig', { status: 0, location: target.loc, face: target.faceId, sequence: 0 }) // начало «копания»
      }
      bot.swingArm()
      later(() => {
        if (bot._client && typeof bot._client.write === 'function') {
          bot._client.write('block_dig', { status: 1, location: target.loc, face: 0, sequence: 0 }) // отмена — блок цел
        }
        if (blocked()) { abortSeries(); return }
        if (left > 1) later(() => tapOnce(target, left - 1), rand(250, 700))
        else {
          tapping = false
          nextTapAt = Date.now() + rand(12000, 30000)
        }
      }, rand(110, 240))
    }

    function tapSeries (target, left) {
      head.glanceAt(target.center, rand(1.2, 2.0)) // сначала взгляд на блок...
      const t = aimTo(target.center)
      const t0 = Date.now()
      const poll = setInterval(() => {
        if (blocked()) { clearInterval(poll); timers.delete(poll); abortSeries(); return }
        // ...и только когда голова довернулась (или 1.5 с максимум) — первый тычок
        if (offFrom(t) < 0.12 || Date.now() - t0 > 1500) {
          clearInterval(poll)
          timers.delete(poll)
          tapOnce(target, left)
        }
      }, 60)
      timers.add(poll)
    }

    const onTick = () => {
      if (!bot.entity || tapping || suppressed || exploreBusy) return
      if (++ticks % 10 !== 0) return // раз в полсекунды
      if (nav.moving || bot.heldItem || (bot.currentWindow && bot.currentWindow !== bot.inventory) || Date.now() < nextTapAt || mobNear()) return
      const target = findTapBlock()
      if (!target) return
      tapping = true
      if (Date.now() - lastLogAt > 30000) {
        lastLogAt = Date.now()
        log('простой', 'постучу по блоку, пока стою')
      }
      tapSeries(target, 1 + Math.floor(rand(0, 3))) // 1–3 тычка
    }

    bot.on('physicsTick', onTick)
    return { stop: () => { bot.removeListener('physicsTick', onTick); for (const t of timers) clearTimeout(t); timers.clear() } }
  }
}
