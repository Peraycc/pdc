// Внимание «как у человека»: куда смотреть, когда навигацией взгляд не занят.
// Реестр точек интереса (игроки, мобы, дроп) обновляется раз в полсекунды; выбор цели —
// по весам (недавно говоривший > движущийся игрок > моб > хозяин > дроп > просто посмотреть вокруг).
// Пока pur2 идёт (nav.moving и не nav.waiting), взглядом рулит навигация — здесь только короткие взгляды на говорящего.
// В режиме «дошла и ждёт» (nav.waiting) взглядом рулит внимание, как стоя на месте.
const { isOwner } = require('../core/owner')

const HOSTILE = new Set(['zombie', 'zombie_villager', 'husk', 'drowned', 'skeleton', 'stray', 'bogged', 'wither_skeleton',
  'creeper', 'spider', 'cave_spider', 'enderman', 'witch', 'slime', 'magma_cube', 'blaze', 'ghast', 'hoglin', 'zoglin',
  'piglin_brute', 'phantom', 'silverfish', 'pillager', 'vindicator', 'evoker', 'ravager', 'vex', 'warden', 'breeze'])
// Мирные мобы: на них тоже изредка поглядываем (этап 2: «взгляд на ближайших мобов»)
const PASSIVE = new Set(['cow', 'mooshroom', 'sheep', 'pig', 'chicken', 'rabbit', 'horse', 'donkey', 'mule',
  'llama', 'cat', 'ocelot', 'wolf', 'parrot', 'goat', 'frog', 'turtle', 'allay', 'fox', 'panda',
  'villager', 'wandering_trader', 'squid', 'glow_squid', 'dolphin', 'axolotl', 'bee', 'iron_golem', 'snow_golem',
  'strider', 'camel', 'sniffer', 'armadillo', 'trader_llama', 'cod', 'salmon', 'tropical_fish', 'pufferfish'])

const rand = (a, b) => a + Math.random() * (b - a)

module.exports = {
  name: 'attention',
  deps: ['nav'],
  init ({ bot, cfg, bus, log, modules }) {
    const nav = modules.nav.api
    const head = nav.head
    const me = () => bot.entity.position

    let lastChat = null // { player, at } — кто говорил последним
    const lastPos = new Map() // ник → позиция на прошлом обновлении (двигался ли игрок)
    let nextPickAt = 0 // не вертеть головой слишком часто
    let lastLogAt = 0
    let ticks = 0

    bus.on('chat', ({ player }) => { lastChat = { player, at: Date.now() } })

    // Точки интереса вокруг: игроки ≤ 24, мобы ≤ 20 (мирные) / ≤ 16 (враждебные), дроп ≤ 12
    function collect () {
      const out = []
      const now = Date.now()
      for (const [name, pl] of Object.entries(bot.players)) {
        if (name === bot.username) continue
        const e = pl.entity
        if (!e || e.isValid === false) continue
        const d = e.position.distanceTo(me())
        if (d > 24) continue
        const prev = lastPos.get(name)
        const moved = !!prev && now - prev.at < 3000 && prev.pos.distanceTo(e.position) > 0.25
        const owner = isOwner(cfg, name)
        out.push({ kind: owner ? 'owner' : 'player', name, entity: e, d, moved, w: owner ? 1.6 : 2 + (moved ? 2 : 0) })
        lastPos.set(name, { entity: e, pos: e.position.clone(), at: now })
      }
      for (const e of Object.values(bot.entities)) {
        if (e === bot.entity || e.isValid === false) continue
        const d = e.position.distanceTo(me())
        if (e.kind === 'drops' || e.name === 'item') {
          if (d <= 12) out.push({ kind: 'drop', entity: e, d, w: 0.8 })
        } else if (HOSTILE.has(e.name) && d <= 16) {
          out.push({ kind: 'mob', entity: e, d, w: 2 })
        } else if (PASSIVE.has(e.name) && d <= 20) {
          out.push({ kind: 'mob', entity: e, d, w: 1.4 }) // мирные — взгляд легче, чем на враждебных
        }
      }
      return out
    }

    const eyePoint = (poi) => poi.entity.position.offset(0, poi.kind === 'drop' ? 0.3 : (poi.entity.name === 'enderman' ? 0.8 : 1.6), 0)

    function pick () {
      const poi = collect()
      // говоривший последним (недавно) — почти всегда стоит взгляда
      const sp = lastChat && Date.now() - lastChat.at < 3000
        ? poi.find(p => p.name === lastChat.player)
        : null
      if (sp) poi.push({ kind: 'speaker', name: sp.name, entity: sp.entity, d: sp.d, w: 10 })
      // и «просто посмотреть вокруг» — заметный фон, чтобы взгляд не прилипал к одному
      poi.push({ kind: 'wander', w: 2.6 })
      // мимолётное «что это там?» — дополнительный шанс бросить взгляд в сторону
      if (Math.random() < 0.18) poi.push({ kind: 'wander', w: 1.4 })

      let sum = 0
      for (const p of poi) sum += p.w
      let r = Math.random() * sum
      for (const p of poi) { r -= p.w; if (r <= 0) return p }
      return poi[poi.length - 1]
    }

    function lookAt (poi) {
      const hold = poi.kind === 'owner'
        ? rand(700, 1600) // на хозяина в тишине — короткими порциями, как человек
        : poi.kind === 'mob' && poi.d <= 5
          ? rand(3000, 7000) // моб совсем рядом — разглядываем его подольше
          : rand(1000, 4000)
      nextPickAt = Date.now() + hold
      if (poi.kind === 'wander') {
        head.aim(head.yaw + (Math.random() < 0.5 ? -1 : 1) * rand(0.5, 1.4), rand(-0.2, 0.5), 'calm')
        return
      }
      // дроп — иногда коротким взглядом; мобов рассматриваем охотнее (близкие — почти всегда взглядом)
      if (poi.kind === 'drop' && Math.random() < 0.25) {
        head.glanceAt(eyePoint(poi), rand(0.5, 0.9))
        return
      }
      if (poi.kind === 'mob' && poi.d <= 6 && Math.random() < 0.5) {
        head.glanceAt(eyePoint(poi), rand(0.6, 1.1))
        return
      }
      if (poi.kind === 'mob' && Math.random() < 0.35) {
        head.glanceAt(eyePoint(poi), rand(0.5, 0.9))
        return
      }
      // хозяина в тишине чаще бросить взгляд, чем разглядывать
      if (poi.kind === 'owner' && Math.random() < 0.45) {
        head.glanceAt(eyePoint(poi), rand(0.6, 1.2))
        return
      }
      head.lookAtPoint(eyePoint(poi), poi.kind === 'speaker' ? 'normal' : 'calm')
      if ((poi.kind === 'player' || poi.kind === 'owner' || poi.kind === 'speaker') && Date.now() - lastLogAt > 10000) {
        lastLogAt = Date.now()
        log('взор', `смотрю на ${poi.name}${poi.kind === 'speaker' ? ' (говорит)' : ''}`)
      }
    }

    const onTick = () => {
      if (!bot.entity || head.paused) return
      if (++ticks % 10 !== 0) return // раз в полсекунды
      const now = Date.now()
      // на ходу взгляд занят дорогой: изредка глянуть на того, кто говорит
      if (nav.moving && !nav.waiting) {
        if (!lastChat || now - lastChat.at > 3000 || head.busyGlancing()) return
        const pl = bot.players[lastChat.player]
        const e = pl && pl.entity
        if (!e || e.isValid === false) return
        head.glanceAt(e.position.offset(0, 1.6, 0), rand(0.6, 1.1))
        lastChat = null // один взгляд на реплику
        return
      }
      // пока nav после прихода ещё держит взгляд на том, кого догнали, или другой модуль держит взгляд — не отбираем
      if (nav.gazeHeld || (head.busyHolding && head.busyHolding())) return
      if (now < nextPickAt) return
      lookAt(pick())
    }

    bot.on('physicsTick', onTick)
    return { stop: () => bot.removeListener('physicsTick', onTick) }
  }
}

module.exports.HOSTILE = HOSTILE
module.exports.PASSIVE = PASSIVE
