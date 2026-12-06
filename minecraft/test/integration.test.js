// Сквозная интеграционная проверка всех модулей Пур v1.0 (loadAll + русские команды + цепочки «потом» + сундуки explore/memory + мост CoreBridge).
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
const { CoreBridge, isLocalCommand } = require('../src/core/bridge')
const { ALLOWED_CORE_CMDS } = require('../src/modules/commands')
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

// Реалистичное расширение FakeBot для сквозной проверки всех модулей и навыков
class IntegrationBot extends FakeBot {
  constructor (fw, start) {
    super(fw, start)
    this.setMaxListeners(32)
    this.username = 'Pur'
    this.version = '1.21.1'
    this.game = { dimension: 'overworld' }
    this.time = { timeOfDay: 6000 }
    this.isRaining = false
    this.thunderState = 0
    this.players = {}
    this.entities = {}
    this.chats = []
    this.tossed = []
    this.currentWindow = null
    this.chestStores = new Map() // 'x,y,z' -> [{ name, type, count }]
    this.lookAtCalled = 0
    this._slots = new Array(46).fill(null)
    this._client = { write () {} }
  }

  // Запрещаем мгновенный роботизированный bot.lookAt — модули должны крутить голову плавно через nav.head / human.lookAtSmooth
  lookAt () {
    this.lookAtCalled++
    throw new Error('Запрещён мгновенный bot.lookAt — используй human.lookAtSmooth / nav.head!')
  }

  chat (msg) {
    const s = String(msg)
    this.chats.push(s)
    // Как реальный сервер: публичное сообщение возвращается в messagestr от имени бота
    if (!s.startsWith('/')) {
      this.emit('messagestr', `<${this.username}> ${s}`)
    }
  }

  give (name, count = 1, extra = {}) {
    const info = mcData.itemsByName[name]
    const existing = this.items.find(i => i.name === name && !extra.durabilityUsed && !i.durabilityUsed)
    if (existing && (!info || info.stackSize > 1)) {
      existing.count += count
      return existing
    }
    const item = {
      name,
      type: info ? info.id : 1,
      count,
      stackSize: info ? info.stackSize : 64,
      maxDurability: info ? info.maxDurability : undefined,
      ...extra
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
    else if (dest === 'head') this._slots[5] = item
    else if (dest === 'torso') this._slots[6] = item
    else if (dest === 'legs') this._slots[7] = item
    else if (dest === 'feet') this._slots[8] = item
  }

  async unequip (dest = 'hand') {
    if (dest === 'hand' || !dest) this.heldItem = null
  }

  swingArm () {}
  deactivateItem () {}
  stopDigging () {}

  digTime (block) {
    if (!block || block.name === 'air') return 0
    return 50
  }

  findBlocks ({ matching, maxDistance = 32, count = 64 } = {}) {
    const out = []
    const p = this.entity.position.floored()
    const r = Math.min(28, Math.ceil(maxDistance))
    const pred = typeof matching === 'function'
      ? matching
      : Array.isArray(matching)
        ? (b) => matching.includes(b.type)
        : (b) => b.type === matching

    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -6; dy <= 10; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          if (dx * dx + dy * dy + dz * dz > maxDistance * maxDistance) continue
          const bx = p.x + dx
          const by = p.y + dy
          const bz = p.z + dz
          const b = this.fw.block(bx, by, bz)
          if (b && b.name !== 'air' && pred(b)) {
            out.push(new Vec3(bx, by, bz))
          }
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
    const dropMap = {
      stone: 'cobblestone',
      coal_ore: 'coal',
      iron_ore: 'raw_iron',
      diamond_ore: 'diamond',
      grass_block: 'dirt'
    }
    const dropName = dropMap[cur.name] || cur.name
    this.fw.put(pos.x, pos.y, pos.z, 'air')
    if (mcData.itemsByName[dropName]) {
      this.give(dropName, 1)
    }
  }

  async placeBlock (refBlock, faceVec) {
    await this._placeBlockWithOptions(refBlock, faceVec)
    this.items = this.items.filter(i => i && i.count > 0)
  }

  async toss (itemType, _metadata, count = 1) {
    let left = count
    for (const it of this.items) {
      if (left <= 0) break
      const id = it.type != null ? it.type : (mcData.itemsByName[it.name] && mcData.itemsByName[it.name].id)
      if (it.count > 0 && (id === itemType || it.name === itemType)) {
        const take = Math.min(left, it.count)
        it.count -= take
        left -= take
        this.tossed.push({ name: it.name, type: id, count: take, atPos: this.entity.position.clone() })
      }
    }
    this.items = this.items.filter(i => i && i.count > 0)
  }

  putChest (x, y, z, initialItems = []) {
    this.fw.put(x, y, z, 'chest')
    const key = `${x},${y},${z}`
    this.chestStores.set(key, initialItems.map(it => ({
      name: it.name,
      type: (mcData.itemsByName[it.name] && mcData.itemsByName[it.name].id) || 1,
      count: it.count
    })))
  }

  async openContainer (block) {
    const p = block.position || block
    const key = `${Math.floor(p.x)},${Math.floor(p.y)},${Math.floor(p.z)}`
    if (!this.chestStores.has(key)) this.chestStores.set(key, [])
    const store = this.chestStores.get(key)
    const self = this
    let closed = false
    const win = {
      get closed () { return closed },
      items: () => store.filter(i => i.count > 0).map(i => ({ ...i })),
      containerItems: () => store.filter(i => i.count > 0).map(i => ({ ...i })),
      async deposit (itemType, _meta, amount) {
        let left = amount
        for (const invIt of self.items) {
          if (left <= 0) break
          const id = invIt.type ?? (mcData.itemsByName[invIt.name] && mcData.itemsByName[invIt.name].id)
          if (invIt.count > 0 && (id === itemType || invIt.name === itemType)) {
            const take = Math.min(left, invIt.count)
            invIt.count -= take
            left -= take
            const ex = store.find(s => s.name === invIt.name)
            if (ex) ex.count += take
            else store.push({ name: invIt.name, type: id, count: take })
          }
        }
        self.items = self.items.filter(i => i && i.count > 0)
      },
      async withdraw (itemType, _meta, amount) {
        let left = amount
        for (const stIt of store) {
          if (left <= 0) break
          if (stIt.count > 0 && (stIt.type === itemType || stIt.name === itemType)) {
            const take = Math.min(left, stIt.count)
            stIt.count -= take
            left -= take
            self.give(stIt.name, take)
          }
        }
      },
      close () {
        closed = true
        if (self.currentWindow === win) self.currentWindow = null
      }
    }
    this.currentWindow = win
    return win
  }
}

async function run () {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-mc-int-'))
  const memoryFile = path.join(tmpDir, 'world.json')

  const fw = new FakeWorld((x, y, z) => {
    if (y < 0) return 'stone'
    if (y === 0) return 'grass_block'
    return 'air'
  })

  // Посадим натуральный дуб рядом с Пур: ствол + листва (чтобы fellTree распознал живое дерево и пересадил саженец!)
  fw.put(3, 1, 0, 'oak_log')
  fw.put(3, 2, 0, 'oak_log')
  fw.put(3, 3, 0, 'oak_log')
  for (let dx = -1; dx <= 1; dx++) {
    for (let dz = -1; dz <= 1; dz++) {
      fw.put(3 + dx, 4, dz, 'oak_leaves')
    }
  }

  const bot = new IntegrationBot(fw, [0, 1, 0])
  bot.putChest(-3, 1, 0, [
    { name: 'iron_ingot', count: 6 },
    { name: 'cooked_beef', count: 4 }
  ])
  bot.give('oak_sapling', 2)
  bot.give('torch', 16)

  // Поставим владельца в 6 метрах от бота
  const ownerEnt = {
    id: 77,
    username: '-_Sniper-_',
    type: 'player',
    name: 'player',
    isValid: true,
    position: new Vec3(0.5, 1, 6.5)
  }
  bot.players['-_Sniper-_'] = { username: '-_Sniper-_', entity: ownerEnt }
  bot.entities[77] = ownerEnt

  // Тикер физики + головы для живой работы nav.goto и плавного взгляда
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

  let mods
  try {
    // 1. Сквозная загрузка всех модулей через loadAll
    mods = loadAll({ bot, cfg, bus, log: () => {}, bridge, fastMode: true })
    bridge.attachBot(bot, bus, mods)

    const expectedMods = ['nav', 'agency', 'survival', 'combat', 'skills', 'commands', 'explore', 'attention', 'loiter', 'fidget', 'posture', 'ownerchat', 'state']
    for (const mName of expectedMods) {
      assert.ok(mods.has(mName), `модуль ${mName} должен быть загружен в loadAll`)
    }
    const skills = mods.get('skills').api
    assert.strictEqual(typeof skills.gatherResource, 'function')
    assert.strictEqual(typeof skills.achieveItem, 'function')
    assert.strictEqual(typeof skills.depositItems, 'function')
    assert.strictEqual(typeof skills.withdrawItems, 'function')
    assert.strictEqual(skills.resolveItem('железная кирка').id, 'iron_pickaxe')
    console.log('ok   loadAll + skills wiring (все модули и навыки связаны)')

    // 2. Разделение обычного чата и локальных команд (без дублей и самоответов)
    wsOut.length = 0
    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> привет пур, как настроение?')
    await sleep(40)
    assert.strictEqual(wsOut.filter(p => p.type === 'chat').length, 1, 'обычная реплика уходит в Python Core')
    assert.strictEqual(bot.chats.length, 0, 'commands.js не отвечает на обычный разговорный чат')

    wsOut.length = 0
    bot.emit('messagestr', '<Pur> я сама сказала')
    await sleep(30)
    assert.strictEqual(wsOut.length, 0, 'эхо собственных сообщений игнорируется')
    assert.strictEqual(isLocalCommand('наруби дерева, потом сделай кирку'), true)
    assert.strictEqual(isLocalCommand('пур, пойдём за мной, посмотрим пещеру'), false)
    console.log('ok   разделение чата и локальных команд (без дублей и самоэха)')

    // 3. Составная русская команда через «потом»: «наруби дерева 3, потом сделай деревянную кирку»
    wsOut.length = 0
    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> наруби дерева 3, потом сделай деревянную кирку')
    const craftedPick = await waitUntil(() => bot.countOf('wooden_pickaxe') >= 1, 6000)
    assert.ok(craftedPick, 'цепочка «наруби дерева -> сделай деревянную кирку» должна скрафтить кирку: ' + JSON.stringify({ items: bot.items, chats: bot.chats }))
    assert.strictEqual(wsOut.filter(p => p.type === 'chat').length, 0, 'локальная цепочка команд не дублируется в Core')
    assert.strictEqual(fw.block(3, 1, 0).name, 'oak_sapling', 'после рубки дерева на пне должен быть посажен саженец')
    assert.ok(bot.chats.some(c => c.includes('нарубила') && c === c.toLowerCase()), 'живой ответ о рубке в нижнем регистре')
    assert.ok(bot.chats.some(c => c.includes('деревянная кирка') || c.includes('сделала')), 'живой ответ о крафте кирки')
    console.log('ok   русская цепочка «потом» (рубка дуба + посадка саженца + крафт кирки с верстаком)')

    // 4. Точки памяти, статус, инвентарь, передача предмета хозяину («дай факелы 4» + «ещё»)
    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> запомни базу')
    await waitUntil(() => bot.chats.some(c => c.includes('база')), 1500)
    const savedBase = bot.pur.memory.getPlace('дом') // алиас дом <-> база
    assert.ok(savedBase, 'точка «база» должна находиться по алиасу «дом»')

    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> инвентарь')
    await waitUntil(() => bot.chats.some(c => c.includes('у меня:')), 1500)

    bot.chats.length = 0
    bot.emit('messagestr', '<-_Sniper-_> статус')
    await waitUntil(() => bot.chats.some(c => c.includes('хп 20/20')), 1500)

    bot.tossed.length = 0
    bot.emit('messagestr', '<-_Sniper-_> дай факелы 4')
    const gaveOnce = await waitUntil(() => bot.tossed.reduce((s, t) => s + t.count, 0) === 4, 4000)
    assert.ok(gaveOnce, 'Пур должна подойти к хозяину и скинуть 4 факела')
    assert.ok(bot.tossed[0].atPos.distanceTo(ownerEnt.position) <= 2.6, 'передача предмета происходит вблизи хозяина (<= 2.6м)')

    bot.emit('messagestr', '<-_Sniper-_> ещё')
    const gaveTwice = await waitUntil(() => bot.tossed.reduce((s, t) => s + t.count, 0) === 8, 4000)
    assert.ok(gaveTwice, 'команда «ещё» должна повторить предыдущую команду и скинуть ещё 4 факела')
    console.log('ok   места, инвентарь, статус, передача предмета вблизи хозяина и повтор «ещё»')

    // 5. Режим explore записывает осмотренный сундук в WorldMemory, уступает agency, а сундучные команды забирают вещи
    bot.emit('messagestr', '<-_Sniper-_> гуляй 20')
    for (let i = 0; i < 15; i++) bot.emit('physicsTick')
    const chestRemembered = await waitUntil(() => bot.pur.memory.findChestsWithItem('iron_ingot').length > 0, 4000)
    assert.ok(chestRemembered, 'explore должен записать содержимое осмотренного сундука в WorldMemory')
    assert.strictEqual(bot.currentWindow, null, 'окно сундука гарантированно закрыто после осмотра')

    // Перехват задачи через agency ставит explore на паузу, а «стой» выключает режим
    let preemptRan = false
    await bot.pur.agency.run({
      id: 'test:reflex_check',
      name: 'проверка перехвата',
      priority: 100,
      fn: async (act) => {
        preemptRan = true
        await act.sleep(20)
      }
    })
    assert.strictEqual(preemptRan, true)
    bot.emit('messagestr', '<-_Sniper-_> стой')
    await sleep(30)
    assert.strictEqual(mods.get('explore').api.isActive(), false, 'режим explore остановлен командой «стой»')

    // Забираем железные слитки из запомненного сундука командой чата
    bot.emit('messagestr', '<-_Sniper-_> возьми из сундука железный слиток 3')
    const gotIron = await waitUntil(() => bot.countOf('iron_ingot') >= 3, 4000)
    assert.ok(gotIron, 'команда «возьми из сундука» должна забрать 3 iron_ingot')
    assert.strictEqual(bot.currentWindow, null, 'окно сундука закрыто после withdrawItems')
    const remChests = bot.pur.memory.findChestsWithItem('iron_ingot')
    assert.strictEqual(remChests[0].matchCount, 3, 'память сундука обновлена до остатка 3 iron_ingot')
    console.log('ok   explore -> запись сундука в память + перехват agency + забор из сундука')

    // 6. Исполнение core_command от ядра + телеметрия snapshot() + анти-спам pur_event + «отмена»
    wsOut.length = 0
    bridge.handleIncoming({ type: 'command', cmd: 'set_place', place: 'шахта' })
    await sleep(30)
    assert.ok(bot.pur.memory.getPlace('шахта'), 'core_command set_place сохранил точку «шахта»')

    bridge.handleIncoming({ type: 'command', cmd: 'make', item: 'stick', count: 4 })
    const gotTaskDoneEv = await waitUntil(() => wsOut.some(p => p.type === 'event' && p.kind === 'task_done' && p.cmd === 'make'), 4000)
    assert.ok(gotTaskDoneEv, 'core_command make выполнил крафт и отправил pur_event task_done в мост')

    // Анти-спам событий моста
    wsOut.length = 0
    bot.emit('pur_event', { kind: 'low_hp', health: 5 })
    bot.emit('pur_event', { kind: 'low_hp', health: 4 })
    assert.strictEqual(wsOut.filter(p => p.type === 'event' && p.kind === 'low_hp').length, 1, 'повторный low_hp внутри кулдауна подавлен мостом')

    // Проверка «отмена» на долгой задаче
    let cancelledCaught = false
    const longPromise = bot.pur.agency.run({
      id: 'test:long_job',
      name: 'долгая работа',
      priority: 50,
      fn: async (act) => {
        try {
          await act.sleep(5000)
        } catch (e) {
          if (e && e.cancelled) cancelledCaught = true
          throw e
        }
      }
    }).catch(() => {})
    await sleep(25)
    bot.emit('messagestr', '<-_Sniper-_> отмена')
    await longPromise
    assert.strictEqual(cancelledCaught, true, 'команда «отмена» мгновенно прерывает активную задачу agency')

    // Телеметрия CoreBridge и 1-в-1 соответствие списков команд с Python
    const snap = bridge.snapshot()
    for (const key of ['health', 'food', 'pos', 'dimension', 'isNight', 'weather', 'mode', 'task', 'equipped', 'inventory', 'threats', 'places', 'recoverableDeath']) {
      assert.ok(key in snap, `поле ${key} должно присутствовать в bridge.snapshot()`)
    }
    assert.ok(snap.places.includes('база') && snap.places.includes('шахта'), 'места попали в телеметрию моста')
    assert.strictEqual(ALLOWED_CORE_CMDS.size, 23, 'все 23 команды ядра поддерживаются в commands.js')
    assert.strictEqual(bot.lookAtCalled, 0, 'ни один модуль не вызвал мгновенный bot.lookAt')
    console.log('ok   core_command, телеметрия CoreBridge, кулдаун pur_event, отмена задач и 0 вызовов bot.lookAt')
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
