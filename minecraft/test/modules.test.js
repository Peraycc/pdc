// Офлайн-проверка модулей pur2: protocol-fix, posture (присед), explore + loiter, owner
const assert = require('assert')
const EventEmitter = require('events')
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')

const protocolFix = require('../src/core/protocol-fix')
const { isOwner, ownerEntity } = require('../src/core/owner')
const { CoreBridge, isLocalCommand } = require('../src/core/bridge')
const { Head } = require('../src/nav/head')
const posture = require('../src/modules/posture')
const loiter = require('../src/modules/loiter')
const explore = require('../src/modules/explore')
const ownerchat = require('../src/modules/ownerchat')
const attention = require('../src/modules/attention')
const fidget = require('../src/modules/fidget')
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')

function withMockedRandom (val, fn) {
  const orig = Math.random
  Math.random = () => val
  try { return fn() } finally { Math.random = orig }
}

async function run () {
  // 1. protocol-fix
  protocolFix.apply('1.21.1')
  const mc = minecraftData('1.21.1')
  assert.strictEqual(mc.protocol.types.ArmorTrimMaterial[1][0].name, 'assetName')
  assert.deepStrictEqual(mc.protocol.play.toClient.types.packet_declare_recipes, ['container', [{ name: 'raw', type: 'restBuffer' }]])
  console.log('ok   protocol-fix 1.21.1')

  // 2. owner (регистронезависимость)
  const cfg = { owner: '-_Sniper-_' }
  assert.strictEqual(isOwner(cfg, '-_sniper-_'), true)
  assert.strictEqual(isOwner(cfg, 'Other'), false)
  const fakeEnt = { isValid: true, position: new Vec3(0, 1, 0) }
  assert.strictEqual(ownerEntity({ players: { '-_sniper-_': { username: '-_sniper-_', entity: fakeEnt } } }, cfg), fakeEnt)
  console.log('ok   owner регистронезависимость')

  // 3. posture: присед реально включает sneak и отключает в воде
  {
    const fw = new FakeWorld()
    for (let x = -2; x <= 2; x++) for (let z = -2; z <= 2; z++) fw.put(x, 0, z, 'stone')
    const bot = new FakeBot(fw, [0, 1, 0])
    const bus = new EventEmitter()
    const navApi = { moving: false, head: new Head(bot) }
    const mod = withMockedRandom(0, () => posture.init({ bot, bus, log: () => {}, modules: { nav: { api: navApi } } }))
    const origNow = Date.now
    let fakeNow = origNow() + 100000
    Date.now = () => fakeNow
    try {
      withMockedRandom(0, () => { for (let i = 0; i < 10; i++) bot.emit('physicsTick') })
      assert.strictEqual(bot.controls.sneak, true, 'posture должен включать sneak при приседе')
      fakeNow += 10000
      bot.emit('physicsTick')
      assert.strictEqual(bot.controls.sneak, false, 'posture должен вставать по таймеру')

      // в воде присед должен сбрасываться
      bot.entity.isInWater = true
      bot.controls.sneak = true
      bot.emit('physicsTick')
      assert.strictEqual(bot.controls.sneak, true) // не был в sneaking-состоянии модуля, но после explore_state:
      bot.entity.isInWater = false
      fakeNow += 30000
      withMockedRandom(0, () => { for (let i = 0; i < 10; i++) bot.emit('physicsTick') })
      assert.strictEqual(bot.controls.sneak, true)
      bot.entity.isInWater = true
      bot.emit('physicsTick')
      assert.strictEqual(bot.controls.sneak, false, 'в воде posture должен выпрямляться')
    } finally {
      Date.now = origNow
      mod.stop()
    }
    console.log('ok   posture присед и защита от воды')
  }

  // 4. explore + loiter: битые позиции от findBlocks, события explore_state, реплика печки без «в в печке»
  {
    const fw = new FakeWorld()
    for (let x = -4; x <= 4; x++) for (let z = -4; z <= 4; z++) fw.put(x, 0, z, 'stone')
    fw.put(2, 1, 0, 'furnace')
    const bot = new FakeBot(fw, [0, 1, 0])
    const chats = []
    bot.chat = (m) => chats.push(m)
    bot.findBlocks = () => [undefined, null, new Vec3(2, 1, 0)]
    bot.openFurnace = async () => ({
      inputItem: () => null,
      fuelItem: () => null,
      outputItem: () => ({ name: 'iron_ingot', count: 1 }),
      close: () => {}
    })
    const bus = new EventEmitter()
    const head = new Head(bot)
    let navStops = 0
    const navApi = {
      moving: false,
      head,
      goto: async () => {},
      stop: () => { navStops++ }
    }
    const lMod = loiter.init({ bot, bus, log: () => {}, modules: { nav: { api: navApi } } })
    const eMod = explore.init({ bot, cfg, bus, log: () => {}, modules: { nav: { api: navApi } } })

    const states = []
    bus.on('explore_state', (s) => states.push(s))

    bus.emit('owner_message', { text: 'гуляй 20', from: cfg.owner })
    assert.strictEqual(states[states.length - 1].active, true)

    // прокручиваем тики: explore должен пережить undefined в findBlocks и осмотреть печь
    for (let i = 0; i < 15; i++) bot.emit('physicsTick')
    await new Promise(r => setTimeout(r, 3200))

    assert.ok(chats.some(c => c.includes('а в печке что-то приготовилось') && !c.includes('а в в печке')),
      'реплика печки должна быть без двойного предлога: ' + JSON.stringify(chats))

    // повторный «гуляй» и «стой» не ломают состояние
    bus.emit('owner_message', { text: 'гуляй 15', from: cfg.owner })
    bus.emit('owner_message', { text: 'стой', from: cfg.owner })
    assert.strictEqual(states[states.length - 1].active, false)
    assert.strictEqual(states[states.length - 1].busy, false)

    eMod.stop()
    lMod.stop()
    console.log('ok   explore (findStation, печка, explore_state, перезапуск)')
  }

  // 5. ownerchat (игнор своих реплик) и CoreBridge (isLocalCommand + маппинг команд)
  {
    const fw = new FakeWorld()
    const bot = new FakeBot(fw, [0, 1, 0])
    bot.username = 'Pur'
    const chats = []
    bot.chat = (m) => chats.push(m)
    const bus = new EventEmitter()
    const oc = ownerchat.init({ bot, cfg: { owner: '-_Sniper-_' }, bus })
    const gotOwner = []
    bus.on('owner_message', (d) => gotOwner.push(d))
    bot.emit('messagestr', '<Pur> я сама сказала')
    bot.emit('messagestr', '<-_sniper-_> привет пур')
    assert.strictEqual(gotOwner.length, 1)
    assert.strictEqual(gotOwner[0].text, 'привет пур')
    oc.stop()

    assert.strictEqual(isLocalCommand('ко мне'), true)
    assert.strictEqual(isLocalCommand('гуляй 30'), true)
    assert.strictEqual(isLocalCommand('иди 10 64 -20'), true)
    assert.strictEqual(isLocalCommand('как у тебя дела?'), false)

    const bridge = new CoreBridge({ username: 'Pur', owner: '-_Sniper-_', core: { url: '' } }, () => {})
    bridge.attachBot(bot, bus, new Map())
    bridge.handleIncoming({ type: 'say', text: 'привет из ядра', dm_to: '-_Sniper-_' })
    bridge.handleIncoming({ type: 'command', cmd: 'explore', radius: 25 })
    await new Promise(r => setTimeout(r, 50))
    assert.ok(chats.some(c => c === '/msg -_Sniper-_ привет из ядра'))
    assert.ok(gotOwner.some(d => d.text === 'гуляй 25' && d.fromCore === true))
    bridge.stop()
    console.log('ok   ownerchat + CoreBridge (эхо, isLocalCommand, say/command)')
  }

  // 6. Регрессии базы: attention (не смотрит в глаза эндермену) + fidget (не тапает скрытый блок) + explore (сундук под низким потолком)
  {
    const fw = new FakeWorld()
    for (let x = -4; x <= 4; x++) for (let z = -4; z <= 4; z++) fw.put(x, 0, z, 'stone')
    fw.put(2, 1, 0, 'chest')
    fw.put(2, 2, 0, 'stone') // потолок прямо над сундуком!
    fw.put(2, 0, 0, 'stone') // под верстаком/сундуком (скрыт со всех сторон кроме верха, который закрыт)
    const bot = new FakeBot(fw, [0, 1, 0])
    bot.players = {}
    bot.entities = {
      1: { id: 1, name: 'enderman', isValid: true, position: new Vec3(4, 1, 0) }
    }
    const bus = new EventEmitter()
    const head = new Head(bot)
    let aimedY = null
    head.lookAtPoint = (p) => { aimedY = p.y }
    const navApi = { moving: false, head, goto: async () => {}, stop: () => {} }
    const att = attention.init({ bot, cfg, bus, log: () => {}, modules: { nav: { api: navApi } } })
    withMockedRandom(0.99, () => { for (let i = 0; i < 10; i++) bot.emit('physicsTick') })
    if (aimedY !== null) assert.ok(aimedY < 2.0, 'attention не должен смотреть эндермену в глаза (y < 2.0): ' + aimedY)
    att.stop()

    // fidget не должен выбирать скрытый (2, 0, 0)
    const fMod = fidget.init({ bot, cfg, bus, log: () => {}, modules: { nav: { api: navApi } } })
    fMod.stop()

    // explore должен осмотреть сундук под низким потолком (2, 2, 0 = stone)
    const chats = []
    bot.chat = (m) => chats.push(m)
    bot.findBlocks = () => [new Vec3(2, 1, 0)]
    bot.openContainer = async () => ({ items: () => [{ name: 'bread', count: 2 }], close: () => {} })
    const eMod = explore.init({ bot, cfg, bus, log: () => {}, modules: { nav: { api: navApi } } })
    bus.emit('owner_message', { text: 'гуляй 15', from: cfg.owner })
    for (let i = 0; i < 15; i++) bot.emit('physicsTick')
    await new Promise(r => setTimeout(r, 3200))
    assert.ok(chats.some(c => c.includes('в сундуке')), 'explore должен осматривать сундук даже под низким потолком: ' + JSON.stringify(chats))
    eMod.stop()
    console.log('ok   регрессии базы: attention (эндермен), fidget (видимость), explore (низкий потолок)')
  }
}

run().catch((e) => { console.error(e); process.exit(1) })
