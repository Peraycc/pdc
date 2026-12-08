'use strict'

const { Vec3 } = require('vec3')
const { ownerEntity } = require('../core/owner')
const sight = require('../interact/sight')
const hands = require('../interact/hands')
const { createActions } = require('../interact/actions')

const RU_BLOCK_NAMES = new Map([
  ['земля', ['dirt', 'grass_block']], ['землю', ['dirt', 'grass_block']],
  ['дерн', ['grass_block']], ['дёрн', ['grass_block']],
  ['камень', ['stone']], ['камня', ['stone']],
  ['булыжник', ['cobblestone']], ['булыжника', ['cobblestone']],
  ['песок', ['sand']], ['гравий', ['gravel']],
  ['дерево', ['oak_log', 'birch_log', 'spruce_log', 'jungle_log', 'acacia_log', 'dark_oak_log', 'cherry_log']],
  ['бревно', ['oak_log', 'birch_log', 'spruce_log']],
  ['дуб', ['oak_log', 'oak_planks']], ['береза', ['birch_log']], ['берёза', ['birch_log']], ['ель', ['spruce_log']],
  ['доски', ['oak_planks', 'spruce_planks', 'birch_planks', 'dark_oak_planks']],
  ['верстак', ['crafting_table']],
  ['печка', ['furnace']], ['печку', ['furnace']], ['печь', ['furnace']],
  ['сундук', ['chest']],
  ['факел', ['torch']],
  ['трава', ['short_grass', 'tall_grass', 'grass']], ['листва', ['oak_leaves', 'birch_leaves', 'spruce_leaves']],
  ['уголь', ['coal_ore', 'deepslate_coal_ore']], ['угля', ['coal_ore', 'deepslate_coal_ore']],
  ['железо', ['iron_ore', 'deepslate_iron_ore']], ['руда', ['iron_ore', 'coal_ore', 'copper_ore', 'gold_ore']]
])

function isInteractCommand (text) {
  const t = String(text || '').toLowerCase().replace(/[.!,]/g, '').trim()
  if (!t) return false
  if (/^(сломай(?:\s+.+)?|поставь\s+.+|возьми\s+.+|подбери|снимок рук|снимок взаимодействия|отмена|отмени|хватит|прекрати|отбой)$/.test(t)) {
    return true
  }
  return false
}

function findNearestBlockByNames (bot, names, maxDistance = 16) {
  const origin = bot?.entity?.position
  if (!bot || !origin || !names.length) return null
  const set = new Set(names)
  if (typeof bot.findBlocks === 'function') {
    const list = bot.findBlocks({ matching: b => b && set.has(b.name), maxDistance, count: 32 }) || []
    list.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin))
    return list[0] || null
  }
  const cands = []
  const base = origin.floored()
  const r = Math.min(8, maxDistance)
  for (let dx = -r; dx <= r; dx++) {
    for (let dy = -3; dy <= 4; dy++) {
      for (let dz = -r; dz <= r; dz++) {
        const p = base.offset(dx, dy, dz)
        const b = bot.blockAt(p, false)
        if (b && set.has(b.name)) cands.push(p)
      }
    }
  }
  cands.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin))
  return cands[0] || null
}

function pickNearbyPlaceSpot (bot) {
  const base = bot?.entity?.position?.floored()
  if (!base) return null
  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [-1, -1]]) {
    for (const dy of [0, 1, -1]) {
      const p = base.offset(dx, dy, dz)
      const at = bot.blockAt(p, false)
      const below = bot.blockAt(p.offset(0, -1, 0), false)
      if (at && sight.isAirOrFluid(at) && below && !sight.isAirOrFluid(below)) return p
    }
  }
  return null
}

function formatFailReason (res) {
  if (!res) return 'не получилось'
  if (res.reason === 'occluded') return `не вижу блок — мешает ${res.blocker || 'преграда'}`
  if (res.reason === 'lost_sight') return `потеряла блок из виду (${res.blocker || 'перекрыли'})`
  if (res.reason === 'missing_tool') return `нужна ${res.missingTier || 'подходящая кирка'}`
  if (res.reason === 'adjacent_lava') return 'там лава рядом, не буду ломать'
  if (res.reason === 'underfoot_hazard') return 'под ногами обрыв или лава'
  if (res.reason === 'missing_item') return 'у меня такого нет'
  if (res.reason === 'no_visible_anchor') return 'некуда прикрепить блок отсюда'
  if (res.reason === 'occupied') return `там уже стоит ${res.blocker || 'блок'}`
  return res.reason || 'не получилось'
}

module.exports = {
  name: 'interact',
  deps: ['nav'],
  isInteractCommand,
  init (ctx) {
    const { bot, cfg, bus, log = () => {} } = ctx
    const actions = createActions(ctx)

    const say = (text) => {
      log('руки', text)
      if (typeof bot.chat === 'function') bot.chat(text)
    }

    const onOwnerMsg = ({ text }) => {
      const t = String(text || '').toLowerCase().replace(/[.!,]/g, '').trim()
      if (!t) return

      if (/^(стой|стоп|стоять|отмена|отмени|хватит|прекрати|отбой|ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне|за мной|следуй|иди за мной|иди -?\d+ -?\d+ -?\d+)$/.test(t)) {
        const stopped = actions.cancel('хозяин отменил')
        if (stopped && /^(отмена|отмени|хватит|прекрати|отбой)$/.test(t)) say('ладно, бросила')
        return
      }

      let m
      if (t === 'снимок рук' || t === 'снимок взаимодействия') {
        const owner = ownerEntity(bot, cfg)
        const hit = owner ? sight.ownerLookTarget(bot, owner, 8.0) : null
        const file = actions.saveCase({
          action: 'manual_snap',
          reason: 'by_owner',
          targetPos: hit?.pos || null
        })
        say(file ? `снимок сохранён` : 'не вышло сохранить снимок')
        return
      }

      if (t === 'подбери') {
        actions.pickupNearby(bot.entity?.position).then((res) => {
          say(res.picked > 0 ? `подобрала (${res.picked})` : 'рядом ничего не лежит')
        }).catch(() => {})
        return
      }

      if ((m = /^возьми\s+(.+)$/.exec(t))) {
        const q = m[1].trim()
        actions.equipByQuery(q).then((res) => {
          if (res.ok) say(`взяла ${res.item}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
        return
      }

      if (t === 'сломай' || t === 'сломай это') {
        const owner = ownerEntity(bot, cfg)
        const hit = owner ? sight.ownerLookTarget(bot, owner, 8.0) : null
        if (!hit) { say('не вижу на какой блок ты смотришь'); return }
        actions.digBlock(hit.pos).then((res) => {
          if (res.ok) say(`сломала ${res.block}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
        return
      }

      if ((m = /^сломай\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)$/.exec(t))) {
        const pos = new Vec3(+m[1], +m[2], +m[3])
        actions.digBlock(pos).then((res) => {
          if (res.ok) say(res.alreadyAir ? 'там и так пусто' : `сломала ${res.block}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
        return
      }

      if ((m = /^сломай\s+(.+)$/.exec(t))) {
        const raw = m[1].trim()
        const names = RU_BLOCK_NAMES.get(raw) || hands.resolveQueryNames(raw)
        const pos = findNearestBlockByNames(bot, names, 16)
        if (!pos) { say(`не нашла ${raw} рядом`); return }
        actions.digBlock(pos).then((res) => {
          if (res.ok) say(`сломала ${res.block}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
        return
      }

      if ((m = /^поставь\s+(\S+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)$/.exec(t))) {
        const itemQ = m[1].trim()
        const pos = new Vec3(+m[2], +m[3], +m[4])
        actions.placeBlock(pos, itemQ).then((res) => {
          if (res.ok) say(`поставила ${res.placed}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
        return
      }

      if ((m = /^поставь\s+(.+)$/.exec(t))) {
        const itemQ = m[1].trim()
        const owner = ownerEntity(bot, cfg)
        const hit = owner ? sight.ownerLookTarget(bot, owner, 8.0) : null
        const dest = hit ? hit.pos.plus(hit.faceVec) : pickNearbyPlaceSpot(bot)
        if (!dest) { say('не вижу куда поставить'); return }
        actions.placeBlock(dest, itemQ).then((res) => {
          if (res.ok) say(`поставила ${res.placed}`)
          else if (!res.cancelled) say(formatFailReason(res))
        }).catch(() => {})
      }
    }

    const onDeath = () => actions.cancel('умерла')
    bus.on('owner_message', onOwnerMsg)
    bot.on('death', onDeath)

    const api = {
      sight,
      hands,
      ...actions
    }
    bot.interact = api

    return {
      api,
      stop () {
        actions.cancel('модуль остановлен')
        bus.removeListener('owner_message', onOwnerMsg)
        bot.removeListener('death', onDeath)
      }
    }
  }
}
