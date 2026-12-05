// Отладка: по `состояние` пишет в журнал здоровье, еду, позицию, инвентарь.
module.exports = {
  name: 'state',
  init ({ bot, bus, log }) {
    bus.on('dump_state', () => {
      const p = bot.entity && bot.entity.position
      const pos = p ? [p.x, p.y, p.z].map(Math.floor).join(' ') : '?'
      const inv = {}
      for (const i of bot.inventory.items()) inv[i.name] = (inv[i.name] || 0) + i.count
      log('тест', `здоровье ${Math.round(bot.health)}, еда ${bot.food}, поз ${pos}, инвентарь ${JSON.stringify(inv)}`)
    })
  }
}
