'use strict'

const assert = require('assert')
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')

const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')
const { Head } = require('../src/nav/head')

const names = require('../src/skills/names')
const craft = require('../src/skills/craft')
const smelt = require('../src/skills/smelt')
const planner = require('../src/skills/planner')

const mc = minecraftData('1.21.1')

function makeFlatWorld (size = 8) {
  const fw = new FakeWorld()
  for (let x = -size; x <= size; x++) {
    for (let z = -size; z <= size; z++) {
      fw.put(x, 0, z, 'stone')
    }
  }
  return fw
}

function makeBotAndCtx (startItems = [], worldSetup = null, opts = {}) {
  const fw = makeFlatWorld(8)
  if (worldSetup) worldSetup(fw)
  const bot = new FakeBot(fw, [0, 1, 0])
  for (const [name, count] of startItems) {
    const id = mc.itemsByName[name]?.id
    bot.items.push({ name, type: id, count })
  }

  // Найти блоки в FakeWorld
  bot.findBlocks = ({ matching, maxDistance = 16, count = 16 }) => {
    const out = []
    const me = bot.entity.position.floored()
    const r = Math.min(16, Math.ceil(maxDistance))
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -3; dy <= 3; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          const p = me.offset(dx, dy, dz)
          if (p.distanceTo(bot.entity.position) > maxDistance) continue
          const b = bot.blockAt(p)
          if (b && matching(b)) out.push(p)
        }
      }
    }
    return out.slice(0, count)
  }
  bot.findBlock = (o) => {
    const ps = bot.findBlocks({ ...o, count: 1 })
    return ps.length ? bot.blockAt(ps[0]) : null
  }
  bot.placeBlock = (ref, face) => bot._placeBlockWithOptions(ref, face)
  bot.dig = async (blk) => {
    const p = blk.position
    fw.put(p.x, p.y, p.z, 'air')
    const existing = bot.items.find(i => i.name === blk.name)
    if (existing) existing.count += 1
    else bot.items.push({ name: blk.name, type: mc.itemsByName[blk.name]?.id, count: 1 })
  }

  const head = new Head(bot)
  const headHolds = []
  const origHold = head.hold.bind(head)
  head.hold = (sec) => { headHolds.push(sec); return origHold(sec) }

  const nav = {
    head,
    moving: false,
    gotoCalls: [],
    goto: async (goal) => {
      nav.gotoCalls.push(goal)
      bot.entity.position = new Vec3(goal.x + 0.5, 1, goal.z + 0.5)
    },
    stop: () => {}
  }

  // Реалистичный мок печки поверх FakeBot инвентаря
  const furnaceWindows = []
  bot.openFurnace = async (block) => {
    let closed = false
    const slots = { input: null, fuel: null, output: null }
    let fuelLeft = 0
    let progress = 0

    const takeFromBot = (itemId, count) => {
      const name = mc.items[itemId]?.name
      let rem = count
      for (const it of bot.items) {
        if (rem <= 0) break
        if ((it.type === itemId || it.name === name) && it.count > 0) {
          const t = Math.min(rem, it.count)
          it.count -= t
          rem -= t
        }
      }
      bot.items = bot.items.filter(i => i.count > 0)
      return count - rem
    }

    const giveToBot = (name, count) => {
      if (count <= 0) return
      const ex = bot.items.find(i => i.name === name)
      if (ex) ex.count += count
      else bot.items.push({ name, type: mc.itemsByName[name]?.id, count })
    }

    const stepSmelt = () => {
      if (closed || opts.freezeFurnace) return
      if (!slots.input || slots.input.count <= 0) return
      const rec = smelt.SMELT_BY_INPUT.get(slots.input.name)
      if (!rec) return
      if (fuelLeft <= 0) {
        if (!slots.fuel || slots.fuel.count <= 0) return
        const fSpec = smelt.selectBestFuel([slots.fuel], 1)
        const gain = fSpec ? fSpec.smeltsPerItem : 1
        slots.fuel.count -= 1
        if (slots.fuel.count <= 0) slots.fuel = null
        fuelLeft += gain
      }
      progress += 0.5
      if (progress >= 1) {
        progress = 0
        fuelLeft = Math.max(0, fuelLeft - 1)
        slots.input.count -= 1
        if (slots.input.count <= 0) slots.input = null
        if (!slots.output) slots.output = { name: rec.output, count: 1 }
        else slots.output.count += 1
      }
    }

    const win = {
      type: `minecraft:${block.name}`,
      get closed () { return closed },
      get fuel () { return fuelLeft },
      get progress () { return progress },
      inputItem: () => slots.input,
      fuelItem: () => slots.fuel,
      outputItem: () => slots.output,
      putInput: async (itemId, _meta, count) => {
        const name = mc.items[itemId].name
        const got = takeFromBot(itemId, count)
        if (!slots.input) slots.input = { name, count: got }
        else slots.input.count += got
      },
      putFuel: async (itemId, _meta, count) => {
        const name = mc.items[itemId].name
        const got = takeFromBot(itemId, count)
        if (!slots.fuel) slots.fuel = { name, count: got }
        else slots.fuel.count += got
      },
      takeOutput: async () => {
        const out = slots.output
        slots.output = null
        if (out) giveToBot(out.name, out.count)
        return out
      },
      takeInput: async () => {
        const inp = slots.input
        slots.input = null
        if (inp) giveToBot(inp.name, inp.count)
        return inp
      },
      close: () => { closed = true },
      _tick: stepSmelt
    }
    furnaceWindows.push(win)
    bot.currentWindow = win
    return win
  }

  const ctx = {
    bot,
    nav,
    fastMode: opts.fastMode !== false,
    log: () => {},
    _headHolds: headHolds,
    _furnaceWindows: furnaceWindows
  }

  const act = {
    cancelled: () => Boolean(act._cancelled),
    check () {
      if (this._cancelled) {
        const err = new Error('Task cancelled')
        err.cancelled = true
        throw err
      }
    },
    async sleep (ms) {
      this.check()
      for (const w of furnaceWindows) w._tick()
      if (ms > 0 && !ctx.fastMode) {
        await new Promise(r => setTimeout(r, ms))
      }
      this.check()
    },
    setDetail: () => {}
  }

  return { fw, bot, ctx, act }
}

function invCount (bot, itemName) {
  return bot.inventory.items()
    .filter(i => i.name === itemName)
    .reduce((acc, i) => acc + i.count, 0)
}

async function testNamesLexicon () {
  // 1. Все ID в RU_NAMES, DIRECT_ITEM_ALIASES, списках вариантов и MOB_DEFS обязаны существовать в minecraft-data('1.21.1')
  for (const key of Object.keys(names.RU_NAMES)) {
    assert.ok(mc.itemsByName[key], `RU_NAMES содержит несуществующий в 1.21.1 ID: ${key}`)
  }
  for (const [alias, entry] of names.DIRECT_ITEM_ALIASES.entries()) {
    assert.ok(mc.itemsByName[entry.id], `Алиас "${alias}" указывает на несуществующий ID: ${entry.id}`)
    if (entry.opts?.items) {
      for (const sub of entry.opts.items) {
        assert.ok(mc.itemsByName[sub], `Под-элемент "${sub}" алиаса "${alias}" не существует в 1.21.1`)
      }
    }
  }
  for (const list of [
    names.LOG_ITEMS, names.PLANKS_ITEMS, names.BOAT_ITEMS,
    names.DOOR_ITEMS, names.WOOL_ITEMS, names.BED_ITEMS,
    names.STONE_TOOL_MATERIALS, names.FOOD_ITEMS
  ]) {
    assert.ok(list.length > 0)
    for (const id of list) {
      assert.ok(mc.itemsByName[id], `Список категорий содержит невалидный 1.21.1 ID: ${id}`)
    }
  }
  for (const mob of names.MOB_DEFS) {
    assert.ok(mc.entitiesByName[mob.id], `MOB_DEFS содержит невалидный 1.21.1 entity ID: ${mob.id}`)
  }

  // 2. Разбор русских падежей, сленга и композиций
  const cases = [
    ['дерево', 'oak_log'],
    ['бревно', 'oak_log'],
    ['дуб', 'oak_log'],
    ['березовое бревно', 'birch_log'],
    ['доски', 'oak_planks'],
    ['палки', 'stick'],
    ['булыжник', 'cobblestone'],
    ['камень', 'cobblestone'],
    ['уголь', 'coal'],
    ['железо', 'iron_ingot'],
    ['железный слиток', 'iron_ingot'],
    ['сырое железо', 'raw_iron'],
    ['медь', 'copper_ingot'],
    ['золото', 'gold_ingot'],
    ['алмазы', 'diamond'],
    ['кремень', 'flint'],
    ['нитки', 'string'],
    ['паутина', 'string'],
    ['перья', 'feather'],
    ['кожа', 'leather'],
    ['шерсть', 'white_wool'],
    ['верстак', 'crafting_table'],
    ['печка', 'furnace'],
    ['печь', 'furnace'],
    ['коптильня', 'smoker'],
    ['сундук', 'chest'],
    ['кровать', 'white_bed'],
    ['факелы', 'torch'],
    ['щит', 'shield'],
    ['ведро', 'bucket'],
    ['ведро воды', 'water_bucket'],
    ['лук', 'bow'],
    ['стрелы', 'arrow'],
    ['ножницы', 'shears'],
    ['зажигалка', 'flint_and_steel'],
    ['лодка', 'oak_boat'],
    ['хлеб', 'bread'],
    ['мясо', 'cooked_beef'],
    ['стейк', 'cooked_beef'],
    ['еда', 'cooked_beef'],
    ['деревянную кирку', 'wooden_pickaxe'],
    ['каменный топор', 'stone_axe'],
    ['железную кирку', 'iron_pickaxe'],
    ['золотой меч', 'golden_sword'],
    ['алмазную лопату', 'diamond_shovel'],
    ['железная мотыга', 'iron_hoe'],
    ['железный шлем', 'iron_helmet'],
    ['алмазный нагрудник', 'diamond_chestplate'],
    ['кожаные поножи', 'leather_leggings'],
    ['золотые ботинки', 'golden_boots'],
    ['iron_pickaxe', 'iron_pickaxe']
  ]

  for (const [q, expectedId] of cases) {
    const res = names.resolveItem(q, mc)
    assert.ok(res, `Не удалось распознать предмет "${q}"`)
    assert.strictEqual(res.id, expectedId, `Ожидался ${expectedId} для "${q}", получено ${res.id}`)
    assert.ok(res.displayRu && res.displayRu.length > 0)
  }

  const fullSet = names.resolveItem('полный сет железной брони', mc)
  assert.strictEqual(fullSet.category, 'armor_set')
  assert.deepStrictEqual(fullSet.items, ['iron_helmet', 'iron_chestplate', 'iron_leggings', 'iron_boots'])

  // 3. Мобы
  const mobCases = [
    ['зомби', 'zombie', true],
    ['скелета', 'skeleton', true],
    ['крипера', 'creeper', true],
    ['паука', 'spider', true],
    ['эндермена', 'enderman', true],
    ['ведьму', 'witch', true],
    ['овцу', 'sheep', false],
    ['корову', 'cow', false],
    ['курицу', 'chicken', false],
    ['свинью', 'pig', false]
  ]
  for (const [q, expectedMob, hostile] of mobCases) {
    const m = names.resolveMob(q, mc)
    assert.ok(m, `Не распознан моб "${q}"`)
    assert.strictEqual(m.id, expectedMob)
    assert.strictEqual(m.hostile, hostile)
  }

  // 4. parseItemAndCount и ruName
  const p1 = names.parseItemAndCount('16 факелов', mc)
  assert.strictEqual(p1.count, 16)
  assert.strictEqual(p1.resolved.id, 'torch')

  const p2 = names.parseItemAndCount('железную кирку', mc)
  assert.strictEqual(p2.count, 1)
  assert.strictEqual(p2.resolved.id, 'iron_pickaxe')

  const p3 = names.parseItemAndCount('факелы 32', mc)
  assert.strictEqual(p3.count, 32)
  assert.strictEqual(p3.resolved.id, 'torch')

  assert.strictEqual(names.ruName('iron_pickaxe', mc), 'железная кирка')
  assert.strictEqual(names.ruName(mc.itemsByName.crafting_table.id, mc), 'верстак')

  console.log('ok   names.js: 1.21.1 IDs, падежи, броня, мобы, parseItemAndCount')
}

async function testCrafting () {
  // 1. 2x2 крафт с взаимозаменяемостью дерева (birch_log -> birch_planks -> stick & crafting_table) без постановки верстака
  {
    const { bot, ctx, act, fw } = makeBotAndCtx([['birch_log', 2]])
    const rPlanks = await craft.craftItem(ctx, act, 'доски', 8)
    assert.strictEqual(rPlanks.ok, true)
    assert.strictEqual(rPlanks.item, 'birch_planks')
    assert.strictEqual(rPlanks.usedTable, false)
    assert.strictEqual(invCount(bot, 'birch_planks'), 8)

    const rSticks = await craft.craftItem(ctx, act, 'stick', 4)
    assert.strictEqual(rSticks.ok, true)
    assert.strictEqual(rSticks.usedTable, false)
    assert.strictEqual(invCount(bot, 'stick'), 4)

    // Убедимся, что ни одного верстака в мире не поставлено
    assert.strictEqual(craft.findNearbyTable(bot, 8), null)
    assert.ok(fw)
  }

  // 2. Смешанные породы досок (2 oak_planks + 2 spruce_planks -> crafting_table)
  {
    const { bot, ctx, act } = makeBotAndCtx([['oak_planks', 2], ['spruce_planks', 2]])
    const rTbl = await craft.craftItem(ctx, act, 'crafting_table', 1)
    assert.strictEqual(rTbl.ok, true)
    assert.strictEqual(invCount(bot, 'crafting_table'), 1)
    assert.strictEqual(invCount(bot, 'oak_planks'), 0)
    assert.strictEqual(invCount(bot, 'spruce_planks'), 0)
  }

  // 3. 3x3 крафт: автоматический крафт + постановка верстака + плавный взгляд + pickupTable
  {
    const { bot, ctx, act } = makeBotAndCtx([['birch_planks', 7], ['stick', 2]])
    const res = await craft.craftItem(ctx, act, 'wooden_pickaxe', 1, { pickupTable: true })
    assert.strictEqual(res.ok, true)
    assert.strictEqual(res.usedTable, true)
    assert.strictEqual(res.placedTable, true)
    assert.strictEqual(invCount(bot, 'wooden_pickaxe'), 1)
    assert.ok(ctx._headHolds.length > 0, 'должен удерживать плавный взгляд head.hold перед работой с верстаком')
    // После pickupTable верстак собран обратно в инвентарь
    assert.strictEqual(craft.findNearbyTable(bot, 8), null)
    assert.strictEqual(invCount(bot, 'crafting_table'), 1)
  }

  // 4. Варианты шерсти и камня: red_wool + jungle_planks -> red_bed, cobbled_deepslate -> stone_pickaxe & furnace
  {
    const { bot, ctx, act } = makeBotAndCtx(
      [['red_wool', 3], ['jungle_planks', 3], ['cobbled_deepslate', 11], ['stick', 2]],
      (fw) => fw.put(2, 1, 0, 'crafting_table')
    )
    const rBed = await craft.craftItem(ctx, act, 'any_bed', 1)
    assert.strictEqual(rBed.ok, true)
    assert.strictEqual(rBed.item, 'red_bed')
    assert.strictEqual(rBed.placedTable, false, 'должен переиспользовать стоящий рядом верстак')
    assert.strictEqual(invCount(bot, 'red_bed'), 1)

    const rPick = await craft.craftItem(ctx, act, 'stone_pickaxe', 1)
    assert.strictEqual(rPick.ok, true)
    assert.strictEqual(invCount(bot, 'stone_pickaxe'), 1)

    const rFur = await craft.craftItem(ctx, act, 'furnace', 1)
    assert.strictEqual(rFur.ok, true)
    assert.strictEqual(invCount(bot, 'furnace'), 1)
  }

  // 5. Человеческая пауза (не 0 мс бурст при выключенном fastMode)
  {
    const { ctx, act } = makeBotAndCtx([['oak_log', 1]], null, { fastMode: false })
    const t0 = Date.now()
    const res = await craft.craftItem(ctx, act, 'oak_planks', 4)
    const elapsed = Date.now() - t0
    assert.strictEqual(res.ok, true)
    assert.ok(elapsed >= 180, `Крафт должен выдерживать человеческую паузу >=200ms, прошло ${elapsed}ms`)
  }

  console.log('ok   craft.js: 2x2, 3x3, варианты дерева/шерсти/камня, авто-верстак, человеческий темп')
}

async function testSmelting () {
  // 1. Все ID в SMELT_RECIPES существуют в 1.21.1
  for (const r of smelt.SMELT_RECIPES) {
    assert.ok(mc.itemsByName[r.output], `Невалидный output плавки: ${r.output}`)
    for (const inp of r.inputs) assert.ok(mc.itemsByName[inp], `Невалидный input плавки: ${inp}`)
    for (const st of r.stations) assert.ok(mc.blocksByName[st], `Невалидный блок печи: ${st}`)
  }

  // 2. Математика топлива и строгий запрет сжигания инструментов, оружия, щитов, кроватей, сундуков
  const forbiddenOnly = [
    { name: 'wooden_pickaxe', count: 1 },
    { name: 'wooden_sword', count: 1 },
    { name: 'shield', count: 1 },
    { name: 'white_bed', count: 1 },
    { name: 'chest', count: 2 },
    { name: 'crafting_table', count: 1 },
    { name: 'oak_boat', count: 1 },
    { name: 'crimson_planks', count: 16 }
  ]
  assert.strictEqual(smelt.selectBestFuel(forbiddenOnly, 2), null, 'Запрещённые предметы никогда не должны сжигаться!')

  const mixedFuel = [
    ...forbiddenOnly,
    { name: 'coal_block', count: 1 },
    { name: 'coal', count: 3 },
    { name: 'oak_planks', count: 8 }
  ]
  const sel12 = smelt.selectBestFuel(mixedFuel, 12)
  assert.strictEqual(sel12.name, 'coal')
  assert.strictEqual(sel12.count, 2)
  assert.strictEqual(sel12.totalSmelts, 16)

  const planksFuel = [{ name: 'birch_planks', count: 6 }]
  const selPlanks = smelt.selectBestFuel(planksFuel, 4)
  assert.strictEqual(selPlanks.name, 'birch_planks')
  assert.strictEqual(selPlanks.count, 3) // 3 * 1.5 = 4.5 >= 4

  // 3. Живая плавка с autoFurnace (крафт + установка печки из 8 булыжника)
  {
    const { bot, ctx, act } = makeBotAndCtx(
      [['raw_iron', 3], ['coal', 1], ['cobblestone', 8]],
      (fw) => fw.put(2, 1, 0, 'crafting_table')
    )
    const res = await smelt.smeltItem(ctx, act, 'iron_ingot', 3, { autoFurnace: true })
    assert.strictEqual(res.ok, true)
    assert.strictEqual(res.smelted, 3)
    assert.strictEqual(res.placedFurnace, true)
    assert.strictEqual(invCount(bot, 'iron_ingot'), 3)
    assert.ok(ctx._furnaceWindows.every(w => w.closed), 'Окно печки обязано быть закрыто после плавки')
  }

  // 4. Предпочтение smoker для еды и ГАРАНТИРОВАННОЕ закрытие окна печки в finally при отмене задачи!
  {
    const { ctx, act } = makeBotAndCtx(
      [['beef', 4], ['coal', 1]],
      (fw) => {
        fw.put(2, 1, 0, 'furnace')
        fw.put(3, 1, 0, 'smoker')
      }
    )
    const cookRes = await smelt.smeltItem(ctx, act, 'cooked_beef', 2)
    assert.strictEqual(cookRes.ok, true)
    assert.strictEqual(cookRes.usedStation, 'smoker', 'Для мяса должна предпочитаться коптильня (smoker)')
    assert.strictEqual(cookRes.smelted, 2)
  }

  {
    const { ctx, act } = makeBotAndCtx(
      [['raw_iron', 4], ['coal', 1]],
      (fw) => fw.put(2, 1, 0, 'furnace'),
      { freezeFurnace: true }
    )
    let polls = 0
    const origSleep = act.sleep.bind(act)
    act.sleep = async (ms) => {
      polls++
      if (polls >= 3) act._cancelled = true
      return origSleep(ms)
    }

    let caughtCancel = false
    try {
      await smelt.smeltItem(ctx, act, 'iron_ingot', 4)
    } catch (err) {
      if (err.cancelled) caughtCancel = true
      else throw err
    }
    assert.strictEqual(caughtCancel, true, 'Должен пробросить TaskCancelledError при отмене')
    assert.strictEqual(ctx._furnaceWindows.length, 1)
    assert.strictEqual(ctx._furnaceWindows[0].closed, true, 'Окно печки ОБЯЗАНО закрываться в finally при отмене!')
  }

  console.log('ok   smelt.js: SMELT_RECIPES, selectBestFuel, autoFurnace, smoker, закрытие окна при отмене')
}

async function runMockedSurvivalScenario (targetQuery, count = 1, scenarioOpts = {}) {
  const { bot, ctx, act } = makeBotAndCtx(scenarioOpts.initialItems || [], scenarioOpts.worldSetup || null)
  const chestStore = new Map(Object.entries(scenarioOpts.chestItems || {}))

  const hasPickaxeRank = (minPick) => {
    const req = planner.PICKAXE_RANK[minPick] || 1
    for (const it of bot.inventory.items()) {
      if ((planner.PICKAXE_RANK[it.name] || 0) >= req) return true
    }
    return false
  }

  const give = (name, qty) => {
    const ex = bot.items.find(i => i.name === name)
    if (ex) ex.count += qty
    else bot.items.push({ name, type: mc.itemsByName[name]?.id, count: qty })
  }

  const hooks = {
    withdrawItems: async (_ctx, _act, itemName, qty) => {
      const avail = chestStore.get(itemName) || 0
      if (avail <= 0) return { ok: false, withdrawn: 0 }
      const take = Math.min(avail, qty)
      chestStore.set(itemName, avail - take)
      give(itemName, take)
      return { ok: true, withdrawn: take, items: [{ name: itemName, count: take }] }
    },
    gatherResource: async (_ctx, _act, resourceKey, qty) => {
      if (resourceKey === 'log' || names.LOG_ITEMS.includes(resourceKey)) {
        const dropLog = scenarioOpts.treeLogVariant || (resourceKey === 'log' ? 'oak_log' : resourceKey)
        give(dropLog, qty)
        return { ok: true, gathered: qty, item: dropLog }
      }
      const src = planner.RAW_WORLD_SOURCES[resourceKey]
      if (src?.neededTool && !hasPickaxeRank(src.neededTool)) {
        return { ok: false, gathered: 0, item: resourceKey, reason: 'missing_tool', neededTool: src.neededTool }
      }
      give(resourceKey, qty)
      return { ok: true, gathered: qty, item: resourceKey }
    },
    mineSession: async (_ctx, _act, { targetOre, item, count: qty }) => {
      const outItem = item || (targetOre === 'iron' ? 'raw_iron' : targetOre === 'gold' ? 'raw_gold' : targetOre)
      const src = planner.RAW_WORLD_SOURCES[outItem]
      if (src?.neededTool && !hasPickaxeRank(src.neededTool)) {
        return { ok: false, gathered: 0, item: outItem, reason: 'missing_tool', neededTool: src.neededTool }
      }
      give(outItem, qty)
      return { ok: true, gathered: qty, item: outItem, torchesPlaced: 1, steps: 8, returned: true }
    },
    hunt: async (dropOrMob, qty) => {
      const drop = dropOrMob === 'wool'
        ? (scenarioOpts.sheepWoolVariant || 'white_wool')
        : dropOrMob
      give(drop, qty)
      return { ok: true, gained: qty, kills: qty, target: dropOrMob, dropItem: drop }
    }
  }

  const res = await planner.achieveItem(ctx, act, targetQuery, count, {
    hooks,
    chestCounts: Object.fromEntries(chestStore)
  })
  return { res, bot, ctx }
}

async function testPlannerProgression () {
  // 1. Сухой прогон planSteps + живой achieveItem с ПУСТОГО инвентаря до всех ключевых целей выживания!
  const fullProgressionTargets = [
    ['wooden_pickaxe', 1],
    ['stone_pickaxe', 1],
    ['iron_pickaxe', 1],
    ['diamond_pickaxe', 1],
    ['shield', 1],
    ['white_bed', 1],
    ['bow', 1],
    ['arrow', 16],
    ['torch', 16],
    ['cooked_beef', 2]
  ]

  for (const [target, qty] of fullProgressionTargets) {
    const dryPlan = planner.planSteps(mc, {}, target, qty)
    assert.strictEqual(dryPlan.ok, true, `planSteps не смог построить план с нуля для ${target} x${qty}: ${dryPlan.reason}`)
    assert.ok(Array.isArray(dryPlan) && dryPlan.length > 0)

    const { res, bot } = await runMockedSurvivalScenario(target, qty)
    assert.strictEqual(res.ok, true, `achieveItem с пустого инвентаря упал на ${target} x${qty}: ${res.reason}`)
    assert.ok(invCount(bot, target) >= qty, `В инвентаре нет ${target} x${qty} (есть ${invCount(bot, target)})`)
  }

  // Проверка иерархии кирок в плане iron_pickaxe: сначала wooden_pickaxe, затем stone_pickaxe, затем raw_iron, затем iron_pickaxe
  const ironPlan = planner.planSteps(mc, {}, 'iron_pickaxe', 1)
  const idxWood = ironPlan.findIndex(s => s.action === 'craft' && s.item === 'wooden_pickaxe')
  const idxStone = ironPlan.findIndex(s => s.action === 'craft' && s.item === 'stone_pickaxe')
  const idxMineIron = ironPlan.findIndex(s => s.action === 'mine' && s.item === 'raw_iron')
  const idxSmeltIron = ironPlan.findIndex(s => s.action === 'smelt' && s.item === 'iron_ingot')
  const idxIronPick = ironPlan.findIndex(s => s.action === 'craft' && s.item === 'iron_pickaxe')
  assert.ok(idxWood >= 0 && idxWood < idxStone, 'wooden_pickaxe должна крафтиться до stone_pickaxe')
  assert.ok(idxStone < idxMineIron, 'stone_pickaxe должна крафтиться до добычи raw_iron')
  assert.ok(idxMineIron < idxSmeltIron && idxSmeltIron < idxIronPick, 'raw_iron -> smelt iron_ingot -> craft iron_pickaxe')

  // 2. any_bed с нестандартными вариантами мира (берёзовый лес + серые овцы -> gray_bed!)
  {
    const { res, bot } = await runMockedSurvivalScenario('any_bed', 1, {
      treeLogVariant: 'birch_log',
      sheepWoolVariant: 'gray_wool'
    })
    assert.strictEqual(res.ok, true, `any_bed на берёзе и серой шерсти не собралась: ${res.reason}`)
    assert.strictEqual(invCount(bot, 'gray_bed'), 1)
  }

  // 3. Срезание пути через сундук (withdraw shortcut — пропускает шахту и печку!)
  {
    const chestPlan = planner.planSteps(mc, {}, 'iron_pickaxe', 1, {
      chestCounts: { iron_ingot: 3, stick: 2, crafting_table: 1 }
    })
    assert.strictEqual(chestPlan.ok, true)
    assert.ok(chestPlan.some(s => s.action === 'withdraw' && s.item === 'iron_ingot'))
    assert.ok(!chestPlan.some(s => s.action === 'mine' || s.action === 'smelt'), 'Не должен копать/плавить, если слитки уже в сундуке!')

    const { res, bot } = await runMockedSurvivalScenario('iron_pickaxe', 1, {
      chestItems: { iron_ingot: 3, stick: 2, crafting_table: 1 }
    })
    assert.strictEqual(res.ok, true)
    assert.strictEqual(invCount(bot, 'iron_pickaxe'), 1)
    assert.ok(res.stepsExecuted.some(s => s.action === 'withdraw' && s.item === 'iron_ingot'))
    assert.ok(!res.stepsExecuted.some(s => s.action === 'mine' || s.action === 'smelt'))
  }

  // 4. Полный сет железной брони с нуля
  {
    const { res, bot } = await runMockedSurvivalScenario('полный сет железной брони', 1)
    assert.strictEqual(res.ok, true)
    for (const piece of ['iron_helmet', 'iron_chestplate', 'iron_leggings', 'iron_boots']) {
      assert.strictEqual(invCount(bot, piece), 1, `Должен быть скрафчен ${piece}`)
    }
  }

  // 5. Защита от циклов и превышения глубины MAX_DEPTH
  {
    const shallow = planner.planSteps(mc, {}, 'diamond_pickaxe', 1, { maxDepth: 2 })
    assert.strictEqual(shallow.ok, false)
    assert.strictEqual(shallow.reason, 'max_depth_exceeded')

    // Проверка отсутствия зацикливания на iron_block <-> iron_ingot и на искусственно зацикленном хуке
    const blockPlan = planner.planSteps(mc, {}, 'iron_block', 1)
    assert.strictEqual(blockPlan.ok, true, 'iron_block должен планироваться через 9 raw_iron без цикла iron_ingot <-> iron_block')

    const { ctx, act } = makeBotAndCtx([])
    const shallowLive = await planner.achieveItem(ctx, act, 'diamond_pickaxe', 1, { maxDepth: 2 })
    assert.strictEqual(shallowLive.ok, false)
    assert.strictEqual(shallowLive.reason, 'max_depth_exceeded')
  }

  console.log('ok   planner.js: пустой инвентарь -> деревянная/каменная/железная/алмазная кирка, щит, кровать, лук, стрелы x16, факелы x16, стейк, броня, сундуки, анти-цикл')
}

async function run () {
  await testNamesLexicon()
  await testCrafting()
  await testSmelting()
  await testPlannerProgression()
  console.log('ALL CRAFT TESTS PASSED')
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
