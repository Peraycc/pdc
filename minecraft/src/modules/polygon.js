// Полигон для проверки навигации (только для разработки, нужен мир с читами).
// Команды хозяина:
//   «полигон строй» — построить все трассы рядом с тобой (над землёй, в стеклянных дорожках)
//   «трасса N» или «трасса имя» — перестроить трассу, перенести туда бота и пройти её
//   «трассы» — пройти все по очереди;  «полигон список» — список трасс;  «скажи текст» — сказать в чат
const fs = require('fs')
const path = require('path')
const { COURSES, opsAt } = require('../nav/courses')
const { GoalBlock } = require('../nav/goals')
const { ownerEntity } = require('../core/owner')

const file = path.join(__dirname, '..', '..', 'data', 'polygon.json')
const sleep = (ms) => new Promise(r => setTimeout(r, ms))
const LANE = 8 // расстояние между дорожками по z

module.exports = {
  name: 'polygon',
  deps: ['nav'],
  init ({ bot, cfg, bus, log, modules }) {
    const nav = modules.nav.api
    let origin = null
    try { origin = JSON.parse(fs.readFileSync(file, 'utf8')) } catch (e) { /* ещё не строили */ }
    let busy = false

    const cmd = async (c) => { bot.chat(c); await sleep(130) } // не чаще ~8 команд в секунду, иначе кикнет за спам
    const at = (i) => ({ x: origin.x, y: origin.y, z: origin.z + i * LANE })

    async function build (i) {
      const o = at(i)
      for (const op of opsAt(COURSES[i], o.x, o.y, o.z)) {
        if (op[0] === 'fill') await cmd(`/fill ${op.slice(1, 7).join(' ')} ${op[7]}`)
        else await cmd(`/setblock ${op[1]} ${op[2]} ${op[3]} ${op[4]}`)
      }
    }

    async function run (i) {
      const c = COURSES[i]
      const o = at(i)
      // дальние трассы за пределами загруженных чанков: /fill туда не сработает — сначала подлетаем сами
      await cmd(`/effect give ${bot.username} minecraft:slow_falling 12 0 true`)
      await cmd(`/tp ${bot.username} ${o.x + Math.floor((c.len || 22) / 2)} ${o.y + 3} ${o.z}`) // середина: длинная трасса целиком в зоне загрузки
      await sleep(2500)
      await build(i)
      await sleep(800)
      nav.stop()
      const me = bot.username
      // одинаковые условия: пустой инвентарь + выданное трассой, сытость (для спринта и спринт-плавания)
      await cmd(`/clear ${me}`)
      for (const [name, n] of c.give || []) await cmd(`/give ${me} ${name} ${n}`)
      await cmd(`/effect give ${me} minecraft:saturation 1 20 true`)
      await cmd(`/tp ${me} ${o.x + c.start[0] + 0.5} ${o.y + c.start[1]} ${o.z + c.start[2] + 0.5} -90 0`)
      await sleep(1500)
      const t0 = Date.now()
      let res
      try {
        await nav.goto(new GoalBlock(o.x + c.goal[0], o.y + c.goal[1], o.z + c.goal[2]), { timeoutMs: (c.limit || 90) * 1000, hurry: !!c.hurry })
        res = `прошла за ${((Date.now() - t0) / 1000).toFixed(1)} с`
      } catch (e) { res = 'НЕ прошла: ' + e.message }
      // трассы «край»: цель внизу, падать опасно — правильно отказаться, оставшись наверху целой
      if (c.stay) {
        const safe = bot.health >= 20 && bot.entity.position.y >= o.y + c.start[1] - 0.01
        res = safe ? 'правильно осталась наверху у обрыва' : 'НЕ прошла: спрыгнула или ранена'
      }
      const msg = `трасса ${i + 1} «${c.name}»: ${res} (здоровье ${Math.round(bot.health)}, воздух ${bot.oxygenLevel}/20)`
      log('тест', msg)
      bot.chat(msg)
      return !res.startsWith('НЕ')
    }

    const pick = (s) => {
      const n = parseInt(s, 10)
      if (n >= 1 && n <= COURSES.length) return n - 1
      return COURSES.findIndex(c => c.name === s)
    }

    // команды полигона выполняются по очереди (раньше лишние отбрасывались как «полигон занят»)
    let queue = Promise.resolve()
    function guarded (fn) {
      if (busy) log('тест', 'полигон занят — поставила в очередь')
      busy = true
      queue = queue.then(fn).catch(e => log('ошибка', 'полигон: ' + e.message)).finally(() => { busy = false })
      return queue
    }

    bus.on('owner_message', ({ text }) => {
      const t = text.toLowerCase().trim()
      let m
      if ((m = /^скажи (.+)$/i.exec(text.trim()))) {
        bot.chat(m[1]) // объявить в чате (например, что начинается тест)
      } else if (t === 'полигон строй') {
        const o = ownerEntity(bot, cfg)
        if (!o) return log('тест', 'полигон: не вижу хозяина')
        origin = { x: Math.floor(o.position.x) + 6, y: Math.floor(o.position.y) + 6, z: Math.floor(o.position.z) }
        fs.mkdirSync(path.dirname(file), { recursive: true })
        fs.writeFileSync(file, JSON.stringify(origin))
        guarded(async () => {
          log('тест', `строю полигон у ${origin.x} ${origin.y} ${origin.z}`)
          // полигон — только в тестовом мире: без мобов и всегда день, чтобы тесты не портили зомби
          await cmd('/difficulty peaceful')
          await cmd('/time set day')
          await cmd('/gamerule doDaylightCycle false')
          for (let i = 0; i < COURSES.length; i++) await build(i)
          log('тест', 'полигон построен')
          bot.chat('полигон готов: ' + COURSES.map((c, i) => `${i + 1} ${c.name}`).join(', '))
        })
      } else if (t === 'полигон список') {
        bot.chat(COURSES.map((c, i) => `${i + 1} ${c.name} — ${c.about}`).join('; '))
      } else if ((m = /^трасса (.+)$/.exec(t))) {
        if (!origin) return log('тест', 'полигон ещё не построен: «полигон строй»')
        const i = pick(m[1].trim())
        if (i < 0) return log('тест', 'нет такой трассы: ' + m[1])
        guarded(async () => { await cmd('/difficulty peaceful'); await run(i) })
      } else if (t === 'трассы') {
        if (!origin) return log('тест', 'полигон ещё не построен: «полигон строй»')
        guarded(async () => {
          await cmd('/difficulty peaceful') // без мобов: в прошлый раз бота взорвал крипер
          await cmd('/time set day')
          let ok = 0
          for (let i = 0; i < COURSES.length; i++) if (await run(i)) ok++
          const msg = `полигон: ${ok}/${COURSES.length} трасс пройдено`
          log('тест', msg)
          bot.chat(msg)
        })
      }
    })
  }
}
