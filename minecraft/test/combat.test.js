// Офлайн-проверка человекоподобного боя, защиты, стрельбы из лука и охоты (src/modules/combat.js)
const assert = require('assert')
const EventEmitter = require('events')
const fs = require('fs')
const os = require('os')
const path = require('path')
const { Vec3 } = require('vec3')

const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')
const { Head } = require('../src/nav/head')
const { GoalFollow } = require('../src/nav/goals')
const agencyMod = require('../src/modules/agency')
const combatMod = require('../src/modules/combat')

const tmpMemFile = path.join(os.tmpdir(), `pur-combat-test-${process.pid}.json`)

// Создаёт плоскую арену с физикой FakeBot, реальным Head, реальным agency и combat
function createArena (opts = {}) {
  const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
  if (opts.worldOps) fw.apply(opts.worldOps)

  const bot = new FakeBot(fw, opts.start || [0, 1, 0])
  bot.username = 'Pur'
  bot.version = '1.21.1'
  bot.fastMode = true
  bot.entities = {}
  bot.players = {}

  let nextEntityId = 10
  const attacks = []
  const swings = []
  const equipCalls = []
  const activateCalls = []
  const deactivateCalls = []
  const purEvents = []
  const navGotoCalls = []

  // Расширяем инвентарь под слоты правой и левой руки (slot 45 = off-hand в 1.21.1)
  bot.offHandItem = null
  const slots = new Array(46).fill(null)
  Object.defineProperty(bot, 'inventory', {
    configurable: true,
    get () {
      slots[45] = bot.offHandItem
      return {
        slots,
        items: () => bot.items.filter(i => i && i.count > 0)
      }
    }
  })

  bot.equip = async (item, dest = 'hand') => {
    equipCalls.push({ item, dest, at: Date.now() })
    if (dest === 'off-hand') {
      bot.offHandItem = item
      slots[45] = item
    } else {
      bot.heldItem = item
    }
  }

  bot.unequip = async (dest = 'hand') => {
    if (dest === 'off-hand') {
      bot.offHandItem = null
      slots[45] = null
    } else {
      bot.heldItem = null
    }
  }

  const origActivate = bot.activateItem.bind(bot)
  bot.activateItem = (offHand = false) => {
    activateCalls.push({ offHand: !!offHand, held: bot.heldItem && bot.heldItem.name, off: bot.offHandItem && bot.offHandItem.name, at: Date.now() })
    if (!offHand) origActivate()
  }

  bot.deactivateItem = () => {
    deactivateCalls.push({ at: Date.now(), held: bot.heldItem && bot.heldItem.name })
  }

  bot.swingArm = () => {
    swings.push({ at: Date.now() })
  }

  bot.attack = (target) => {
    const now = Date.now()
    attacks.push({
      target,
      weapon: bot.heldItem ? bot.heldItem.name : 'hand',
      at: now,
      dist: bot.entity.position.distanceTo(target.position),
      botYaw: bot.entity.yaw,
      botPitch: bot.entity.pitch
    })
    if (typeof opts.onAttack === 'function') {
      opts.onAttack(target, bot, now)
    } else if (typeof target.health === 'number') {
      const dmg = bot.heldItem && bot.heldItem.name.endsWith('_sword') ? 7
        : bot.heldItem && bot.heldItem.name.endsWith('_axe') ? 9 : 2
      target.health -= dmg
      if (target.health <= 0) {
        target.isValid = false
        delete bot.entities[target.id]
        if (typeof target.onKilled === 'function') target.onKilled(target)
      }
    }
  }

  bot.on('pur_event', (ev) => purEvents.push(ev))

  const head = new Head(bot)
  let navMoving = false
  let navGoal = null
  const navApi = {
    head,
    get moving () { return navMoving },
    goto: async (goal, navOpts = {}) => {
      navGotoCalls.push({ goal, opts: navOpts, at: Date.now() })
      if (opts.customNavGoto) return opts.customNavGoto(goal, navOpts, bot)
      navMoving = true
      navGoal = goal
      // Для GoalNear (подбор дропа) мягко подводим физическими шагами
      if (!(goal instanceof GoalFollow)) {
        for (let i = 0; i < 60 && navMoving; i++) {
          const p = bot.entity.position
          const dx = goal.x - p.x
          const dz = goal.z - p.z
          const d = Math.hypot(dx, dz)
          if (d <= (goal.r || 1.0)) break
          const step = Math.min(0.28, d)
          bot.entity.position = new Vec3(p.x + (dx / d) * step, p.y, p.z + (dz / d) * step)
          await new Promise(r => setTimeout(r, 15))
        }
        navMoving = false
        return true
      }
      // Для GoalFollow держим динамическое ведение, пока combat не вызовет nav.stop()
      return new Promise((resolve, reject) => {
        const iv = setInterval(() => {
          if (!navMoving || navGoal !== goal) {
            clearInterval(iv)
            reject(Object.assign(new Error('stopped'), { cancelled: true }))
            return
          }
          const tPos = goal.where()
          const p = bot.entity.position
          const dx = tPos.x - p.x
          const dz = tPos.z - p.z
          const d = Math.hypot(dx, dz)
          if (d > goal.r) {
            const step = Math.min(0.28, d - goal.r + 0.1)
            bot.entity.position = new Vec3(p.x + (dx / d) * step, p.y, p.z + (dz / d) * step)
          }
        }, 40)
        if (iv.unref) iv.unref()
      })
    },
    stop: () => {
      navMoving = false
      navGoal = null
    }
  }

  const cfg = { owner: opts.owner || 'MasterPlayer', version: '1.21.1', memoryFile: tmpMemFile, fastMode: true }
  const bus = new EventEmitter()
  const log = () => {}

  // Запускаем физический тик раз в 45 мс + автоподбор дропа в радиусе 1.3 м
  const tickTimer = setInterval(() => {
    bot.step()
    head.tick()
    for (const e of Object.values(bot.entities)) {
      if (!e || e.isValid === false || (e.name !== 'item' && e.kind !== 'drops')) continue
      if (e.position.distanceTo(bot.entity.position) <= 1.35) {
        e.isValid = false
        delete bot.entities[e.id]
        if (e.dropItem) {
          const existing = bot.items.find(i => i.name === e.dropItem)
          if (existing) existing.count += (e.dropCount || 1)
          else bot.items.push({ name: e.dropItem, count: e.dropCount || 1 })
        }
      }
    }
  }, 45)
  if (tickTimer.unref) tickTimer.unref()

  const agOut = agencyMod.init({
    bot,
    cfg,
    bus,
    log,
    fastMode: true,
    modules: { nav: { api: navApi } }
  })

  const cbOut = combatMod.init({
    bot,
    cfg,
    bus,
    log,
    fastMode: true,
    modules: {
      nav: { api: navApi },
      agency: agOut
    }
  })

  function spawnMob (name, posArr, extra = {}) {
    const id = nextEntityId++
    const ent = {
      id,
      name,
      type: extra.type || 'mob',
      position: new Vec3(posArr[0], posArr[1], posArr[2]),
      velocity: extra.velocity || new Vec3(0, 0, 0),
      health: extra.health ?? 20,
      height: extra.height,
      metadata: extra.metadata || [],
      isValid: true,
      ...extra
    }
    bot.entities[id] = ent
    return ent
  }

  function spawnPlayer (username, posArr, extra = {}) {
    const id = nextEntityId++
    const ent = {
      id,
      username,
      name: 'player',
      type: 'player',
      position: new Vec3(posArr[0], posArr[1], posArr[2]),
      velocity: new Vec3(0, 0, 0),
      health: 20,
      height: 1.8,
      isValid: true,
      ...extra
    }
    bot.entities[id] = ent
    bot.players[username] = { username, entity: ent }
    return ent
  }

  function spawnDrop (dropItem, dropCount, posVec) {
    const id = nextEntityId++
    const ent = {
      id,
      name: 'item',
      kind: 'drops',
      dropItem,
      dropCount,
      position: posVec.clone(),
      isValid: true
    }
    bot.entities[id] = ent
    return ent
  }

  function cleanup () {
    clearInterval(tickTimer)
    cbOut.stop()
    agOut.stop()
    try { if (fs.existsSync(tmpMemFile)) fs.unlinkSync(tmpMemFile) } catch (_) {}
  }

  return {
    fw,
    bot,
    cfg,
    bus,
    head,
    navApi,
    agency: agOut.api,
    combat: cbOut.api,
    attacks,
    swings,
    equipCalls,
    activateCalls,
    deactivateCalls,
    purEvents,
    navGotoCalls,
    spawnMob,
    spawnPlayer,
    spawnDrop,
    cleanup
  }
}

async function waitUntil (pred, timeoutMs = 4000, stepMs = 30) {
  const t0 = Date.now()
  while (Date.now() - t0 < timeoutMs) {
    if (pred()) return true
    await new Promise(r => setTimeout(r, stepMs))
  }
  return false
}

async function run () {
  // 1. КД ударов 1.9+ (меч ~625 мс vs топор ~1050 мс) + защита прочности <= 2 (включая 1.21.1 components)
  {
    const a = createArena()
    try {
      // Хрупкий алмазный меч (осталась прочность 2 через 1.21.1 components) НЕ должен выбираться и ломаться!
      a.bot.items.push(
        { name: 'diamond_sword', count: 1, components: [{ type: 'max_damage', data: 1561 }, { type: 'damage', data: 1559 }] },
        { name: 'iron_sword', count: 1, durabilityUsed: 10, maxDurability: 250 },
        { name: 'diamond_axe', count: 1, durabilityUsed: 0, maxDurability: 1561 }
      )
      const z1 = a.spawnMob('zombie', [0.5, 1, -2.1], { health: 21 })
      const resSword = await a.combat.attackTarget(z1, { skipReaction: true })
      assert.strictEqual(resSword.ok, true, 'зомби должен быть побеждён мечом')
      assert.strictEqual(a.attacks.length, 3, 'должно быть 3 удара железным мечом')
      assert.ok(a.attacks.every(h => h.weapon === 'iron_sword'), 'предпочтение мечу над топором, хрупкий алмазный меч не тронут')

      const swordGap1 = a.attacks[1].at - a.attacks[0].at
      const swordGap2 = a.attacks[2].at - a.attacks[1].at
      assert.ok(swordGap1 >= 575 && swordGap1 <= 820, `КД меча 1.9+ (~625мс), получено ${swordGap1}мс`)
      assert.ok(swordGap2 >= 575 && swordGap2 <= 820, `КД меча #2 (~625мс), получено ${swordGap2}мс`)

      // Теперь убираем меч — остаётся только топор (~1050 мс КД)
      a.attacks.length = 0
      a.bot.items = [{ name: 'diamond_axe', count: 1, durabilityUsed: 0, maxDurability: 1561 }]
      a.bot.heldItem = a.bot.items[0]
      const z2 = a.spawnMob('zombie', [0.5, 1, -2.1], { health: 18 })
      const resAxe = await a.combat.attackTarget(z2, { skipReaction: true })
      assert.strictEqual(resAxe.ok, true, 'зомби должен быть побеждён топором')
      assert.strictEqual(a.attacks.length, 2)
      const axeGap = a.attacks[1].at - a.attacks[0].at
      assert.ok(axeGap >= 995 && axeGap <= 1250, `КД топора 1.9+ (~1050мс), получено ${axeGap}мс`)
    } finally {
      a.cleanup()
    }
    console.log('ok   1.9+ КД меча (~625 мс) и топора (~1050 мс) + защита оружия <= 2 прочности')
  }

  // 2. Строгий иммунитет хозяина, жителей, приручённых волков и мирных големов
  {
    const a = createArena({ owner: '-_Sniper-_' })
    try {
      a.bot.give('iron_sword', 1)
      const owner = a.spawnPlayer('-_sniper-_', [0.5, 1, -1.8])
      const villager = a.spawnMob('villager', [2.0, 1, 0.5])
      const tamedWolf = a.spawnMob('wolf', [-1.5, 1, 0.5], { metadata: (() => { const m = []; m[17] = 0x04; return m })() })
      const calmGolem = a.spawnMob('iron_golem', [2.2, 1, -1.5])

      // Прямой вызов attackTarget по защищённым целям обязан отклоняться
      for (const safeEnt of [owner, villager, tamedWolf, calmGolem]) {
        const r = await a.combat.attackTarget(safeEnt)
        assert.strictEqual(r.ok, false)
        assert.strictEqual(r.reason, 'protected_target')
      }
      assert.strictEqual(a.attacks.length, 0, 'ни одного удара по защищённым сущностям')

      // Случайный удар от хозяина по Пур -> мирная реакция (присед / взгляд), НОЛЬ ответных ударов!
      let sawSneakOrStep = false
      const origSetCtrl = a.bot.setControlState.bind(a.bot)
      a.bot.setControlState = (k, v) => {
        if ((k === 'sneak' || k === 'back' || k === 'forward' || k === 'left' || k === 'right') && v === true) {
          sawSneakOrStep = true
        }
        origSetCtrl(k, v)
      }
      a.bot.emit('entityHurt', a.bot.entity, owner)
      await new Promise(r => setTimeout(r, 320))

      assert.strictEqual(a.attacks.length, 0, 'Пур НИКОГДА не бьёт хозяина в ответ!')
      assert.strictEqual(a.combat.isFighting(), false)
      assert.strictEqual(sawSneakOrStep, true, 'человеческая реакция на случайный удар хозяина')
      assert.strictEqual(a.bot.controls.sneak, false, 'присед аккуратно снят после реакции')
    } finally {
      a.cleanup()
    }
    console.log('ok   строгая безопасность хозяина, жителей, приручённых питомцев и големов')
  }

  // 3. Проверка прямой видимости (не бить сквозь стену!) и взгляд в ноги неагрессивному эндермену
  {
    const a = createArena({
      // Каменная стена высотой 3 блока между Пур (0.5, 1, 0.5) и мобом (0.5, 1, -1.8)
      worldOps: [['fill', -2, 1, -1, 2, 3, -1, 'stone']],
      customNavGoto: async () => { await new Promise(r => setTimeout(r, 40)) }
    })
    try {
      a.bot.give('iron_sword', 1)
      const walledZombie = a.spawnMob('zombie', [0.5, 1, -1.8], { health: 20 })
      const resWall = await a.combat.attackTarget(walledZombie, { skipReaction: true, maxDurationMs: 450 })
      assert.strictEqual(resWall.killed, false)
      assert.strictEqual(a.attacks.length, 0, 'нельзя бить моба сквозь сплошную каменную стену!')
    } finally {
      a.cleanup()
    }

    // Эндермен без агрессии: взгляд должен идти вниз к ногам/торсу (y + 0.85 -> pitch < -0.2), а НЕ в глаза (y + 2.5)!
    const b = createArena()
    try {
      b.bot.give('diamond_sword', 1)
      b.bot.give('shield', 1)
      const ender = b.spawnMob('enderman', [0.5, 1, -2.2], { health: 7, height: 2.9 })
      let firstHitPitch = null
      b.attacks.length = 0
      const resEnder = await b.combat.attackTarget(ender, { skipReaction: true })
      assert.strictEqual(resEnder.ok, true)
      firstHitPitch = b.attacks[0].botPitch
      // Глаза Пур на y=2.62, ноги/нижний торс эндермена на y=1.85 -> взгляд направлен заметно вниз (< -0.15 рад)
      assert.ok(firstHitPitch < -0.15, `взгляд на неагрессивного эндермена должен быть опущен к ногам (pitch=${firstHitPitch.toFixed(3)})`)
    } finally {
      b.cleanup()
    }
    console.log('ok   проверка прямой видимости (стена блокирует удар) и безопасный взгляд на эндермена')
  }

  // 4. Самооборона, защита хозяина (partner defense) и режим охраны периметра (guard)
  {
    const a = createArena({ owner: 'MasterPlayer' })
    try {
      a.bot.give('diamond_sword', 1)
      const owner = a.spawnPlayer('MasterPlayer', [2.5, 1, 0.5])

      // 4а: моб ударил хозяина -> Пур автоматически вступает в бой!
      const zOwner = a.spawnMob('zombie', [0.5, 1, -2.0], { health: 7 })
      a.bot.emit('entityHurt', owner, zOwner)
      const killed1 = await waitUntil(() => !zOwner.isValid, 3000)
      assert.strictEqual(killed1, true, 'Пур должна защитить раненого хозяина')

      await waitUntil(() => !a.combat.isFighting(), 1000)

      // 4б: хозяин сам ударил скелета в пределах 18 м -> Пур помогает добить!
      const skel = a.spawnMob('skeleton', [0.5, 1, -2.2], { health: 7 })
      a.bot.emit('entityHurt', skel, owner)
      const killed2 = await waitUntil(() => !skel.isValid, 3000)
      assert.strictEqual(killed2, true, 'Пур должна поддержать атаку хозяина')

      await waitUntil(() => !a.combat.isFighting(), 1000)

      // 4в: режим guard (12 м периметр)
      const gRes = a.combat.guard({ radius: 12 })
      assert.strictEqual(gRes.mode, 'guard')
      assert.strictEqual(a.agency.getMode(), 'guard')
      const intruder = a.spawnMob('husk', [0.5, 1, -2.4], { health: 7 })
      const killed3 = await waitUntil(() => !intruder.isValid, 3500)
      assert.strictEqual(killed3, true, 'в режиме guard враг в радиусе 12 м перехватывается автоматически')
    } finally {
      a.cleanup()
    }
    console.log('ok   самооборона, защита напарника (owner hurt / owner attack) и периметр guard')
  }

  // 5. Тактика против крипера: спринт-удар + отход на >= 6 м + поднятие щита при раздувании / <= 4.5 м
  {
    const a = createArena()
    try {
      a.bot.give('iron_sword', 1)
      a.bot.give('shield', 1)
      const creeper = a.spawnMob('creeper', [0.5, 1, -2.3], { health: 20 })

      let maxDistAfterHit = 0
      let shieldRaisedNearCreeper = false

      const checkIv = setInterval(() => {
        if (a.attacks.length >= 1 && creeper.isValid) {
          const d = a.bot.entity.position.distanceTo(creeper.position)
          if (d > maxDistAfterHit) maxDistAfterHit = d
          if (a.combat.status().shieldUp) shieldRaisedNearCreeper = true
        }
      }, 25)
      if (checkIv.unref) checkIv.unref()

      const fightPromise = a.combat.attackTarget(creeper, { skipReaction: true })

      // Ждём первого удара и раздуваем крипера (metadata[16] = 1), проверяя отход >= 6 м со щитом
      const hitOnce = await waitUntil(() => a.attacks.length >= 1, 2500)
      assert.strictEqual(hitOnce, true, 'Пур должна нанести первый спринт-удар по криперу')
      creeper.metadata[16] = 1 // крипер начал шипеть!

      const retreatedFar = await waitUntil(() => maxDistAfterHit >= 6.0, 3500)
      clearInterval(checkIv)
      a.combat.stopCombat('test_done')
      await fightPromise.catch(() => {})

      assert.strictEqual(retreatedFar, true, `Пур должна отойти от крипера >= 6 м (достигнуто ${maxDistAfterHit.toFixed(2)} м)`)
      assert.ok(
        shieldRaisedNearCreeper || a.activateCalls.some(c => c.offHand === true),
        'Пур должна поднять щит в левой руке при отходе от шипящего/близкого крипера'
      )
    } finally {
      a.cleanup()
    }
    console.log('ok   крипер: hit-and-retreat >= 6 м и блок щитом при шипении')
  }

  // 6. Тактика против скелета: экипировка щита в off-hand, блок по таймингу выстрела и опускание для удара
  {
    const a = createArena()
    try {
      a.bot.give('iron_sword', 1)
      a.bot.give('shield', 1)
      // Ставим скелета на 5.5 м, затем подпускаем в ближний бой
      const skel = a.spawnMob('skeleton', [0.5, 1, -5.5], { health: 14 })
      // Имитируем недавний выстрел скелета ~1.3 с назад -> скоро следующий выстрел!
      const arrow = { id: 999, name: 'arrow', position: skel.position.clone() }
      a.bot.emit('entitySpawn', arrow)

      const fightPromise = a.combat.attackTarget(skel, { skipReaction: true })
      const raised = await waitUntil(() => a.activateCalls.some(c => c.offHand === true), 2600)
      const killed = await waitUntil(() => !skel.isValid, 5000)
      await fightPromise

      assert.ok(a.equipCalls.some(c => c.dest === 'off-hand' && c.item.name === 'shield'), 'щит должен быть взят в off-hand')
      assert.strictEqual(raised, true, 'против скелета поднимается щит по таймингу выстрела')
      assert.ok(a.deactivateCalls.length >= 1, 'щит опускается перед нанесением удара мечом')
      assert.strictEqual(killed, true, 'скелет успешно побеждён')
    } finally {
      a.cleanup()
    }
    console.log('ok   скелет: ритм щита (поднятие под выстрел -> опускание под удар)')
  }

  // 7. Стрельба из лука: баллистическая дуга и выдержка натяжения 1.0–1.15 с
  {
    const a = createArena()
    try {
      a.bot.give('bow', 1)
      a.bot.give('arrow', 8)
      // Летающий гаст на расстоянии 16 м на той же высоте глаз -> баллистика должна задрать pitch вверх!
      const ghast = a.spawnMob('ghast', [0.5, 1.0, -16.0], { health: 10, height: 4.0 })

      let shotCount = 0
      let bowReleaseAt = 0
      const origDeactivate = a.bot.deactivateItem.bind(a.bot)
      a.bot.deactivateItem = () => {
        origDeactivate()
        if (shotCount === 0 && a.bot.heldItem && a.bot.heldItem.name === 'bow' && a.activateCalls.some(c => !c.offHand && c.held === 'bow')) {
          shotCount++
          bowReleaseAt = Date.now()
          ghast.health = 0
          ghast.isValid = false
          delete a.bot.entities[ghast.id]
        }
      }

      const res = await a.combat.attackTarget(ghast, { skipReaction: true })
      assert.strictEqual(res.ok, true, 'гаст сбит из лука')
      assert.ok(shotCount >= 1, 'выполнен выстрел из лука')

      const drawCall = a.activateCalls.find(c => !c.offHand && c.held === 'bow')
      assert.ok(drawCall && bowReleaseAt > 0, 'зафиксированы натяжение и спуск тетивы')
      const chargeMs = bowReleaseAt - drawCall.at
      assert.ok(chargeMs >= 990 && chargeMs <= 1220, `натяжение лука должно быть ~1.0–1.15 с, получено ${chargeMs} мс`)

      // Проверяем формулу баллистики напрямую и на боте
      const eye = new Vec3(0, 2.62, 0)
      const target = new Vec3(0, 2.62, -20)
      const bal = combatMod.ballisticAim(eye, target, null, { jitter: false })
      assert.ok(bal.pitch > 0.04, `баллистическая поправка поднимает прицел над горизонтом (pitch=${bal.pitch.toFixed(4)})`)
    } finally {
      a.cleanup()
    }
    console.log('ok   стрельба из лука: баллистическая поправка гравитации и натяжение 1.0–1.15 с')
  }

  // 8. Охота (hunt): поддержка имён дропа и мобов (RU/EN), пропуск детёнышей и сбор выпавшего лута
  {
    const a = createArena()
    try {
      a.bot.give('iron_sword', 1)

      // Детёныш овцы (metadata[16] = true) рядом — Пур НЕ должна его трогать!
      const babySheep = a.spawnMob('sheep', [1.2, 1, -1.5], {
        health: 8,
        metadata: (() => { const m = []; m[16] = true; return m })()
      })

      // Две взрослые овцы на дистанции 3–5 м, при гибели роняют white_wool на землю
      const s1 = a.spawnMob('sheep', [0.5, 1, -2.5], {
        health: 7,
        onKilled: (mob) => a.spawnDrop('white_wool', 1, mob.position)
      })
      const s2 = a.spawnMob('sheep', [-2.5, 1, -3.5], {
        health: 7,
        onKilled: (mob) => a.spawnDrop('white_wool', 2, mob.position)
      })

      const res = await a.combat.hunt('шерсть', 3, { lootSpawnWaitMs: 30, lootPickupWaitMs: 60 })
      assert.strictEqual(res.ok, true, 'охота за 3 шерсти должна завершиться успешно')
      assert.strictEqual(res.gained, 3, 'собрано ровно 3 единицы шерсти')
      assert.strictEqual(res.kills, 2, 'добыто 2 взрослых овцы')
      assert.strictEqual(babySheep.isValid, true, 'детёныш овцы остался цел и невредим!')
      assert.strictEqual(s1.isValid, false)
      assert.strictEqual(s2.isValid, false)
    } finally {
      a.cleanup()
    }
    console.log('ok   охота (hunt): сбор дропа до нужного количества и сохранение детёнышей')
  }

  // 9. Тактическое отступление при низком ХП (health <= 7): щит, событие low_hp и поедание золотого яблока
  {
    const a = createArena({ owner: 'MasterPlayer' })
    try {
      a.bot.health = 6
      a.bot.food = 18
      a.bot.give('iron_sword', 1)
      a.bot.give('shield', 1)
      a.bot.give('golden_apple', 1)
      a.spawnPlayer('MasterPlayer', [0.5, 1, 7.0])
      const z = a.spawnMob('zombie', [0.5, 1, -2.2], { health: 20 })

      const res = await a.combat.attackTarget(z, { skipReaction: true, retreatMs: 260, eatMs: 260 })
      assert.strictEqual(res.retreated, true, 'при HP <= 7 без восстановления до >7 Пур тактически разрывает дистанцию')
      assert.strictEqual(res.reason, 'low_hp')
      assert.ok(a.purEvents.some(e => e.kind === 'low_hp' && e.health <= 7), 'отправлено событие pur_event low_hp')
      assert.ok(a.equipCalls.some(c => c.item && c.item.name === 'golden_apple'), 'при отступлении взято золотое яблоко для лечения')
      assert.ok(a.bot.entity.position.z > 0.6, 'Пур отступила назад в сторону хозяина')
    } finally {
      a.cleanup()
    }
    console.log('ok   тактическое отступление при низком ХП (pur_event low_hp, отход к хозяину, лечение)')
  }

  // 10. Чистый сброс всех клавиш управления и щита/лука при отмене и вытеснении (preemption)
  {
    const a = createArena()
    try {
      a.bot.give('bow', 1)
      a.bot.give('arrow', 5)
      const blaze = a.spawnMob('blaze', [0.5, 3, -12.0], { health: 20 })

      const fightPromise = a.combat.attackTarget(blaze, { skipReaction: true, preferBow: true })
      // Дожидаемся начала натяжения лука и движения
      const drawing = await waitUntil(() => a.activateCalls.some(c => !c.offHand && c.held === 'bow'), 2000)
      assert.strictEqual(drawing, true, 'лук натянут перед отменой')

      // Вытесняем задачу более высоким приоритетом REFLEX (100) через арбитр agency!
      const deactBefore = a.deactivateCalls.length
      await a.agency.run({
        id: 'test:reflex',
        name: 'рефлекс проверки',
        priority: a.agency.PRIORITY.REFLEX,
        fn: async (act) => { await act.sleep(40) }
      })
      const cancelledRes = await fightPromise
      assert.strictEqual(cancelledRes.ok, false)

      for (const k of ['forward', 'back', 'left', 'right', 'sprint', 'jump', 'sneak']) {
        assert.strictEqual(!!a.bot.controls[k], false, `клавиша ${k} должна быть сброшена в false после отмены`)
      }
      assert.ok(a.deactivateCalls.length > deactBefore, 'deactivateItem() вызван в finally при вытеснении')
      assert.strictEqual(a.combat.isFighting(), false)
    } finally {
      a.cleanup()
    }
    console.log('ok   гарантированный сброс клавиш WASD/sprint/jump/sneak и deactivateItem при отмене/вытеснении')
  }

  // 11. Тактика против толпы (3+ враждебных моба в радиусе 4.5 м): отступление спиной (swarm_kite)
  {
    const a = createArena()
    try {
      a.bot.give('iron_sword', 1)
      const z1 = a.spawnMob('zombie', [0.5, 1, -2.2], { health: 20 })
      a.spawnMob('zombie', [-1.2, 1, -2.5], { health: 20 })
      a.spawnMob('husk', [1.8, 1, -2.6], { health: 20 })

      let sawSwarmKite = false
      const iv = setInterval(() => {
        if (a.combat.status().tactic === 'swarm_kite') sawSwarmKite = true
      }, 25)
      if (iv.unref) iv.unref()

      const p = a.combat.attackTarget(z1, { skipReaction: true })
      await waitUntil(() => sawSwarmKite && a.bot.entity.position.z > 0.7, 2000)
      clearInterval(iv)
      a.combat.stopCombat('done')
      await p.catch(() => {})

      assert.strictEqual(sawSwarmKite, true, 'при 3+ врагах включается тактика swarm_kite')
      assert.ok(a.bot.entity.position.z > 0.65, 'Пур отступает спиной, вытягивая толпу перед собой')
    } finally {
      a.cleanup()
    }
    console.log('ok   толпа (3+ врага <= 4.5 м): тактика вытягивания спиной (swarm_kite)')
  }
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
