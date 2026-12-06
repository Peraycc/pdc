// Бот без сервера: та же физика prismarine-physics, тот же интерфейс, что использует навигация.
const EventEmitter = require('events')
const { Vec3 } = require('vec3')
const { physicsFor } = require('./fakeworld')
const { makeState } = require('../src/nav/sim')
const { fallMult, fallDamage } = require('../src/nav/moves')

class FakeBot extends EventEmitter {
  constructor (fw, start) {
    super()
    this.fw = fw
    this.physics = physicsFor(fw)
    this.entity = {
      position: new Vec3(start[0] + 0.5, start[1], start[2] + 0.5),
      velocity: new Vec3(0, 0, 0),
      onGround: true, isInWater: false, isCollidedHorizontally: false, yaw: 0, pitch: 0
    }
    this.controls = {}
    this.air = 300
    this.oxygenLevel = 20
    this.food = 20
    this.jumpTicks = 0
    this.health = 20
    this.ticks = 0
    this.items = []
    this.heldItem = null
  }

  hurt (n, why) {
    this.health -= n
    if (!this.hurtBy) this.hurtBy = why
  }

  // инвентарь: give('cobblestone', 16)
  give (name, count) { this.items.push({ name, count }) }
  get inventory () { return { items: () => this.items.filter(i => i.count > 0) } }
  equip (item) { this.heldItem = item; return Promise.resolve() }

  // Поставить блок как сервер: клетка свободна, не пересекается с телом, в пределах досягаемости
  _placeBlockWithOptions (ref, face) {
    const p = ref.position.plus(face)
    const cur = this.fw.block(p.x, p.y, p.z)
    const e = this.entity.position
    const item = this.heldItem
    if (!item || item.count <= 0) return Promise.reject(new Error('must be holding an item to place'))
    if (!['air', 'water', 'cave_air'].includes(cur.name)) return Promise.reject(new Error('занято: ' + cur.name))
    const hit = e.x + 0.3 > p.x && e.x - 0.3 < p.x + 1 && e.z + 0.3 > p.z && e.z - 0.3 < p.z + 1 && e.y + 1.8 > p.y && e.y < p.y + 1
    if (hit) return Promise.reject(new Error('мешает тело'))
    if (e.offset(0, 1.62, 0).distanceTo(p.offset(0.5, 0.5, 0.5)) > 4.5) return Promise.reject(new Error('далеко'))
    const SEED_TO_BLOCK = {
      wheat_seeds: 'wheat[age=0]',
      beetroot_seeds: 'beetroots[age=0]',
      carrot: 'carrots[age=0]',
      potato: 'potatoes[age=0]',
      melon_seeds: 'melon_stem[age=0]',
      pumpkin_seeds: 'pumpkin_stem[age=0]'
    }
    this.fw.put(p.x, p.y, p.z, SEED_TO_BLOCK[item.name] || item.name)
    item.count--
    this.placed = (this.placed || 0) + 1
    return Promise.resolve()
  }

  // Ведро (как сервер: луч из глаз по взгляду, досягаемость 4,5): полным — поставить воду на грань,
  // пустым — зачерпнуть источник воды
  activateItem () {
    const item = this.heldItem
    if (!item) return
    const e = this.entity
    const dir = new Vec3(-Math.sin(e.yaw) * Math.cos(e.pitch), Math.sin(e.pitch), -Math.cos(e.yaw) * Math.cos(e.pitch))
    // сервер получает use_item раньше пакета движения этого тика — глаза в прошлом положении
    const eye = (this.prevPos || e.position).offset(0, 1.62, 0)
    let prev = null
    for (let d = 0; d <= 4.5; d += 0.05) {
      const p = eye.plus(dir.scaled(d))
      const c = p.floored()
      const b = this.fw.block(c.x, c.y, c.z)
      if (item.name === 'bucket' && b.name === 'water') {
        this.fw.put(c.x, c.y, c.z, 'air'); item.name = 'water_bucket'; this.scooped = (this.scooped || 0) + 1; return
      }
      if (item.name === 'water_bucket' && b.shapes && b.shapes.length && b.name !== 'water') {
        if (prev) { this.fw.put(prev.x, prev.y, prev.z, 'water'); item.name = 'bucket'; this.poured = (this.poured || 0) + 1 }
        return
      }
      if (!prev || !prev.equals(c)) prev = c
    }
  }

  blockAt (v) { return this.fw.block(Math.floor(v.x), Math.floor(v.y), Math.floor(v.z)) }
  setControlState (k, v) { this.controls[k] = v }
  look (yaw, pitch) { this.entity.yaw = yaw; this.entity.pitch = pitch; return Promise.resolve() }

  // открыть/закрыть дверь: меняем свойство open у обеих половин
  activateBlock (b) {
    const p = b.position
    for (const dy of [-1, 0, 1]) {
      const o = this.fw.block(p.x, p.y + dy, p.z)
      if (o.name !== b.name) continue
      const pr = { ...o.getProperties(), open: !b.getProperties().open }
      this.fw.put(p.x, p.y + dy, p.z, `${o.name}[${Object.entries(pr).map(([k, v]) => k + '=' + v).join(',')}]`)
    }
    return Promise.resolve()
  }

  step () {
    const e = this.entity
    this.prevPos = e.position.clone()
    const s = makeState({ pos: e.position, vel: e.velocity, onGround: e.onGround, isInWater: e.isInWater, yaw: e.yaw, pitch: e.pitch, jumpTicks: this.jumpTicks })
    s.control = { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false, ...this.controls }
    s.isCollidedHorizontally = e.isCollidedHorizontally
    this.physics.simulatePlayer(s, this.fw.physicsWorld)
    e.position = s.pos; e.velocity = s.vel; e.onGround = s.onGround; e.isInWater = s.isInWater
    e.isCollidedHorizontally = s.isCollidedHorizontally
    this.jumpTicks = s.jumpTicks
    // лава, огонь, кактус, магма (капельник ранит только при падении на него — это ловит урон от падения ниже)
    if (s.isInLava) this.hurt(4, 'лава')
    for (const dy of [0, 1]) {
      const b = this.blockAt(e.position.offset(0, dy + 0.1, 0))
      if (b && /fire|cactus|magma/.test(b.name)) this.hurt(1, b.name)
    }
    // воздух: глаза в воде — убывает
    const eye = this.blockAt(e.position.offset(0, 1.62, 0))
    if (eye && eye.name === 'water') this.air = Math.max(0, this.air - 1); else this.air = Math.min(300, this.air + 4)
    if (this.air === 0 && this.ticks % 20 === 0) this.hurt(2, 'утонула')
    this.oxygenLevel = Math.round(this.air / 15)
    this.ticks++
    this.emit('physicsTick')
    // пакет движения приходит на сервер после use_item этого тика — урон от падения считаем после обработчиков
    // урон от падения как в игре: ceil(высота падения − 3), высота — от высшей точки в воздухе; вода и лестница сбрасывают
    const onLadder = /ladder|vine/.test((this.blockAt(e.position) || {}).name || '')
    // как в игре: перед уроном сервер проверяет, не в воде ли ноги (вода глубиной 1 пролетается за тик — сейв всё равно работает)
    const feetWater = (this.blockAt(e.position.offset(0, 0.1, 0)) || {}).name === 'water'
    if (e.isInWater || onLadder || feetWater) this.peakY = null
    else if (!e.onGround) this.peakY = Math.max(this.peakY ?? e.position.y, e.position.y)
    else {
      // множитель по блоку приземления: слизь 0 (если не присел), сено/мёд 0.2, кровать 0.5
      if (this.peakY != null && this.peakY - e.position.y > 3) {
        const below = this.blockAt(e.position.offset(0, -0.5, 0))
        let mult = fallMult(below)
        if (below && below.name === 'slime_block' && this.controls.sneak) mult = 1
        const dmg = fallDamage(this.peakY - e.position.y, mult)
        if (dmg > 0) this.hurt(dmg, 'падение на ' + (below ? below.name : '?'))
        this.lastFall = { h: this.peakY - e.position.y, on: below && below.name, dmg }
      }
      this.peakY = null
    }
  }
}

module.exports = { FakeBot }
