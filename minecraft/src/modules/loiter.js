// Лёгкие занятия «от нечего делать», когда pur2 никуда не идёт (nav.moving === false):
// постояв 20–45 с, изредка делает прогулку (4–10 блоков от места простоя, не дальше 12 от него),
// а совсем изредка (раз в 20–40 мин) — «очень долгую прогулку» по окрестностям: 25–45 блоков
// от места простоя, 1–3 минуты пути. Команда хозяина перебивает прогулку сама (nav.goto → cancel).
// «Стой/стоп/стоять» — значит стоять: прогулки подавляются, пока хозяин не позовёт.
const { Vec3 } = require('vec3')
const { GoalNear } = require('../nav/goals')

const rand = (a, b) => a + Math.random() * (b - a)
const LONG_MIN_MS = 20 * 60 * 1000 // очень долгая прогулка — не чаще раза в 20–40 мин

module.exports = {
  name: 'loiter',
  deps: ['nav'],
  init ({ bot, bus, log, modules }) {
    const nav = modules.nav.api

    let since = null // с какого момента стоим (Date.now)
    let nextStrollAt = Infinity // когда пора прогуляться (случайные 20–45 с после начала простоя)
    let nextStrollOkAt = 0 // не чаще одной прогулки в 25–60 с
    let strolling = false // сейчас идёт прогулка
    let nextLongAt = Date.now() + rand(LONG_MIN_MS, LONG_MIN_MS * 2) // очередь дальней прогулки
    let suppressed = false // «стой» — прогулки запрещены
    let exploring = false // активен режим explore — не перебиваем его прогулками
    let anchor = null // место, где начался простой: { x, y, z }

    const stopStroll = () => { strolling = false; nextStrollOkAt = Date.now() + rand(25000, 60000) }

    bus.on('explore_state', ({ active }) => {
      exploring = !!active
      if (active) resetIdle()
    })

    bus.on('owner_message', ({ text }) => {
      const t = String(text).toLowerCase().replace(/[.!,]/g, '').trim()
      if (/^(стой|стоп|стоять)$/.test(t)) {
        suppressed = true
        stopStroll()
      } else if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне|за мной|следуй|иди за мной|иди \d|беги \d|гуляй(?:\s+\d+)?|сломай|поставь|возьми|подбери)/.test(t)) {
        suppressed = false // хозяин что-то поручил — можно и гулять снова
      }
      resetIdle()
    })

    function resetIdle () {
      since = nav.moving ? null : Date.now()
      nextStrollAt = since ? since + rand(20000, 45000) : Infinity
      if (strolling) stopStroll()
    }

    // прогулка — маленький_goto: цель в 4–10 блоках от себя и не дальше 12 от места простоя
    function stroll () {
      const p = bot.entity.position
      const a = anchor || { x: p.x, y: p.y, z: p.z }
      for (let i = 0; i < 12; i++) {
        const yaw = Math.random() * Math.PI * 2
        const r = rand(4, 10)
        const x = Math.floor(p.x - Math.sin(yaw) * r)
        const z = Math.floor(p.z - Math.cos(yaw) * r)
        if (Math.hypot(x + 0.5 - a.x, z + 0.5 - a.z) > 12) continue
        const ground = findGround(new Vec3(x, Math.floor(p.y) + 2, z), 3)
        if (ground === null) continue
        strolling = true
        log('простой', 'прогуляюсь немного')
        nav.goto(new GoalNear(x + 0.5, ground + 0.6, z + 0.5, 1.5), { timeoutMs: 20000 })
          .catch(() => {})
          .finally(stopStroll)
        return true
      }
      return false
    }

    // очень долгая прогулка: цель в 25–45 блоках от места простоя (не дальше 60 от себя), путь 1–3 мин
    function longStroll () {
      const p = bot.entity.position
      const a = anchor || { x: p.x, y: p.y, z: p.z }
      for (let i = 0; i < 24; i++) {
        const yaw = Math.random() * Math.PI * 2
        const r = rand(25, 45)
        const x = Math.floor(a.x - Math.sin(yaw) * r)
        const z = Math.floor(a.z - Math.cos(yaw) * r)
        if (Math.hypot(x + 0.5 - p.x, z + 0.5 - p.z) > 60) continue
        const ground = findGround(new Vec3(x, Math.floor(p.y) + 6, z), 6)
        if (ground === null) continue
        strolling = true
        log('простой', 'отправлюсь на дальнюю прогулку')
        nav.goto(new GoalNear(x + 0.5, ground + 0.6, z + 0.5, 3), { timeoutMs: 180000 })
          .catch(() => {})
          .finally(() => {
            stopStroll()
            nextLongAt = Date.now() + rand(LONG_MIN_MS, LONG_MIN_MS * 2)
          })
        return true
      }
      return false
    }

    // верх твёрдой земли в столбе (в пределах ±range от начальной высоты)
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

    const onTick = () => {
      if (!bot.entity) return
      const idle = !nav.moving && !exploring // в follow-ожидании и в режиме explore прогулки нельзя
      if (idle && !since) { // только что перестали двигаться
        since = Date.now()
        anchor = { x: bot.entity.position.x, y: bot.entity.position.y, z: bot.entity.position.z }
        nextStrollAt = since + rand(20000, 45000)
      } else if (!idle && since) {
        resetIdle() // пошли по делу — таймер простоя сбросится, когда остановимся
      }
      // очень долгая прогулка: по своему расписанию (раз в 20–40 мин), когда есть 15+ с простоя
      if (idle && !suppressed && !strolling && Date.now() - since >= 15000 && Date.now() >= nextLongAt) {
        if (longStroll()) return
        nextLongAt = Date.now() + rand(4, 8) * 60 * 1000 // вокруг не нашлось точки — попробуем позже
      }
      if (!idle || suppressed || strolling || Date.now() < nextStrollAt || Date.now() < nextStrollOkAt) return
      if (Date.now() - since < 15000) return // страховка: прогулка не раньше 15 с простоя
      if (stroll()) nextStrollAt = Date.now() + rand(25000, 60000) // следующая — не сразу, ходим изредка
    }

    bot.on('physicsTick', onTick)
    return { stop: () => bot.removeListener('physicsTick', onTick) }
  }
}
