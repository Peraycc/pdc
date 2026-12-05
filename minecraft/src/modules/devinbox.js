// Только для разработки: data/test-inbox.txt → сообщения хозяина (живые тесты с ПК, навык pur2-live-test).
// Каждая строка уходит в шину как 'owner_message' и 'chat' (тест-строки имитируют речь хозяина —
// на них работает, например, внимание attention); файл после чтения удаляется.
// Спец-строки: `состояние` (событие 'dump_state'), `ждать N` (пауза, не больше 600 с).
const fs = require('fs')
const path = require('path')
const file = path.join(__dirname, '..', '..', 'data', 'test-inbox.txt')
const sleep = (ms) => new Promise(r => setTimeout(r, ms))

module.exports = {
  name: 'devinbox',
  init ({ cfg, bus, log }) {
    if (!cfg.dev || !cfg.dev.inbox) return
    let busy = false
    const timer = setInterval(async () => {
      if (busy || !fs.existsSync(file)) return
      busy = true
      try {
        const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
        fs.unlinkSync(file)
        for (const l of lines) {
          log('тест', '>', l)
          const w = /^ждать\s+(\d+)/i.exec(l)
          if (w) await sleep(Math.min(600, Number(w[1])) * 1000)
          else if (/^состояние$/i.test(l)) bus.emit('dump_state')
          else {
            bus.emit('owner_message', { text: l, from: cfg.owner, test: true })
            bus.emit('chat', { player: cfg.owner, text: l, dm: true })
          }
        }
        log('тест', 'сценарий закончен')
      } catch (e) {
        log('ошибка', e.message)
      } finally {
        busy = false
      }
    }, 2000)
    return { stop: () => clearInterval(timer) }
  }
}
