// Голова и ноги «как у человека».
// Голова поворачивается плавно (не мгновенно, с лёгкой дрожью), а ноги — клавиши WASD относительно взгляда.
// Поэтому можно идти в одну сторону и посматривать в другую, как игрок, а не робот, всегда смотрящий строго по ходу.

const wrap = (a) => { while (a > Math.PI) a -= 2 * Math.PI; while (a < -Math.PI) a += 2 * Math.PI; return a }
const rand = (a, b) => a + Math.random() * (b - a)

class Head {
  constructor (bot) {
    this.bot = bot
    this.yaw = bot.entity ? bot.entity.yaw : 0
    this.pitch = 0
    this.want = { yaw: this.yaw, pitch: 0 }
    this.speed = 0.35 // рад/тик
    this.drift = 0 // медленное блуждание взгляда по высоте
    this.glance = null // { yaw, pitch, until }
    this.heldUntil = 0 // удержание взгляда модулями (например, explore при осмотре)
    this.preciseUntil = 0 // точный режим удержания (минимальный дрейф при копании/установке)
  }

  hold (seconds = 1, opts = {}) {
    const until = Date.now() + seconds * 1000
    this.heldUntil = until
    if (opts.precise) this.preciseUntil = until
  }
  busyHolding () { return this.heldUntil > Date.now() }

  // Куда смотреть. speed: 'calm' | 'normal' | 'fast'
  aim (yaw, pitch, speed = 'normal') {
    this.want = { yaw, pitch }
    this.speed = speed === 'fast' ? 0.9 : speed === 'calm' ? 0.18 : 0.35
  }

  // Повернуться сразу (паркур: перед прыжком и в полёте взгляд — точно на линию)
  snap (yaw, pitch) {
    this.yaw = yaw; this.pitch = pitch
    this.want = { yaw, pitch }
    this.glance = null
    this.bot.look(yaw, pitch, true)
  }

  lookAtPoint (p, speed) {
    const e = this.bot.entity.position
    const dx = p.x - e.x; const dz = p.z - e.z; const dy = p.y - (e.y + 1.62)
    this.aim(Math.atan2(-dx, -dz), Math.atan2(dy, Math.hypot(dx, dz)), speed)
  }

  // Бросить взгляд на точку на время (сек.)
  glanceAt (p, seconds = 0.6) {
    const e = this.bot.entity.position
    const dx = p.x - e.x; const dz = p.z - e.z; const dy = p.y - (e.y + 1.62)
    this.glance = { yaw: Math.atan2(-dx, -dz), pitch: Math.atan2(dy, Math.hypot(dx, dz)), until: Date.now() + seconds * 1000 }
  }

  busyGlancing () { return this.glance && this.glance.until > Date.now() }

  tick () {
    if (this.paused) return // взглядом сейчас управляет действие (ставим блок)
    const g =this.busyGlancing() ? this.glance : this.want
    if (!this.busyGlancing()) this.glance = null
    const precise = this.preciseUntil > Date.now()
    const maxDrift = precise ? 0.01 : 0.08
    const driftStep = precise ? 0.0015 : 0.006
    const jitterYaw = precise ? 0.0005 : 0.003
    this.drift = Math.max(-maxDrift, Math.min(maxDrift, this.drift + rand(-driftStep, driftStep)))
    const dy = wrap(g.yaw - this.yaw)
    const dp = (g.pitch + this.drift) - this.pitch
    const k = 0.45 // доля оставшегося угла за тик: быстро в начале, мягко в конце
    this.yaw = wrap(this.yaw + Math.max(-this.speed, Math.min(this.speed, dy * k)) + rand(-jitterYaw, jitterYaw))
    this.pitch = Math.max(-1.5, Math.min(1.5, this.pitch + Math.max(-this.speed, Math.min(this.speed, dp * k))))
    this.bot.look(this.yaw, this.pitch, true)
  }
}

// Клавиши для движения в мировом направлении (dx, dz) при текущем взгляде yaw.
// Возвращает { forward, back, left, right }; sprint возможен только с одним forward.
function keysFor (dx, dz, yaw) {
  const len = Math.hypot(dx, dz)
  if (len < 1e-6) return { forward: false, back: false, left: false, right: false }
  const fx = -Math.sin(yaw); const fz = -Math.cos(yaw) // «вперёд»
  const rx = Math.cos(yaw); const rz = -Math.sin(yaw) // «вправо»
  const f = (dx * fx + dz * fz) / len
  const s = (dx * rx + dz * rz) / len
  const T = 0.38 // ≈ сектора по 45°
  return { forward: f > T, back: f < -T, right: s > T, left: s < -T }
}

module.exports = { Head, keysFor, wrap }
