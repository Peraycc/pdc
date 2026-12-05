// Поиск пути на всех трассах полигона (без исполнения).
const assert = require('assert')
const { FakeWorld, physicsFor } = require('./fakeworld')
const { COURSES, opsAt } = require('../src/nav/courses')
const { World } = require('../src/nav/cells')
const { findPath } = require('../src/nav/search')
const { GoalBlock } = require('../src/nav/goals')
const { checkJump } = require('../src/nav/sim')

// какие ходы обязаны быть в пути на трассе
const MUST = {
  ступени: ['up', 'drop'],
  бассейн: ['swim', 'exit'],
  нырок: ['swim_down', 'swim_up', 'exit'],
  'водяной столб': ['walk', 'swim_up', 'exit'],
  лестница: ['climb_up', 'up'],
  паркур: ['jump'],
  дверь: ['walk'],
  'прыжок в воду': ['swim', 'exit'], // спуститься или прыгнуть с башни прямо в бассейн — оба годятся
  заплыв: ['swim', 'exit'],
  лава: ['jump'],
  мост: ['bridge'],
  стена: ['pillar', 'up'],
  комбо: ['exit', 'climb_up', 'jump', 'bridge', 'pillar'],
  диагональ: ['jump'],
  нео: ['jump'],
  потолок: ['jump'],
  слизь: ['drop'],
  сено: ['drop'],
  ведро: ['drop'],
  'вода вдали': ['jump', 'exit'],
  башня: ['jump', 'up'],
  шоу: ['swim', 'swim_down', 'exit', 'jump', 'up']
}
const GIVE = (c) => (c.give || []).filter(([n]) => n !== 'water_bucket').reduce((s, [, n]) => s + n, 0)

let fail = 0
const only = process.argv[2]
for (const c of COURSES) {
  if (only && c.name !== only) continue
  const fw = new FakeWorld().apply(opsAt(c, 0, 0, 0))
  const physics = physicsFor(fw)
  const w = new World((x, y, z) => fw.block(x, y, z))
  const jumpCheck = (a, b, runup, strict) => checkJump(physics, fw.physicsWorld, a, b, runup, strict)
  global.__jumpChecks = 0
  const t0 = Date.now()
  const r = findPath(w, { x: c.start[0], y: c.start[1], z: c.start[2] }, new GoalBlock(...c.goal), { jumpCheck, swimSprint: true, blocks: GIVE(c), waterBucket: (c.give || []).some(([n]) => n === 'water_bucket'), fallBudget: 2, ...(c.len > 100 ? { radius: 250, maxNodes: 200000 } : {}) }) // длинная трасса: поиск шире обычного
  const moves = r.path.map(p => p.move)
  const line = r.path.map(p => `${p.move}(${p.x},${p.y},${p.z})`).join(' ')
  try {
    if (c.stay) { // цель недостижима без урона — путь найден быть не должен
      assert(!r.found, 'нашла путь вниз с опасным падением: ' + line)
      console.log(`ok   ${c.name}: пути вниз нет (правильно), ${r.expanded} узлов`)
      continue
    }
    assert(r.found, 'путь не найден')
    if (c.name === 'нео') assert(r.path.some(p => p.jump && p.jump.neo), 'нет нео-прыжка')
    for (const m of MUST[c.name] || []) assert(moves.includes(m), 'нет хода ' + m)
    console.log(`ok   ${c.name}: ${r.path.length} шагов, ${r.expanded} узлов, ${Date.now() - t0} мс`)
  } catch (e) {
    fail++
    console.log(`FAIL ${c.name}: ${e.message}\n     ${line}`)
  }
  if (process.env.V) console.log('     ' + line)
}
process.exit(fail ? 1 : 0)
