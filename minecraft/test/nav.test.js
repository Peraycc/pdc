// Прохождение трасс полигона целиком: поиск + исполнитель + физика, без сервера.
// node test/nav.test.js [имя трассы]   V=1 — подробный журнал
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')
const { COURSES, opsAt } = require('../src/nav/courses')
const { Nav } = require('../src/nav')
const { GoalBlock } = require('../src/nav/goals')

// время игры вместо настоящего: 1 тик = 50 мс
let now = 1e12
Date.now = () => now
// между тиками даём выполниться промисам (надеть блок, поставить блок)
const flush = () => new Promise(resolve => setImmediate(resolve))

async function runCourse (c) {
  const fw = new FakeWorld().apply(opsAt(c, 0, 0, 0))
  const bot = new FakeBot(fw, c.start)
  for (const [name, n] of c.give || []) bot.give(name, n)
  const logs = []
  const stamp = () => `${(bot.ticks / 20).toFixed(1)}с`
  const nav = new Nav(bot, { log: (tag, ...a) => logs.push(`${stamp()} ${a.join(' ')}`) })
  let failed = null
  let doorOpened = false
  const doorWas = bot.activateBlock.bind(bot)
  bot.activateBlock = (b) => { doorOpened = true; logs.push(`${stamp()} открыла ${b.name}`); return doorWas(b) }
  nav.goto(new GoalBlock(...c.goal), { hurry: !!c.hurry, timeoutMs: (c.limit || 90) * 1000 + 30000 }).catch((e) => { failed = e.message })
  let minAir = 300
  while (bot.ticks < 20 * (c.limit || 90)) {
    bot.step()
    now += 50
    await flush()
    minAir = Math.min(minAir, bot.air)
    if (bot.health <= 0) { failed = 'умерла: ' + bot.hurtBy; break }
    if (!nav.moving) break
  }
  await flush()
  const p = bot.entity.position
  const secs = bot.ticks / 20
  let why = failed || (nav.moving ? 'не успела' : null)
  if (c.stay) {
    // цель недостижима без урона: правильно — остаться наверху целой, у обрыва, и сдаться
    why = bot.health < 20 ? 'ранена: ' + bot.hurtBy : p.y < c.start[1] - 0.01 ? 'спрыгнула вниз' : p.x < 5 ? 'не дошла до края' : null
    console.log(`${why ? 'FAIL' : 'ok  '} ${c.name}: ${why ? why + ', ' : ''}осталась наверху у края (${p.x.toFixed(1)}, ${p.y.toFixed(1)}), итог навигации: ${failed || 'нет'}`)
    if (why || process.env.V) console.log(logs.map(l => '     ' + l).join('\n'))
    nav.stop(); bot.removeAllListeners()
    return { ok: !why, secs }
  }
  if (!why && c.name === 'дверь' && !doorOpened) why = 'дверь не открывала'
  if (!why && c.maxTime && secs > c.maxTime) why = `дольше ${c.maxTime} с`
  if (!why && 20 - bot.health > (c.maxDamage || 0)) why = 'ранена: ' + bot.hurtBy
  if (!why && c.keep && !bot.items.some(i => i.name === c.keep)) why = 'не забрала ' + c.keep
  if (bot.poured || bot.scooped) logs.push(`ведро: вылила ${bot.poured || 0}, зачерпнула ${bot.scooped || 0}`)
  if (bot.lastFall) logs.push(`последнее падение: ${bot.lastFall.h.toFixed(1)} бл. на ${bot.lastFall.on}, урон ${bot.lastFall.dmg}`)
  if (!why && !(Math.floor(p.x) === c.goal[0] && Math.floor(p.z) === c.goal[2])) why = 'остановилась не там'
  console.log(`${why ? 'FAIL' : 'ok  '} ${c.name}: ${why ? why + ', ' : ''}${secs.toFixed(1)} с, здоровье ${bot.health}, ` +
    `воздух мин. ${Math.round(minAir / 15)}/20, блоков ${bot.placed || 0}, конец (${p.x.toFixed(1)}, ${p.y.toFixed(1)}, ${p.z.toFixed(1)})`)
  if (why || process.env.V) console.log(logs.map(l => '     ' + l).join('\n'))
  nav.stop() // снять таймер цели, иначе процесс ждёт его 2 минуты
  bot.removeAllListeners()
  return { ok: !why, secs }
}

async function main () {
  const only = process.argv[2]
  let fail = 0
  const times = {}
  for (const c of COURSES) {
    if (only && c.name !== only) continue
    const r = await runCourse(c)
    times[c.name] = r.secs
    if (!r.ok) fail++
  }
  // спешка должна давать заметный выигрыш
  if (times['тоннель'] && times['тоннель бегом']) {
    const ok = times['тоннель бегом'] < times['тоннель'] * 0.85
    if (!ok) fail++
    console.log(`${ok ? 'ok  ' : 'FAIL'} спешка в тоннеле: ${times['тоннель бегом'].toFixed(1)} с против ${times['тоннель'].toFixed(1)} с шагом`)
  }
  process.exitCode = fail ? 1 : 0
}

main()
