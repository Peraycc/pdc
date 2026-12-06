// Живые русские команды хозяина в чате + исполнение структурированных команд ядра (core_command).
const { Vec3 } = require('vec3')
const { GoalBlock, GoalNear } = require('../nav/goals')
const { ownerEntity, isOwner } = require('../core/owner')

const ALLOWED_CORE_CMDS = new Set([
  'come', 'rush', 'follow', 'stop', 'explore', 'goto',
  'gather', 'mine', 'make', 'smelt', 'build',
  'give', 'deposit', 'withdraw',
  'attack', 'hunt', 'guard',
  'eat', 'equip', 'sleep',
  'set_place', 'go_place', 'recover'
])

const ORE_ALIASES = new Map([
  ['уголь', 'coal'], ['угля', 'coal'], ['каменный уголь', 'coal'], ['coal', 'coal'],
  ['медь', 'copper'], ['меди', 'copper'], ['медную руду', 'copper'], ['copper', 'copper'],
  ['железо', 'iron'], ['железа', 'iron'], ['железную руду', 'iron'], ['iron', 'iron'], ['raw_iron', 'iron'],
  ['лазурит', 'lapis'], ['лазурита', 'lapis'], ['lapis', 'lapis'], ['lapis_lazuli', 'lapis'],
  ['золото', 'gold'], ['золота', 'gold'], ['золотую руду', 'gold'], ['gold', 'gold'], ['raw_gold', 'gold'],
  ['редстоун', 'redstone'], ['редстоуна', 'redstone'], ['красный камень', 'redstone'], ['красную пыль', 'redstone'], ['redstone', 'redstone'],
  ['алмаз', 'diamond'], ['алмазы', 'diamond'], ['алмазов', 'diamond'], ['алмазную руду', 'diamond'], ['diamond', 'diamond']
])

const STATION_MAP = new Map([
  ['факел', 'torch'], ['torch', 'torch'],
  ['верстак', 'crafting_table'], ['crafting_table', 'crafting_table'],
  ['печку', 'furnace'], ['печь', 'furnace'], ['печка', 'furnace'], ['furnace', 'furnace'],
  ['коптильню', 'smoker'], ['коптильня', 'smoker'], ['smoker', 'smoker'],
  ['плавильню', 'blast_furnace'], ['доменную печь', 'blast_furnace'], ['blast_furnace', 'blast_furnace'],
  ['сундук', 'chest'], ['chest', 'chest'],
  ['кровать', 'bed'], ['bed', 'bed'], ['white_bed', 'bed']
])

const PLACE_FORMS = new Map([
  ['базу', 'база'], ['базе', 'база'], ['базы', 'база'],
  ['дом', 'дом'], ['домой', 'дом'], ['дому', 'дом'], ['дома', 'дом'],
  ['шахту', 'шахта'], ['шахте', 'шахта'],
  ['ферму', 'ферма'], ['ферме', 'ферма'],
  ['деревню', 'деревня'], ['деревне', 'деревня'],
  ['кузницу', 'кузница'], ['кузнице', 'кузница'],
  ['лесопилку', 'лесопилка'], ['лесопилке', 'лесопилка'],
  ['склад', 'склад'], ['складу', 'склад'],
  ['портал', 'портал'], ['порталу', 'портал']
])

function cleanSegment (raw) {
  return String(raw || '')
    .trim()
    .replace(/^[.,!?;:]+|[.,!?;:]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

function normMatch (s) {
  return cleanSegment(s).toLowerCase().replace(/ё/g, 'е')
}

function stripBotVocative (s) {
  return s.replace(/^пур(?:\s*,|\s+)\s*/i, '').trim()
}

function normalizePlaceName (raw) {
  const cleaned = cleanSegment(raw).replace(/^["'«»]+|["'«»]+$/g, '').trim()
  const key = cleaned.toLowerCase().replace(/ё/g, 'е')
  return PLACE_FORMS.get(key) || cleaned.toLowerCase()
}

function normalizeOreKey (raw) {
  if (!raw) return 'iron'
  const t = normMatch(raw).replace(/\s+\d+$/, '').replace(/^\d+\s+/, '').trim()
  if (ORE_ALIASES.has(t)) return ORE_ALIASES.get(t)
  for (const [k, v] of ORE_ALIASES.entries()) {
    if (t.includes(k)) return v
  }
  return 'iron'
}

function extractTrailingOrLeadingCount (raw, fallback = null) {
  const s = cleanSegment(raw)
  let m = /^(\d+)\s+(.+)$/.exec(s)
  if (m) return { count: Math.max(1, Math.min(512, +m[1])), rest: m[2].trim() }
  m = /^(.+?)\s+(\d+)$/.exec(s)
  if (m) return { count: Math.max(1, Math.min(512, +m[2])), rest: m[1].trim() }
  return { count: fallback, rest: s }
}

function splitCompound (text) {
  const raw = cleanSegment(text)
  if (!raw) return []
  return raw
    .split(/\s*(?:,\s*)?(?:(?:а|и)\s+)?(?:потом|затем)\s+/i)
    .map(cleanSegment)
    .filter(Boolean)
}

function parseSingleCommand (rawSeg) {
  const orig = cleanSegment(rawSeg)
  if (!orig) return null
  const strippedOrig = stripBotVocative(orig)
  const hadVocative = strippedOrig !== orig
  const t = normMatch(strippedOrig)
  if (!t) return null

  let m

  // Навигация и прогулка (совместимо с nav.js / explore.js, в том числе внутри цепочек «потом»)
  if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне)$/.test(t)) {
    return { kind: 'nav_come', hurry: /беги|бегом|быстро/.test(t), hadVocative }
  }
  if (/^(за мной|следуй|иди за мной)$/.test(t)) {
    return { kind: 'nav_follow', hadVocative }
  }
  if (/^(стой|стоп|стоять)$/.test(t)) {
    return { kind: 'nav_stop', hadVocative }
  }
  if ((m = /^гуляй(?:\s+(\d+))?$/.exec(t))) {
    return { kind: 'explore', radius: m[1] ? +m[1] : 30, hadVocative }
  }
  if ((m = /^иди\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)$/.exec(t))) {
    return { kind: 'nav_goto', x: +m[1], y: +m[2], z: +m[3], hadVocative }
  }

  // Отмена и повтор
  if (/^(отмена|отмени|хватит|прекрати|отбой|стоп задачи)$/.test(t)) {
    return { kind: 'cancel' }
  }
  if (/^(еще|еще раз|повтори)$/.test(t)) {
    return { kind: 'repeat' }
  }

  // Сон / еда / экипировка / возврат вещей
  if (/^(ложись спать|ляг спать|иди спать|ложись|спи|спать)$/.test(t)) {
    return { kind: 'sleep' }
  }
  if (/^(поешь|перекуси|ешь|скушай|покушай)(?:\s+что-нибудь|\s+еду)?$/.test(t)) {
    return { kind: 'eat' }
  }
  if (/^(экипируйся|надень броню|одень броню|оденься|вооружись|снарядись)$/.test(t)) {
    return { kind: 'equip' }
  }
  if (/^(верни вещи|забери вещи|сбегай за вещами|подбери вещи|верни лут)$/.test(t)) {
    return { kind: 'recover' }
  }

  // Сундуки (проверяем до общих глаголов «собери/возьми/забери»)
  if ((m = /^(?:сложи|убери|выгрузи|положи)\s+в\s+сундук(?:\s+(.+))?$/.exec(t))) {
    return { kind: 'deposit', arg: (m[1] || '').trim() }
  }
  if ((m = /^(?:сложи|убери|выгрузи|положи)\s+(.+?)\s+в\s+сундук$/.exec(t))) {
    return { kind: 'deposit', arg: (m[1] || '').trim() }
  }
  if ((m = /^(?:возьми|достань|забери)\s+из\s+сундука\s+(.+)$/.exec(t))) {
    return { kind: 'withdraw', arg: m[1].trim() }
  }
  if ((m = /^(?:возьми|достань|забери)\s+(.+?)\s+из\s+сундука$/.exec(t))) {
    return { kind: 'withdraw', arg: m[1].trim() }
  }

  // Дерево и сбор ресурсов
  if ((m = /^(?:наруби|сруби|поруби)(?:\s+(.+))?$/.exec(t))) {
    return { kind: 'chop', arg: (m[1] || 'дерево 4').trim() }
  }
  if ((m = /^(?:добудь|собери|накопай|нарви|настриги)\s+(.+)$/.exec(t))) {
    return { kind: 'gather', arg: m[1].trim() }
  }

  // Шахта
  if ((m = /^(?:копай шахту|иди в шахту|в шахту)(?:\s+(?:за\s+|на\s+)?(.+))?$/.exec(t))) {
    return { kind: 'mine', arg: (m[1] || '').trim() }
  }
  if ((m = /^копай\s+(.+)$/.exec(t))) {
    return { kind: 'mine', arg: m[1].trim() }
  }

  // Крафт и плавка
  if ((m = /^(?:сделай|скрафти|изготовь|смастери|выкуй)\s+(.+)$/.exec(t))) {
    return { kind: 'make', arg: m[1].trim() }
  }
  if ((m = /^(?:переплавь|выплавь|расплавь|пожарь|приготовь|запеки)\s+(.+)$/.exec(t))) {
    return { kind: 'smelt', arg: m[1].trim() }
  }

  // Строительство и установка блоков
  if (/^построй\s+(?:укрытие|коробку|времянку|домик|будку|убежище)$/.test(t)) {
    return { kind: 'build', structure: 'shelter', count: 1 }
  }
  if ((m = /^построй\s+мост(?:\s+(\d+))?$/.exec(t))) {
    return { kind: 'build', structure: 'bridge', count: m[1] ? +m[1] : 5 }
  }
  if ((m = /^построй\s+(?:лестницу|ступеньки|подъем)(?:\s+(\d+))?$/.exec(t))) {
    return { kind: 'build', structure: 'stairs', count: m[1] ? +m[1] : 5 }
  }
  if ((m = /^построй\s+стену(?:\s+(\d+))?$/.exec(t))) {
    return { kind: 'build', structure: 'wall', count: m[1] ? +m[1] : 5 }
  }
  if ((m = /^(?:поставь|воткни|установи)\s+(факел|верстак|печку|печь|коптильню|плавильню|доменную печь|сундук|кровать)$/.exec(t))) {
    return { kind: 'place_station', station: STATION_MAP.get(m[1]) || m[1] }
  }

  // Бой, охота, охрана
  if ((m = /^(?:убей|атакуй|бей|вдарь)(?:\s+(.+))?$/.exec(t))) {
    return { kind: 'attack', arg: (m[1] || '').trim() }
  }
  if ((m = /^(?:охоться|поохоться)(?:\s+(?:на\s+|за\s+)?(.+))?$/.exec(t))) {
    return { kind: 'hunt', arg: (m[1] || '').trim() }
  }
  if (/^(защищай|охраняй|прикрой|прикрывай)(?:\s+меня)?$/.test(t)) {
    return { kind: 'guard' }
  }

  // Передача предметов
  if ((m = /^(?:дай|скинь|выброси|выкинь|отдай|передай)\s+(?:мне\s+)?(.+)$/.exec(t))) {
    return { kind: 'give', arg: m[1].trim() }
  }

  // Места и точки памяти
  if ((m = /^(?:здесь|тут)\s+([а-яa-z0-9_-]{2,30})$/i.exec(strippedOrig)) && !/^(?:что|кто|как|пусто|хорошо|ладно|темно|светло|красиво)$/i.test(m[1])) {
    return { kind: 'set_place', place: normalizePlaceName(m[1]) }
  }
  if ((m = /^(?:запомни|сохрани|отметь)\s+(?:место\s+|точку\s+|здесь\s+|тут\s+)?(.+)$/i.exec(strippedOrig))) {
    return { kind: 'set_place', place: normalizePlaceName(m[1]) }
  }
  if (/^(домой|иди домой|беги домой)$/.test(t)) {
    return { kind: 'go_place', place: 'дом', hurry: /^беги/.test(t) }
  }
  if (/^(на базу|иди на базу|беги на базу)$/.test(t)) {
    return { kind: 'go_place', place: 'база', hurry: /^беги/.test(t) }
  }
  if ((m = /^(?:иди|беги)\s+(?:на|к|в)\s+(.+)$/i.exec(strippedOrig))) {
    const rawPlace = normMatch(m[1])
    if (!/^(мне|мной|шахту|спать|-?\d+)/.test(rawPlace)) {
      return { kind: 'go_place', place: normalizePlaceName(m[1]), hurry: /^беги/i.test(strippedOrig) }
    }
  }
  if (/^(места|точки|список мест|какие места(?:\s+помнишь)?)$/.test(t)) {
    return { kind: 'list_places' }
  }

  // Инвентарь и статус
  if (/^(инвентарь|что у тебя|что в инвентаре|что в карманах|карманы|сумка)$/.test(t)) {
    return { kind: 'inventory' }
  }
  if (/^(статус|хп|сколько хп|здоровье|жизни|сытость)$/.test(t)) {
    return { kind: 'status' }
  }

  return null
}

function parseCommandChain (text) {
  const parts = splitCompound(text)
  if (!parts.length) return null
  const parsed = []
  for (const p of parts) {
    const cmd = parseSingleCommand(p)
    if (!cmd) return null
    parsed.push(cmd)
  }
  return parsed
}

function isOwnerCommandText (text) {
  return parseCommandChain(text) !== null
}

module.exports = {
  name: 'commands',
  deps: ['nav', 'agency', 'survival', 'combat', 'skills'],
  ALLOWED_CORE_CMDS,
  parseSingleCommand,
  parseCommandChain,
  isOwnerCommandText,
  init (ctx) {
    const { bot, cfg, bus, log, modules } = ctx
    const nav = ctx.nav || (modules.nav && modules.nav.api) || (bot.pur && bot.pur.nav)
    const agencyMod = modules.agency || {}
    const agency = ctx.agency || agencyMod.api || (bot.pur && bot.pur.agency)
    const PRIORITY = agencyMod.PRIORITY || (agency && agency.PRIORITY) || { REFLEX: 100, COMBAT: 80, COMMAND: 50, NEED: 30, IDLE: 10 }
    const human = ctx.human || agencyMod.human || (agency && agency.human) || (bot.pur && bot.pur.human)
    const memory = ctx.memory || agencyMod.memory || (agency && agency.memory) || (bot.pur && bot.pur.memory)
    const survival = ctx.survival || (modules.survival && modules.survival.api) || (bot.pur && bot.pur.survival)
    const combat = ctx.combat || (modules.combat && modules.combat.api) || (bot.pur && bot.pur.combat)
    const skills = ctx.skills || (modules.skills && modules.skills.api) || (bot.pur && bot.pur.skills)
    const getExplore = () => (modules.explore && modules.explore.api) || bot.explore || null

    const skillCtx = {
      ...ctx,
      nav,
      agency,
      human,
      memory,
      survival,
      combat,
      skills
    }

    const mcData = skills && typeof skills.getMcData === 'function'
      ? skills.getMcData(bot.version || cfg.version || '1.21.1')
      : require('minecraft-data')(bot.version || cfg.version || '1.21.1')

    let lastRepeatableText = null
    let chainEpoch = 0

    const say = (text) => {
      if (!text) return
      const msg = String(text).trim().toLowerCase()
      log('команды', msg)
      try { bot.chat(msg) } catch (_) {}
    }

    const ru = (idOrQuery) => {
      if (!idOrQuery) return 'предмет'
      if (skills && typeof skills.ruName === 'function') {
        const n = skills.ruName(idOrQuery, mcData)
        if (n) return String(n).toLowerCase()
      }
      return String(idOrQuery).replace(/_/g, ' ').toLowerCase()
    }

    const emitCoreTaskEvent = (ok, cmdName, info = {}) => {
      const ev = {
        kind: ok ? 'task_done' : 'task_failed',
        cmd: cmdName,
        task: info.task || cmdName,
        ...(info.item ? { item: info.item } : {}),
        ...(info.count ? { count: info.count } : {}),
        ...(info.reason ? { reason: info.reason } : {}),
        ...(info.summary ? { summary: info.summary } : {})
      }
      bot.emit('pur_event', ev)
    }

    const ownerEnt = () => ownerEntity(bot, cfg)

    const lookDirHorizontal = () => {
      const yaw = (bot.entity && typeof bot.entity.yaw === 'number') ? bot.entity.yaw : 0
      const dx = -Math.sin(yaw)
      const dz = -Math.cos(yaw)
      if (Math.abs(dx) >= Math.abs(dz)) return new Vec3(dx >= 0 ? 1 : -1, 0, 0)
      return new Vec3(0, 0, dz >= 0 ? 1 : -1)
    }

    const parseItemArg = (rawArg, defaultCount = 1) => {
      if (skills && typeof skills.parseItemAndCount === 'function') {
        const parsed = skills.parseItemAndCount(rawArg, mcData)
        if (parsed) {
          const id = (parsed.resolved && parsed.resolved.id) || parsed.query || rawArg
          return {
            query: parsed.query || rawArg,
            resolved: parsed.resolved || null,
            id,
            count: parsed.count || defaultCount
          }
        }
      }
      const { count, rest } = extractTrailingOrLeadingCount(rawArg, defaultCount)
      const res = skills && typeof skills.resolveItem === 'function' ? skills.resolveItem(rest, mcData) : null
      return {
        query: rest,
        resolved: res,
        id: (res && res.id) || rest,
        count: count || defaultCount
      }
    }

    const cancelAllActive = (reason = 'cancel') => {
      chainEpoch++
      const exp = getExplore()
      if (exp && typeof exp.stop === 'function' && exp.isActive && exp.isActive()) exp.stop(reason)
      if (combat && typeof combat.stopCombat === 'function') {
        try { combat.stopCombat('cancel') } catch (_) {}
      }
      if (agency) {
        try {
          if (typeof agency.cancelAll === 'function') agency.cancelAll(reason)
          else if (typeof agency.cancel === 'function') agency.cancel(reason)
          else if (typeof agency.cancelCurrent === 'function') agency.cancelCurrent(reason)
        } catch (_) {}
      }
      if (nav && typeof nav.stop === 'function') {
        try { nav.stop() } catch (_) {}
      }
    }

    const runAgencyTask = async (name, fn, opts = {}) => {
      if (agency && typeof agency.run === 'function') {
        return agency.run({
          id: opts.id || `${name}_${Date.now()}`,
          name,
          priority: opts.priority || PRIORITY.COMMAND,
          resumable: !!opts.resumable,
          preemptible: opts.preemptible !== false,
          meta: opts.meta || {},
          fn
        })
      }
      const fallbackAct = {
        id: name,
        name,
        priority: PRIORITY.COMMAND,
        cancelled: () => false,
        check () {},
        sleep: (ms) => new Promise(r => setTimeout(r, ctx.fastMode ? 5 : ms)),
        setDetail () {},
        holdHead: async () => {}
      }
      return fn(fallbackAct)
    }

    // Подойти к игроку (≤ 2.5 м), плавно посмотреть в глаза и скинуть предмет
    async function giveItemToPlayer (act, rawItemQuery, requestedCount = 1, targetPlayerName = null) {
      const invItems = (bot.inventory && typeof bot.inventory.items === 'function') ? bot.inventory.items() : []
      const parsed = parseItemArg(rawItemQuery, requestedCount)
      const count = requestedCount || parsed.count || 1
      const resolved = parsed.resolved || (skills && skills.resolveItem ? skills.resolveItem(rawItemQuery, mcData) : null)

      const matchItem = (it) => {
        if (!it || it.count <= 0) return false
        const qNorm = normMatch(parsed.query || rawItemQuery)
        if (it.name === parsed.id || it.name === rawItemQuery) return true
        if (resolved) {
          if (it.name === resolved.id) return true
          if (Array.isArray(resolved.items) && resolved.items.includes(it.name)) return true
          if (resolved.generic) {
            if (resolved.category === 'log' && /_log$|_stem$/.test(it.name)) return true
            if (resolved.category === 'planks' && /_planks$/.test(it.name)) return true
            if (resolved.category === 'wool' && /_wool$/.test(it.name)) return true
            if (resolved.category === 'bed' && /_bed$/.test(it.name)) return true
            if (resolved.category === 'food' && skills && Array.isArray(skills.FOOD_ITEMS) && skills.FOOD_ITEMS.includes(it.name)) return true
          }
        }
        if (/^(дерев|бревн)/.test(qNorm) && /_log$|_stem$/.test(it.name)) return true
        if (/^доск/.test(qNorm) && /_planks$/.test(it.name)) return true
        if (/^шерст/.test(qNorm) && /_wool$/.test(it.name)) return true
        if (/^кроват/.test(qNorm) && /_bed$/.test(it.name)) return true
        if (/^(еда|еду|поесть|мясо)/.test(qNorm) && /cooked_|bread|apple|carrot|baked_potato|steak|beef|porkchop|mutton|chicken/.test(it.name)) return true
        return ru(it.name) === qNorm
      }

      const matching = invItems.filter(matchItem)
      if (!matching.length) {
        return { ok: false, tossed: 0, item: parsed.id, reason: 'нет предмета в инвентаре' }
      }

      let targetEnt = null
      if (targetPlayerName && bot.players && bot.players[targetPlayerName] && bot.players[targetPlayerName].entity) {
        targetEnt = bot.players[targetPlayerName].entity
      } else if (targetPlayerName && bot.players) {
        for (const pl of Object.values(bot.players)) {
          if (pl && pl.username && pl.username.toLowerCase() === String(targetPlayerName).toLowerCase() && pl.entity) {
            targetEnt = pl.entity
            break
          }
        }
      }
      if (!targetEnt) targetEnt = ownerEnt()

      if (targetEnt && targetEnt.position && bot.entity && bot.entity.position) {
        const dist = bot.entity.position.distanceTo(targetEnt.position)
        if (dist > 2.5 && nav && typeof nav.goto === 'function') {
          await nav.goto(new GoalNear(targetEnt.position.x, targetEnt.position.y, targetEnt.position.z, 2.1), { timeoutMs: 25000 })
        }
        if (act && act.check) act.check()
        const eyePos = targetEnt.position.offset(0, 1.62, 0)
        if (human && typeof human.lookAtSmooth === 'function') {
          await human.lookAtSmooth(eyePos, { speed: 'normal', holdMs: 1400 })
        } else if (nav && nav.head) {
          if (nav.head.hold) nav.head.hold(1.4)
          nav.head.lookAtPoint(eyePos, 'normal')
          await act.sleep(ctx.fastMode ? 10 : 220)
        }
      }

      await act.sleep(ctx.fastMode ? 5 : 140)

      let left = count
      let tossed = 0
      const chosenName = matching[0].name
      for (const st of matching) {
        if (left <= 0) break
        if (act && act.check) act.check()
        const take = Math.min(left, st.count)
        if (take <= 0) continue
        const typeId = st.type != null ? st.type : (mcData.itemsByName[st.name] && mcData.itemsByName[st.name].id)
        if (typeof bot.toss === 'function') {
          await bot.toss(typeId, st.metadata ?? null, take)
        } else if (typeof bot.tossStack === 'function') {
          await bot.tossStack(st)
        } else {
          return { ok: false, tossed, item: chosenName, reason: 'нет метода toss' }
        }
        tossed += take
        left -= take
        if (left > 0) await act.sleep(ctx.fastMode ? 5 : 120)
      }

      return { ok: tossed > 0, tossed, item: chosenName }
    }

    async function placeStationOrTorch (act, stationKey) {
      if (stationKey === 'torch') {
        const hasTorch = (bot.inventory.items() || []).some(i => i.name === 'torch' && i.count > 0)
        if (!hasTorch && skills && typeof skills.achieveItem === 'function') {
          await skills.achieveItem(skillCtx, act, 'torch', 4)
        }
        return skills.placeTorchHere(skillCtx, act)
      }
      let itemName = stationKey
      if (stationKey === 'bed') {
        const invBed = (bot.inventory.items() || []).find(i => /_bed$/.test(i.name) && i.count > 0)
        itemName = invBed ? invBed.name : 'white_bed'
      }
      const hasStation = (bot.inventory.items() || []).some(i => (i.name === itemName || (stationKey === 'bed' && /_bed$/.test(i.name))) && i.count > 0)
      if (!hasStation && skills && typeof skills.craftItem === 'function') {
        await skills.craftItem(skillCtx, act, itemName, 1)
      }
      return skills.placeWorkstation(skillCtx, act, itemName)
    }

    async function executeBuildStructure (act, structureRaw, count = 5) {
      const s = normMatch(structureRaw)
      if (s === 'shelter' || s === 'укрытие' || s === 'домик' || s === 'коробка') {
        return skills.buildShelter(skillCtx, act)
      }
      if (s === 'bridge' || s === 'мост') {
        return skills.buildBridge(skillCtx, act, count || 5, lookDirHorizontal())
      }
      if (s === 'stairs' || s === 'лестница' || s === 'ступеньки') {
        return skills.buildStairs(skillCtx, act, count || 5, lookDirHorizontal())
      }
      if (s === 'wall' || s === 'стена') {
        return skills.buildWall(skillCtx, act, count || 5, 3, lookDirHorizontal())
      }
      if (STATION_MAP.has(s)) {
        return placeStationOrTorch(act, STATION_MAP.get(s))
      }
      return { ok: false, reason: 'неизвестная постройка: ' + structureRaw }
    }

    async function executeParsedStep (step, { isStepInChain = false } = {}) {
      switch (step.kind) {
        case 'cancel': {
          cancelAllActive('хозяин отменил')
          if (agency && typeof agency.setMode === 'function') agency.setMode('free')
          bot.emit('pur_event', { kind: 'owner_stop', reason: 'cancel', summary: 'хозяин отменил задачу' })
          say('ладно, отменяю')
          return { ok: true }
        }
        case 'nav_stop': {
          cancelAllActive('стой')
          if (agency && typeof agency.setMode === 'function') agency.setMode('stay')
          bot.emit('pur_event', { kind: 'owner_stop', reason: 'stop', summary: 'хозяин сказал стой' })
          return { ok: true }
        }
        case 'nav_come': {
          const wasBusy = (agency && agency.busy && agency.busy()) || (combat && combat.isFighting && combat.isFighting())
          if (wasBusy || isStepInChain || step.hadVocative) {
            if (wasBusy) cancelAllActive('ко мне')
            if (agency && typeof agency.setMode === 'function') agency.setMode('free')
            const o = ownerEnt()
            if (!o) { say('не вижу тебя рядом'); return { ok: false, reason: 'не вижу хозяина' } }
            await nav.goto(new GoalNear(o.position.x, o.position.y + 0.6, o.position.z, 1.5), { hurry: !!step.hurry })
          } else if (agency && typeof agency.setMode === 'function') {
            agency.setMode('free')
          }
          return { ok: true }
        }
        case 'nav_follow': {
          const wasBusy = (agency && agency.busy && agency.busy()) || (combat && combat.isFighting && combat.isFighting())
          if (wasBusy) cancelAllActive('за мной')
          if (agency && typeof agency.setMode === 'function') agency.setMode('follow')
          if (wasBusy || isStepInChain || step.hadVocative) {
            const o = ownerEnt()
            if (o) nav.follow(o, 2.5, { resolve: ownerEnt })
          }
          return { ok: true }
        }
        case 'nav_goto': {
          const wasBusy = (agency && agency.busy && agency.busy()) || (combat && combat.isFighting && combat.isFighting())
          if (wasBusy || isStepInChain || step.hadVocative) {
            if (wasBusy) cancelAllActive('иди на координаты')
            if (agency && typeof agency.setMode === 'function') agency.setMode('free')
            await nav.goto(new GoalBlock(step.x, step.y, step.z))
          } else if (agency && typeof agency.setMode === 'function') {
            agency.setMode('free')
          }
          return { ok: true }
        }
        case 'explore': {
          const wasBusy = (agency && agency.busy && agency.busy()) || (combat && combat.isFighting && combat.isFighting())
          if (wasBusy) cancelAllActive('гуляй')
          if (agency && typeof agency.setMode === 'function') agency.setMode('free')
          if (isStepInChain || step.hadVocative) {
            const exp = getExplore()
            if (exp && typeof exp.start === 'function') exp.start(step.radius)
          }
          return { ok: true }
        }
        case 'chop': {
          const { count, rest } = extractTrailingOrLeadingCount(step.arg || 'дерево', 4)
          const q = normMatch(rest)
          let key = 'log'
          if (q && !/^(дерев|бревн|дров)/.test(q)) {
            const r = skills && skills.resolveItem ? skills.resolveItem(rest, mcData) : null
            if (r && r.id) key = r.id
          }
          const res = await runAgencyTask('рубка дерева', (act) => skills.gatherResource(skillCtx, act, key, count || 4), { resumable: true })
          if (res && res.ok) {
            say(`нарубила ${ru(res.item || key)} x${res.gathered || count}`)
            return res
          }
          say(`не вышло нарубить дерево${res && res.reason ? ' (' + res.reason + ')' : ''}`)
          return res || { ok: false }
        }
        case 'gather': {
          const parsed = parseItemArg(step.arg, 4)
          const key = (parsed.resolved && parsed.resolved.generic && parsed.resolved.category === 'log')
            ? 'log'
            : (parsed.id || parsed.query)
          const res = await runAgencyTask('добыча ресурса', (act) => skills.gatherResource(skillCtx, act, key, parsed.count), { resumable: true })
          if (res && res.ok) {
            say(`добыла ${ru(res.item || key)} x${res.gathered || parsed.count}`)
            return res
          }
          if (res && res.reason === 'missing_tool' && res.neededTool) {
            say(`нужна ${ru(res.neededTool)}, без неё не выкопаю`)
          } else {
            say(`не нашла ${ru(key)} поблизости`)
          }
          return res || { ok: false }
        }
        case 'mine': {
          const { count, rest } = extractTrailingOrLeadingCount(step.arg || 'железо', 8)
          const targetOre = normalizeOreKey(rest || 'iron')
          const res = await runAgencyTask('шахта', (act) => skills.mineSession(skillCtx, act, { targetOre, count: count || 8 }), { resumable: true })
          if (res && res.ok) {
            say(`вернулась из шахты: ${ru(res.item || targetOre)} x${res.gathered || 0}`)
            return res
          }
          if (res && res.neededTool) {
            say(`для шахты нужна ${ru(res.neededTool)}`)
          } else {
            say(`в шахте пока пусто${res && res.reason ? ': ' + res.reason : ''}`)
          }
          return res || { ok: false }
        }
        case 'make': {
          const parsed = parseItemArg(step.arg, 1)
          const target = parsed.query || parsed.id
          const res = await runAgencyTask('крафт', (act) => skills.achieveItem(skillCtx, act, target, parsed.count), { resumable: true })
          if (res && res.ok) {
            say(`готово, сделала ${ru(res.item || parsed.id)}${parsed.count > 1 ? ' x' + parsed.count : ''}`)
            return res
          }
          say(`не хватило ресурсов на ${ru(parsed.id || target)}`)
          return res || { ok: false }
        }
        case 'smelt': {
          const parsed = parseItemArg(step.arg, 1)
          let target = parsed.id || parsed.query
          if (/^(мясо|еду|еда)$/.test(normMatch(parsed.query))) {
            const rawFood = (bot.inventory.items() || []).find(i =>
              /^(beef|porkchop|mutton|chicken|rabbit|cod|salmon|potato|kelp)$/.test(i.name)
            )
            if (rawFood) target = rawFood.name
          }
          const res = await runAgencyTask('плавка', (act) => skills.smeltItem(skillCtx, act, target, parsed.count, { autoFurnace: true }))
          if (res && res.ok) {
            say(`переплавила: ${ru(res.item || target)} x${res.smelted || parsed.count}`)
            return res
          }
          say(`не получилось переплавить ${ru(target)}`)
          return res || { ok: false }
        }
        case 'build': {
          const res = await runAgencyTask('стройка', (act) => executeBuildStructure(act, step.structure, step.count))
          if (res && res.ok) {
            say('готово, построила')
            return res
          }
          say(`не вышло построить${res && res.reason ? ': ' + res.reason : ''}`)
          return res || { ok: false }
        }
        case 'place_station': {
          const res = await runAgencyTask('установка блока', (act) => placeStationOrTorch(act, step.station))
          if (res && res.ok) {
            say(`поставила ${ru(step.station === 'bed' ? 'white_bed' : step.station)}`)
            return res
          }
          say(`не получилось поставить ${ru(step.station === 'bed' ? 'white_bed' : step.station)}`)
          return res || { ok: false }
        }
        case 'attack': {
          let target = 'nearest'
          if (step.arg) {
            const mob = skills && skills.resolveMob ? skills.resolveMob(step.arg, mcData) : null
            target = (mob && mob.id) || step.arg
          }
          const res = await combat.attackTarget(target)
          if (res && res.ok) {
            say(res.killed ? `разобралась с ${ru(res.targetName || target)}` : 'отогнала')
            return res
          }
          say('врагов рядом не вижу')
          return res || { ok: false }
        }
        case 'hunt': {
          const { count, rest } = extractTrailingOrLeadingCount(step.arg || 'мясо', 2)
          let query = rest || 'meat'
          const mob = skills && skills.resolveMob ? skills.resolveMob(rest, mcData) : null
          const item = skills && skills.resolveItem ? skills.resolveItem(rest, mcData) : null
          if (mob && mob.id) query = mob.id
          else if (item && item.id) query = item.generic && item.category === 'wool' ? 'wool' : item.id
          const res = await runAgencyTask('охота', (act) => combat.hunt(query, count || 2, { act }))
          if (res && res.ok) {
            say(`поохотилась, добыто x${res.gained || res.kills || 1}`)
            return res
          }
          say('дичи поблизости не видно')
          return res || { ok: false }
        }
        case 'guard': {
          const res = combat.guard()
          say('прикрываю, держусь рядом')
          return res || { ok: true }
        }
        case 'eat': {
          const res = await survival.eatNow()
          if (res && res.ok === false) {
            say(bot.food >= 20 ? 'я сыта' : 'нечего поесть')
            return res
          }
          say('перекусила')
          return res || { ok: true }
        }
        case 'equip': {
          const res = await survival.equipBestGear()
          say('проверила снаряжение')
          return res || { ok: true }
        }
        case 'sleep': {
          const res = await survival.sleepNow()
          if (res && res.ok) {
            say('легла спать')
            return res
          }
          say('сейчас не лечь — нет кровати рядом или ещё день')
          return res || { ok: false }
        }
        case 'recover': {
          const res = await survival.recoverLastDeath()
          if (res && res.ok) {
            say('вернула вещи с места смерти')
            return res
          }
          say('нечего возвращать или точка смерти уже устарела')
          return res || { ok: false }
        }
        case 'give': {
          const parsed = parseItemArg(step.arg, 1)
          const res = await runAgencyTask('передача предмета', (act) => giveItemToPlayer(act, step.arg, parsed.count, cfg.owner))
          if (res && res.ok) {
            say(`держи, скинула ${ru(res.item)} x${res.tossed}`)
            return res
          }
          say(`у меня нет ${ru(parsed.id || parsed.query)}`)
          return res || { ok: false }
        }
        case 'deposit': {
          const raw = normMatch(step.arg || '')
          const isAll = !raw || /^(вещи|все|лут|ресурсы|хлам)$/.test(raw)
          let filter = null
          if (!isAll) {
            const parsed = parseItemArg(step.arg, null)
            filter = parsed.id || parsed.query
          }
          const res = await runAgencyTask('склад в сундук', (act) => skills.depositItems(skillCtx, act, filter))
          if (res && res.ok) {
            say(res.total > 0 ? `сложила в сундук (${res.total} шт.)` : 'лишних вещей для сундука нет')
            return res
          }
          say('рядом нет подходящего сундука')
          return res || { ok: false }
        }
        case 'withdraw': {
          const parsed = parseItemArg(step.arg, 1)
          const res = await runAgencyTask('взять из сундука', (act) => skills.withdrawItems(skillCtx, act, parsed.id || parsed.query, parsed.count))
          if (res && res.ok && res.withdrawn > 0) {
            say(`взяла из сундука ${ru(parsed.id || parsed.query)} x${res.withdrawn}`)
            return res
          }
          say(`в сундуках не нашлось ${ru(parsed.id || parsed.query)}`)
          return res || { ok: false }
        }
        case 'set_place': {
          if (!bot.entity || !memory || typeof memory.setPlace !== 'function') return { ok: false }
          const p = bot.entity.position
          const dim = (bot.game && bot.game.dimension) || 'overworld'
          memory.setPlace(step.place, p, dim)
          say(`запомнила точку «${step.place}» (${Math.round(p.x)}, ${Math.round(p.y)}, ${Math.round(p.z)})`)
          return { ok: true }
        }
        case 'go_place': {
          if (!memory || typeof memory.getPlace !== 'function') return { ok: false }
          let pl = memory.getPlace(step.place)
          if (!pl && (step.place === 'дом' || step.place === 'база')) {
            pl = memory.getPlace('база') || memory.getPlace('дом')
          }
          if (!pl) {
            say(`не знаю, где «${step.place}» — скажи «здесь ${step.place}»`)
            return { ok: false, reason: 'точка не найдена' }
          }
          const res = await runAgencyTask(`путь: ${pl.name || step.place}`, async () => {
            await nav.goto(new GoalNear(pl.x, pl.y, pl.z, 1.8), { hurry: !!step.hurry })
            return { ok: true }
          })
          say(`пришла на «${pl.name || step.place}»`)
          return res
        }
        case 'list_places': {
          const list = (memory && typeof memory.listPlaces === 'function') ? memory.listPlaces() : []
          if (!list || !list.length) {
            say('пока никаких мест не запоминала')
          } else {
            const txt = list.slice(0, 8).map(p => `${p.name || p.key} (${Math.round(p.x)}, ${Math.round(p.y)}, ${Math.round(p.z)})`).join(', ')
            say('помню места: ' + txt)
          }
          return { ok: true }
        }
        case 'inventory': {
          const items = (bot.inventory && typeof bot.inventory.items === 'function') ? bot.inventory.items() : []
          const counts = new Map()
          for (const i of items) {
            if (i && i.count > 0) counts.set(i.name, (counts.get(i.name) || 0) + i.count)
          }
          if (!counts.size) {
            say('в карманах пусто')
          } else {
            const top = [...counts.entries()].slice(0, 10).map(([n, c]) => c > 1 ? `${ru(n)} x${c}` : ru(n)).join(', ')
            say('у меня: ' + top)
          }
          return { ok: true }
        }
        case 'status': {
          const hp = Math.round(bot.health ?? 20)
          const food = Math.round(bot.food ?? 20)
          const st = agency && typeof agency.status === 'function' ? agency.status() : null
          const modeMap = { free: 'свободный', follow: 'за тобой', stay: 'жду', guard: 'охрана' }
          const curName = st && st.current ? (st.current.name || st.current) : (nav && nav.moving ? 'в пути' : 'свободна')
          const modeStr = st && st.mode ? (modeMap[st.mode] || st.mode) : 'свободный'
          say(`хп ${hp}/20, сытость ${food}/20, режим ${modeStr}, сейчас: ${curName}`)
          return { ok: true }
        }
        default:
          return { ok: false }
      }
    }

    const NON_REPEATABLE = new Set(['cancel', 'repeat', 'nav_stop', 'inventory', 'status', 'list_places'])

    async function handleOwnerText (rawText) {
      const steps = parseCommandChain(rawText)
      if (!steps || !steps.length) return false

      if (steps.length === 1 && steps[0].kind === 'repeat') {
        if (!lastRepeatableText) {
          say('пока нечего повторять')
          return true
        }
        return handleOwnerText(lastRepeatableText)
      }

      if (steps.some(s => !NON_REPEATABLE.has(s.kind))) {
        lastRepeatableText = rawText
      }

      const myEpoch = ++chainEpoch
      const isChain = steps.length > 1
      for (let i = 0; i < steps.length; i++) {
        if (myEpoch !== chainEpoch) break
        try {
          const res = await executeParsedStep(steps[i], { isStepInChain: isChain && i > 0 })
          if (isChain && res && res.ok === false) break
        } catch (err) {
          if (err && err.cancelled) break
          log('ошибка', 'команда: ' + (err && (err.stack || err.message || err)))
          break
        }
      }
      return true
    }

    // Приём структурированных команд из Python Core (core_command)
    async function handleCoreCommand (cmdObj) {
      if (!cmdObj || typeof cmdObj !== 'object') return false
      const cmd = String(cmdObj.cmd || '').trim().toLowerCase()
      if (!ALLOWED_CORE_CMDS.has(cmd)) return false

      try {
        switch (cmd) {
          case 'come':
          case 'rush': {
            cancelAllActive(cmd)
            if (agency && agency.setMode) agency.setMode('free')
            const o = ownerEnt()
            if (!o) {
              emitCoreTaskEvent(false, cmd, { reason: 'хозяина не видно рядом' })
              return false
            }
            await nav.goto(new GoalNear(o.position.x, o.position.y + 0.6, o.position.z, 1.5), { hurry: cmd === 'rush' })
            return true
          }
          case 'follow': {
            cancelAllActive('follow')
            if (agency && agency.setMode) agency.setMode('follow')
            const o = ownerEnt()
            if (!o) {
              emitCoreTaskEvent(false, 'follow', { reason: 'хозяина не видно рядом' })
              return false
            }
            nav.follow(o, 2.5, { resolve: ownerEnt })
            return true
          }
          case 'stop': {
            cancelAllActive('core_stop')
            if (agency && agency.setMode) agency.setMode('stay')
            return true
          }
          case 'explore': {
            cancelAllActive('core_explore')
            if (agency && agency.setMode) agency.setMode('free')
            const exp = getExplore()
            if (exp && typeof exp.start === 'function') exp.start(cmdObj.radius || 30)
            else bus.emit('owner_message', { text: 'гуляй ' + (cmdObj.radius || 30), from: cfg.owner, fromCore: true })
            return true
          }
          case 'goto': {
            if (cmdObj.x == null || cmdObj.y == null || cmdObj.z == null) return false
            await runAgencyTask('путь к точке', async () => {
              await nav.goto(new GoalBlock(+cmdObj.x, +cmdObj.y, +cmdObj.z))
            })
            emitCoreTaskEvent(true, 'goto', { summary: `дошла до (${Math.round(cmdObj.x)}, ${Math.round(cmdObj.y)}, ${Math.round(cmdObj.z)})` })
            return true
          }
          case 'gather': {
            const itemKey = cmdObj.item || cmdObj.target || 'log'
            const cnt = cmdObj.count || 4
            const res = await runAgencyTask('добыча', (act) => skills.gatherResource(skillCtx, act, itemKey, cnt), { resumable: true })
            emitCoreTaskEvent(!!(res && res.ok), 'gather', {
              item: (res && res.item) || itemKey,
              count: (res && res.gathered) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'mine': {
            const targetOre = normalizeOreKey(cmdObj.target || cmdObj.item || 'iron')
            const cnt = cmdObj.count || 8
            const res = await runAgencyTask('шахта', (act) => skills.mineSession(skillCtx, act, { targetOre, count: cnt }), { resumable: true })
            emitCoreTaskEvent(!!(res && res.ok), 'mine', {
              item: (res && res.item) || targetOre,
              count: (res && res.gathered) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'make': {
            const target = cmdObj.item || cmdObj.target
            if (!target) return false
            const cnt = cmdObj.count || 1
            const res = await runAgencyTask('крафт', (act) => skills.achieveItem(skillCtx, act, target, cnt), { resumable: true })
            emitCoreTaskEvent(!!(res && res.ok), 'make', {
              item: (res && res.item) || target,
              count: cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'smelt': {
            const target = cmdObj.item || cmdObj.target
            if (!target) return false
            const cnt = cmdObj.count || 1
            const res = await runAgencyTask('плавка', (act) => skills.smeltItem(skillCtx, act, target, cnt, { autoFurnace: true }))
            emitCoreTaskEvent(!!(res && res.ok), 'smelt', {
              item: (res && res.item) || target,
              count: (res && res.smelted) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'build': {
            const st = cmdObj.structure || cmdObj.item || 'shelter'
            const cnt = cmdObj.count || 5
            const res = await runAgencyTask('стройка', (act) => executeBuildStructure(act, st, cnt))
            emitCoreTaskEvent(!!(res && res.ok), 'build', {
              item: st,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'give': {
            const item = cmdObj.item || cmdObj.target
            if (!item) return false
            const cnt = cmdObj.count || 1
            const res = await runAgencyTask('передача предмета', (act) => giveItemToPlayer(act, item, cnt, cmdObj.target && cmdObj.item ? cmdObj.target : cfg.owner))
            emitCoreTaskEvent(!!(res && res.ok), 'give', {
              item: (res && res.item) || item,
              count: (res && res.tossed) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'deposit': {
            const filter = cmdObj.item || null
            const res = await runAgencyTask('склад в сундук', (act) => skills.depositItems(skillCtx, act, filter, { count: cmdObj.count }))
            emitCoreTaskEvent(!!(res && res.ok), 'deposit', {
              item: filter || 'вещи',
              count: res && res.total,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'withdraw': {
            const item = cmdObj.item || cmdObj.target
            if (!item) return false
            const cnt = cmdObj.count || 1
            const res = await runAgencyTask('взять из сундука', (act) => skills.withdrawItems(skillCtx, act, item, cnt))
            emitCoreTaskEvent(!!(res && res.ok), 'withdraw', {
              item,
              count: (res && res.withdrawn) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'attack': {
            const res = await combat.attackTarget(cmdObj.target || cmdObj.item || 'nearest')
            emitCoreTaskEvent(!!(res && res.ok), 'attack', {
              item: (res && res.targetName) || cmdObj.target,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'hunt': {
            const target = cmdObj.target || cmdObj.item || 'meat'
            const cnt = cmdObj.count || 2
            const res = await runAgencyTask('охота', (act) => combat.hunt(target, cnt, { act }))
            emitCoreTaskEvent(!!(res && res.ok), 'hunt', {
              item: target,
              count: (res && res.gained) || cnt,
              reason: res && res.reason
            })
            return !!(res && res.ok)
          }
          case 'guard': {
            combat.guard()
            return true
          }
          case 'eat': {
            const res = await survival.eatNow()
            return !!(res && res.ok !== false)
          }
          case 'equip': {
            const res = await survival.equipBestGear()
            return !!(res && res.ok !== false)
          }
          case 'sleep': {
            const res = await survival.sleepNow()
            emitCoreTaskEvent(!!(res && res.ok), 'sleep', { reason: res && res.reason })
            return !!(res && res.ok)
          }
          case 'set_place': {
            if (!cmdObj.place || !bot.entity || !memory) return false
            const p = bot.entity.position
            const dim = (bot.game && bot.game.dimension) || 'overworld'
            memory.setPlace(normalizePlaceName(cmdObj.place), p, dim)
            return true
          }
          case 'go_place': {
            if (!cmdObj.place || !memory) return false
            const pName = normalizePlaceName(cmdObj.place)
            const pl = memory.getPlace(pName) || ((pName === 'дом' || pName === 'база') ? (memory.getPlace('база') || memory.getPlace('дом')) : null)
            if (!pl) {
              emitCoreTaskEvent(false, 'go_place', { item: cmdObj.place, reason: 'точка не найдена' })
              return false
            }
            await runAgencyTask(`путь: ${pl.name || pName}`, async () => {
              await nav.goto(new GoalNear(pl.x, pl.y, pl.z, 1.8))
            })
            emitCoreTaskEvent(true, 'go_place', { item: pl.name || pName })
            return true
          }
          case 'recover': {
            const res = await survival.recoverLastDeath()
            emitCoreTaskEvent(!!(res && res.ok), 'recover', { reason: res && res.reason })
            return !!(res && res.ok)
          }
        }
      } catch (err) {
        if (!err || !err.cancelled) {
          emitCoreTaskEvent(false, cmd, { reason: (err && err.message) || 'ошибка выполнения' })
        }
        return false
      }
      return false
    }

    const onOwnerMessage = ({ text, from, fromCore }) => {
      if (fromCore) return
      if (from && cfg.owner && !isOwner(cfg, from)) return
      handleOwnerText(text).catch((e) => log('ошибка', 'owner_message: ' + (e && e.message)))
    }

    const onCoreCommand = (cmdObj) => {
      handleCoreCommand(cmdObj).catch((e) => log('ошибка', 'core_command: ' + (e && e.message)))
    }

    bus.on('owner_message', onOwnerMessage)
    bot.on('core_command', onCoreCommand)

    const api = {
      handleOwnerText,
      handleCoreCommand,
      giveItemToPlayer,
      cancelAllActive,
      isOwnerCommandText
    }
    ctx.commands = api
    if (bot) {
      bot.commands = api
      if (bot.pur) bot.pur.commands = api
    }

    return {
      api,
      stop () {
        bus.removeListener('owner_message', onOwnerMessage)
        bot.removeListener('core_command', onCoreCommand)
      }
    }
  }
}
