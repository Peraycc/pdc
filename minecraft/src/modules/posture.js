// Позы «как у человека» в простое: изредка приседает на 2–8 с, изредка подпрыгивает на месте.
// Только когда стоит (nav.moving === false) и нет команды «стой»; любая команда хозяина или
// начало движения — сразу выпрямиться (присед замедлил бы ходьбу).
const rand = (a, b) => a + Math.random() * (b - a)

module.exports = {
  name: 'posture',
  deps: ['nav'],
  init ({ bot, bus, log, modules }) {
    const nav = modules.nav.api

    let sneaking = false
    let unsneakAt = 0 // когда пора выпрямиться
    let nextPoseAt = Date.now() + rand(8000, 25000) // первая поза через 8–25 с после старта
    let suppressed = false // «стой» — стоять смирно, без поз
    let exploreBusy = false // осмотр в explore — не перебиваем позу
    const timers = new Set()
    let lastLogAt = 0
    let ticks = 0

    const standUp = () => {
      if (!sneaking) return
      sneaking = false
      if (bot.entity) bot.setControlState('sneak', false)
    }

    bus.on('explore_state', ({ busy }) => {
      exploreBusy = !!busy
      if (busy) standUp()
    })

    bus.on('owner_message', ({ text }) => {
      const t = String(text).toLowerCase().replace(/[.!,]/g, '').trim()
      if (/^(стой|стоп|стоять)$/.test(t)) suppressed = true
      else if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне|за мной|следуй|иди за мной|иди \d|беги \d|сломай|поставь|возьми|подбери)/.test(t)) suppressed = false
      standUp()
      nextPoseAt = Date.now() + rand(8000, 25000)
    })

    const later = (fn, ms) => {
      const id = setTimeout(() => {
        timers.delete(id)
        fn()
      }, ms)
      timers.add(id)
      return id
    }

    // прыжок на месте безопасен, если над головой свободно
    function canHop () {
      const base = bot.entity.position.floored()
      for (const dy of [2, 3]) {
        const b = bot.blockAt(base.offset(0, dy, 0))
        if (b && b.boundingBox === 'block') return false
      }
      return true
    }

    const onTick = () => {
      if (!bot.entity) return
      const winOpen = !!(bot.currentWindow && bot.currentWindow !== bot.inventory)
      if (nav.moving || suppressed || exploreBusy || bot.entity.isInWater || winOpen) { // идём, «стой», вода, окно — выпрямиться
        standUp()
        nextPoseAt = Date.now() + rand(8000, 25000)
        return
      }
      if (sneaking && Date.now() >= unsneakAt) standUp()
      if (++ticks % 10 !== 0) return // раз в полсекунды
      if (Date.now() < nextPoseAt) return
      const r = Math.random()
      if (r < 0.7) { // присесть на 2–8 с
        sneaking = true
        bot.setControlState('sneak', true)
        unsneakAt = Date.now() + rand(2000, 8000)
        if (Date.now() - lastLogAt > 60000) {
          lastLogAt = Date.now()
          log('простой', 'присяду на секунду')
        }
      } else if (r < 0.9 && canHop()) { // подпрыгнуть на месте
        bot.setControlState('jump', true)
        later(() => bot.setControlState('jump', false), 200)
        if (Date.now() - lastLogAt > 60000) {
          lastLogAt = Date.now()
          log('простой', 'подпрыгну')
        }
      }
      nextPoseAt = Date.now() + rand(8000, 25000)
    }

    bot.on('physicsTick', onTick)
    return {
      stop: () => {
        bot.removeListener('physicsTick', onTick)
        standUp()
        if (bot.entity) bot.setControlState('jump', false)
        for (const t of timers) clearTimeout(t)
        timers.clear()
      }
    }
  }
}
