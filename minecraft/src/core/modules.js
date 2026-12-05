// Загрузчик модулей. Модуль — файл src/modules/<имя>.js:
//   module.exports = { name, deps: [имена], init (ctx) { ...; return { stop } } }
// ctx = { bot, cfg, bus (EventEmitter), log (tag, ...текст), modules (уже запущенные, по имени) }.
// События шины договариваемся вводить по ходу; пока есть:
//   'owner_message' { text, from, test } — хозяин что-то сказал (из чата или test-inbox)
//   'dump_state' — записать состояние в журнал (для тестов)
const fs = require('fs')
const path = require('path')
const dir = path.join(__dirname, '..', 'modules')

function loadAll (ctx) {
  const defs = fs.readdirSync(dir).filter(f => f.endsWith('.js')).map(f => require(path.join(dir, f)))
  const done = new Map()

  const start = (m, stack = []) => {
    if (done.has(m.name)) return
    if (stack.includes(m.name)) throw new Error('цикл зависимостей: ' + [...stack, m.name].join(' → '))
    for (const d of m.deps || []) {
      const dm = defs.find(x => x.name === d)
      if (!dm) throw new Error(`модуль ${m.name} требует ${d}, его нет`)
      start(dm, [...stack, m.name])
    }
    try {
      done.set(m.name, m.init({ ...ctx, modules: Object.fromEntries(done) }) || {})
    } catch (e) {
      ctx.log('ошибка', `модуль ${m.name} не запустился: ${e.stack || e.message}`)
    }
  }

  defs.forEach(m => start(m))
  return done
}

module.exports = { loadAll }
