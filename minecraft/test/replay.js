// Повтор случая из снимка data/nav-cases/case-*.json: тот же мир (вокруг — воздух), та же цель (конец пути).
// node test/replay.js <файл>   — код выхода 0, если теперь доходит.
const path = require('path')
const { Vec3 } = require('vec3')
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')
const { Nav } = require('../src/nav')
const { GoalBlock } = require('../src/nav/goals')

let now = 1e12
Date.now = () => now

function replay (file, verbose) {
  const d = require(path.resolve(file))
  const fw = new FakeWorld(() => 'air')
  for (const [k, b] of Object.entries(d.blocks)) { const [x, y, z] = k.split(',').map(Number); fw.put(x, y, z, b) }
  const end = d.path[d.path.length - 1]
  const bot = new FakeBot(fw, [0, 0, 0])
  bot.entity.position = new Vec3(d.pos.x, d.pos.y, d.pos.z)
  const logs = []
  const nav = new Nav(bot, { log: (tag, ...a) => logs.push(`${(bot.ticks / 20).toFixed(1)}с ${a.join(' ')}`) })
  let failed = null
  nav.on('failed', (w) => { failed = w })
  nav.goto(new GoalBlock(end.x, end.y, end.z)).catch(() => {})
  while (bot.ticks < 20 * 60 && nav.moving && bot.health > 0) { bot.step(); now += 50 }
  const p = bot.entity.position
  const ok = !nav.moving && !failed && Math.floor(p.x) === end.x && Math.floor(p.z) === end.z && bot.health > 0
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${path.basename(file)} «${d.reason}»: ${(bot.ticks / 20).toFixed(1)} с, здоровье ${bot.health}, конец (${p.x.toFixed(2)}, ${p.y.toFixed(2)}, ${p.z.toFixed(2)}) цель (${end.x},${end.y},${end.z})${failed ? ', ' + failed : ''}`)
  if (!ok || verbose) console.log(logs.map(l => '     ' + l).join('\n'))
  nav.stop()
  return ok
}

if (require.main === module) {
  const fs = require('fs')
  // аргументы — файлы снимков или папки с ними
  const files = process.argv.slice(2).flatMap(a => fs.statSync(a).isDirectory()
    ? fs.readdirSync(a).filter(f => f.endsWith('.json')).map(f => path.join(a, f))
    : [a])
  const ok = files.map(f => replay(f, process.env.V)).every(Boolean)
  process.exitCode = ok ? 0 : 1
}
module.exports = { replay }
