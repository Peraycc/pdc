// Временно, до модуля речи: сообщения в чате и в личке → события шины.
// Событие mineflayer 'chat' в LAN-мире 1.21 не срабатывает, поэтому разбираем готовую строку чата сами:
//   «<ник> текст» — общий чат;  «ник whispers to you: текст» / «ник шепчет вам: текст» — личка.
// Для хозяина — 'owner_message' { text, from }, для всех — 'chat' { player, text, dm }
// (например, attention так узнаёт, кто говорит и куда смотреть).
const { isOwner } = require('../core/owner')

const PATTERNS = [
  /^<([^>]+)> (.+)$/,
  /^(\S+) whispers to you: (.+)$/,
  /^(\S+) шепчет вам: (.+)$/
]

module.exports = {
  name: 'ownerchat',
  init ({ bot, cfg, bus }) {
    const on = (line) => {
      for (const re of PATTERNS) {
        const m = re.exec(String(line).trim())
        if (!m) continue
        if (bot.username && m[1].toLowerCase() === bot.username.toLowerCase()) return
        bus.emit('chat', { player: m[1], text: m[2], dm: re !== PATTERNS[0] })
        if (isOwner(cfg, m[1])) bus.emit('owner_message', { text: m[2], from: m[1] })
        return
      }
    }
    bot.on('messagestr', on)
    return { stop: () => bot.removeListener('messagestr', on) }
  }
}
