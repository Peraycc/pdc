// Навигация Пур v2: план (A* + проверка прыжков физикой) и исполнение «как человек».
//   nav.goto(goal) → Promise (пришла / Error)      nav.follow(entity, r)      nav.stop()
// События: 'arrived', 'failed' (причина), 'stuck', 'plan' ({ length, found, ms }).
const EventEmitter = require('events')
const fs = require('fs')
const path = require('path')
const { Vec3 } = require('vec3')
const { World, K } = require('./cells')
const { Search } = require('./search')
const { GoalFollow } = require('./goals')
const { checkJump, jumpStep, playJump, predictFall, stateFromBot, control, yawTo, findJumpFromState } = require('./sim')
const { Head, keysFor, wrap } = require('./head')
const { AIR_MAX, fallDamage, fallMult } = require('./moves')

const MAX_NODES = 25000
const SWIMS = new Set(['swim', 'swim_up', 'swim_down'])
const GUARDED = new Set(['walk', 'up', 'drop', 'swim']) // ходы, где страховка у края следит за незапланированным падением
const THROWAWAY = new Set(['cobblestone', 'dirt', 'cobbled_deepslate', 'netherrack', 'stone', 'andesite', 'diorite', 'granite',
  'tuff', 'blackstone', 'deepslate', 'end_stone', 'sandstone', 'mud', 'coarse_dirt'])

class Nav extends EventEmitter {
  constructor (bot, opt = {}) {
    super()
    this.bot = bot
    this.log = opt.log || (() => {})
    this.casesDir = opt.casesDir || null
    require('./swimphys').patch(bot.physics) // спринт-плавание в физике бота
    require('./offsets').patchBot(bot) // настоящие формы капельников (случайный сдвиг, как на сервере)
    this.physWorld = { getBlock: (p) => bot.blockAt(p, false) }
    this.head = new Head(bot)
    this.blocked = new Map()
    this.fallWatch = new Map() // слежу за игроками: кто с какого края шагнул в пустоту
    this.trails = [] // их приземления (8 с): «прыжок за хозяином» — можно повторить безопасный спрыг
    this.reset()
    this.onTick = () => {
      try { this.tick() } catch (e) { this.log('ошибка', 'nav: ' + (e.stack || e.message)); this.halt('ошибка') }
    }
    bot.on('physicsTick', this.onTick)
    // следы прыжков игроков (для «прыжка за хозяином»): кто где шагнул в пустоту и где приземлился
    this.onTrailTick = () => {
      try { this.watchFalls() } catch (e) {}
    }
    bot.on('physicsTick', this.onTrailTick)
  }

  // Смотрины: у игрока под ногами нет опоры и он движется — запоминаем край и его высоту; приземлился (onGround,
  // не в воде/лестнице) — если высота падения ≤ 8 и выжил, кладём «след» на 8 с: с какого края и куда можно спрыгнуть.
  watchFalls () {
    const bot = this.bot
    if (!bot.entity || !bot.players) return
    // раз в 4 тика (0,2 с): след не требует точности до тика
    if (++this.trailTicks % 4 !== 0) return
    const now = Date.now()
    while (this.trails.length && now > this.trails[0].until) this.trails.shift()
    const w = this.world()
    for (const pl of Object.values(bot.players)) {
      const e = pl && pl.entity
      if (!e || e.isValid === false) continue
      if (e === bot.entity) continue
      const pos = e.position
      const key = pl.username
      const inCell = bot.blockAt(pos, false)
      const onClimb = !!inCell && (inCell.name === 'ladder' || inCell.name === 'vine' || inCell.name.endsWith('_vines') || inCell.name.endsWith('_vines_plant'))
      const cur = { x: Math.floor(pos.x), y: Math.floor(pos.y + 0.6), z: Math.floor(pos.z) }
      const grounded = e.onGround || onClimb
      let f = this.fallWatch.get(key)
      if (grounded) {
        if (f) {
          // приземлился: след живёт 8 с
          const h = f.top - pos.y
          if (h > 1.2 && h <= 8 && e.onGround && pos.y < f.top - 1.2) {
            this.trails.push({ until: now + 8000, name: key, edge: f.edge, land: cur, h: Math.ceil(h) })
            if (this.trails.length > 12) this.trails.shift()
          }
          this.fallWatch.delete(key)
        }
        continue
      }
      // в полёте: обновляем топ и край
      if (!f) { f = { top: pos.y, edge: cur, at: now } }
      if (pos.y > f.top) f.top = pos.y
      this.fallWatch.set(key, f)
    }
  }

  reset () {
    this.goal = null
    this.search = null
    this.path = null
    this.idx = 0
    this.waiter = null
    this.failures = 0
    this.still = 0
    this.strikes = 0
    this.off = 0
    this.retryAt = 0
    this.coolUntil = 0 // пауза перед новым планом после поиска, выбравшего все узлы (цель недостижима)
    this.exhausted = 0
    this.jumped = false
    this.planFrom = null
    this.arrived = false
    this.partial = false
    this.lastY = null // иначе после телепорта «неожиданное падение» считается от старой высоты
    this.lastPos = null
    this.hurry = false
    this.waitGazeUntil = null
  }

  get moving () { return !!this.goal }

  // Динамическая цель достигнута (дошли и ждём, кого догнали): взгляд можно отдать вниманию
  get waiting () { return !!(this.goal && this.goal.dynamic && this.arrived) }

  // Пока idle держит взгляд на цели ожидания, attention не вмешивается
  get gazeHeld () { return !!(this.goal && this.goal.entity && this.waitGazeUntil != null && Date.now() < this.waitGazeUntil) }

  // ---------- интерфейс ----------
  // hurry — спешка: бег с прыжками везде, где можно, в том числе под низким потолком
  goto (goal, { timeoutMs = 120000, hurry = false } = {}) {
    this.cancel('новая цель')
    this.goal = goal
    this.hurry = hurry
    this.plan()
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => this.halt('время вышло'), timeoutMs)
      this.waiter = { resolve: (v) => { clearTimeout(timer); resolve(v) }, reject: (e) => { clearTimeout(timer); reject(e) } }
    })
  }

  // resolve — как заново найти сущность, если прежняя пропала (хозяин умер, сменил измерение, вышел из зоны видимости)
  follow (entity, r = 2.5, { hurry = false, resolve = null } = {}) {
    this.cancel('новая цель')
    this.goal = new GoalFollow(entity, r, resolve)
    this.hurry = hurry
    this.plan()
  }

  stop () { this.cancel('остановлена') }

  // ---------- внутреннее ----------
  cancel (why) {
    const w = this.waiter
    const had = !!this.goal
    this.reset()
    if (had) this.release()
    if (w) w.reject(Object.assign(new Error(why), { cancelled: true }))
  }

  halt (why) {
    const w = this.waiter
    const goal = this.goal
    this.bounce = null; this.mlg = null
    this.reset()
    this.release()
    this.log('nav', `не дошла (${why})${goal ? ': ' + goal : ''}`)
    this.emit('failed', why)
    if (w) w.reject(new Error(why))
  }

  arrive () {
    const w = this.waiter
    this.release()
    if (this.goal && this.goal.dynamic) { this.path = null; this.arrived = true; return }
    this.reset()
    this.emit('arrived')
    if (w) w.resolve(true)
  }

  release () {
    const b = this.bot
    // на лестнице/лиане отпускать клавиши нельзя: стянет вниз (цикл «взобралась-сползла»).
    // Вцепиться: присед + упор в стену, пока путь не продолжится
    if (this.onLadder()) {
      b.setControlState('sneak', true)
      if (this.climbHold) {
        const c = this.climbHold
        const pos = b.entity.position
        this.head.snap(yawTo(c.x + 0.5 - pos.x, c.z + 0.5 - pos.z), 0.35)
        const keys = keysFor(c.x + 0.5 - pos.x, c.z + 0.5 - pos.z, this.head.yaw)
        for (const k of ['forward', 'back', 'left', 'right']) b.setControlState(k, false)
        if (keys.forward) b.setControlState('forward', true)
      }
      return
    }
    for (const c of ['forward', 'back', 'left', 'right', 'jump', 'sprint']) b.setControlState(c, false)
    // у края ещё немного держим присед, пока гасится скорость (иначе инерция унесёт вниз)
    b.setControlState('sneak', Date.now() < (this.sneakUntil || 0))
  }

  world () {
    for (const [k, t] of this.blocked) if (t < Date.now()) this.blocked.delete(k)
    return new World((x, y, z) => this.bot.blockAt(new Vec3(x, y, z), false), { blocked: this.blocked })
  }

  cell () {
    const p = this.bot.entity.position
    return { x: Math.floor(p.x), y: Math.floor(p.y + 0.6), z: Math.floor(p.z) }
  }

  // Клетка стены лестницы для упора (если придётся висеть на пути): соседняя solid-клетка за climb-узлом
  climbHoldFor (path) {
    const w = this.world()
    for (let i = Math.max(1, this.idx || 1); i < path.length; i++) {
      const wall = ladderWall(w, path[i])
      if (wall) return { x: path[i].x + wall[0], y: path[i].y, z: path[i].z + wall[1] }
    }
    return null
  }

  // Висим на лестнице, а цель засчитана/путь кончился: долезть до твёрдой земли и только там закончить.
  // Держим упор в стену; если сверху годная опора — поднимаемся, иначе спускаемся.
  climbThrough () {
    const bot = this.bot
    const cur = this.cell()
    const w = this.world()
    const c = { forward: false, back: false, left: false, right: false, jump: false, sneak: false }
    const hold = this.climbHold
    if (hold) {
      this.head.snap(yawTo(hold.x + 0.5 - bot.entity.position.x, hold.z + 0.5 - bot.entity.position.z), 0.35)
      const k = keysFor(hold.x + 0.5 - bot.entity.position.x, hold.z + 0.5 - bot.entity.position.z, this.head.yaw)
      if (k.forward) c.forward = true
    }
    // есть твёрдая опора в клетке над головой сбоку? нет — лезем вниз, пока не найдём землю
    const standableAt = (x, y, z) => {
      const below = bot.blockAt(new Vec3(x, y - 1, z), false)
      return !!below && below.boundingBox === 'block' && !w.water(x, y, z)
    }
    const above = standableAt(cur.x, cur.y + 1, cur.z) || standableAt(cur.x, cur.y + 2, cur.z)
    if (above) { c.jump = true } else c.sneak = true
    for (const k in c) bot.setControlState(k, !!c[k])
    this.head.tick()
  }

  // «Прыжок за хозяином»: стоим без пути; если недавно (8 с) игрок спрыгнул с края рядом с нами вниз и выжил —
  // шагаем с того же края. Условия: след ещё жив, край в 1 шаге, перепад 2–8, под целью твёрдое (не лава),
  // урон (если есть) не смертелен, мы на земле.
  ownerJumpChance (cur) {
    const bot = this.bot
    if (!bot.entity.onGround || bot.entity.isInWater) return false
    const now = Date.now()
    while (this.trails.length && now > this.trails[0].until) this.trails.shift()
    if (!this.trails.length) return false
    const w = this.world()
    for (let i = this.trails.length - 1; i >= 0; i--) {
      const t = this.trails[i]
      const dx = t.edge.x - cur.x; const dz = t.edge.z - cur.z
      if (Math.abs(dx) + Math.abs(dz) > 1) continue // край не рядом — не наш случай
      const h = t.h
      if (h < 2 || h > 8) continue
      const land = t.land
      const under = bot.blockAt(new Vec3(land.x, land.y - 1, land.z), false)
      if (!under || under.boundingBox !== 'block') continue
      if (w.k(land.x, land.y - 1, land.z) === K.LAVA) continue
      const dmg = fallDamage(h, fallMult(under))
      if (dmg >= bot.health) continue // прыжок убьёт — не прыгаем
      this.log('nav', `прыгнула за ${t.name || 'игроком'} с ${h} бл (он приземлился и выжил)`)
      this.trails.splice(i, 1) // след одноразовый
      const e = bot.entity
      const pos = e.position
      this.head.snap(yawTo(land.x + 0.5 - pos.x, land.z + 0.5 - pos.z), -0.6)
      const keys = keysFor(land.x + 0.5 - pos.x, land.z + 0.5 - pos.z, this.head.yaw)
      for (const k of ['forward', 'back', 'left', 'right']) bot.setControlState(k, !!keys[k])
      bot.setControlState('jump', true)
      bot.setControlState('sneak', false)
      bot.setControlState('sprint', false)
      this.jumpFor = { until: Date.now() + 1200, h, top: Date.now() + 400 }
      return true
    }
    return false
  }

  // Исполнение начатого прыжка за хозяином: ждём приземления (максимум 1,2 с), потом перепланируем
  jumpFollowTick () {
    const jf = this.jumpFor
    if (!jf) return false
    const bot = this.bot
    const e = bot.entity
    if (e.onGround && Date.now() > jf.top) {
      this.log('nav', `спрыгнула (${jf.h} бл)`)
      this.jumpFor = null
      this.lastY = e.position.y
      this.path = null
      this.plan()
      return false
    }
    if (Date.now() > jf.until) {
      this.jumpFor = null // не приземлилась (вода/подцепилась) — обычный цикл разберётся
      return false
    }
    return true
  }

  startCell (w) {
    const p = this.bot.entity.position
    const x = Math.floor(p.x); const z = Math.floor(p.z)
    for (const y of [Math.floor(p.y + 0.6), Math.floor(p.y), Math.floor(p.y) + 1, Math.floor(p.y) - 1]) if (w.standable(x, y, z)) return { x, y, z }
    return this.cell()
  }

  plan () {
    if (!this.goal) return
    const bot = this.bot
    const w = this.world()
    const physWorld = { getBlock: (p) => bot.blockAt(p, false) }
    // проверки прыжков дорогие — помним их 10 с (за хозяином путь пересчитывается часто, мир за это время почти не меняется)
    const jumps = this.jumpCache || (this.jumpCache = new Map())
    const now = Date.now()
    if (jumps.size > 20000) jumps.clear()
    const jumpCheck = (a, b, runup, strict) => {
      const k = `${a.x},${a.y},${a.z}>${b.x},${b.y},${b.z}${runup ? `r${runup.dx},${runup.dz}` : ''}${strict ? 's' : ''}`
      const hit = jumps.get(k)
      if (hit && now - hit.t < 10000) return hit.v
      const v = checkJump(bot.physics, physWorld, a, b, runup, strict)
      jumps.set(k, { v, t: now })
      return v
    }
    const start = this.startCell(w)
    const air = bot.entity.isInWater && bot.oxygenLevel != null ? bot.oxygenLevel * 15 : AIR_MAX
    this.search = new Search(w, start, this.goal, {
      jumpCheck,
      air,
      swimSprint: this.fed(),
      blocks: this.blocksAvailable(),
      waterBucket: !!this.waterBucket(), // можно прыгать высоко на твёрдое — сейв ведром
      fallBudget: this.bot.health >= 16 ? 2 : 0, // сколько здоровья не жалко на спуск по сену/кровати (2 = 1 сердце)
      maxNodes: MAX_NODES,
      radius: 100
    })
    this.planFrom = start
    this.planAt = Date.now()
  }

  tick () {
    const bot = this.bot
    if (!bot.entity) return
    // сейв от падения ведром воды — рефлекс, работает и без цели (сбили с края, сорвалась)
    if (this.clutch()) return
    if (this.slimeBounce()) return
    // начатый «прыжок за хозяином»: пока летим — навигация не рулит
    if (this.jumpFollowTick()) return
    if (!this.goal) { this.head.tick(); return }
    const goal = this.goal
    const cur = this.cell()
    // в полёте (прыжок, падение) путь не трогаем: новый план посреди прыжка = падение (так гибла, идя «за мной»)
    const e = bot.entity
    const airborne = !e.onGround && !e.isInWater && !this.onLadder()

    // хозяин ушёл — перепланируем, продолжая идти по старому пути
    if (goal.dynamic && !this.search && !airborne && Date.now() >= this.coolUntil && Date.now() - (this.planAt || 0) > 600 && goal.moved()) {
      goal.refresh(); this.arrived = false; this.plan()
    }

    if (goal.isEnd(cur.x, cur.y, cur.z) && (bot.entity.onGround || bot.entity.isInWater) && !this.search) {
      this.lastY = e.position.y
      // на лестнице цель «пришли» не засчитываем: на клетке лестницы нельзя бросать управление (стянет вниз),
      // продолжаем, пока не сойдём на твёрдую землю/воду — путь после лестницы всегда ведёт дальше
      const onLadder = this.onLadder()
      if (onLadder) { this.climbThrough(); return }
      if (!this.arrived) this.arrive()
      if (goal.dynamic) this.idle()
      return
    }

    if (this.search && !(airborne && this.path)) this.think()
    if (!this.path) {
      this.lastY = e.position.y
      // путей нет: может, стоит у края, откуда хозяин только что спрыгнул? повторим его прыжок.
      if (this.ownerJumpChance(cur)) { this.head.tick(); return }
      if (this.onLadder()) { this.release(); bot.setControlState('sneak', true) } else this.release()
      if (!this.search && Date.now() >= Math.max(this.retryAt, this.coolUntil)) this.plan()
      this.idle()
      return
    }
    this.walk(cur)    // гасим отскок на слизи / инерцию у края — присед поверх обычного управления
    if (Date.now() < (this.sneakUntil || 0)) bot.setControlState('sneak', true)
    this.head.tick()
  }

  // Шаг поиска: не дольше 8 мс за тик
  think () {
    // пока идём по старому пути — думаем понемногу, стоим — можно крупнее
    if (!this.search.step(this.path ? 6 : 15)) return
    const r = this.search.result
    this.search = null
    const ms = Date.now() - this.planAt
    this.emit('plan', { length: r.path.length, found: r.found, ms })
    // поиск выбрал все узлы и не дошёл до цели (она за стеной, на недоступной высоте): повторять сразу бессмысленно —
    // тот же результат за те же 2 с процессора. Идём по частичному пути, а новый план — с нарастающей паузой.
    if (!r.found && r.expanded > MAX_NODES) {
      this.exhausted++
      this.coolUntil = Date.now() + Math.min(8000, 2000 * this.exhausted)
    } else this.exhausted = 0
    if (r.path.length > 1) {
      this.log('nav', `план: ${r.path.length - 1} ходов${r.found ? '' : ' (частичный)'}, ${r.expanded} узлов, ${ms} мс: ${summary(r.path)}`)
      this.path = r.path
      this.partial = !r.found
      this.idx = 1
      this.jumped = false
      this.failures = 0
      this.still = 0
      this.off = 0
      this.lastY = this.bot.entity ? this.bot.entity.position.y : null
      this.climbHold = this.climbHoldFor(r.path) // клетка стены лестницы (упор в неё, если придётся висеть)
      return
    }
    this.path = null
    this.failures++
    if (this.goal.dynamic) { this.retryAt = Date.now() + 1500; return }
    if (this.failures >= 3) return this.halt('нет пути')
    this.retryAt = Date.now() + 500
  }

  // Ждём на месте: секунду-две смотрим на того, за кем пришли, дальше взглядом рулит внимание (attention)
  idle () {
    const g = this.goal
    const now = Date.now()
    if (this.waitGazeUntil == null) this.waitGazeUntil = now + 1200 + Math.random() * 1400
    if (g && g.entity && now < this.waitGazeUntil && !this.head.busyGlancing()) {
      this.head.lookAtPoint(g.where().offset(0, 1.5, 0), 'calm')
      this.head.tick()
      return
    }
    this.head.tick()
  }

  matches (n, c) {
    if (n.x !== c.x || n.z !== c.z) return false
    if (n.y === c.y) return true
    return SWIMS.has(n.move) && Math.abs(n.y - c.y) <= 1 && this.bot.entity.isInWater
  }

  walk (cur) {
    this.waitGazeUntil = null // снова идём — при следующей остановке окно «взгляд на цель» начнётся заново
    const bot = this.bot
    const e = bot.entity
    const pos = e.position
    const path = this.path

    // продвинуться по пути: если стоим в одном из ближайших узлов — следующий узел цель
    for (let j = this.idx; j < Math.min(path.length, this.idx + 5); j++) {
      const midair = !e.onGround && !e.isInWater
      if (this.matches(path[j], cur) && !(midair && (path[j].move === 'jump' || path[j].move === 'pillar'))) {
        this.idx = j + 1; this.jumped = false; this.jumpWait = 0
        break
      }
    }
    if (this.idx >= path.length) {
      this.path = null
      if (this.onLadder()) { this.release(); bot.setControlState('sneak', true) } else this.release()
      if (this.partial || !this.goal.isEnd(cur.x, cur.y, cur.z)) this.retryAt = Date.now() + 200
      return
    }
    // прыжок в воду: приземлились в воду (пусть и в соседнюю клетку) — прыжок выполнен
    if (path[this.idx].move === 'jump' && this.jumped && e.isInWater) {
      this.idx++; this.jumped = false
      if (this.idx >= path.length) { this.path = null; this.retryAt = Date.now() + 200; return }
    }
    const t = path[this.idx]
    const prev = path[this.idx - 1]

    // сбились с пути
    const far = (n) => Math.abs(cur.x - n.x) > 2 || Math.abs(cur.z - n.z) > 2 || Math.abs(cur.y - n.y) > 3
    const falling = !e.onGround && !e.isInWater && (t.move === 'drop' || t.move === 'jump' || t.move === 'climb_down')
    if (far(t) && far(prev) && !falling) { // в полёте спуска/прыжка высота и должна быть «не та»
      if (++this.off > 12) { this.log('nav', `сбилась с пути у ${fmt(cur)}`); this.off = 0; this.path = null; this.plan(); return }
    } else this.off = 0

    // прыжок не удался: летим ниже старта и цели — разобрать потом по снимку
    if (t.move === 'jump' && this.jumped && pos.y < Math.min(prev.y, t.y) - 1.5 && !e.isInWater) {
      this.log('nav', `прыжок ${fmt(prev)} → ${fmt(t)} не удался`)
      this.snap('прыжок не удался', true)
      this.jumped = false
      this.path = null; this.plan(); return
    }

    // неожиданно упала
    if (this.lastY != null && this.lastY - pos.y > 1.2 && !['drop', 'jump', 'swim_down', 'climb_down'].includes(t.move) && !e.isInWater) {
      this.log('nav', `упала у ${fmt(cur)}, перепланирую`)
      this.snap('падение')
      this.lastY = pos.y
      this.path = null; this.plan(); return
    }
    this.lastY = pos.y

    if (this.stuckCheck(cur, t)) return
    if (bot.entity.isInWater && bot.oxygenLevel != null && bot.oxygenLevel <= 6 && !this.airAlarm) {
      this.airAlarm = true // воздуха мало — перепланировать с учётом остатка (поиск сам выведет к поверхности)
      this.log('nav', 'мало воздуха, ищу путь к поверхности')
      this.path = null; this.plan(); return
    }
    if (!bot.entity.isInWater || bot.oxygenLevel > 12) this.airAlarm = false

    this.openDoors()
    this.drive(t, prev)
  }

  // ---------- управление по типу хода ----------
  drive (t, prev) {
    const bot = this.bot
    const e = bot.entity
    const pos = e.position
    const w = this.world()
    const c = { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false }
    const flatTo = (n) => Math.hypot(n.x + 0.5 - pos.x, n.z + 0.5 - pos.z)
    const inWater = e.isInWater
    let aim = { x: t.x + 0.5, z: t.z + 0.5 }
    let pitch = -0.22 // по умолчанию смотрим немного вниз, на дорогу впереди
    let precise = false
    let headSpeed = 'normal'

    // Под водой и на воде — плыть как человек: одним движением по прямой к дальней видимой точке пути
    // (в 3D: заранее уходить вниз по диагонали, не упираясь в стену), всё время на спринте, глубина — взглядом.
    if (t.move === 'jump') return this.driveJump(t, prev)
    // нео: нужен разгон на спринте — сначала по прямой к блоку отрыва, а за блок до него поворот на косую линию
    // разбега (так прыжок и проверялся); иначе узкое окно не поймать
    const nxt = this.path[this.idx + 1]
    if (t.move === 'walk' && !inWater && e.onGround && nxt && nxt.move === 'jump' && nxt.jump && nxt.jump.neo) {
      const d = Math.hypot(pos.x - (t.x + 0.5), pos.z - (t.z + 0.5))
      if (d < 2.6) {
        this.head.snap(d < 1.05 ? nxt.jump.yaw : yawTo(t.x + 0.5 - pos.x, t.z + 0.5 - pos.z), -0.45)
        const cc = control({ forward: true, sprint: true })
        for (const k in cc) bot.setControlState(k, !!cc[k])
        return
      }
    }

    const swim3 = inWater && SWIMS.has(t.move) && this.fed() ? this.swimAim(w, pos) : null
    if (swim3) {
      aim = { x: swim3.x, z: swim3.z }
      c.sprint = true
      pitch = swim3.pitch
      c.jump = swim3.jump
      this.head.aim(yawTo(aim.x - pos.x, aim.z - pos.z), pitch, 'normal')
      Object.assign(c, keysFor(aim.x - pos.x, aim.z - pos.z, this.head.yaw))
      if (!c.forward || c.left || c.right) c.sprint = false
      for (const k in c) bot.setControlState(k, !!c[k])
      return
    }

    // мимо капельников — по коридору, который нашёл поиск (то же боковое смещение)
    if (t.move === 'walk' && !inWater && (w.thinCol(t.x, t.y, t.z) || w.thinCol(prev.x, prev.y, prev.z))) {
      const o = w.passThin(prev.x, prev.y, prev.z, t.x, t.z)
      if (o !== null) return this.squeeze(t, prev, o)
    }

    switch (t.move) {
      case 'walk':
      case 'swim': {
        const k = this.lookahead(w)
        aim = this.nodePoint(w, k) // центр клетки или щель между капельниками
        const straight = k - this.idx
        const dist = Math.hypot(aim.x - pos.x, aim.z - pos.z)
        precise = this.edgy(w, t)
        // перед нырком/подъёмом тормозим: на спринте влетим в стену, и вода «выплюнет» наверх
        const after = this.path[k + 1]
        const brake = after && (after.move === 'swim_down' || after.move === 'swim_up') && dist < 1.6
        // низкий свод под водой (проход ровно 2 блока): тело 1,8 — плыть только прижавшись ко дну,
        // иначе макушка упирается в потолок и бот висит на месте (так затупила на «нырке»)
        let low = false
        for (let j = this.idx; j <= Math.min(k + 1, this.path.length - 1); j++) {
          const n = this.path[j]
          if (w.water(n.x, n.y, n.z) && !w.pass(n.x, n.y + 2, n.z)) low = true
        }
        if (inWater && w.water(t.x, t.y, t.z) && this.fed() && !brake && (straight >= 1 || dist > 1.2)) {
          // спринт-плавание: глубину держим взглядом (под водой — середина узла, наверху — голова над водой)
          const under = w.under(t.x, t.y, t.z)
          const wantY = low ? t.y - 0.3 : under ? t.y + 0.1 : t.y - 0.4
          c.sprint = true
          pitch = Math.max(-0.7, Math.min(0.6, Math.atan2(wantY - pos.y, Math.max(dist, 1))))
          c.jump = !under && !low && pos.y < t.y - 0.75 // на поверхности начали тонуть — подтолкнуться
        } else if (inWater) {
          // на поверхности держимся наверху (дышим), под водой — держим глубину узла (под низким сводом — дно)
          c.jump = low ? false : w.surface(t.x, t.y, t.z) || !w.water(t.x, t.y, t.z) ? true : pos.y < t.y + 0.15
          pitch = w.under(t.x, t.y, t.z) ? -0.1 : -0.05
        } else {
          c.sprint = straight >= 2 && dist > 2.5 && !precise && this.fed()
          // бег с прыжками: на длинной прямой; под низким потолком — только когда спешим
          if (c.sprint && e.onGround && this.hopOk(w, k, dist)) { c.jump = true; pitch = -0.1 }
        }
        break
      }
      case 'up': {
        precise = true
        c.jump = (e.onGround && flatTo(t) < 1.45) || inWater || e.isCollidedHorizontally
        pitch = -0.3
        // со ступеньки дальше прыжок: на неё взбегаем на бегу — скорость нужна для разбега
        const after = this.path[this.idx + 1]
        if (after && after.move === 'jump' && this.fed()) c.sprint = true
        break
      }
      case 'exit':
        precise = true
        c.jump = true
        pitch = 0
        break
      case 'drop': {
        precise = true
        pitch = -0.7
        if (!e.onGround && !inWater) {
          // в полёте подруливаем к точке приземления (узкая слизь/сено/вода): вперёд, назад, вбок — как игрок;
          // гасим снос по инерции, целясь в место, где окажемся, если продолжить
          const fx = pos.x + e.velocity.x * 4; const fz = pos.z + e.velocity.z * 4
          const dx = t.x + 0.5 - fx; const dz = t.z + 0.5 - fz
          if (Math.hypot(dx, dz) > 0.12) Object.assign(c, keysFor(dx, dz, this.head.yaw))
          this.head.aim(this.head.want.yaw, -0.9, 'normal')
          for (const k in c) bot.setControlState(k, !!c[k])
          return
        }
        break
      }
      // по вертикали в воде держимся точно в центре столба: тело шириной 0,6, и если оно заходит
      // в соседнюю клетку с падающей водой, течение тянет вниз (так застревали в водяном столбе)
      case 'swim_up': {
        c.jump = true
        precise = true
        pitch = 0.5
        if (flatTo(t) < 0.08) aim = null
        // в столбе со стенкой — спринт-плавание вверх (вдвое быстрее): взгляд вверх, гребём в сплошную стенку,
        // а не в сторону, где может течь вода (течение тянет вниз)
        const wall = this.fed() && solidSide(w, t)
        if (wall) {
          const perp = wall[0] !== 0 ? pos.z - (t.z + 0.5) : pos.x - (t.x + 0.5)
          if (Math.abs(perp) < 0.12) {
            aim = { x: pos.x + wall[0] * 3, z: pos.z + wall[1] * 3 }
            c.sprint = true
            pitch = 1.4
          }
        }
        break
      }
      case 'swim_down':
        precise = true
        if (flatTo(t) < 0.2) aim = null // ближе не подгребаем: упор в стену выталкивает из воды
        pitch = -0.6
        break
      case 'climb_up': {
        c.jump = true
        const wall = ladderWall(w, t) || ladderWall(w, prev)
        aim = wall ? { x: t.x + 0.5 + wall[0], z: t.z + 0.5 + wall[1] } : aim
        pitch = 0.7
        break
      }
      case 'climb_down':
        {
          const wall = ladderWall(w, t) || ladderWall(w, prev)
          if (wall && !this.onLadder() && pos.y >= t.y + 0.95) {
            c.sneak = true
            const tx = t.x + 0.5 - wall[0] * 0.08
            const tz = t.z + 0.5 - wall[1] * 0.08
            aim = Math.hypot(tx - pos.x, tz - pos.z) < 0.04 ? null : { x: tx, z: tz }
          } else if (flatTo(t) < 0.3) {
            aim = null
          }
        }
        pitch = -0.8
        break
      case 'bridge': {
        // мост: присев, подойти к краю и поставить блок на боковую грань блока под собой
        precise = true
        c.sneak = true
        pitch = -1.1
        if (w.ground(t.x, t.y - 1, t.z)) break // блок уже стоит — шагаем на него (присев)
        const dx = Math.sign(t.x - prev.x); const dz = Math.sign(t.z - prev.z)
        const along = (pos.x - (prev.x + 0.5)) * dx + (pos.z - (prev.z + 0.5)) * dz
        if (along >= 0.2 || this.placing) { aim = null; this.place(prev.x, prev.y - 1, prev.z, dx, 0, dz, t) }
        break
      }
      case 'pillar': {
        // столб: встать по центру, подпрыгнуть и поставить блок под себя
        precise = true
        pitch = -1.45
        if (w.ground(prev.x, prev.y, prev.z)) { aim = null; break } // поставили — приземляемся
        if (flatTo(prev) > 0.2 && e.onGround) { aim = { x: prev.x + 0.5, z: prev.z + 0.5 }; break }
        aim = null
        c.jump = true
        if (pos.y >= prev.y + 1.02) this.place(prev.x, prev.y - 1, prev.z, 0, 1, 0, t)
        break
      }
    }

    // взгляд и ноги
    if (aim) {
      const dx = aim.x - pos.x; const dz = aim.z - pos.z
      const yaw = yawTo(dx, dz)
      this.head.aim(yaw, pitch, precise ? 'fast' : headSpeed)
      if (!precise && !this.hurry && !this.head.busyGlancing() && t.move === 'walk' && Math.random() < 0.009) this.maybeGlance()
      const keys = keysFor(dx, dz, this.head.yaw)
      if (precise) {
        // точные ходы — только «вперёд» и только когда смотрим куда надо
        const off = Math.abs(wrap(yaw - this.head.yaw))
        Object.assign(c, { forward: off < 0.6 })
      } else Object.assign(c, keys)
      if (!c.forward || c.left || c.right) c.sprint = false
    } else {
      this.head.aim(this.head.want.yaw, pitch, headSpeed)
    }
    if (Date.now() < (this.forceJumpUntil || 0)) c.jump = true // «подпрыгнуть, если застряла» (иначе drive сразу сбросит клавишу)
    if (GUARDED.has(t.move)) this.guard(c, t, prev) // страховка у края вправе отменить и этот прыжок
    for (const k in c) bot.setControlState(k, !!c[k])
  }

  // ---------- сейв от падения (ведро воды) ----------
  // Падаем, и приземление будет с уроном → заранее берём ведро в руку и смотрим вниз; когда земля в досягаемости
  // (глаза ≤ 4,3 блока от её верха) — ставим воду; приземлились в неё — забираем обратно. Возвращает true,
  // пока сейв идёт (навигация в это время не рулит).
  clutch () {
    const r = this.clutchStep()
    // где нас знает сервер: mineflayer отправляет положение после этого обработчика тика,
    // так что на следующем тике сервер будет знать именно это
    this.sentPos = this.bot.entity.position.clone()
    return r
  }

  // Сервер обрабатывает «использовал ведро» по положению с прошлого тика (оно на 1–1,6 блока выше, чем мы сейчас),
  // но раньше пакета движения этого тика: поэтому воду можно ставить даже в тик приземления — она встанет раньше,
  // чем сервер засчитает падение. Досягаемость — 4,5 блока от глаз на прошлом месте.
  clutchStep () {
    const bot = this.bot
    const e = bot.entity
    const m = this.mlg
    const server = this.sentPos || e.position
    if (m && m.phase === 'placed') {
      m.ticks++
      if ((e.isInWater && Math.abs(e.velocity.y) < 0.25) || e.onGround || m.ticks > 40) {
        if (++m.wait >= 2) {
          // забрать воду обратно: смотрим на неё и пустым ведром «черпаем»
          const w = bot.blockAt(m.at, false)
          if (w && w.name === 'water' && bot.heldItem && bot.heldItem.name === 'bucket') {
            // смотрим на источник воды и «черпаем»
            const p = e.position
            const ex = m.at.x + 0.5 - p.x; const ez = m.at.z + 0.5 - p.z; const ey = m.at.y + 0.5 - (p.y + 1.62)
            this.head.snap(Math.hypot(ex, ez) > 0.05 ? yawTo(ex, ez) : this.head.yaw, Math.atan2(ey, Math.hypot(ex, ez)))
            bot.activateItem()
            this.log('nav', 'сейв: приземлилась в воду, забрала воду обратно')
          } else this.log('nav', e.isInWater ? 'сейв: приземлилась в воду' : 'сейв: вода не встала — упала')
          this.mlg = null
        }
      }
      if (this.onLadder()) { this.release(); bot.setControlState('sneak', true) } else this.release()
      return true
    }
    // приземлились в этот тик, а вода ещё не поставлена — ставим сейчас (сервер обработает её раньше приземления)
    if (m && m.phase === 'armed' && e.onGround && !e.isInWater && m.land && bot.heldItem && bot.heldItem.name === 'water_bucket') {
      this.aimAt(server, m.land)
      bot.activateItem()
      this.mlg = { phase: 'placed', at: new Vec3(Math.floor(m.land.x), Math.round(m.land.y), Math.floor(m.land.z)), ticks: 0, wait: 0 }
      if (this.onLadder()) { this.release(); bot.setControlState('sneak', true) } else this.release()
      return true
    }
    if (e.onGround || e.isInWater || this.onLadder()) {
      if (this.fallTop != null) this.landedFall = this.fallTop - e.position.y // с какой высоты приземлились
      this.fallTop = null
      if (m) this.mlg = null
      return false
    }
    this.fallTop = Math.max(this.fallTop ?? e.position.y, e.position.y)
    if (e.velocity.y > -0.15) return false
    const bucket = this.waterBucket()
    if (!bucket) return false
    const land = this.predictLanding()
    if (!land || land.water) return false
    const dmg = fallDamage(this.fallTop - land.y, fallMult(land.block))
    if (dmg <= 0) return false
    // заранее: ведро в руку и взгляд в точку, куда приземлимся с учётом сноса по инерции
    // (сервер берёт направление взгляда из прошлого пакета движения)
    if (!m) { this.mlg = { phase: 'armed' }; this.log('nav', `падаю на ${(this.fallTop - land.y).toFixed(0)} блоков — сейв ведром`) }
    this.mlg.land = land
    this.release()
    this.aimAt(server, land) // смотрим из того места, где нас знает сервер, в точку приземления
    if (!bot.heldItem || bot.heldItem.name !== 'water_bucket') {
      if (!this.equipping) { this.equipping = true; bot.equip(bucket, 'hand').catch(() => {}).finally(() => { this.equipping = false }) }
      return true
    }
    // от глаз (на сервере) до точки на верху блока, куда падаем
    const reach = Math.hypot(land.x - server.x, land.y - (server.y + 1.62), land.z - server.z)
    if (reach <= 4.4) {
      bot.activateItem()
      this.mlg = { phase: 'placed', at: new Vec3(Math.floor(land.x), Math.round(land.y), Math.floor(land.z)), ticks: 0, wait: 0 }
    }
    return true
  }

  aimAt (from, p) {
    const ex = p.x - from.x; const ez = p.z - from.z; const ey = p.y - (from.y + 1.62)
    const flat = Math.hypot(ex, ez)
    this.head.snap(flat > 0.05 ? yawTo(ex, ez) : this.head.yaw, Math.atan2(ey, flat))
  }

  waterBucket () {
    const dim = String((this.bot.game && this.bot.game.dimension) || '')
    if (dim.includes('nether')) return null // в Незере вода испаряется
    const inv = this.bot.inventory
    return inv ? inv.items().find(i => i.name === 'water_bucket') || null : null
  }

  // Где приземлимся, если не трогать управление: { y — уровень ног, block — блок под ногами, water, ticks }
  predictLanding () {
    const s = stateFromBot(this.bot)
    s.control = control()
    for (let t = 1; t <= 80; t++) {
      this.bot.physics.simulatePlayer(s, this.physWorld)
      if (s.isInWater) return { y: Math.floor(s.pos.y), x: s.pos.x, z: s.pos.z, water: true, ticks: t }
      if (s.onGround) {
        const y = Math.round(s.pos.y * 1000) / 1000
        return { y, x: s.pos.x, z: s.pos.z, block: this.bot.blockAt(new Vec3(s.pos.x, y - 0.5, s.pos.z), false), water: false, ticks: t }
      }
    }
    return null
  }

  // Отскок на слизи. В игре присед при ударе о слизь = полный урон от падения, поэтому высокий отскок
  // гасим без приседа: держимся над слизью, пока отскок не станет низким (≤ 3 блоков), и тогда приседаем.
  slimeBounce () {
    const bot = this.bot; const e = bot.entity
    if (e.onGround) {
      const fell = this.landedFall || 0
      this.landedFall = 0
      const b = bot.blockAt(e.position.offset(0, -0.5, 0), false)
      if (!this.bounce && fell > 1 && b && b.name === 'slime_block' && e.velocity.y > 0.05) {
        this.bounce = { x: b.position.x + 0.5, z: b.position.z + 0.5, y: b.position.y + 1, until: Date.now() + 10000 }
        this.log('nav', `отскок от слизи с ${fell.toFixed(1)} бл. — держусь над ней, пока не утихнет`)
      }
    }
    const m = this.bounce
    if (!m) return false
    if (e.isInWater || this.onLadder() || Date.now() > m.until || (e.onGround && e.velocity.y <= 0.01)) {
      this.bounce = null
      return false
    }
    for (const k of ['forward', 'back', 'left', 'right', 'jump', 'sprint']) bot.setControlState(k, false)
    const dx = m.x - e.position.x; const dz = m.z - e.position.z
    if (Math.hypot(dx, dz) > 0.2) for (const [k, v] of Object.entries(keysFor(dx, dz, this.head.yaw))) bot.setControlState(k, v)
    const top = Math.max(this.fallTop ?? e.position.y, e.position.y)
    bot.setControlState('sneak', e.velocity.y < 0 && top - m.y <= 3)
    this.head.tick()
    return true
  }

  // ---------- прыжок наверняка ----------
  // Перед отрывом каждый тик «в уме» прыгаем из настоящего положения и скорости. Прыгаем, только если долетаем
  // с запасом. Если следующий шаг уже сорвёт с края, а прыжок не выходит, — садимся у края и ищем другой путь.
  driveJump (t, prev) {
    const bot = this.bot
    const e = bot.entity
    const plan = t.jump || { yaw: yawTo(t.x - prev.x, t.z - prev.z), sprint: true, jumpAt: 0.55, steer: true }
    const c = control()
    let yaw = plan.yaw
    if (this.jumped) {
      this.airTicks++
      const r = jumpStep({ pos: e.position, onGround: e.onGround }, prev, t, plan, true, this.airTicks)
      yaw = r.yaw
      Object.assign(c, r.c)
    } else if (e.onGround) {
      this.jumpWait = (this.jumpWait || 0) + 1
      const margin = plan.neo ? 0 : 0.08
      const maxTicks = 45 + 4 * Math.max(0, prev.y - t.y) // далеко вниз — полёт длиннее
      const sim = (p, jumpNow, m) => {
        const s = stateFromBot(bot); s.yaw = p.yaw
        return playJump(bot.physics, this.physWorld, s, prev, t, p, { jumpNow, margin: m, maxTicks })
      }
      // 1) весь остаток плана из настоящего положения: добежать по линии разбега и прыгнуть в его точке
      // 2) запасной вариант — прыгнуть прямо сейчас (с бегом или шагом)
      let mode = null
      if (sim(plan, false, margin)) mode = { p: plan, now: false }
      else {
        const v = [plan, { ...plan, sprint: !plan.sprint }].find(p => sim(p, true, margin))
        if (v) mode = { p: v, now: true }
      }
      // 3) подобрать прыжок под то, как реально подбежали (перебор той же физикой)
      if (!mode) {
        const st = stateFromBot(bot)
        const p = findJumpFromState(bot.physics, this.physWorld, st, prev, t, plan, margin)
        if (p) mode = p.jumpAt === -9 ? { p: { ...p, jumpAt: 0 }, now: true } : { p, now: false }
      }
      // ещё шаг — и сорвёмся с края (или упёрлись): тогда годится прыжок и без запаса
      const s = stateFromBot(bot); s.yaw = plan.yaw; s.control = control({ forward: true, sprint: plan.sprint })
      bot.physics.simulatePlayer(s, this.physWorld); bot.physics.simulatePlayer(s, this.physWorld)
      const leaving = !s.onGround || e.isCollidedHorizontally
      if (!mode && leaving) {
        const v = [plan, { ...plan, sprint: !plan.sprint }].find(p => sim(p, true, 0))
        if (v) mode = { p: v, now: true }
      }
      if (process.env.PUR_DEBUG_JUMP) this.log('nav', `взлёт? поз ${e.position.x.toFixed(3)},${e.position.z.toFixed(3)} → ${mode ? (mode.now ? 'прыгаю' : 'по плану') : 'нет'}`)
      if (mode) {
        const r = mode.now
          ? { yaw: mode.p.yaw, c: control({ forward: true, sprint: mode.p.sprint, jump: true }) }
          : jumpStep({ pos: e.position, onGround: true }, prev, t, mode.p, false, 0)
        t.jump = mode.p
        yaw = r.yaw
        Object.assign(c, r.c)
        if (c.jump) { this.jumped = true; this.airTicks = 0 }
      } else if (leaving || this.jumpWait > 40) {
        return this.abortJump(t, prev)
      } else {
        Object.assign(c, { forward: true, sprint: plan.sprint }) // бежим к краю по линии разбега
      }
    }
    // в паркуре взгляд сразу на линию прыжка, без плавного поворота
    this.head.snap(yaw, -0.45)
    for (const k in c) this.bot.setControlState(k, !!c[k])
  }

  // Протиснуться мимо капельников по коридору со смещением o поперёк хода: сначала встать на линию коридора
  // в клетке, где стоим (её точка проверена поиском), потом присев идти по линии в клетку цели.
  // Небольшой промах вбок выправляют сами столкновения: упёрлись — съезжаем вдоль капельника.
  squeeze (t, prev, o) {
    const bot = this.bot
    const pos = bot.entity.position
    const dx = t.x - prev.x; const dz = t.z - prev.z
    const S = { x: prev.x + 0.5 + (dz ? o : 0), z: prev.z + 0.5 + (dx ? o : 0) }
    const G = { x: t.x + 0.5 + (dz ? o : 0), z: t.z + 0.5 + (dx ? o : 0) }
    const lateral = dx ? pos.z - S.z : pos.x - S.x
    if (this.squeezeAt !== this.idx) { this.squeezeAt = this.idx; this.staged = false }
    if (!this.staged && Math.abs(lateral) < 0.03) this.staged = true
    const p = this.staged ? G : S
    const dist = Math.hypot(p.x - pos.x, p.z - pos.z)
    // присев — только пока выравниваемся на линию коридора; по линии идём обычным шагом
    const c = control({ forward: dist > 0.03, sneak: !this.staged })
    if (dist > 0.03) this.head.snap(yawTo(p.x - pos.x, p.z - pos.z), -0.35)
    for (const k in c) bot.setControlState(k, !!c[k])
  }

  abortJump (t, prev) {
    this.log('nav', `прыжок ${fmt(prev)} → ${fmt(t)} не выйдет — стою у края, ищу другой путь`)
    this.sneakUntil = Date.now() + 700
    this.release()
    this.blocked.set(`${t.x},${t.y},${t.z}`, Date.now() + 15000)
    this.jumpCache && this.jumpCache.clear()
    this.path = null
    this.plan()
  }

  // ---------- страховка у края ----------
  // Прогноз на полсекунды вперёд той же физикой: если управление ведёт к незапланированному опасному падению
  // (больше 3 блоков, лава, пропасть) — отпускаем клавиши и приседаем, как игрок на Shift у обрыва.
  guard (c, t, prev) {
    const e = this.bot.entity
    if (!e.onGround || e.isInWater || this.onLadder()) return
    // разбег перед прыжком не тормозим: у прыжка своя проверка «долетаю ли» (иначе гасили разбег)
    const n1 = this.path[this.idx + 1]; const n2 = this.path[this.idx + 2]
    if ((n1 && n1.move === 'jump') || (n2 && n2.move === 'jump' && t.move === 'walk')) return
    if (n1 && n1.move === 'bridge') return // к краю перед мостом подходим намеренно (мост сам идёт присев)
    if (!c.forward && !c.back && !c.left && !c.right && !c.jump) return
    const s = stateFromBot(this.bot)
    const f = predictFall(this.bot.physics, this.physWorld, s, c, 6)
    // запланированный спуск (этот ход или следующий) — можно с его высоты
    const drop = t.move === 'drop' ? t : (n1 && n1.move === 'drop' ? n1 : null)
    const from = t.move === 'drop' ? prev : t
    const allowed = drop ? Math.max(3.2, from.y - drop.y + 0.7) : 3.2
    // мягкое приземление (вода, слизь, сено в пределах «бюджета») — тоже не опасно
    let soft = false
    if (f.landed && !f.lava && f.pos) {
      const below = this.bot.blockAt(f.pos.offset(0, -0.5, 0), false)
      const mult = fallMult(below)
      const dmg = fallDamage(f.fall, mult)
      soft = f.water || dmg === 0 || (mult < 1 && dmg <= (this.bot.health >= 16 ? 2 : 0))
    }
    if (!f.lava && f.landed && (f.fall <= allowed || soft)) { this.guardTicks = 0; return }
    for (const k of ['forward', 'back', 'left', 'right', 'jump', 'sprint']) c[k] = false
    c.sneak = true
    this.sneakUntil = Date.now() + 500
    if (++this.guardTicks === 1) this.log('nav', `край у ${fmt(this.cell())}: ${f.lava ? 'лава' : f.landed ? 'падение ' + f.fall.toFixed(1) : 'пропасть'} — торможу`)
    if (this.guardTicks > 30) { // стоим у края больше 1,5 с — путь туда не годится
      this.guardTicks = 0
      this.blocked.set(`${t.x},${t.y},${t.z}`, Date.now() + 15000)
      this.path = null; this.plan()
    }
  }

  onLadder () {
    const b = this.bot.blockAt(this.bot.entity.position, false)
    return !!b && (b.name === 'ladder' || b.name === 'vine' || b.name.endsWith('_vines') || b.name.endsWith('_vines_plant'))
  }

  // Самый дальний узел впереди, до которого можно идти по прямой (сглаживание «лесенки» клеток)
  lookahead (w) {
    const p = this.path
    const pos = this.bot.entity.position
    let k = this.idx
    const t = p[this.idx]
    for (let j = this.idx + 1; j < p.length && j <= this.idx + 6; j++) {
      const n = p[j]
      if (n.move !== t.move || n.y !== t.y) break
      if (Math.hypot(n.x + 0.5 - pos.x, n.z + 0.5 - pos.z) > 5) break
      if (!this.clearLine(w, pos, n, this.nodePoint(w, j))) break
      k = j
    }
    return k
  }

  // Высота ног, на которой плыть через водный узел: на поверхности — голова над водой,
  // под низким сводом (ровно 2 блока) — у дна, иначе — середина клетки
  swimY (w, n) {
    if (!w.water(n.x, n.y, n.z)) return n.y
    if (!w.pass(n.x, n.y + 2, n.z)) return n.y - 0.05
    return w.under(n.x, n.y, n.z) ? n.y + 0.1 : n.y - 0.4
  }

  // Тело (0,6 × 1,8) проходит по прямой от ног в from до ног в to: все клетки на пути не твёрдые
  clear3 (w, from, to) {
    const len = from.distanceTo(to)
    const steps = Math.max(1, Math.ceil(len / 0.2))
    for (let i = 1; i <= steps; i++) {
      const f = i / steps
      const x = from.x + (to.x - from.x) * f; const y = from.y + (to.y - from.y) * f; const z = from.z + (to.z - from.z) * f
      for (const [ox, oz] of [[0.31, 0.31], [-0.31, -0.31], [0.31, -0.31], [-0.31, 0.31]]) {
        for (const oy of [0.02, 0.9, 1.78]) {
          if (!w.pass(Math.floor(x + ox), Math.floor(y + oy), Math.floor(z + oz))) return false
        }
      }
    }
    return true
  }

  // Куда плыть сейчас: дальний узел из подряд идущих водных ходов, до которого чистая прямая (≤ 6 блоков).
  // null — если цель прямо над/под нами (столб): там своё управление.
  swimAim (w, pos) {
    const p = this.path
    let best = null
    for (let j = this.idx; j < p.length && j <= this.idx + 7; j++) {
      const n = p[j]
      if (!SWIMS.has(n.move) && !(j > this.idx && n.move === 'exit')) break
      if (n.move === 'exit') break
      const to = new Vec3(n.x + 0.5, this.swimY(w, n), n.z + 0.5)
      if (to.distanceTo(pos) > 6.5) break
      if (j > this.idx && !this.clear3(w, pos, to)) break
      best = { n, to }
    }
    if (!best) return null
    const dx = best.to.x - pos.x; const dz = best.to.z - pos.z
    const flat = Math.hypot(dx, dz)
    if (flat < 0.6) return null // по вертикали — управление столба/нырка
    const dy = best.to.y - pos.y
    const pitch = Math.max(-1.0, Math.min(1.0, Math.atan2(dy, flat)))
    // на поверхности, если начали тонуть, — подтолкнуться
    const surf = !w.under(best.n.x, best.n.y, best.n.z) && w.water(best.n.x, best.n.y, best.n.z)
    return { x: best.to.x, z: best.to.z, pitch, jump: surf && pos.y < best.n.y - 0.75 }
  }

  // По прямой от pos до точки pt узла n — все клетки проходимы (с запасом на ширину тела),
  // а рядом с тонкими блоками (капельник) — тело действительно пролезает по настоящим формам
  clearLine (w, pos, n, pt = { x: n.x + 0.5, z: n.z + 0.5 }) {
    const ex = pt.x; const ez = pt.z
    const len = Math.hypot(ex - pos.x, ez - pos.z)
    const steps = Math.ceil(len / 0.2)
    const water = w.water(n.x, n.y, n.z)
    for (let i = 1; i <= steps; i++) {
      const f = i / steps
      const x = pos.x + (ex - pos.x) * f; const z = pos.z + (ez - pos.z) * f
      let thin = false
      for (const [ox, oz] of [[0, 0], [0.3, 0.3], [-0.3, -0.3], [0.3, -0.3], [-0.3, 0.3]]) {
        const cx = Math.floor(x + ox); const cz = Math.floor(z + oz)
        if (w.thin(cx, n.y, cz) || w.thin(cx, n.y + 1, cz)) thin = true
        if (water ? !(w.water(cx, n.y, cz) && w.pass(cx, n.y + 1, cz)) : !(w.standable(cx, n.y, cz) && !w.water(cx, n.y, cz))) return false
      }
      if (thin && !w.bodyFits(x, n.y, z)) return false
    }
    return true
  }

  // Куда целиться в узле j: обычно центр клетки; если в клетке тонкий блок — ближайшая к линии пути точка,
  // где тело помещается (щель между капельниками)
  nodePoint (w, j) {
    const n = this.path[j]
    const c = { x: n.x + 0.5, z: n.z + 0.5 }
    // открытая дверь оставляет проём шириной ~0,8 (створка 0,19): целиться ровно в центр клетки нельзя — тело 0,6 цепляет створку
    const door = w.k(n.x, n.y, n.z) === K.DOOR || w.k(n.x, n.y + 1, n.z) === K.DOOR
    if (door && !w.bodyFits(c.x, n.y, c.z) && !w.bodyFits(c.x + 0.1, n.y, c.z) && !w.bodyFits(c.x, n.y, c.z + 0.1)) return c // закрыта: сначала откроем (точку не запоминаем)
    if (!(w.thin(n.x, n.y, n.z) || w.thin(n.x, n.y + 1, n.z) || this.thinAround(w, n) || door)) return c
    const key = this.path.length + ':' + j
    if (this.points && this.points.path === this.path && this.points.has(key)) return this.points.get(key)
    if (!this.points || this.points.path !== this.path) { this.points = new Map(); this.points.path = this.path }
    this.gapMiss = false
    const p = this.findGap(w, j, n, c, door ? 0.08 : 0)
    if (this.gapMiss && door) return p // дверь ещё закрыта — щели нет; точку не запоминаем, посчитаем заново, когда откроем
    this.points.set(key, p)
    return p
  }

  // Щель для тела в клетке: между соседними капельниками зазор ~0,625 при ширине тела 0,6 — окно в 0,025 блока,
  // поэтому сетка мелкая (шаг 1/40)
  findGap (w, j, n, c, margin = 0) {
    const a = this.path[j - 1] || n; const b = this.path[j + 1] || n
    let dx = b.x - a.x; let dz = b.z - a.z
    const l = Math.hypot(dx, dz) || 1; dx /= l; dz /= l
    // коридор: от точки на 0,8 до щели, через неё и на 0,8 после — тело везде помещается
    const corridor = (x, z) => {
      for (let s = -0.8; s <= 0.8001; s += 0.1) if (!w.bodyFits(x + dx * s, n.y, z + dz * s)) return false
      return true
    }
    // margin — запас вбок от щели (у двери окно широкое, берём середину, а не край)
    const lx = -dz; const lz = dx
    const roomy = (x, z) => corridor(x, z) && (!margin || (corridor(x + lx * margin, z + lz * margin) && corridor(x - lx * margin, z - lz * margin)))
    if (roomy(c.x, c.z)) return c
    const ax = a.x + 0.5; const az = a.z + 0.5; const bx = b.x + 0.5; const bz = b.z + 0.5
    let best = null
    for (let ix = 0; ix <= 40; ix++) {
      for (let iz = 0; iz <= 40; iz++) {
        const x = n.x + ix / 40; const z = n.z + iz / 40
        if (!w.bodyFits(x, n.y, z) || !roomy(x, z)) continue
        const d = segDist(x, z, ax, az, bx, bz) + 0.3 * Math.hypot(x - c.x, z - c.z)
        if (!best || d < best.d) best = { x, z, d }
      }
    }
    if (!best) { this.gapMiss = true; if (!margin) this.log('nav', `щели у ${fmt(n)} не нашла`) }
    return best || c
  }

  thinAround (w, n) {
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) if (w.thin(n.x + dx, n.y, n.z + dz) || w.thin(n.x + dx, n.y + 1, n.z + dz)) return true
    return false
  }

  fed () { return this.bot.food == null || this.bot.food > 6 }

  // Блоки, которые не жалко ставить (мост, столб)
  throwaway () {
    const inv = this.bot.inventory
    return inv ? inv.items().filter(i => THROWAWAY.has(i.name)) : []
  }

  blocksAvailable () { return Math.min(64, this.throwaway().reduce((s, i) => s + i.count, 0)) }

  async equipBlock () {
    const held = this.bot.heldItem
    if (held && THROWAWAY.has(held.name)) return
    const item = this.throwaway()[0]
    if (!item) throw new Error('нет блоков')
    await this.bot.equip(item, 'hand')
  }

  // Поставить блок на грань (fx,fy,fz) блока (rx,ry,rz). Пока ставим, голова не дёргается — смотрим на грань.
  place (rx, ry, rz, fx, fy, fz, t) {
    if (this.placing) return
    const bot = this.bot
    const ref = bot.blockAt(new Vec3(rx, ry, rz), false)
    if (!ref) return
    this.placing = true
    this.head.paused = true
    const face = new Vec3(fx, fy, fz)
    const finish = (err) => {
      this.placing = false
      this.head.paused = false
      this.head.yaw = bot.entity.yaw; this.head.pitch = bot.entity.pitch
      if (!err) { this.placeFails = 0; return }
      this.placeFails = (this.placeFails || 0) + 1
      this.log('nav', `не смогла поставить блок у ${fmt(t)}: ${err.message}`)
      if (err.message === 'нет блоков' || this.placeFails >= 3) {
        this.placeFails = 0
        this.blocked.set(`${t.x},${t.y},${t.z}`, Date.now() + 15000)
        this.path = null; this.plan()
      }
    }
    this.equipBlock()
      .then(() => bot._placeBlockWithOptions
        ? bot._placeBlockWithOptions(ref, face, { forceLook: true, swingArm: 'right' })
        : bot.placeBlock(ref, face))
      .then(() => finish(), finish)
  }

  // Спешим: попросили (бегство, «беги») или мало здоровья
  get urgent () { return this.hurry || (this.bot.health != null && this.bot.health <= 6) }

  // Можно ли прыгать на бегу по прямой до узла k.
  // Открытое небо — по настроению (человек то прыгает, то просто бежит); потолок в 2 блока
  // (удар головой укорачивает прыжок, а разгон остаётся) — только когда спешим.
  hopOk (w, k, dist) {
    if (dist < 3.5) return false
    const now = Date.now()
    if (now > (this.moodUntil || 0)) { this.hopMood = Math.random() < 0.6; this.moodUntil = now + 4000 + Math.random() * 6000 }
    const urgent = this.urgent
    if (!urgent && !this.hopMood) return false
    for (let j = this.idx; j <= k; j++) {
      const n = this.path[j]
      const above = w.k(n.x, n.y + 2, n.z)
      if (above === K.HURT || above === K.LAVA) return false // сталактит, лава — не прыгать
      if (!w.pass(n.x, n.y + 2, n.z) && !urgent) return false
      if (this.edgy(w, n)) return false
    }
    return true
  }

  // Рядом обрыв или вода — идём аккуратно
  edgy (w, n) {
    if (w.water(n.x, n.y, n.z)) return false
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      if (w.pass(n.x + dx, n.y, n.z + dz) && !w.standable(n.x + dx, n.y, n.z + dz) && !w.standable(n.x + dx, n.y - 1, n.z + dz)) return true
    }
    return false
  }

  // Изредка посмотреть на хозяина или в сторону — как человек на прогулке
  maybeGlance () {
    const bot = this.bot
    const g = this.goal
    if (g && g.entity && Math.random() < 0.35) { this.head.glanceAt(g.where().offset(0, 1.5, 0), 0.7); return }
    const a = this.head.yaw + (Math.random() < 0.5 ? -1 : 1) * (0.5 + Math.random() * 0.6)
    const p = bot.entity.position
    this.head.glanceAt(new Vec3(p.x - Math.sin(a) * 6, p.y + 1.2, p.z - Math.cos(a) * 6), 0.5 + Math.random() * 0.5)
  }

  // Застряла: сначала подпрыгнуть, потом считать клетку запретной и искать обход
  stuckCheck (cur, t) {
    const p = this.bot.entity.position
    if (this.lastPos && p.distanceTo(this.lastPos) < 0.015) this.still++
    else this.still = 0
    this.lastPos = p.clone()
    // торможение у края и постановка блока — намеренное стояние, не застревание
    if (this.placing || Date.now() < (this.sneakUntil || 0)) { this.still = 0; return false }
    if (this.still < 30) return false
    this.still = 0
    this.strikes++
    this.log('nav', `застряла у ${fmt(cur)} → ${fmt(t)} ${t.move}`)
    this.emit('stuck', { at: cur, to: t })
    this.snap('застряла')
    if (this.strikes % 2 === 1 && t.move !== 'climb_down') {
      this.forceJumpUntil = Date.now() + 250
      return false
    }
    this.blocked.set(`${t.x},${t.y},${t.z}`, Date.now() + 15000)
    if (this.strikes >= 6) { this.halt('застряла'); return true }
    this.path = null; this.plan()
    return true
  }

  // Закрытая деревянная дверь/калитка в ближайших узлах — открыть, посмотрев на неё
  openDoors () {
    const now = Date.now()
    if (now - (this.doorAt || 0) < 800) return
    const bot = this.bot
    for (let i = this.idx; i < Math.min(this.path.length, this.idx + 3); i++) {
      for (const dy of [0, 1]) {
        const n = this.path[i]
        const b = bot.blockAt(new Vec3(n.x, n.y + dy, n.z), false)
        if (!b || !/_door$|_fence_gate$/.test(b.name) || b.name.startsWith('iron_')) continue
        let open = false
        try { open = !!b.getProperties().open } catch (e) {}
        if (open || bot.entity.position.distanceTo(b.position.offset(0.5, 0.5, 0.5)) > 3.5) continue
        this.doorAt = now
        this.head.glanceAt(b.position.offset(0.5, 0.6, 0.5), 0.4)
        bot.activateBlock(b).catch(() => {})
        return
      }
    }
  }

  // Снимок мира вокруг — чтобы повторить случай офлайн-тестом
  snap (reason, force = false) {
    if (!this.casesDir || (!force && Date.now() - (this.lastSnap || 0) < 15000)) return
    this.lastSnap = Date.now()
    try {
      const bot = this.bot
      const c = this.cell()
      const blocks = {}
      // охват: бот ±6 и весь оставшийся путь (не больше 24 блоков в каждую сторону) — чтобы повтор дошёл до цели
      // и цель (например, хозяин на башне): иначе снимок обрежется у бота, и случай не повторить
      const g = this.goal
      const pts = [c, ...(this.path || []).slice(this.idx), ...(g && g.x != null ? [{ x: g.x, y: g.y, z: g.z }] : [])]
      const lo = (k, pad) => Math.max(c[k] - 24, Math.min(...pts.map(p => p[k])) - pad)
      const hi = (k, pad) => Math.min(c[k] + 24, Math.max(...pts.map(p => p[k])) + pad)
      for (let x = lo('x', 6); x <= hi('x', 6); x++) {
        for (let y = lo('y', 5); y <= hi('y', 5); y++) {
          for (let z = lo('z', 6); z <= hi('z', 6); z++) {
            const b = bot.blockAt(new Vec3(x, y, z), false)
            if (!b || b.name === 'air') continue
            const pr = b.getProperties ? b.getProperties() : {}
            const ps = Object.entries(pr).map(([k, v]) => `${k}=${v}`).join(',')
            blocks[`${x},${y},${z}`] = ps ? `${b.name}[${ps}]` : b.name
          }
        }
      }
      const data = { reason, at: new Date().toISOString(), goal: String(this.goal), pos: bot.entity.position, path: this.path, idx: this.idx, blocks }
      fs.mkdirSync(this.casesDir, { recursive: true })
      const file = path.join(this.casesDir, `case-${Date.now()}.json`)
      fs.writeFileSync(file, JSON.stringify(data))
      this.log('nav', `снимок «${reason}» → ${path.basename(file)}`)
    } catch (e) { this.log('nav', 'снимок не удался: ' + e.message) }
  }
}

// Сторона узла, где сплошной блок на высоте тела (обе клетки), — в неё можно упираться, плывя вверх
function solidSide (w, n) {
  for (const d of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    if (w.ground(n.x + d[0], n.y, n.z + d[1]) && w.ground(n.x + d[0], n.y + 1, n.z + d[1])) return d
  }
  return null
}

// Направление к стене, на которой висит лестница (смотреть в неё, чтобы лезть)
function ladderWall (w, n) {
  const b = n && w.block(n.x, n.y, n.z)
  if (!b || b.name !== 'ladder') return null
  let f
  try { f = b.getProperties().facing } catch (e) { return null }
  return { north: [0, 1], south: [0, -1], west: [1, 0], east: [-1, 0] }[f] || null
}

const fmt = (n) => `(${n.x},${n.y},${n.z})`

// расстояние от точки до отрезка
function segDist (px, pz, ax, az, bx, bz) {
  const vx = bx - ax; const vz = bz - az
  const l2 = vx * vx + vz * vz
  const t = l2 ? Math.max(0, Math.min(1, ((px - ax) * vx + (pz - az) * vz) / l2)) : 0
  return Math.hypot(px - (ax + vx * t), pz - (az + vz * t))
}

function summary (p) {
  const out = []
  for (let i = 1; i < p.length; i++) {
    const m = p[i].move
    if (out.length && out[out.length - 1][0] === m) out[out.length - 1][1]++
    else out.push([m, 1])
  }
  return out.map(([m, n]) => n > 1 ? `${m}×${n}` : m).join(' ')
}

module.exports = { Nav, K }
