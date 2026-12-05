// Журнал: консоль + logs/bot.log. Теги: [чат] [пур] [тест] [модуль:имя] [ошибка].
const fs = require('fs')
const path = require('path')
const file = path.join(__dirname, '..', '..', 'logs', 'bot.log')
fs.mkdirSync(path.dirname(file), { recursive: true })

// ключи ИИ в журнал целиком не попадают
const hide = (x) => x.replace(/\bsk-[\w-]{12,}/g, (k) => 'sk-•••' + k.slice(-4))

function log (tag, ...a) {
  const text = a.map(x => typeof x === 'string' ? x : JSON.stringify(x)).join(' ')
  const line = `${new Date().toLocaleTimeString('ru-RU')} [${tag}] ${hide(text)}`
  console.log(line)
  try { fs.appendFileSync(file, line + '\n') } catch (e) { /* журнал не должен ронять бота */ }
}

module.exports = log
