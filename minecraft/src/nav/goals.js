// Цели навигации: h(x,y,z) — оценка оставшегося пути, isEnd(x,y,z) — пришли ли.
const { Vec3 } = require('vec3')
const dist = (ax, ay, az, bx, by, bz) => Math.hypot(ax - bx, (ay - by) * 1.2, az - bz)

class GoalBlock {
  constructor (x, y, z) { this.x = Math.floor(x); this.y = Math.floor(y); this.z = Math.floor(z) }
  h (x, y, z) { return dist(x, y, z, this.x, this.y, this.z) }
  isEnd (x, y, z) { return x === this.x && y === this.y && z === this.z }
  toString () { return `клетка ${this.x} ${this.y} ${this.z}` }
}

// Подойти на r блоков (по высоте допускаем чуть больше: стоять рядом на ступеньке нормально)
class GoalNear {
  constructor (x, y, z, r = 2) { this.x = Math.floor(x); this.y = Math.floor(y); this.z = Math.floor(z); this.r = r }
  h (x, y, z) { return Math.max(0, dist(x, y, z, this.x, this.y, this.z) - this.r) }
  isEnd (x, y, z) { return Math.hypot(x - this.x, z - this.z) <= this.r && Math.abs(y - this.y) <= Math.max(1, this.r / 2) }
  toString () { return `рядом с ${this.x} ${this.y} ${this.z} (r=${this.r})` }
}

// Идти за сущностью (хозяином). Динамическая: цель перемещается.
class GoalFollow extends GoalNear {
  constructor (entity, r = 2.5, resolve = null) {
    super(entity.position.x, entity.position.y + 0.6, entity.position.z, r)
    this.entity = entity
    this.resolve = resolve
    this.last = entity.position.clone()
    this.dynamic = true
  }

  // Где цель сейчас. Сущность могла пропасть (смерть, респаун, другое измерение, вышла из зоны) — ищем заново,
  // а пока не нашли, помним последнее место.
  where () {
    let e = this.entity
    if (!e || e.isValid === false) {
      const f = this.resolve && this.resolve()
      if (f && f.isValid !== false) this.entity = e = f
    }
    if (e && e.isValid !== false) this.last = e.position.clone()
    return this.last
  }

  // сдвинулась ли цель настолько, что старый план устарел
  moved () {
    const p = this.where()
    return Math.hypot(p.x - (this.x + 0.5), p.z - (this.z + 0.5)) > 1.5 || Math.abs(Math.floor(p.y + 0.6) - this.y) >= 1
  }

  refresh () {
    const p = this.where()
    this.x = Math.floor(p.x); this.y = Math.floor(p.y + 0.6); this.z = Math.floor(p.z)
  }

  toString () { return `за ${this.entity.username || this.entity.name || 'сущностью'} (r=${this.r})` }
}

// Подойти к блоку для взаимодействия с прямой видимостью (не через стену)
class GoalInteract {
  constructor (bot, x, y, z, r = 3.2, losFn = null, opts = {}) {
    this.bot = bot
    this.x = Math.floor(x)
    this.y = Math.floor(y)
    this.z = Math.floor(z)
    this.r = r
    this.losFn = losFn
    this.vantageSet = opts.vantageSet || null
    this.avoidTop = Boolean(opts.avoidTop)
  }

  h (x, y, z) { return Math.max(0, dist(x, y, z, this.x, this.y, this.z) - this.r) }

  isEnd (x, y, z) {
    if (x === this.x && z === this.z && (y === this.y || y + 1 === this.y)) return false
    if (this.avoidTop && x === this.x && z === this.z && y === this.y + 1) return false
    if (this.vantageSet) return this.vantageSet.has(`${x},${y},${z}`)
    if (this.losFn && this.bot) {
      return this.losFn(this.bot, new Vec3(this.x, this.y, this.z), new Vec3(x + 0.5, y + 1.62, z + 0.5), this.r) === true
    }
    const eyeDist = Math.hypot((x + 0.5) - (this.x + 0.5), (y + 1.62) - (this.y + 0.5), (z + 0.5) - (this.z + 0.5))
    return eyeDist <= this.r + 0.25
  }

  toString () { return `взаимодействие с ${this.x} ${this.y} ${this.z} (r=${this.r})` }
}

module.exports = { GoalBlock, GoalNear, GoalFollow, GoalInteract }
