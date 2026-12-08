'use strict'

const assert = require('assert')
const fs = require('fs')
const os = require('os')
const path = require('path')
const EventEmitter = require('events')
const { Vec3 } = require('vec3')
const mcData = require('minecraft-data')('1.21.1')

const { Nav } = require('../src/nav')
const sight = require('../src/interact/sight')
const hands = require('../src/interact/hands')
const { createActions } = require('../src/interact/actions')
const interactMod = require('../src/modules/interact')
const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')

class InteractTestBot extends FakeBot {
  constructor (fw, start) {
    super(fw, start)
    this.setMaxListeners(32)
    this.username = 'Pur'
    this.players = {}
    this.entities = {}
    this.chats = []
    this.lookAtCalled = 0
    this.swings = 0
    this.digPackets = []
    this.placeOpts = []
    this.quickBarSlot = 0
    this.quickBarHistory = []
    this.moveSlotCalls = []
    this._slots = new Array(46).fill(null)

    this._client = {
      write: (name, payload) => {
        if (name === 'block_dig') {
          this.digPackets.push({ ...payload, location: payload.location.clone ? payload.location.clone() : payload.location })
          const p = payload.location
          const oldB = this.fw.block(p.x, p.y, p.z)
          const instant = payload.status === 0 && this.digTime(oldB) === 0
          if (payload.status === 2 || instant) {
            this.fw.put(p.x, p.y, p.z, 'air')
            const newB = this.fw.block(p.x, p.y, p.z)
            this.emit(`blockUpdate:${p}`, oldB, newB)
          }
        }
      }
    }
  }

  get inventory () {
    return {
      slots: this._slots,
      items: () => this._slots.slice(9, 45).filter(i => i && i.count > 0)
    }
  }

  giveSlot (slot, name, count = 1, extra = {}) {
    const info = mcData.itemsByName[name]
    const it = {
      name,
      type: info ? info.id : undefined,
      count,
      slot,
      maxDurability: info?.maxDurability,
      ...extra
    }
    this._slots[slot] = it
    if (slot === 36 + this.quickBarSlot) this.heldItem = it
    return it
  }

  setQuickBarSlot (idx) {
    this.quickBarSlot = idx
    this.quickBarHistory.push(idx)
    this.heldItem = this._slots[36 + idx] || null
  }

  async moveSlotItem (from, to) {
    this.moveSlotCalls.push([from, to])
    const item = this._slots[from]
    this._slots[from] = this._slots[to] || null
    if (this._slots[from]) this._slots[from].slot = from
    this._slots[to] = item
    if (item) item.slot = to
    this.heldItem = this._slots[36 + this.quickBarSlot] || null
  }

  lookAt () {
    this.lookAtCalled++
    throw new Error('Запрещён мгновенный bot.lookAt!')
  }

  swingArm () {
    this.swings++
  }

  digTime (block) {
    if (!block || block.name === 'air') return 0
    if (block.name === 'short_grass' || block.name === 'torch') return 0
    if (block.name === 'stone' || block.name === 'iron_ore') return 120
    return 80
  }

  _placeBlockWithOptions (ref, face, opts = {}) {
    this.placeOpts.push({ refName: ref.name, face: face.clone(), delta: opts.delta, sneak: Boolean(this.controls.sneak) })
    const p = ref.position.plus(face)
    const cur = this.fw.block(p.x, p.y, p.z)
    const item = this.heldItem
    if (!item || item.count <= 0) return Promise.reject(new Error('must be holding an item to place'))
    if (!['air', 'water', 'cave_air'].includes(cur.name)) return Promise.reject(new Error('занято: ' + cur.name))
    const e = this.entity.position
    const hit = e.x + 0.3 > p.x && e.x - 0.3 < p.x + 1 && e.z + 0.3 > p.z && e.z - 0.3 < p.z + 1 && e.y + 1.8 > p.y && e.y < p.y + 1
    if (hit) return Promise.reject(new Error('мешает тело'))
    if (e.offset(0, 1.62, 0).distanceTo(p.offset(0.5, 0.5, 0.5)) > 4.5) return Promise.reject(new Error('далеко'))
    this.fw.put(p.x, p.y, p.z, item.name)
    item.count--
    if (item.count <= 0 && item.slot != null) {
      this._slots[item.slot] = null
      this.heldItem = null
    }
    return Promise.resolve()
  }

  chat (m) {
    this.chats.push(String(m))
  }
}

function makeHarness (fw, start, tmpCasesDir) {
  const bot = new InteractTestBot(fw, start)
  const bus = new EventEmitter()
  const nav = new Nav(bot, { log: () => {} })
  const timer = setInterval(() => bot.step(), 15)
  const ctx = { bot, cfg: { owner: 'Owner', fastMode: true }, bus, log: () => {}, nav, casesDir: tmpCasesDir, fastMode: true }
  const actions = createActions(ctx)
  return {
    bot,
    bus,
    nav,
    actions,
    stop () {
      clearInterval(timer)
      actions.cancel('test_done')
      nav.stop()
      bot.removeListener('physicsTick', nav.onTick)
      bot.removeListener('physicsTick', nav.onTrailTick)
    }
  }
}

async function run () {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pur-interact-'))

  try {
    // 1. Баг из плейтеста: блок под верстаком в сплошном полу -> НЕ должен ломаться!
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(2, 1, 0, 'crafting_table') // закрывает (2, 0, 0) сверху; боковые грани (2,0,0) закрыты полом y=0
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        h.bot.giveSlot(36, 'iron_pickaxe', 1)
        const res = await h.actions.digBlock(new Vec3(2, 0, 0), { fast: true })
        assert.strictEqual(res.ok, false, 'блок под верстаком в полу не должен ломаться')
        assert.strictEqual(res.reason, 'occluded', 'причина должна быть occluded: ' + JSON.stringify(res))
        assert.strictEqual(fw.block(2, 0, 0).name, 'stone', 'сам блок под верстаком должен остаться целым')
        assert.strictEqual(h.bot.digPackets.length, 0, 'нельзя слать ни одного пакета block_dig при отсутствии видимости')
        const files = fs.readdirSync(tmpDir).filter(f => f.endsWith('.json'))
        assert.ok(files.length >= 1, 'отказ occluded должен сохранять снимок кейса')
        // Реплей сохранённого снимка
        const snap = JSON.parse(fs.readFileSync(path.join(tmpDir, files[0]), 'utf8'))
        const rf = new FakeWorld(() => 'air')
        for (const [dx, dy, dz, name] of snap.blocks) rf.put(snap.center[0] + dx, snap.center[1] + dy, snap.center[2] + dz, name)
        const rb = new InteractTestBot(rf, [snap.botPos[0] - 0.5, snap.botPos[1], snap.botPos[2] - 0.5])
        const rVis = sight.findVisibleFace(rb, new Vec3(...snap.targetPos))
        assert.strictEqual(rVis.visible, false, 'реплей снимка должен воспроизводить невидимость')
        assert.strictEqual(h.bot.lookAtCalled, 0)
      } finally {
        h.stop()
      }
      console.log('ok   блок под верстаком в полу -> отказ occluded + снимок кейса')
    }

    // 2. Блок под верстаком на возвышении -> бот обходит и ломает через открытую боковую грань (faceId !== 1)
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(3, 1, 0, 'dirt') // цель на y=1
      fw.put(3, 2, 0, 'crafting_table') // верстак сверху закрывает верхнюю грань
      fw.put(2, 1, 0, 'cobblestone') // спереди закрыто
      fw.put(3, 1, 1, 'cobblestone') // с юга закрыто
      fw.put(3, 1, -1, 'cobblestone') // с севера закрыто — открыта только восточная грань (x=4)!
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        const res = await h.actions.digBlock(new Vec3(3, 1, 0), { fast: true, collectDrops: false })
        assert.strictEqual(res.ok, true, 'бот должен обойти к открытой боковой грани: ' + JSON.stringify(res))
        assert.strictEqual(fw.block(3, 1, 0).name, 'air')
        assert.strictEqual(res.faceId, 5, 'должен ломать именно в восточную грань (faceId=5), не верх (1)')
        assert.strictEqual(fw.block(3, 2, 0).name, 'crafting_table', 'верстак сверху должен остаться целым')
        assert.strictEqual(h.bot.lookAtCalled, 0)
      } finally {
        h.stop()
      }
      console.log('ok   обход к видимой боковой грани под верстаком (faceId=5)')
    }

    // 3. Мягкая трава перед целевым блоком (единственный обзор через траву) -> сначала сбивает траву, потом ломает цель
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(2, 2, 0, 'short_grass')
      fw.put(3, 2, 0, 'dirt')
      fw.put(3, 1, 0, 'stone')
      fw.put(2, 1, 0, 'stone')
      fw.put(3, 2, 1, 'stone')
      fw.put(3, 2, -1, 'stone')
      fw.put(4, 2, 0, 'stone')
      fw.put(3, 3, 0, 'stone')
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        const res = await h.actions.digBlock(new Vec3(3, 2, 0), { fast: true, collectDrops: false })
        assert.strictEqual(res.ok, true, 'после сбития травы должен сломать целевой блок: ' + JSON.stringify(res))
        assert.strictEqual(fw.block(2, 2, 0).name, 'air', 'трава должна быть сбита')
        assert.strictEqual(fw.block(3, 2, 0).name, 'air', 'целевой блок должен быть сломан')
      } finally {
        h.stop()
      }
      console.log('ok   мягкая трава перед блоком сбивается, потом ломается цель')
    }

    // 4. Перекрытие луча взгляда прямо посреди копания -> мгновенный block_dig status:1
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(2, 2, 0, 'stone')
      fw.put(2, 1, 0, 'stone')
      fw.put(2, 3, 0, 'stone')
      fw.put(2, 2, 1, 'stone')
      fw.put(2, 2, -1, 'stone')
      fw.put(3, 2, 0, 'stone')
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        h.bot.giveSlot(36, 'iron_pickaxe', 1)
        h.bot.digTime = () => 600
        let placedBlocker = false
        const origWrite = h.bot._client.write
        h.bot._client.write = (name, payload) => {
          origWrite(name, payload)
          if (name === 'block_dig' && payload.status === 0 && !placedBlocker) {
            placedBlocker = true
            setTimeout(() => fw.put(1, 2, 0, 'cobblestone'), 35)
          }
        }
        const res = await h.actions.digBlock(new Vec3(2, 2, 0), { fast: false, collectDrops: false })
        assert.strictEqual(res.ok, false, 'копание должно прерваться при перекрытии луча')
        assert.ok(res.reason === 'lost_sight' || res.reason === 'occluded', 'причина должна быть lost_sight/occluded: ' + res.reason)
        assert.ok(h.bot.digPackets.some(p => p.status === 1), 'должен отправить отмену block_dig status=1')
        assert.strictEqual(fw.block(2, 2, 0).name, 'stone', 'заслонённый блок не должен доломаться')
      } finally {
        h.stop()
      }
      console.log('ok   ежетиковый raycast прерывает копание при перекрытии луча (status=1)')
    }

    // 5. Живые руки: прокрутка колёсиком, быстрый хоткей, остановка для рюкзака, прочность <= 2, missing_tool
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        const sword = h.bot.giveSlot(36, 'iron_sword', 1)
        const torch = h.bot.giveSlot(38, 'torch', 8) // слот 2 (шаг +2 -> прокрутка 1 -> 2)
        const apple = h.bot.giveSlot(42, 'apple', 4) // слот 6 (далеко -> прямой хоткей)
        const pickBp = h.bot.giveSlot(15, 'diamond_pickaxe', 1) // рюкзак!

        h.bot.quickBarHistory.length = 0
        await hands.equipItemHuman({ bot: h.bot, nav: h.nav, fastMode: true }, torch)
        assert.deepStrictEqual(h.bot.quickBarHistory, [1, 2], 'соседний слот должен крутиться колёсиком по 1 слоту')

        h.bot.quickBarHistory.length = 0
        await hands.equipItemHuman({ bot: h.bot, nav: h.nav, fastMode: true }, apple)
        assert.deepStrictEqual(h.bot.quickBarHistory, [6], 'дальний слот хотбара берётся напрямую хоткеем')

        let stopped = false
        const fakeNavMoving = { moving: true, stop: () => { stopped = true }, head: h.nav.head }
        const bpRes = await hands.equipItemHuman({ bot: h.bot, nav: fakeNavMoving, fastMode: true }, pickBp)
        assert.strictEqual(bpRes.method, 'backpack')
        assert.strictEqual(stopped, true, 'при доставании из рюкзака бот должен остановиться')
        assert.strictEqual(h.bot.moveSlotCalls.length, 1, 'должен переложить предмет из рюкзака в хотбар')

        // Защита прочности <= 2 (через durabilityUsed и через 1.21.1 components)
        const fragA = { name: 'iron_pickaxe', type: mcData.itemsByName.iron_pickaxe.id, count: 1, maxDurability: 250, durabilityUsed: 248 }
        const fragB = { name: 'diamond_pickaxe', type: mcData.itemsByName.diamond_pickaxe.id, count: 1, components: [{ type: 'damage', data: 1560 }] }
        assert.strictEqual(hands.isNearBreak(fragA, mcData, 2), true, 'durabilityUsed=248/250 -> <=2')
        assert.strictEqual(hands.isNearBreak(fragB, mcData, 2), true, '1.21.1 components damage=1560/1561 -> <=2')

        // Проверка missing_tool для железной руды с деревянной киркой
        const bareBot = new InteractTestBot(fw, [0, 1, 0])
        bareBot.giveSlot(36, 'wooden_pickaxe', 1)
        const oreRes = hands.selectBestToolFor(bareBot, { name: 'iron_ore' }, mcData, 2)
        assert.strictEqual(oreRes.ok, false)
        assert.strictEqual(oreRes.reason, 'missing_tool')
        assert.strictEqual(oreRes.missingTier, 'stone_pickaxe')
        assert.ok(sword)
      } finally {
        h.stop()
      }
      console.log('ok   живые руки: колёсико, хоткей, рюкзак со стопом, прочность <= 2 (1.21.1), missing_tool')
    }

    // 6. Установка блока: только видимая грань опоры + sneak у верстака + отход если тело мешает
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(2, 1, 0, 'crafting_table')
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      try {
        h.bot.giveSlot(37, 'cobblestone', 8)
        const res = await h.actions.placeBlock(new Vec3(2, 2, 0), 'cobblestone', { fast: true })
        assert.strictEqual(res.ok, true, 'установка блока на верстак должна пройти: ' + JSON.stringify(res))
        assert.strictEqual(res.sneaked, true, 'на верстак нужно ставить вприсядку')
        assert.strictEqual(h.bot.placeOpts[0].sneak, true, 'во время _placeBlockWithOptions sneak должен быть true')
        assert.strictEqual(h.bot.controls.sneak, false, 'после установки sneak должен отпускаться')
        assert.strictEqual(fw.block(2, 2, 0).name, 'cobblestone')

        // Попытка поставить в ту же клетку, где стоит сам бот -> бот отходит и ставит
        const resSelf = await h.actions.placeBlock(new Vec3(0, 1, 0), 'cobblestone', { fast: true })
        assert.strictEqual(resSelf.ok, true, 'бот должен отойти с клетки и поставить блок: ' + JSON.stringify(resSelf))
        assert.strictEqual(fw.block(0, 1, 0).name, 'cobblestone')
      } finally {
        h.stop()
      }
      console.log('ok   установка на интерактивный блок (sneak) + отход от собственного хитбокса')
    }

    // 7. Прицел владельца (headYaw приоритетнее body yaw + присед 1.27) и команда чата «сломай»
    {
      const fw = new FakeWorld((x, y, z) => (y <= 0 ? 'stone' : 'air'))
      fw.put(3, 2, 0, 'oak_log')
      const h = makeHarness(fw, [0, 1, 0], tmpDir)
      const mod = interactMod.init({ bot: h.bot, cfg: { owner: 'Owner', fastMode: true }, bus: h.bus, log: () => {}, nav: h.nav, casesDir: tmpDir })
      try {
        // Владелец стоит в (1, 1, 0), тело смотрит на юг (yaw=0), но голова (headYaw=-PI/2) смотрит на +X (oak_log в 3,2,0)
        const ownerEnt = {
          isValid: true,
          position: new Vec3(1.5, 1, 0.5),
          yaw: 0,
          headYaw: -Math.PI / 2,
          pitch: 0,
          crouching: true
        }
        h.bot.players.Owner = { username: 'Owner', entity: ownerEnt }
        const hit = sight.ownerLookTarget(h.bot, ownerEnt, 8.0)
        assert.ok(hit && hit.pos.equals(new Vec3(3, 2, 0)), 'ownerLookTarget должен учитывать headYaw и присед 1.27: ' + JSON.stringify(hit?.pos))

        h.bus.emit('owner_message', { text: 'сломай', from: 'Owner' })
        await new Promise(r => setTimeout(r, 350))
        assert.strictEqual(fw.block(3, 2, 0).name, 'air', 'команда «сломай» по прицелу владельца должна сломать oak_log')
        assert.strictEqual(h.bot.lookAtCalled, 0, 'за весь тест ноль мгновенных bot.lookAt')
      } finally {
        mod.stop()
        h.stop()
      }
      console.log('ok   ownerLookTarget (headYaw + присед) + чат-команда «сломай»')
    }

    console.log('ALL LAYER 1 INTERACT TESTS PASSED')
  } finally {
    try { fs.rmSync(tmpDir, { recursive: true, force: true }) } catch (_) {}
  }
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
