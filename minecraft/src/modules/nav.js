// Модуль навигации. Другим модулям: ctx.modules.nav.api — объект Nav (goto, follow, stop, события).
// Временные команды хозяина для проверки (потом их заберёт модуль речи):
//   «ко мне» («беги ко мне» — в спешке), «за мной», «стой», «иди X Y Z»
const path = require('path')
const { Vec3 } = require('vec3')
const { Nav } = require('../nav')
const { GoalBlock, GoalNear } = require('../nav/goals')
const { ownerEntity } = require('../core/owner')

module.exports = {
  name: 'nav',
  init ({ bot, cfg, bus, log }) {
    const nav = new Nav(bot, { log, casesDir: path.join(__dirname, '..', '..', 'data', 'nav-cases') })
    const owner = () => ownerEntity(bot, cfg)
    // последнее место, где видели хозяина: «ко мне» работает и когда он за пределами зоны видимости
    let seen = null
    const watch = () => { const o = owner(); if (o && o.isValid !== false) seen = { pos: o.position.clone(), at: Date.now() } }
    bot.on('physicsTick', watch)
    const ownerPos = () => {
      const o = owner()
      if (o && o.isValid !== false) return o.position
      if (seen && Date.now() - seen.at < 60000) { log('nav', 'хозяина не вижу — иду к месту, где видела'); return seen.pos }
      return null
    }
    const go = (goal, opt = {}) => {
      const t0 = Date.now()
      log('nav', (opt.hurry ? 'бегу: ' : 'иду: ') + goal)
      nav.goto(goal, opt).then(
        () => log('nav', `пришла за ${((Date.now() - t0) / 1000).toFixed(1)} с`),
        (e) => { if (!e.cancelled) log('nav', 'не пришла: ' + e.message) })
    }

    bus.on('owner_message', ({ text }) => {
      const t = text.toLowerCase().replace(/[.!,]/g, '').trim()
      let m
      if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне)$/.test(t)) {
        const p = ownerPos()
        if (!p) return log('nav', 'не вижу хозяина')
        go(new GoalNear(p.x, p.y + 0.6, p.z, 1.5), { hurry: /беги|бегом|быстро/.test(t) })
      } else if (/^(за мной|следуй|иди за мной)$/.test(t)) {
        const o = owner()
        if (!o) return log('nav', 'не вижу хозяина')
        log('nav', 'иду за хозяином')
        nav.follow(o, 2.5, { resolve: owner })
      } else if (/^(стой|стоп|стоять)$/.test(t)) {
        nav.stop()
        log('nav', 'стою')
      } else if (t === 'снимок') {
        nav.snap('по просьбе', true) // мир вокруг и путь — для офлайн-разбора
      } else if ((m = /^иди (-?\d+) (-?\d+) (-?\d+)$/.exec(t))) {
        go(new GoalBlock(+m[1], +m[2], +m[3]))
      }
    })

    const onDeath = () => { if (nav.moving) { log('nav', 'умерла — цель сброшена'); nav.halt('умерла') } }
    bot.on('death', onDeath)

    bus.on('dump_state', () => {
      const p = bot.entity.position
      log('тест', `nav: ${nav.moving ? 'иду ' + nav.goal : 'стою'}, в воде ${bot.entity.isInWater}, воздух ${bot.oxygenLevel}/20, клетка ${new Vec3(p.x, p.y, p.z).floored()}`)
    })

    return { api: nav, stop: () => { nav.stop(); bot.removeListener('physicsTick', nav.onTick); bot.removeListener('physicsTick', nav.onTrailTick); bot.removeListener('physicsTick', watch); bot.removeListener('death', onDeath) } }
  }
}
