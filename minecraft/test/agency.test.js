// Комплексные тесты для human.js, memory.js, agency.js и survival.js (Minecraft 1.21.1).
const assert = require('assert')
const fs = require('fs')
const os = require('os')
const path = require('path')
const EventEmitter = require('events')
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')

const protocolFix = require('../src/core/protocol-fix')
protocolFix.apply('1.21.1')
const mc = minecraftData('1.21.1')

const {
  createHuman,
  DELAY_RANGES,
  remainingDurability,
  isNearBreak,
  scoreArmor,
  scoreWeapon,
  scoreTool,
  scoreFood
} = require('../src/core/human')
const { WorldMemory } = require('../src/core/memory')
const agencyMod = require('../src/modules/agency')
const survivalMod = require('../src/modules/survival')
const postureMod = require('../src/modules/posture')
const loiterMod = require('../src/modules/loiter')
const fidgetMod = require('../src/modules/fidget')
const { Head } = require('../src/nav/head')
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')

function makeFlatBot (start = [0, 1, 0]) {
  const fw = new FakeWorld()
  for (let x = -12; x <= 12; x++) {
    for (let z = -12; z <= 12; z++) {
      fw.put(x, 0, z, 'stone')
    }
  }
  const bot = new FakeBot(fw, start)
  bot.username = 'Pur'
  bot.players = {}
  bot.entities = {}
  bot.game = { dimension: 'minecraft:overworld' }
  bot.time = { timeOfDay: 6000 }
  bot.deactivateItem = () => { bot.deactivated = (bot.deactivated || 0) + 1 }
  return { fw, bot }
}

async function run () {
  // 1. Проверка существования всех используемых ID в minecraft-data('1.21.1')
  {
    const itemNames = [
      'netherite_sword', 'diamond_sword', 'iron_sword', 'stone_sword', 'wooden_sword', 'golden_sword',
      'netherite_axe', 'diamond_axe', 'iron_axe', 'stone_axe', 'wooden_axe', 'golden_axe',
      'netherite_pickaxe', 'diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'wooden_pickaxe',
      'netherite_shovel', 'diamond_shovel', 'iron_shovel', 'stone_shovel', 'wooden_shovel',
      'trident', 'mace', 'shears', 'shield', 'totem_of_undying', 'water_bucket', 'bucket',
      'turtle_helmet', 'diamond_helmet', 'iron_chestplate', 'chainmail_leggings', 'leather_boots',
      'cooked_beef', 'bread', 'apple', 'golden_apple', 'enchanted_golden_apple',
      'rotten_flesh', 'spider_eye', 'pufferfish', 'poisonous_potato', 'chicken', 'chorus_fruit', 'suspicious_stew'
    ]
    for (const id of itemNames) {
      assert.ok(mc.itemsByName[id], `Item ${id} must exist in 1.21.1`)
    }
    const blockNames = [
      'lava', 'water', 'fire', 'soul_fire', 'magma_block', 'cactus', 'sweet_berry_bush',
      'powder_snow', 'campfire', 'soul_campfire', 'white_bed', 'red_bed', 'black_bed'
    ]
    for (const id of blockNames) {
      assert.ok(mc.blocksByName[id], `Block ${id} must exist in 1.21.1`)
    }
    console.log('ok   1.21.1 IDs validated in human.js & survival.js')
  }

  // 2. human.js: задержки, плавный взгляд, долговечность 1.21.1, оценка брони/оружия/инструментов/еды
  {
    const humanReal = createHuman({})
    for (const [kind, [lo, hi]] of Object.entries(DELAY_RANGES)) {
      for (let i = 0; i < 30; i++) {
        const d = humanReal.reactionDelay(kind)
        assert.ok(d >= lo && d <= hi, `reactionDelay(${kind}) = ${d} out of [${lo}, ${hi}]`)
      }
    }

    const { bot } = makeFlatBot()
    const head = new Head(bot)
    const navApi = { moving: false, head, stop: () => {} }
    const humanFast = createHuman({ bot, nav: navApi, fastMode: true })
    assert.strictEqual(humanFast.fast, true)
    assert.ok(humanFast.reactionDelay('order') <= 10)

    // Плавный поворот взгляда через nav.head и проверка отсутствия взгляда в глаза эндермена
    let lookCalls = 0
    const origLook = bot.look.bind(bot)
    bot.look = (yaw, pitch, force) => {
      lookCalls++
      return origLook(yaw, pitch, force)
    }
    const enderman = {
      name: 'enderman',
      height: 2.9,
      position: new Vec3(0.5, 1, 5.5)
    }
    await humanFast.lookAtSmooth(enderman, { tolerance: 0.25 })
    assert.ok(lookCalls >= 1, 'lookAtSmooth must turn head smoothly')
    assert.ok(head.busyHolding(), 'lookAtSmooth must hold head via nav.head.hold')
    // Глаза бота на y = 2.62, ноги эндермена ~1.82 -> pitch должен смотреть ВНИЗ (< 0), а не вверх на глаза (y ~ 3.6)!
    assert.ok(bot.entity.pitch < -0.05, `Enderman aim pitch must look down at legs, got ${bot.entity.pitch}`)

    // Фолбэк lookAtSmooth на мок-боте без nav.head (минимум 2 шага, не 0-тик snap)
    const { bot: bareBot } = makeFlatBot()
    let bareLooks = 0
    bareBot.look = async (y, p) => { bareLooks++; bareBot.entity.yaw = y; bareBot.entity.pitch = p }
    const bareHuman = createHuman({ bot: bareBot }, { fast: true })
    await bareHuman.lookAtSmooth(new Vec3(5, 2, 0), { tolerance: 0.1 })
    assert.ok(bareLooks >= 2, `Mock bot lookAtSmooth should interpolate over >=2 steps, got ${bareLooks}`)

    await humanFast.nod()
    assert.strictEqual(bot.controls.sneak, false, 'nod must clean up sneak state')

    // Долговечность 1.21.1: durabilityUsed + components (array и object) + безопасный порог <= 2
    assert.strictEqual(remainingDurability({ name: 'diamond_pickaxe', durabilityUsed: 1559 }, mc), 2)
    assert.strictEqual(isNearBreak({ name: 'diamond_pickaxe', durabilityUsed: 1559 }, mc, 2), true)
    assert.strictEqual(isNearBreak({ name: 'diamond_pickaxe', durabilityUsed: 1558 }, mc, 2), false)
    assert.strictEqual(
      remainingDurability({
        name: 'iron_sword',
        components: [{ type: 'damage', data: 249 }, { type: 'max_damage', data: 250 }]
      }, mc),
      1
    )
    assert.strictEqual(
      isNearBreak({
        name: 'iron_sword',
        components: [{ type: 'minecraft:damage', data: 248 }]
      }, mc, 2),
      true
    )
    assert.strictEqual(remainingDurability({ name: 'cooked_beef', count: 8 }, mc), Infinity)
    assert.strictEqual(isNearBreak({ name: 'cooked_beef', count: 8 }, mc), false)

    // Оценка брони, оружия, инструментов и еды
    assert.ok(scoreArmor({ name: 'netherite_chestplate' }, 'torso', mc) > scoreArmor({ name: 'diamond_chestplate' }, 'torso', mc))
    assert.ok(scoreArmor({ name: 'diamond_chestplate' }, 'torso', mc) > scoreArmor({ name: 'iron_chestplate' }, 'torso', mc))
    assert.ok(scoreArmor({ name: 'iron_chestplate' }, 'torso', mc) > scoreArmor({ name: 'leather_chestplate' }, 'torso', mc))
    assert.strictEqual(scoreArmor({ name: 'diamond_chestplate' }, 'head', mc), 0)
    assert.strictEqual(scoreArmor({ name: 'diamond_chestplate', components: { damage: 527 } }, 'torso', mc), 0)

    assert.ok(scoreWeapon({ name: 'diamond_sword' }, mc) > scoreWeapon({ name: 'diamond_axe' }, mc))
    assert.ok(scoreWeapon({ name: 'diamond_axe' }, mc) > scoreWeapon({ name: 'iron_sword' }, mc))
    assert.ok(scoreWeapon({ name: 'iron_sword' }, mc) > scoreWeapon({ name: 'stone_sword' }, mc))
    assert.strictEqual(scoreWeapon({ name: 'diamond_sword', durabilityUsed: 1560 }, mc), 0)

    assert.ok(scoreTool({ name: 'diamond_pickaxe' }, 'stone', mc) > scoreTool({ name: 'iron_pickaxe' }, 'stone', mc))
    assert.ok(scoreTool({ name: 'iron_pickaxe' }, 'diamond_ore', mc) > 0)
    assert.strictEqual(scoreTool({ name: 'wooden_pickaxe' }, 'diamond_ore', mc), 0, 'wooden_pickaxe cannot harvest diamond_ore')
    assert.strictEqual(scoreTool({ name: 'iron_pickaxe', durabilityUsed: 249 }, 'stone', mc), 0)

    assert.ok(scoreFood({ name: 'cooked_beef' }, 18, 12, mc) > scoreFood({ name: 'bread' }, 18, 12, mc))
    assert.ok(scoreFood({ name: 'apple' }, 18, 12, mc) > 0)
    for (const bad of ['rotten_flesh', 'spider_eye', 'pufferfish', 'poisonous_potato', 'raw_chicken', 'chicken', 'chorus_fruit']) {
      assert.ok(scoreFood({ name: bad }, 18, 12, mc) < 0, `${bad} must be penalized when not starving`)
    }
    // При критическом голоде (food <= 3) гнилая плоть / сырая курица допустимы как крайняя мера, но хуже яблока; иглобрюх всегда запрещён
    assert.ok(scoreFood({ name: 'rotten_flesh' }, 10, 2, mc) > 0)
    assert.ok(scoreFood({ name: 'raw_chicken' }, 10, 2, mc) > 0)
    assert.ok(scoreFood({ name: 'apple' }, 10, 2, mc) > scoreFood({ name: 'rotten_flesh' }, 10, 2, mc))
    assert.ok(scoreFood({ name: 'pufferfish' }, 10, 2, mc) < 0)
    console.log('ok   human.js (delays, smooth gaze, Enderman safety, 1.21.1 durability, gear/food scoring)')
  }

  // 3. memory.js: сохранение в JSON, русские алиасы мест, поиск сундуков, память о смерти
  {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-mem-test-'))
    const memFile = path.join(tmpDir, 'world.json')
    try {
      const mem = new WorldMemory({ filePath: memFile, debounceMs: 20 })
      mem.setPlace('Мой дом', { x: 100, y: 64, z: -200 }, 'minecraft:overworld', { note: 'уютно' })
      mem.setPlace('Шахта', { x: 130, y: 16, z: -180 }, 'overworld')

      assert.strictEqual(mem.getPlace('домой').name, 'Мой дом')
      assert.strictEqual(mem.getPlace('на базу').x, 100)
      assert.strictEqual(mem.getPlace('home').z, -200)
      assert.strictEqual(mem.getPlace('в шахту').y, 16)
      assert.strictEqual(mem.nearestPlace({ x: 105, y: 64, z: -195 }, 'overworld').name, 'Мой дом')

      mem.recordChest({ x: 102, y: 64, z: -198 }, 'overworld', [
        { name: 'iron_ingot', count: 12 },
        { name: 'iron_ingot', count: 4 },
        { name: 'oak_log', count: 32 }
      ])
      mem.recordChest({ x: 150, y: 64, z: -198 }, 'overworld', [
        { name: 'iron_ingot', count: 64 }
      ])
      mem.recordChest({ x: 103, y: 64, z: -198 }, 'the_nether', [
        { name: 'iron_ingot', count: 20 }
      ])

      const found = mem.findChestsWithItem('iron_ingot', { x: 100, y: 64, z: -200 }, 'overworld', 96)
      assert.strictEqual(found.length, 2)
      assert.strictEqual(found[0].x, 102, 'Nearest chest must come first')
      assert.strictEqual(found[0].matchCount, 16, 'Stacks must be consolidated')

      const now = Date.now()
      mem.recordDeath({ x: -45.4, y: 32, z: 88.9 }, 'overworld', 'creeper', now - 10000)
      assert.ok(mem.latestRecoverableDeath(now, 270000))
      assert.strictEqual(mem.latestRecoverableDeath(now + 300000, 270000), null, 'Expired death (>4.5m) must not be recoverable')

      mem.flush()
      const reloaded = new WorldMemory({ filePath: memFile })
      assert.strictEqual(reloaded.getPlace('база').x, 100)
      assert.strictEqual(reloaded.findChestsWithItem('oak_log', null, 'overworld')[0].matchCount, 32)
      assert.strictEqual(reloaded.latestRecoverableDeath(now).cause, 'creeper')
      assert.strictEqual(reloaded.markDeathRecovered(), true)
      assert.strictEqual(reloaded.latestRecoverableDeath(now), null)

      assert.strictEqual(reloaded.forgetChest({ x: 150, y: 64, z: -198 }, 'overworld'), true)
      assert.strictEqual(reloaded.listChests('overworld').length, 1)
      assert.strictEqual(reloaded.removePlace('домой'), true)
      assert.strictEqual(reloaded.getPlace('дом'), null)
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true })
    }
    console.log('ok   memory.js (atomic JSON persistence, RU aliases, chests, death window)')
  }

  // 4. agency.js: приоритетное вытеснение, resumable (до 3 раз), события explore_state + координация с posture/loiter/fidget
  {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-agency-test-'))
    const { bot } = makeFlatBot()
    const bus = new EventEmitter()
    let navStops = 0
    const navApi = {
      moving: false,
      head: new Head(bot),
      goto: async () => {},
      stop: () => { navStops++ }
    }
    const pMod = postureMod.init({ bot, bus, log: () => {}, modules: { nav: { api: navApi } } })
    const lMod = loiterMod.init({ bot, bus, log: () => {}, modules: { nav: { api: navApi } } })
    const fMod = fidgetMod.init({ bot, bus, log: () => {}, modules: { nav: { api: navApi } } })
    const aMod = agencyMod.init({
      bot,
      cfg: { owner: 'Sniper', fastMode: true, memoryFile: path.join(tmpDir, 'world.json') },
      bus,
      log: () => {},
      modules: { nav: { api: navApi } }
    })
    const agency = aMod.api
    const { PRIORITY } = agency

    const botExploreEvents = []
    const busExploreEvents = []
    bot.on('explore_state', (b) => botExploreEvents.push(b))
    bus.on('explore_state', (e) => busExploreEvents.push(e))

    try {
      // Проверка режимов
      assert.strictEqual(agency.getMode(), 'free')
      agency.setMode('guard')
      assert.strictEqual(agency.getMode(), 'guard')
      bus.emit('owner_message', { text: 'за мной', from: 'Sniper' })
      assert.strictEqual(agency.getMode(), 'follow')
      agency.setMode('free')

      // Resumable задача (рубка дерева) прерывается боем (COMBAT), а затем автоматически продолжается и завершает исходный промис!
      const timeline = []
      let gatherRuns = 0
      const gatherPromise = agency.run({
        id: 'cmd:gather',
        name: 'нарубить дерево',
        priority: PRIORITY.COMMAND,
        resumable: true,
        fn: async (act) => {
          gatherRuns++
          timeline.push(`gather_start_${gatherRuns}`)
          await act.sleep(gatherRuns === 1 ? 120 : 20)
          timeline.push(`gather_done_${gatherRuns}`)
          return { gathered: 4, runs: gatherRuns }
        }
      })

      await new Promise(r => setTimeout(r, 20))
      assert.strictEqual(agency.busy(), true)
      assert.strictEqual(botExploreEvents[0], true)
      assert.strictEqual(busExploreEvents[0].active, true)
      assert.strictEqual(busExploreEvents[0].busy, true)

      const combatRes = await agency.run({
        id: 'combat:zombie',
        name: 'бой с зомби',
        priority: PRIORITY.COMBAT,
        fn: async (act) => {
          timeline.push('combat_start')
          await act.sleep(25)
          timeline.push('combat_done')
          return 'zombie_slain'
        }
      })
      assert.strictEqual(combatRes, 'zombie_slain')
      assert.ok(navStops >= 1, 'Preemption must stop nav')

      const finalGather = await gatherPromise
      assert.deepStrictEqual(finalGather, { gathered: 4, runs: 2 })
      assert.deepStrictEqual(timeline, [
        'gather_start_1',
        'combat_start',
        'combat_done',
        'gather_start_2',
        'gather_done_2'
      ])

      await new Promise(r => setTimeout(r, 15))
      assert.strictEqual(agency.busy(), false)
      assert.strictEqual(botExploreEvents[botExploreEvents.length - 1], false)
      assert.strictEqual(busExploreEvents[busExploreEvents.length - 1].active, false)

      // Проверка лимита авто-возобновлений (не более 3 раз — защита от вечного цикла)
      let loopRuns = 0
      const loopTask = agency.run({
        id: 'cmd:loop',
        name: 'бесконечная шахта',
        priority: PRIORITY.COMMAND,
        resumable: true,
        fn: async (act) => {
          loopRuns++
          await act.sleep(150)
          return 'never'
        }
      })
      for (let i = 0; i < 4; i++) {
        await new Promise(r => setTimeout(r, 18))
        await agency.run({
          id: `reflex:interrupt_${i}`,
          priority: PRIORITY.REFLEX,
          fn: async (act) => { await act.sleep(8) }
        })
      }
      let rejectedCancelled = false
      try {
        await loopTask
      } catch (err) {
        rejectedCancelled = !!err.cancelled
      }
      assert.strictEqual(rejectedCancelled, true, 'Task exceeding 3 auto-resumes must cancel cleanly')
      assert.strictEqual(loopRuns, 4, `Initial run + 3 resumes = 4 total attempts, got ${loopRuns}`)
    } finally {
      aMod.stop()
      pMod.stop()
      lMod.stop()
      fMod.stop()
      fs.rmSync(tmpDir, { recursive: true, force: true })
    }
    console.log('ok   agency.js (preemption, resumable recovery, 3-resume cap, explore_state idle sync)')
  }

  // 5. survival.js: рефлексы (лава/ведро, воздух, крипер+щит), личное пространство + эндермен, авто-еда, экипировка, сон, возврат вещей после смерти
  {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-surv-test-'))
    const { fw, bot } = makeFlatBot([0, 1, 0])
    const bus = new EventEmitter()
    const head = new Head(bot)
    const navGoals = []
    const navApi = {
      moving: false,
      head,
      goto: async (goal) => {
        navGoals.push(goal)
        bot.entity.position = new Vec3(goal.x + 0.5, goal.y, goal.z + 0.5)
      },
      stop: () => {}
    }
    const cfg = { owner: 'Sniper', fastMode: true, memoryFile: path.join(tmpDir, 'world.json') }
    const aMod = agencyMod.init({ bot, cfg, bus, log: () => {}, modules: { nav: { api: navApi } } })
    const sMod = survivalMod.init({
      bot,
      cfg,
      bus,
      log: () => {},
      modules: { nav: { api: navApi }, agency: aMod }
    })
    const survival = sMod.api

    const waitIdle = async (maxWait = 500) => {
      const t0 = Date.now()
      while (aMod.api.busy() && (Date.now() - t0) < maxWait) {
        await new Promise(r => setTimeout(r, 12))
      }
    }

    try {
      // 5a. Авто-еда: выбирает стейк вместо гнилой плоти, вызывает activateItem -> deactivateItem и возвращает кирку в руку
      const pick = { name: 'iron_pickaxe', count: 1 }
      bot.items.push(
        pick,
        { name: 'rotten_flesh', count: 5 },
        { name: 'cooked_beef', count: 3 }
      )
      await bot.equip(pick, 'hand')
      bot.food = 12
      bot.health = 15
      let activatedCount = 0
      const origActivate = bot.activateItem.bind(bot)
      bot.activateItem = (offhand) => { activatedCount++; return origActivate(offhand) }

      const eatRes = await survival.eatNow()
      assert.strictEqual(eatRes.ok, true)
      assert.strictEqual(eatRes.eaten, 'cooked_beef')
      assert.strictEqual(bot.food, 20)
      assert.ok(activatedCount >= 1)
      assert.strictEqual(bot.heldItem, pick, 'Must restore previously held tool after eating')

      // 5b. Авто-экипировка лучшей брони + щита/тотема (игнорируя почти сломанные предметы <= 2 прочности)
      bot.items.push(
        { name: 'leather_helmet', count: 1 },
        { name: 'diamond_helmet', count: 1 },
        { name: 'diamond_chestplate', count: 1, durabilityUsed: 527 }, // 1 прочность — нельзя надевать!
        { name: 'iron_chestplate', count: 1 },
        { name: 'shield', count: 1 }
      )
      const eqRes = await survival.equipBestGear()
      assert.strictEqual(eqRes.ok, true)
      assert.ok(eqRes.equipped.some(e => e.slot === 'head' && e.item === 'diamond_helmet'))
      assert.ok(eqRes.equipped.some(e => e.slot === 'torso' && e.item === 'iron_chestplate'))
      assert.ok(eqRes.equipped.some(e => e.slot === 'off-hand' && e.item === 'shield'))
      assert.strictEqual(bot.heldItem, pick, 'Equipping armor/offhand on FakeBot must not clobber main hand')

      // 5c. Рефлекс на шипящего крипера: поднимает щит (activateItem(true)), отступает и чисто сбрасывает управление
      let offhandActivated = false
      bot.activateItem = (offhand) => { if (offhand === true) offhandActivated = true; return origActivate(offhand) }
      bot.entities.creeper1 = {
        id: 101,
        name: 'creeper',
        isValid: true,
        ignited: true,
        position: new Vec3(0.5, 1, 3.5)
      }
      bot.emit('physicsTick')
      bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(600)
      assert.strictEqual(offhandActivated, true, 'Creeper reflex must raise offhand shield')
      assert.strictEqual(bot.controls.back, false, 'Controls must be cleared in finally after creeper reflex')
      delete bot.entities.creeper1

      // 5c-2. Рефлекс горения + тушение ведром воды и сбор воды обратно
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      bot.entity.onFire = true
      const wb = { name: 'water_bucket', count: 1 }
      bot.items.push(wb)
      bot.emit('physicsTick')
      bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(600)
      assert.ok((bot.poured || 0) >= 1, 'Fire reflex must pour water_bucket to extinguish flames')
      assert.strictEqual(wb.name, 'water_bucket', 'Fire reflex must scoop water back into water_bucket')
      assert.strictEqual(bot.entity.onFire, false)

      // 5c-3. Рефлекс удушья в завале (песок на уровне глаз) без поломки лопаты с <= 2 прочности
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        fw.put(dx, 1, dz, 'stone')
        fw.put(dx, 2, dz, 'stone')
      }
      fw.put(0, 2, 0, 'sand')
      const fragileShovel = { name: 'diamond_shovel', count: 1, durabilityUsed: 1560 } // 1 прочность!
      const safeShovel = { name: 'iron_shovel', count: 1, durabilityUsed: 10 }
      bot.items.push(fragileShovel, safeShovel)
      let dugBlockName = null
      let toolDuringDig = null
      bot.dig = async (b) => {
        dugBlockName = b.name
        toolDuringDig = bot.heldItem && bot.heldItem.name
        fw.put(b.position.x, b.position.y, b.position.z, 'air')
      }
      bot.emit('physicsTick')
      bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(600)
      assert.strictEqual(dugBlockName, 'sand', 'Suffocation reflex must dig sand at eye height')
      assert.strictEqual(toolDuringDig, 'iron_shovel', 'Must use safe iron_shovel and not near-break diamond_shovel')
      for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        fw.put(dx, 1, dz, 'air')
        fw.put(dx, 2, dz, 'air')
      }

      // 5d. Личное пространство рядом с эндерменом (≤ 6.5 м): отступает и смотрит ниже глаз!
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      bot.entities.ender1 = {
        id: 102,
        name: 'enderman',
        height: 2.9,
        isValid: true,
        position: new Vec3(0.5, 1, 5.0)
      }
      for (let i = 0; i < 4; i++) bot.emit('physicsTick')
      assert.ok(head.want.pitch < -0.1, `Personal-space watch on Enderman must look down at legs, got pitch=${head.want.pitch}`)
      assert.strictEqual(survival.status().spacingActive, true)
      delete bot.entities.ender1
      for (let i = 0; i < 4; i++) bot.emit('physicsTick')
      assert.strictEqual(survival.status().spacingActive, false)

      // 5e. Рефлекс нехватки воздуха под водой (oxygenLevel <= 6)
      fw.put(0, 1, 0, 'water')
      fw.put(0, 2, 0, 'water')
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      bot.entity.isInWater = true
      bot.oxygenLevel = 4
      let jumpedForAir = false
      const origSetCtrl = bot.setControlState.bind(bot)
      bot.setControlState = (k, v) => {
        if (k === 'jump' && v === true) jumpedForAir = true
        return origSetCtrl(k, v)
      }
      bot.emit('physicsTick')
      bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(600)
      assert.strictEqual(jumpedForAir, true, 'Drowning reflex must swim up with jump=true')
      assert.strictEqual(bot.controls.jump, false, 'Controls must be cleared after drowning reflex')
      fw.put(0, 1, 0, 'air')
      fw.put(0, 2, 0, 'air')
      bot.entity.isInWater = false
      bot.oxygenLevel = 20

      // 5f. Сон рядом с хозяином ночью (запрет днём и в Незере, прямой вызов и авто-сон по событию entitySleep хозяина)
      fw.put(3, 1, 0, 'red_bed')
      bot.time.timeOfDay = 6000
      assert.strictEqual((await survival.sleepNow()).reason, 'not_night', 'Must refuse sleeping at noon')
      bot.game.dimension = 'minecraft:the_nether'
      bot.time.timeOfDay = 14000
      assert.strictEqual((await survival.sleepNow()).reason, 'unsafe_dimension', 'Never sleep in Nether bed!')
      bot.game.dimension = 'minecraft:overworld'
      let sleptBlock = null
      bot.sleep = async (b) => { sleptBlock = b; bot.isSleeping = true }
      const sleepRes = await survival.sleepNow()
      assert.strictEqual(sleepRes.ok, true)
      assert.strictEqual(sleptBlock.name, 'red_bed')
      bot.isSleeping = false
      sleptBlock = null

      fw.put(1, 1, 3, 'blue_bed') // кровать, занятая хозяином
      const ownerEnt = { username: 'Sniper', isValid: true, isSleeping: true, position: new Vec3(1.5, 1, 3.5) }
      bot.players.Sniper = { username: 'Sniper', entity: ownerEnt }
      bot.emit('entitySleep', ownerEnt)
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(500)
      assert.ok(sleptBlock && sleptBlock.name === 'red_bed', 'Auto-sleep must pick free red_bed and not owner occupied blue_bed')
      bot.isSleeping = false
      delete bot.players.Sniper

      // 5f-2. Автономный подбор ценного дропа рядом (≤ 5 м) и игнор мусора (rotten_flesh)
      bot.food = 20
      bot.health = 20
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      navGoals.length = 0
      bot.entities.junkDrop = {
        id: 301,
        name: 'item',
        isValid: true,
        position: new Vec3(2.5, 1, 0.5),
        item: { name: 'rotten_flesh', count: 1 }
      }
      for (let i = 0; i < 12; i++) bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 40))
      assert.strictEqual(navGoals.length, 0, 'Must ignore junk rotten_flesh drop')

      bot.entities.diamondDrop = {
        id: 302,
        name: 'item',
        isValid: true,
        position: new Vec3(3.5, 1, 0.5),
        item: { name: 'diamond', count: 2 }
      }
      await new Promise(r => setTimeout(r, 35))
      for (let i = 0; i < 12; i++) bot.emit('physicsTick')
      await new Promise(r => setTimeout(r, 25))
      await waitIdle(500)
      assert.ok(navGoals.length >= 1, 'Must walk to pick up nearby valuable diamond drop')
      delete bot.entities.junkDrop
      delete bot.entities.diamondDrop

      // 5g. Запись смерти + событие pur_event + возврат вещей (recoverLastDeath)
      const purEvents = []
      bot.on('pur_event', (ev) => purEvents.push(ev))
      bot.entity.position = new Vec3(8.5, 1, -6.5)
      bot.hurtBy = 'skeleton'
      bot.emit('death')

      assert.strictEqual(purEvents.length, 1)
      assert.strictEqual(purEvents[0].kind, 'death')
      assert.strictEqual(purEvents[0].dimension, 'overworld')
      assert.ok(aMod.memory.latestRecoverableDeath(), 'Death must be recorded in memory')

      // Респаун на [0, 1, 0] с выпавшим алмазным мечом и нагрудником на месте гибели
      bot.items = []
      bot.entity.position = new Vec3(0.5, 1, 0.5)
      bot.entities.dropArmor = {
        id: 201,
        name: 'item',
        isValid: true,
        position: new Vec3(8.2, 1, -6.3),
        item: { name: 'netherite_chestplate', count: 1 }
      }
      const recRes = await survival.recoverLastDeath()
      assert.strictEqual(recRes.ok, true)
      assert.strictEqual(recRes.collected, 1)
      assert.ok(recRes.equipped.some(e => e.slot === 'torso' && e.item === 'netherite_chestplate'))
      assert.strictEqual(aMod.memory.latestRecoverableDeath(), null, 'Death must be marked recovered')
    } finally {
      sMod.stop()
      aMod.stop()
      fs.rmSync(tmpDir, { recursive: true, force: true })
    }
    console.log('ok   survival.js (eat, equip, creeper shield, Enderman space, drown, sleep, death recovery)')
  }
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
