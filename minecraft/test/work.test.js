'use strict'

const assert = require('assert')
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')
const protocolFix = require('../src/core/protocol-fix')
protocolFix.apply('1.21.1')

const { FakeWorld } = require('./fakeworld')
const { FakeBot } = require('./fakebot')
const { Head } = require('../src/nav/head')

const dig = require('../src/skills/dig')
const gather = require('../src/skills/gather')
const mine = require('../src/skills/mine')
const build = require('../src/skills/build')
const storage = require('../src/skills/storage')

const mcData = minecraftData('1.21.1')

function makeTestEnv ({ start = [0, 1, 0], background } = {}) {
  const fw = new FakeWorld(background)
  const bot = new FakeBot(fw, start)
  const head = new Head(bot)

  const navHistory = []
  const nav = {
    moving: false,
    head,
    goto: async (goal) => {
      navHistory.push(goal)
      if (goal && typeof goal.x === 'number' && typeof goal.z === 'number') {
        // Move bot cleanly near goal if GoalBlock, or within GoalNear radius if far
        if (goal.r == null) {
          bot.entity.position = new Vec3(goal.x + 0.5, goal.y, goal.z + 0.5)
        } else {
          const cur = bot.entity.position
          const d = Math.hypot(cur.x - (goal.x + 0.5), cur.z - (goal.z + 0.5))
          if (d > goal.r + 0.5) {
            const ang = Math.atan2(cur.z - (goal.z + 0.5), cur.x - (goal.x + 0.5))
            const stopDist = Math.min(goal.r, 1.8)
            const nx = Math.floor(goal.x + 0.5 + Math.cos(ang) * stopDist) + 0.5
            const nz = Math.floor(goal.z + 0.5 + Math.sin(ang) * stopDist) + 0.5
            bot.entity.position = new Vec3(nx, goal.y, nz)
          }
        }
      }
      return true
    },
    stop: () => {}
  }

  // Lightweight in-memory WorldMemory compatible with src/core/memory.js contract
  const places = new Map()
  const chests = new Map()
  const memory = {
    setPlace (name, pos, dimension = 'overworld') {
      const k = ['дом', 'домой', 'база', 'home', 'base'].includes(String(name).toLowerCase()) ? 'база' : String(name).toLowerCase()
      places.set(k, { key: k, name, x: pos.x, y: pos.y, z: pos.z, dimension })
    },
    getPlace (name) {
      const k = ['дом', 'домой', 'база', 'home', 'base'].includes(String(name).toLowerCase()) ? 'база' : String(name).toLowerCase()
      return places.get(k) || null
    },
    recordChest (pos, dimension = 'overworld', items = []) {
      const p = new Vec3(Math.floor(pos.x), Math.floor(pos.y), Math.floor(pos.z))
      chests.set(`${dimension}:${p.x},${p.y},${p.z}`, {
        x: p.x,
        y: p.y,
        z: p.z,
        dimension,
        items: items.map((i) => ({ name: i.name, count: i.count }))
      })
    },
    forgetChest (pos, dimension = 'overworld') {
      chests.delete(`${dimension}:${Math.floor(pos.x)},${Math.floor(pos.y)},${Math.floor(pos.z)}`)
    },
    listChests (dimension = 'overworld') {
      return [...chests.values()].filter((c) => c.dimension === dimension)
    },
    findChestsWithItem (predOrName, originPos, dimension = 'overworld', maxDist = 96) {
      const match = typeof predOrName === 'function' ? predOrName : (it) => it.name === predOrName
      const hits = []
      for (const c of chests.values()) {
        if (c.dimension !== dimension) continue
        const d = originPos ? Math.hypot(c.x - originPos.x, c.y - originPos.y, c.z - originPos.z) : 0
        if (d > maxDist) continue
        const count = c.items.filter(match).reduce((s, i) => s + i.count, 0)
        if (count > 0) hits.push({ ...c, matchCount: count, distance: d })
      }
      hits.sort((a, b) => a.distance - b.distance)
      return hits
    }
  }

  // realistic bot.dig & bot.placeBlock hooks backed by FakeWorld
  const sneakSnapshotsOnPlace = []
  bot.placeBlock = async (refBlock, faceVec) => {
    sneakSnapshotsOnPlace.push({
      refName: refBlock.name,
      sneak: Boolean(bot.controls.sneak)
    })
    await bot._placeBlockWithOptions(refBlock, faceVec)
  }

  bot.dig = async (block) => {
    const p = block.position
    fw.put(p.x, p.y, p.z, 'air')
    if (bot.heldItem && typeof bot.heldItem.durabilityUsed === 'number') {
      bot.heldItem.durabilityUsed += 1
    }
  }

  const ctx = {
    bot,
    nav,
    memory,
    mcData,
    fastMode: true,
    log: () => {}
  }

  const makeAct = () => {
    let isCancelled = false
    const listeners = []
    const signal = {
      get aborted () { return isCancelled },
      addEventListener (ev, fn) { if (ev === 'abort') listeners.push(fn) },
      removeEventListener (ev, fn) {
        const idx = listeners.indexOf(fn)
        if (idx >= 0) listeners.splice(idx, 1)
      }
    }
    return {
      signal,
      cancelled: () => isCancelled,
      check () {
        if (isCancelled) {
          const err = new Error('Task cancelled')
          err.cancelled = true
          throw err
        }
      },
      sleep: async () => {
        if (isCancelled) {
          const err = new Error('Task cancelled')
          err.cancelled = true
          throw err
        }
      },
      cancel () {
        isCancelled = true
        for (const fn of listeners.splice(0)) fn()
      }
    }
  }

  return { fw, bot, ctx, nav, head, memory, navHistory, sneakSnapshotsOnPlace, makeAct }
}

async function run () {
  // 1. Verify 1.21.1 IDs & ORE_PROFILES Y-levels
  {
    assert.strictEqual(mine.ORE_PROFILES.coal.y, 48)
    assert.strictEqual(mine.ORE_PROFILES.copper.y, 48)
    assert.strictEqual(mine.ORE_PROFILES.iron.y, 16)
    assert.strictEqual(+mine.ORE_PROFILES.iron, 16)
    assert.strictEqual(mine.ORE_PROFILES.lapis.y, 0)
    assert.strictEqual(mine.ORE_PROFILES.gold.y, -16)
    assert.strictEqual(mine.ORE_PROFILES.redstone.y, -54)
    assert.strictEqual(mine.ORE_PROFILES.diamond.y, -54)

    for (const logId of gather.NATURAL_LOGS) {
      assert.ok(mcData.blocksByName[logId] && mcData.itemsByName[logId], `invalid 1.21.1 log: ${logId}`)
    }
    for (const sapId of Object.values(gather.LOG_TO_SAPLING)) {
      assert.ok(mcData.itemsByName[sapId] && mcData.blocksByName[sapId], `invalid 1.21.1 sapling: ${sapId}`)
    }
    console.log('ok   1.21.1 IDs and ORE_PROFILES verified')
  }

  // 2. Durability floor (<= 2 never broken!) & harvest tier detection
  {
    const { fw, bot, ctx } = makeTestEnv()
    fw.put(2, 1, 0, 'stone')
    fw.put(2, 1, 1, 'dirt')
    const stoneBlock = fw.block(2, 1, 0)
    const dirtBlock = fw.block(2, 1, 1)

    // Near-break iron pickaxe (250 - 248 = 2 remaining <= 2) + healthy stone pickaxe backup
    const fragileIron = { name: 'iron_pickaxe', count: 1, maxDurability: 250, durabilityUsed: 248 }
    const backupStone = { name: 'stone_pickaxe', count: 1, maxDurability: 131, durabilityUsed: 10 }
    bot.items = [fragileIron, backupStone]
    bot.heldItem = fragileIron

    const res1 = await dig.equipBestToolFor(ctx, stoneBlock)
    assert.strictEqual(res1.ok, true)
    assert.strictEqual(res1.tool, backupStone, 'must switch away from <=2 durability iron_pickaxe to backup stone_pickaxe')
    assert.strictEqual(bot.heldItem, backupStone)

    // 1.21.1 components damage format (250 - 249 = 1 remaining <= 2), NO backup tool
    const compNearBreak = {
      name: 'iron_pickaxe',
      count: 1,
      components: [{ type: 'damage', data: 249 }, { type: 'max_damage', data: 250 }]
    }
    bot.items = [compNearBreak]
    bot.heldItem = compNearBreak

    const resStoneFail = await dig.equipBestToolFor(ctx, stoneBlock)
    assert.strictEqual(resStoneFail.ok, false)
    assert.strictEqual(resStoneFail.missingTier, 'wooden_pickaxe')
    assert.strictEqual(bot.heldItem, null, 'must unequip near-break tool to empty hand')

    // Against dirt, near-break held tool is ALSO unequipped so digging dirt barehanded won't shatter it
    bot.heldItem = compNearBreak
    const resDirt = await dig.equipBestToolFor(ctx, dirtBlock)
    assert.strictEqual(resDirt.ok, true)
    assert.strictEqual(resDirt.tool, null)
    assert.strictEqual(bot.heldItem, null, 'must unequip near-break tool before digging dirt')
    console.log('ok   durability floor (<= 2) & 1.21.1 component damage protection')
  }

  // 3. Lava neighbor abort, underfoot drop guard & base protection
  {
    const { fw, bot, ctx, memory, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    bot.items = [{ name: 'diamond_pickaxe', count: 1, maxDurability: 1561, durabilityUsed: 0 }]

    // Block with adjacent lava behind it
    fw.put(2, 1, 0, 'diamond_ore')
    fw.put(3, 1, 0, 'lava')
    assert.strictEqual(dig.isSafeToDig(ctx, new Vec3(2, 1, 0)), false, 'must detect adjacent lava')
    const lavaRes = await dig.digBlock(ctx, makeAct(), new Vec3(2, 1, 0))
    assert.strictEqual(lavaRes.ok, false)
    assert.strictEqual(lavaRes.reason, 'lava_neighbor')
    assert.strictEqual(fw.block(2, 1, 0).name, 'diamond_ore', 'ore next to lava must remain untouched')

    // Underfoot over hollow drop / lava
    fw.put(0, -1, 0, 'lava')
    assert.strictEqual(dig.isSafeToDig(ctx, new Vec3(0, 0, 0)), false, 'must forbid digging under own feet over lava')

    // Base protection within 12m of 'база'
    memory.setPlace('база', new Vec3(0, 1, 0), 'overworld')
    fw.put(3, 1, 3, 'oak_planks')
    assert.strictEqual(dig.isSafeToDig(ctx, new Vec3(3, 1, 3)), false, 'crafted planks near base must be protected')
    assert.strictEqual(dig.isSafeToDig(ctx, new Vec3(3, 1, 3), { allowBase: true }), true, 'allowBase overrides base guard')
    console.log('ok   lava neighbor abort, underfoot guard & base protection')
  }

  // 4. Sneak-placement against interactive blocks (chest, furnace, crafting_table)
  {
    const { fw, bot, ctx, sneakSnapshotsOnPlace, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    // Place interactive chest at (2, 1, 0), isolate (2, 2, 0) so chest top is the ONLY reference block
    fw.put(2, 1, 0, 'chest')
    bot.give('torch', 4)
    bot.give('cobblestone', 4)

    const pRes = await dig.placeBlockAt(ctx, makeAct(), new Vec3(2, 2, 0), 'cobblestone')
    assert.strictEqual(pRes.ok, true)
    assert.strictEqual(pRes.sneaked, true, 'placeBlockAt must report sneaked=true against chest')
    assert.strictEqual(sneakSnapshotsOnPlace.length, 1)
    assert.strictEqual(sneakSnapshotsOnPlace[0].refName, 'chest')
    assert.strictEqual(sneakSnapshotsOnPlace[0].sneak, true, 'bot must be sneaking during placeBlock against chest')
    assert.strictEqual(bot.controls.sneak, false, 'sneak must be released cleanly after placement')
    assert.strictEqual(fw.block(2, 2, 0).name, 'cobblestone')
    console.log('ok   sneak-placement against interactive blocks')
  }

  // 5. Full tree felling + considerate sapling replanting on stump
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    // Plant natural oak tree at (3, 1..4, 0) + branch at (4, 4, 0) + leaves on grass_block stump at (3, 0, 0)
    fw.put(3, 0, 0, 'grass_block')
    for (let y = 1; y <= 4; y++) fw.put(3, y, 0, 'oak_log')
    fw.put(4, 4, 0, 'oak_log')
    fw.put(3, 5, 0, 'oak_leaves')

    bot.items = [
      { name: 'stone_axe', count: 1, maxDurability: 131, durabilityUsed: 0 },
      { name: 'oak_sapling', count: 2 }
    ]
    bot.dig = async (block) => {
      const p = block.position
      if (block.name === 'oak_log') {
        const existing = bot.items.find((i) => i.name === 'oak_log')
        if (existing) existing.count++
        else bot.items.push({ name: 'oak_log', count: 1 })
      }
      fw.put(p.x, p.y, p.z, 'air')
    }

    const res = await gather.gatherResource(ctx, makeAct(), 'oak_log', 4)
    assert.strictEqual(res.ok, true)
    assert.ok(res.gathered >= 4, `expected >= 4 logs gathered, got ${res.gathered}`)
    for (let y = 2; y <= 4; y++) {
      assert.strictEqual(fw.block(3, y, 0).name, 'air', `trunk at y=${y} should be felled`)
    }
    assert.strictEqual(fw.block(4, 4, 0).name, 'air', 'reachable branch log should be felled')
    assert.strictEqual(fw.block(3, 1, 0).name, 'oak_sapling', 'oak_sapling must be replanted on grass_block stump!')
    console.log('ok   full tree felling + sapling replant on stump')
  }

  // 6. Sugar cane upper-segment harvest leaving bottom root intact + mature crop replant + flint loop + wool hunt
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    fw.put(3, 0, 0, 'sand')
    fw.put(3, 1, 0, 'sugar_cane') // bottom root — must stay intact!
    fw.put(3, 2, 0, 'sugar_cane')
    fw.put(3, 3, 0, 'sugar_cane')

    const caneRes = await gather.gatherResource(ctx, makeAct(), 'sugar_cane', 2)
    assert.strictEqual(caneRes.ok, true)
    assert.strictEqual(caneRes.gathered, 2)
    assert.strictEqual(fw.block(3, 3, 0).name, 'air')
    assert.strictEqual(fw.block(3, 2, 0).name, 'air')
    assert.strictEqual(fw.block(3, 1, 0).name, 'sugar_cane', 'bottom sugar_cane root must remain intact!')

    // Mature wheat harvest + seed replant (skipping immature wheat[age=2])
    fw.put(0, 0, 3, 'farmland')
    fw.put(0, 1, 3, 'wheat[age=7]')
    fw.put(1, 0, 3, 'farmland')
    fw.put(1, 1, 3, 'wheat[age=2]')
    bot.give('wheat_seeds', 2)
    const wheatRes = await gather.gatherResource(ctx, makeAct(), 'wheat', 2)
    assert.strictEqual(wheatRes.ok, true)
    assert.strictEqual(wheatRes.gathered, 1, 'only mature wheat[age=7] should be harvested')
    assert.strictEqual(fw.block(1, 1, 3).name, 'wheat', 'immature wheat[age=2] must not be broken')
    assert.strictEqual(fw.block(0, 1, 3).name, 'wheat', 'wheat_seeds must be replanted as wheat[age=0] on farmland')
    assert.strictEqual(fw.block(0, 1, 3).metadata, 0, 'replanted wheat must be age 0')

    // Flint mining gravel until flint actually drops on 3rd dig
    fw.put(4, 1, 2, 'gravel')
    fw.put(4, 2, 2, 'gravel')
    fw.put(4, 3, 2, 'gravel')
    let gravelDigs = 0
    bot.dig = async (block) => {
      fw.put(block.position.x, block.position.y, block.position.z, 'air')
      if (block.name === 'gravel') {
        gravelDigs++
        if (gravelDigs < 3) bot.give('gravel', 1)
        else bot.give('flint', 1)
      }
    }
    const flintRes = await gather.gatherResource(ctx, makeAct(), 'flint', 1)
    assert.strictEqual(flintRes.ok, true)
    assert.strictEqual(flintRes.gathered, 1)
    assert.strictEqual(gravelDigs, 3, 'must keep mining gravel until flint drops')

    // Wool delegates to ctx.combat.hunt when no shears owned
    let huntCalled = false
    ctx.combat = {
      hunt: async (target, cnt) => {
        huntCalled = true
        assert.strictEqual(target, 'wool')
        assert.strictEqual(cnt, 3)
        bot.give('white_wool', 3)
        return { ok: true, gained: 3 }
      }
    }
    const woolRes = await gather.gatherResource(ctx, makeAct(), 'wool', 3)
    assert.strictEqual(huntCalled, true)
    assert.strictEqual(woolRes.ok, true)
    assert.strictEqual(woolRes.gathered, 3)
    console.log('ok   sugar cane root preservation, mature crop replant, flint & wool')
  }

  // 7. Missing pickaxe tier return for iron & diamond
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    fw.put(2, 1, 0, 'iron_ore')
    fw.put(2, 1, 1, 'diamond_ore')

    // Only wooden_pickaxe -> cannot mine iron_ore!
    bot.items = [{ name: 'wooden_pickaxe', count: 1, maxDurability: 59, durabilityUsed: 0 }]
    const ironFail = await gather.gatherResource(ctx, makeAct(), 'raw_iron', 2)
    assert.strictEqual(ironFail.ok, false)
    assert.strictEqual(ironFail.reason, 'missing_tool')
    assert.strictEqual(ironFail.neededTool, 'stone_pickaxe')
    assert.strictEqual(fw.block(2, 1, 0).name, 'iron_ore')

    // Only stone_pickaxe -> cannot mine diamond_ore!
    bot.items = [{ name: 'stone_pickaxe', count: 1, maxDurability: 131, durabilityUsed: 0 }]
    const diaFail = await gather.gatherResource(ctx, makeAct(), 'diamond', 1)
    assert.strictEqual(diaFail.ok, false)
    assert.strictEqual(diaFail.reason, 'missing_tool')
    assert.strictEqual(diaFail.neededTool, 'iron_pickaxe')
    assert.strictEqual(fw.block(2, 1, 1).name, 'diamond_ore')
    console.log('ok   missing pickaxe tier return for iron (stone_pickaxe) & diamond (iron_pickaxe)')
  }

  // 8. Underground mining session: 1x3 staircase -> target Y=16 -> vein extraction -> torch placement -> return
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({
      start: [0, 20, 0],
      background: (x, y, z) => (y < 20 ? 'stone' : 'air')
    })
    // Carve starting 1x2 pocket at (0, 20..21, 0)
    fw.put(0, 20, 0, 'air')
    fw.put(0, 21, 0, 'air')
    // Place connected iron_ore vein alongside horizontal branch tunnel at z = -8, y = 16
    fw.put(1, 16, -8, 'iron_ore')
    fw.put(1, 16, -9, 'iron_ore')
    fw.put(1, 17, -9, 'iron_ore')

    bot.entity.yaw = 0 // facing -Z (dx=0, dz=-1)
    bot.items = [
      { name: 'iron_pickaxe', count: 1, maxDurability: 250, durabilityUsed: 0 },
      { name: 'torch', count: 16 },
      { name: 'cobblestone', count: 16 }
    ]
    bot.dig = async (block) => {
      fw.put(block.position.x, block.position.y, block.position.z, 'air')
      if (block.name === 'iron_ore') bot.give('raw_iron', 1)
      else if (block.name === 'stone') bot.give('cobblestone', 1)
      if (bot.heldItem && typeof bot.heldItem.durabilityUsed === 'number') bot.heldItem.durabilityUsed++
    }

    const res = await mine.mineSession(ctx, makeAct(), {
      targetOre: 'iron',
      count: 3,
      maxSteps: 12,
      returnToStart: true
    })

    assert.strictEqual(res.ok, true)
    assert.strictEqual(res.gathered, 3, 'should extract full 3-block iron vein')
    assert.ok(res.torchesPlaced >= 1, `expected >= 1 torch placed in dark tunnel, got ${res.torchesPlaced}`)
    assert.strictEqual(res.returned, true, 'should return to tunnel entrance')
    // Verify 1x3 staircase carved cleanly downward from (0, 20, 0) toward y = 16 along -Z
    assert.strictEqual(fw.block(0, 19, -1).name, 'air')
    assert.strictEqual(fw.block(0, 21, -1).name, 'air', '1x3 staircase upper headroom must be carved')
    assert.strictEqual(fw.block(0, 16, -4).name === 'air' || fw.block(0, 16, -4).name === 'torch', true)
    console.log('ok   mineSession 1x3 staircase, ore vein extraction, torch placement & return')
  }

  // 9. Sneak bridge (with finally cleanup on cancel) + workstation placement + memory recording
  {
    const { fw, bot, ctx, memory, sneakSnapshotsOnPlace, makeAct } = makeTestEnv({
      start: [0, 5, 0],
      background: (x, y, z) => (y <= 4 && z >= 0 ? 'stone' : 'air')
    })
    // Ravine gap at z = -1, -2, -3, -4 (y = 4 is air!)
    bot.entity.yaw = 0 // facing -Z
    bot.give('cobblestone', 16)
    bot.give('crafting_table', 1)
    bot.give('chest', 1)

    const bridgeRes = await build.buildBridge(ctx, makeAct(), 3, new Vec3(0, 0, -1))
    assert.strictEqual(bridgeRes.ok, true)
    assert.strictEqual(bridgeRes.placed, 3)
    for (const z of [-1, -2, -3]) {
      assert.strictEqual(fw.block(0, 4, z).name, 'cobblestone', `bridge block at z=${z} must be placed`)
    }
    assert.ok(sneakSnapshotsOnPlace.every((s) => s.sneak === true), 'bot must sneak on every bridge placement')
    assert.strictEqual(bot.controls.sneak, false, 'sneak must be released in finally after bridge completes')

    // Verify sneak is ALSO released in finally if cancelled mid-bridge!
    const cancelAct = makeAct()
    const origPlace = bot.placeBlock
    bot.placeBlock = async (ref, face) => {
      cancelAct.cancel()
      return origPlace(ref, face)
    }
    let caughtCancel = false
    try {
      await build.buildBridge(ctx, cancelAct, 2, new Vec3(0, 0, -1))
    } catch (err) {
      caughtCancel = Boolean(err.cancelled)
    }
    assert.strictEqual(caughtCancel, true)
    assert.strictEqual(bot.controls.sneak, false, 'sneak MUST be cleared in finally on cancellation')
    bot.placeBlock = origPlace

    // Place workstation (crafting_table & chest) on flat ground and verify chest recorded in WorldMemory
    const flatEnv = makeTestEnv({ start: [0, 1, 0] })
    flatEnv.bot.give('crafting_table', 1)
    flatEnv.bot.give('chest', 1)

    const ctRes = await build.placeWorkstation(flatEnv.ctx, flatEnv.makeAct(), 'crafting_table')
    assert.strictEqual(ctRes.ok, true)
    assert.strictEqual(flatEnv.fw.block(ctRes.pos.x, ctRes.pos.y, ctRes.pos.z).name, 'crafting_table')

    const chRes = await build.placeWorkstation(flatEnv.ctx, flatEnv.makeAct(), 'chest')
    assert.strictEqual(chRes.ok, true)
    assert.strictEqual(flatEnv.fw.block(chRes.pos.x, chRes.pos.y, chRes.pos.z).name, 'chest')
    assert.strictEqual(flatEnv.memory.listChests('overworld').length, 1, 'placed chest must be recorded in ctx.memory')
    console.log('ok   sneak bridge (normal + cancel teardown) & workstation placement + chest memory')
  }

  // 10. Chest deposit (keeping essential gear) & withdraw (memory lookup + sync + finally close)
  {
    const { fw, bot, ctx, memory, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    fw.put(3, 1, 0, 'chest')

    // Simulated server chest inventory
    const chestSlots = [{ name: 'iron_ingot', type: mcData.itemsByName.iron_ingot.id, count: 12 }]
    let openCount = 0
    let closeCount = 0

    bot.openContainer = async (blk) => {
      assert.strictEqual(blk.name, 'chest')
      assert.strictEqual(Boolean(bot.controls.sneak), false, 'must not sneak when opening chest')
      openCount++
      return {
        containerItems: () => chestSlots.filter((i) => i.count > 0),
        deposit: async (itemType, _meta, count) => {
          const itemName = typeof itemType === 'number' ? mcData.items[itemType].name : itemType
          const invIt = bot.items.find((i) => i.name === itemName && i.count > 0)
          assert.ok(invIt && invIt.count >= count, `missing ${itemName} in bot inv`)
          invIt.count -= count
          const slot = chestSlots.find((s) => s.name === itemName)
          if (slot) slot.count += count
          else chestSlots.push({ name: itemName, type: mcData.itemsByName[itemName]?.id, count })
        },
        withdraw: async (itemType, _meta, count) => {
          const itemName = typeof itemType === 'number' ? mcData.items[itemType].name : itemType
          const slot = chestSlots.find((s) => s.name === itemName && s.count >= count)
          assert.ok(slot, `missing ${itemName} in chest`)
          slot.count -= count
          const invIt = bot.items.find((i) => i.name === itemName)
          if (invIt) invIt.count += count
          else bot.items.push({ name: itemName, count })
        },
        close: () => { closeCount++ }
      }
    }

    // Give Pur full survival kit + spare/junk loot
    bot.items = [
      { name: 'iron_pickaxe', count: 1, maxDurability: 250, durabilityUsed: 20 },
      { name: 'wooden_pickaxe', count: 1, maxDurability: 59, durabilityUsed: 10 },
      { name: 'iron_sword', count: 1, maxDurability: 250, durabilityUsed: 5 },
      { name: 'shield', count: 1, maxDurability: 336, durabilityUsed: 0 },
      { name: 'cooked_beef', count: 16 },
      { name: 'rotten_flesh', count: 9 },
      { name: 'torch', count: 24 },
      { name: 'water_bucket', count: 1 },
      { name: 'cobblestone', count: 64 },
      { name: 'cobblestone', count: 40 },
      { name: 'diamond', count: 5 }
    ]

    // Deposit non-essential items
    const depRes = await storage.depositItems(ctx, makeAct(), null)
    assert.strictEqual(depRes.ok, true)
    assert.strictEqual(closeCount, openCount, 'container must close in finally after deposit')

    const keptNames = bot.inventory.items().map((i) => i.name)
    assert.ok(keptNames.includes('iron_pickaxe'), 'must keep best pickaxe')
    assert.ok(!keptNames.includes('wooden_pickaxe'), 'inferior wooden_pickaxe should be deposited')
    assert.ok(keptNames.includes('iron_sword'), 'must keep best sword')
    assert.ok(keptNames.includes('shield'), 'must keep shield')
    assert.ok(keptNames.includes('cooked_beef'), 'must keep good food stack')
    assert.ok(!keptNames.includes('rotten_flesh'), 'rotten_flesh should be deposited')
    assert.ok(keptNames.includes('torch'), 'must keep torches')
    assert.ok(keptNames.includes('water_bucket'), 'must keep water_bucket')
    assert.strictEqual(bot.inventory.items().filter((i) => i.name === 'cobblestone').reduce((s, i) => s + i.count, 0), 64, 'must keep 1 stack of blocks and deposit extra stack')
    assert.ok(!keptNames.includes('diamond'), 'valuables like diamonds should be safely deposited')

    // Verify WorldMemory recorded chest with iron_ingot + diamonds!
    const memHits = memory.findChestsWithItem('iron_ingot', bot.entity.position, 'overworld')
    assert.strictEqual(memHits.length, 1)
    assert.strictEqual(memHits[0].matchCount, 12)

    // Move bot 10m away so withdrawItems uses remembered chest coordinates from ctx.memory!
    for (let x = -12; x <= 12; x++) fw.put(x, 0, 0, 'stone')
    bot.entity.position = new Vec3(-8.5, 1, 0.5)
    const wdRes = await storage.withdrawItems(ctx, makeAct(), 'iron_ingot', 5)
    assert.strictEqual(wdRes.ok, true)
    assert.strictEqual(wdRes.withdrawn, 5)
    assert.strictEqual(closeCount, openCount, 'container must close in finally after withdraw')
    assert.strictEqual(bot.inventory.items().find((i) => i.name === 'iron_ingot')?.count, 5)

    // Memory must reflect updated count (12 - 5 = 7 remaining iron_ingot)
    const afterHits = memory.findChestsWithItem('iron_ingot', bot.entity.position, 'overworld')
    assert.strictEqual(afterHits[0].matchCount, 7, 'WorldMemory must sync remaining count after withdrawal')

    // Verify container.close() STILL runs in finally if act cancels mid-withdraw!
    const cancelAct = makeAct()
    const origWithdraw = bot.openContainer
    bot.openContainer = async (blk) => {
      const c = await origWithdraw(blk)
      return {
        ...c,
        withdraw: async () => { cancelAct.cancel(); cancelAct.check() }
      }
    }
    let cancelThrown = false
    try {
      await storage.withdrawItems(ctx, cancelAct, 'iron_ingot', 2)
    } catch (e) {
      cancelThrown = Boolean(e.cancelled)
    }
    assert.strictEqual(cancelThrown, true)
    assert.strictEqual(closeCount, openCount, 'container MUST close in finally even on cancellation!')

    // Explicit deposit of iron_pickaxe works when explicitly requested
    bot.openContainer = origWithdraw
    const expDep = await storage.depositItems(ctx, makeAct(), 'iron_pickaxe')
    assert.strictEqual(expDep.ok, true)
    assert.strictEqual(expDep.total, 1)
    assert.ok(!bot.inventory.items().some((i) => i.name === 'iron_pickaxe'), 'explicitly named item should be deposited')

    // inspectChest records contents cleanly
    const insp = await storage.inspectChest(ctx, makeAct(), new Vec3(3, 1, 0))
    assert.strictEqual(insp.ok, true)
    assert.ok(insp.items.some((i) => i.name === 'iron_pickaxe' && i.count === 1))
    assert.strictEqual(closeCount, openCount)
    console.log('ok   storage deposit/withdraw, essential loadout retention, memory sync & finally close')
  }

  // 11. Shelter (5x5 + door + interior torch), stairs, wall & placeTorchHere
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({ start: [0, 1, 0] })
    for (let x = -6; x <= 6; x++) {
      for (let z = -6; z <= 6; z++) fw.put(x, 0, z, 'stone')
    }
    bot.entity.yaw = 0 // facing -Z -> doorway at (0, 1, -2)
    bot.give('cobblestone', 64)
    bot.give('cobblestone', 64)
    bot.give('oak_door', 1)
    bot.give('torch', 4)

    const sh = await build.buildShelter(ctx, makeAct(), { center: new Vec3(0, 1, 0) })
    assert.strictEqual(sh.ok, true)
    assert.strictEqual(sh.doorPlaced, true, 'shelter should place oak_door in doorway')
    assert.strictEqual(sh.torchPlaced, true, 'shelter should place interior torch')
    assert.strictEqual(fw.block(2, 1, 2).name, 'cobblestone', 'corner wall placed')
    assert.strictEqual(fw.block(0, 4, 0).name, 'cobblestone', 'roof center sealed')
    assert.strictEqual(fw.block(0, 1, -2).name, 'oak_door', 'door placed at front entry')

    // Wall & stairs & placeTorchHere on clean ground
    const bEnv = makeTestEnv({ start: [0, 1, 0] })
    for (let x = -8; x <= 8; x++) for (let z = -8; z <= 8; z++) bEnv.fw.put(x, 0, z, 'stone')
    bEnv.bot.give('oak_planks', 64)
    bEnv.bot.give('torch', 2)

    const wallRes = await build.buildWall(bEnv.ctx, bEnv.makeAct(), 3, 2, new Vec3(1, 0, 0))
    assert.strictEqual(wallRes.ok, true)
    assert.strictEqual(wallRes.placed, 6)

    const stairRes = await build.buildStairs(bEnv.ctx, bEnv.makeAct(), 3, new Vec3(0, 0, 1))
    assert.strictEqual(stairRes.ok, true)
    assert.ok(stairRes.placed >= 3)

    const torchRes = await build.placeTorchHere(bEnv.ctx, bEnv.makeAct())
    assert.strictEqual(torchRes.ok, true)
    console.log('ok   buildShelter (walls + roof + door + torch), buildWall, buildStairs & placeTorchHere')
  }

  // 12. mineSession lava stop & durability floor stop + wool shearing with shears
  {
    const { fw, bot, ctx, makeAct } = makeTestEnv({
      start: [0, 16, 0],
      background: (x, y, z) => (y < 20 ? 'stone' : 'air')
    })
    fw.put(0, 16, 0, 'air')
    fw.put(0, 17, 0, 'air')
    // Put lava pocket ahead at (0, 16, -3) so tunnel at z = -2 sees adjacent lava and stops safely!
    fw.put(0, 16, -3, 'lava')
    bot.entity.yaw = 0
    bot.items = [{ name: 'iron_pickaxe', count: 1, maxDurability: 250, durabilityUsed: 0 }]

    const mLava = await mine.mineSession(ctx, makeAct(), { targetOre: 'iron', count: 4, maxSteps: 10, returnToStart: false })
    assert.strictEqual(mLava.reason, 'hazard_ahead', 'mineSession must stop immediately before lava')
    assert.strictEqual(fw.block(0, 16, -2).name, 'stone', 'retaining wall before lava must stay intact')

    // Shears on sheep in gatherResource('wool')
    const sEnv = makeTestEnv({ start: [0, 1, 0] })
    const sheepEnt = { id: 77, name: 'sheep', isValid: true, position: new Vec3(2, 1, 0) }
    sEnv.bot.entities = { 77: sheepEnt }
    sEnv.bot.items = [{ name: 'shears', count: 1, maxDurability: 238, durabilityUsed: 0 }]
    let usedShears = false
    sEnv.bot.useOn = async (ent) => {
      assert.strictEqual(ent, sheepEnt)
      usedShears = true
      sEnv.bot.give('white_wool', 2)
    }
    const wShear = await gather.gatherResource(sEnv.ctx, sEnv.makeAct(), 'wool', 2)
    assert.strictEqual(usedShears, true)
    assert.strictEqual(wShear.ok, true)
    assert.strictEqual(wShear.gathered, 2)
    console.log('ok   mineSession lava wall safety & gatherWool with shears')
  }
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
