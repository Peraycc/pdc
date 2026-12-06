// Юнит-тесты WS v2 (skill / cancel / skill_result / owner_stop / station_inspected) и skill_rpc.js поверх agency.js + skills.js.
'use strict'

const assert = require('assert')
const fs = require('fs')
const os = require('os')
const path = require('path')
const EventEmitter = require('events')
const { Vec3 } = require('vec3')
const mcData = require('minecraft-data')('1.21.1')

const protocolFix = require('../src/core/protocol-fix')
const { loadAll } = require('../src/core/modules')
const { CoreBridge } = require('../src/core/bridge')
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')

protocolFix.apply('1.21.1')

const sleep = (ms) => new Promise(r => setTimeout(r, ms))

async function waitUntil (pred, timeoutMs = 4000, stepMs = 15) {
  const t0 = Date.now()
  while (Date.now() - t0 < timeoutMs) {
    const val = await pred()
    if (val) return val
    await sleep(stepMs)
  }
  return false
}

class RpcTestBot extends FakeBot {
  constructor (fw, start) {
    super(fw, start)
    this.setMaxListeners(32)
    this.username = 'Pur'
    this.version = '1.21.1'
    this.game = { dimension: 'overworld' }
    this.time = { timeOfDay: 6000 }
    this.oxygenLevel = 17
    this.food = 14
    this.health = 20
    this.isRaining = false
    this.thunderState = 0
    this.isSleeping = false
    this.players = {}
    this.entities = {}
    this.chats = []
    this.currentWindow = null
    this.chestStores = new Map()
    this.furnaceState = {
      input: { name: 'raw_iron', count: 2 },
      fuel: { name: 'coal', count: 4 },
      output: { name: 'iron_ingot', count: 3 },
      fuelTicks: 100,
      progress: 0.4
    }
    this.lookAtCalled = 0
    this._slots = new Array(46).fill(null)
  }

  lookAt () {
    this.lookAtCalled++
    throw new Error('Запрещён мгновенный bot.lookAt — используй human.lookAtSmooth / nav.head!')
  }

  chat (msg) {
    const s = String(msg)
    this.chats.push(s)
  }

  give (name, count = 1) {
    const info = mcData.itemsByName[name]
    const existing = this.items.find(i => i.name === name)
    if (existing && (!info || info.stackSize > 1)) {
      existing.count += count
      return existing
    }
    const item = {
      name,
      type: info ? info.id : 1,
      count,
      stackSize: info ? info.stackSize : 64,
      maxDurability: info ? info.maxDurability : undefined
    }
    this.items.push(item)
    return item
  }

  countOf (name) {
    return this.items.filter(i => i && i.name === name && i.count > 0).reduce((s, i) => s + i.count, 0)
  }

  get inventory () {
    const self = this
    return {
      slots: self._slots,
      items: () => self.items.filter(i => i && i.count > 0)
    }
  }

  async equip (item, dest = 'hand') {
    if (!item) return
    if (dest === 'hand' || !dest) this.heldItem = item
    else if (dest === 'off-hand') this._slots[45] = item
  }

  async unequip () { this.heldItem = null }
  swingArm () {}
  activateItem () {}
  deactivateItem () {}
  stopDigging () {}
  digTime () { return 30 }

  async sleep () {
    this.isSleeping = true
  }

  findBlocks ({ matching, maxDistance = 32, count = 64 } = {}) {
    const out = []
    const p = this.entity.position.floored()
    const r = Math.min(20, Math.ceil(maxDistance))
    const pred = typeof matching === 'function' ? matching : (b) => b.type === matching
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -4; dy <= 6; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          if (dx * dx + dy * dy + dz * dz > maxDistance * maxDistance) continue
          const bx = p.x + dx
          const by = p.y + dy
          const bz = p.z + dz
          const b = this.fw.block(bx, by, bz)
          if (b && b.name !== 'air' && pred(b)) out.push(new Vec3(bx, by, bz))
        }
      }
    }
    out.sort((a, b) => a.distanceTo(this.entity.position) - b.distanceTo(this.entity.position))
    return out.slice(0, count)
  }

  async dig (block) {
    const pos = block.position
    const cur = this.fw.block(pos.x, pos.y, pos.z)
    if (!cur || cur.name === 'air') return
    this.fw.put(pos.x, pos.y, pos.z, 'air')
    if (mcData.itemsByName[cur.name]) this.give(cur.name, 1)
  }

  async placeBlock (refBlock, faceVec) {
    await this._placeBlockWithOptions(refBlock, faceVec)
    this.items = this.items.filter(i => i && i.count > 0)
  }

  putChest (x, y, z, initialItems = []) {
    this.fw.put(x, y, z, 'chest')
    this.chestStores.set(`${x},${y},${z}`, initialItems.map(it => ({
      name: it.name,
      type: (mcData.itemsByName[it.name] && mcData.itemsByName[it.name].id) || 1,
      count: it.count
    })))
  }

  async openContainer (block) {
    const p = block.position || block
    const key = `${Math.floor(p.x)},${Math.floor(p.y)},${Math.floor(p.z)}`
    const store = this.chestStores.get(key) || []
    const self = this
    let closed = false
    const win = {
      get closed () { return closed },
      items: () => store.filter(i => i.count > 0).map(i => ({ ...i })),
      containerItems: () => store.filter(i => i.count > 0).map(i => ({ ...i })),
      close () {
        closed = true
        if (self.currentWindow === win) self.currentWindow = null
      }
    }
    this.currentWindow = win
    return win
  }

  async openFurnace () {
    const self = this
    let closed = false
    const f = {
      fuel: this.furnaceState.fuelTicks,
      progress: this.furnaceState.progress,
      inputItem: () => this.furnaceState.input,
      fuelItem: () => this.furnaceState.fuel,
      outputItem: () => this.furnaceState.output,
      close () {
        closed = true
        if (self.currentWindow === f) self.currentWindow = null
      },
      get closed () { return closed }
    }
    this.currentWindow = f
    return f
  }
}

async function run () {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-mc-rpc-'))
  const memoryFile = path.join(tmpDir, 'world.json')

  const fw = new FakeWorld((x, y, z) => {
    if (y < 0) return 'stone'
    if (y === 0) return 'grass_block'
    return 'air'
  })

  // Подготовка мира: дуб, печка, сундук, кровать
  fw.put(3, 1, 0, 'oak_log')
  fw.put(3, 2, 0, 'oak_log')
  fw.put(3, 3, 0, 'oak_leaves')
  fw.put(2, 1, 2, 'furnace')
  fw.put(-2, 1, 2, 'red_bed')

  const bot = new RpcTestBot(fw, [0, 1, 0])
  bot.putChest(-3, 1, 0, [{ name: 'iron_ingot', count: 5 }, { name: 'bread', count: 3 }])
  bot.give('cooked_beef', 2)
  bot.give('torch', 4)

  const ownerEnt = {
    id: 10,
    username: '-_Sniper-_',
    type: 'player',
    name: 'player',
    isValid: true,
    position: new Vec3(0.5, 1, 4.5)
  }
  bot.players['-_Sniper-_'] = { username: '-_Sniper-_', entity: ownerEnt }
  bot.entities[10] = ownerEnt

  const physInterval = setInterval(() => {
    try { bot.step() } catch (_) {}
  }, 10)

  const cfg = {
    username: 'Pur',
    owner: '-_Sniper-_',
    version: '1.21.1',
    fastMode: true,
    memoryFile,
    dev: { inbox: false },
    core: { url: '', eventCooldownMs: 800 }
  }
  const bus = new EventEmitter()
  const bridge = new CoreBridge(cfg, () => {})
  const wsOut = []
  bridge.ws = {
    readyState: 1,
    send (raw) { wsOut.push(JSON.parse(raw)) },
    close () {}
  }
  bridge.connected = true

  let mods
  try {
    mods = loadAll({ bot, cfg, bus, log: () => {}, bridge, fastMode: true })
    bridge.attachBot(bot, bus, mods)

    assert.ok(mods.has('skill_rpc'), 'skill_rpc должен автозагружаться через loadAll')
    const rpc = mods.get('skill_rpc').api
    assert.strictEqual(rpc.listSkills().length, 14, 'должно быть зарегистрировано 14 RPC-навыков')

    // 1. Расширенный CoreBridge.snapshot() содержит oxygen, active_skill, threat_dist + все прежние поля
    const zombieEnt = { id: 99, name: 'zombie', type: 'mob', isValid: true, position: new Vec3(0.5, 1, -8.5) }
    bot.entities[99] = zombieEnt
    const snap = bridge.snapshot()
    assert.strictEqual(snap.oxygen, 17, 'snapshot.oxygen должен отражать bot.oxygenLevel')
    assert.strictEqual(snap.active_skill, null, 'snapshot.active_skill == null в простое')
    assert.ok(typeof snap.threat_dist === 'number' && snap.threat_dist >= 8 && snap.threat_dist <= 9.5, 'snapshot.threat_dist вычисляется до ближайшей угрозы: ' + snap.threat_dist)
    for (const k of ['inventory', 'equipped', 'threats', 'mode', 'task', 'places', 'recoverableDeath']) {
      assert.ok(k in snap, `snapshot должен сохранять прежнее поле ${k}`)
    }
    console.log('ok   CoreBridge.snapshot() расширен полями oxygen, active_skill, threat_dist')

    // 2. Неизвестный навык -> немедленный skill_result(status='failed')
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-unk', name: 'fly_to_moon', params: {} })
    const unkRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-unk'), 1000)
    assert.ok(unkRes && unkRes.ok === false && unkRes.status === 'failed', 'неизвестный навык возвращает status=failed')
    console.log('ok   неизвестный навык -> skill_result failed')

    // 3. scan_area + explore_state уведомление через agency.run
    const exploreStates = []
    bus.on('explore_state', (s) => exploreStates.push(s))
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-scan', name: 'scan_area', params: { radius: 16 } })
    const scanRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-scan'), 2000)
    assert.ok(scanRes && scanRes.ok === true && scanRes.status === 'done', 'scan_area успешен')
    assert.ok(scanRes.obs && scanRes.obs.scan && scanRes.obs.scan.blocks.chest && scanRes.obs.scan.blocks.furnace, 'scan_area нашёл сундук и печку')
    assert.ok(scanRes.obs.scan.hostiles.some(h => h.name === 'zombie'), 'scan_area видит враждебного моба')
    assert.ok(exploreStates.some(s => s.source === 'agency' && s.busy === true), 'RPC-навык уступает фоновые модули через agency explore_state')
    console.log('ok   scan_area через agency.run + explore_state')

    // 4. inspect_container, inspect_furnace, eat_food, flee_threat, sleep_bed
    delete bot.entities[99] // убираем зомби перед спокойными тестами контейнеров

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-chest', name: 'inspect_container', params: { x: -3, y: 1, z: 0 } })
    const chestRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-chest'), 3000)
    assert.ok(chestRes && chestRes.ok && chestRes.obs.container.items.some(i => i.name === 'iron_ingot' && i.count === 5), 'inspect_container прочитал сундук')
    assert.strictEqual(bot.currentWindow, null, 'окно контейнера закрыто')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-furn', name: 'inspect_furnace', params: { x: 2, y: 1, z: 2 } })
    const furnRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-furn'), 3000)
    assert.ok(furnRes && furnRes.ok && furnRes.obs.furnace.output.name === 'iron_ingot', 'inspect_furnace прочитал печку')
    assert.strictEqual(bot.currentWindow, null, 'окно печки закрыто')

    wsOut.length = 0
    bot.food = 12
    bridge.handleIncoming({ type: 'skill', id: 's-eat', name: 'eat_food', params: {} })
    const eatRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-eat'), 3000)
    assert.ok(eatRes && eatRes.ok && bot.food > 12, 'eat_food восстановил сытость')

    wsOut.length = 0
    bot.time.timeOfDay = 14000 // ночь
    bridge.handleIncoming({ type: 'skill', id: 's-sleep', name: 'sleep_bed', params: {} })
    const sleepRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-sleep'), 3000)
    assert.ok(sleepRes && sleepRes.ok && bot.isSleeping, 'sleep_bed уложил спать в свободную кровать')
    bot.isSleeping = false
    bot.time.timeOfDay = 6000

    // flee_threat: ставим зомби рядом и отходим
    bot.entities[99] = { id: 99, name: 'zombie', type: 'mob', isValid: true, position: bot.entity.position.offset(0, 0, -4) }
    const distBeforeFlee = bot.entity.position.distanceTo(bot.entities[99].position)
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-flee', name: 'flee_threat', params: { distance: 8 } })
    const fleeRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-flee'), 4000)
    assert.ok(fleeRes && fleeRes.ok && bot.entity.position.distanceTo(bot.entities[99].position) > distBeforeFlee, 'flee_threat увеличил дистанцию от угрозы')
    delete bot.entities[99]
    console.log('ok   inspect_container, inspect_furnace, eat_food, sleep_bed, flee_threat')

    // 5. gather_block + craft_item + build_structure(torch) + goto_pos + approach_entity + follow + stop
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-gather', name: 'gather_block', params: { block: 'oak_log', count: 2 } })
    const gatherRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-gather'), 4000)
    assert.ok(gatherRes && gatherRes.ok && bot.countOf('oak_log') >= 2, 'gather_block добыл oak_log')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-craft', name: 'craft_item', params: { item: 'oak_planks', count: 4 } })
    const craftRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-craft'), 4000)
    assert.ok(craftRes && craftRes.ok && bot.countOf('oak_planks') >= 4, 'craft_item скрафтил oak_planks')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-smelt', name: 'smelt_item', params: { item: 'iron_ingot', count: 1 } })
    const smeltRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-smelt'), 4000)
    assert.ok(smeltRes && smeltRes.status === 'failed' && smeltRes.summary.includes('missing_input'), 'smelt_item корректно делегирует в skills.smeltItem: ' + JSON.stringify(smeltRes))

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-build', name: 'build_structure', params: { structure: 'torch' } })
    const buildRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-build'), 4000)
    assert.ok(buildRes && buildRes.ok, 'build_structure поставил факел')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-goto', name: 'goto_pos', params: { x: 1, y: 1, z: 1, radius: 1.5 } })
    const gotoRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-goto'), 4000)
    assert.ok(gotoRes && gotoRes.ok, 'goto_pos дошёл до точки')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-app', name: 'approach_entity', params: { target: 'owner', radius: 2.5 } })
    const appRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-app'), 4000)
    assert.ok(appRes && appRes.ok, 'approach_entity подошёл к хозяину')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-fol', name: 'follow', params: { target: 'owner' } })
    const folRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-fol'), 2000)
    assert.ok(folRes && folRes.ok && bot.pur.agency.getMode() === 'follow', 'follow перевёл в режим follow')

    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-stop', name: 'stop', params: {} })
    const stopRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-stop'), 2000)
    assert.ok(stopRes && stopRes.ok && bot.pur.agency.getMode() === 'stay', 'stop остановил и перевёл в режим stay')
    console.log('ok   gather_block, craft_item, build_structure, goto_pos, approach_entity, follow, stop')

    // 6. Отмена навыка через WS v2 {type: 'cancel', id} -> status: 'cancelled'
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-cancel', name: 'follow', params: { target: 'owner', duration_ms: 5000 }, timeout_ms: 8000 })
    const becameActive = await waitUntil(() => bridge.snapshot().active_skill && bridge.snapshot().active_skill.id === 's-cancel', 1000)
    assert.ok(becameActive, 'active_skill отображается в snapshot во время выполнения навыка')
    bridge.handleIncoming({ type: 'cancel', id: 's-cancel' })
    const cancelRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-cancel'), 1500)
    assert.ok(cancelRes && cancelRes.ok === false && cancelRes.status === 'cancelled', 'WS cancel мгновенно отменяет навык со статусом cancelled: ' + JSON.stringify(cancelRes))
    assert.strictEqual(bridge.snapshot().active_skill, null, 'active_skill очищен после отмены')
    console.log('ok   WS v2 cancel -> skill_result cancelled')

    // 7. Таймаут навыка (timeout_ms) -> status: 'timeout'
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-to', name: 'follow', params: { target: 'owner', duration_ms: 5000 }, timeout_ms: 90 })
    const toRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-to'), 1500)
    assert.ok(toRes && toRes.ok === false && toRes.status === 'timeout', 'истечение timeout_ms возвращает status=timeout: ' + JSON.stringify(toRes))
    console.log('ok   timeout_ms -> skill_result timeout')

    // 8. Локальная команда хозяина «стой» -> событие owner_stop в мост + отмена активного RPC-навыка
    wsOut.length = 0
    bridge.handleIncoming({ type: 'skill', id: 's-owner-stop', name: 'follow', params: { target: 'owner', duration_ms: 5000 }, timeout_ms: 8000 })
    await waitUntil(() => bridge.snapshot().active_skill && bridge.snapshot().active_skill.id === 's-owner-stop', 1000)
    bot.emit('messagestr', '<-_Sniper-_> стой')
    const ownerStopEv = await waitUntil(() => wsOut.find(m => m.type === 'event' && m.kind === 'owner_stop'), 1500)
    const stoppedSkillRes = await waitUntil(() => wsOut.find(m => m.type === 'skill_result' && m.id === 's-owner-stop'), 1500)
    assert.ok(ownerStopEv, 'локальная команда «стой» отправляет event owner_stop в мост')
    assert.ok(stoppedSkillRes && stoppedSkillRes.ok === false && stoppedSkillRes.status === 'cancelled', 'локальная команда «стой» отменяет активный RPC-навык со статусом cancelled')

    // Повторное «стой» сразу же НЕ должно резаться кулдауном событий
    wsOut.length = 0
    bot.emit('messagestr', '<-_Sniper-_> стой')
    const ownerStopEv2 = await waitUntil(() => wsOut.find(m => m.type === 'event' && m.kind === 'owner_stop'), 1000)
    assert.ok(ownerStopEv2, 'повторное owner_stop никогда не подавляется кулдауном')
    console.log('ok   локальное «стой» -> event owner_stop (без кулдауна) + отмена RPC-навыка')

    // 9. explore.js при подключённом ядре шлёт station_inspected вместо сырого хардкод-чата
    wsOut.length = 0
    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> гуляй 15')
    for (let i = 0; i < 15; i++) bot.emit('physicsTick')
    const stationEv = await waitUntil(() => wsOut.find(m => m.type === 'event' && m.kind === 'station_inspected'), 4000)
    assert.ok(stationEv && stationEv.station && stationEv.summary, 'explore.js при подключённом ядре отправляет event station_inspected')
    assert.strictEqual(bot.chats.some(c => c.includes('в сундуке') || c.includes('в печке')), false, 'explore.js не шлёт сырые хардкод-реплики о станциях в чат при подключённом ядре')
    bot.emit('messagestr', '<-_Sniper-_> стой')
    console.log('ok   explore.js -> event station_inspected при подключении к ядру')

    assert.strictEqual(bot.lookAtCalled, 0, 'ни один RPC-навык не вызвал мгновенный bot.lookAt')
    console.log('ALL SKILLS WS V2 TESTS PASSED')
  } finally {
    clearInterval(physInterval)
    bridge.stop()
    if (mods) {
      for (const m of mods.values()) {
        try { if (m.stop) m.stop() } catch (_) {}
      }
    }
    try { fs.rmSync(tmpDir, { recursive: true, force: true }) } catch (_) {}
  }
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
