// Единая связка навыков (src/skills/*) с контекстом бота и модулями agency/nav/survival/combat.
const digMod = require('../skills/dig')
const gatherMod = require('../skills/gather')
const mineMod = require('../skills/mine')
const buildMod = require('../skills/build')
const storageMod = require('../skills/storage')
const namesMod = require('../skills/names')
const craftMod = require('../skills/craft')
const smeltMod = require('../skills/smelt')
const plannerMod = require('../skills/planner')

// Функции навыков, принимающие (ctx, ...) первым аргументом.
const CTX_FN_NAMES = new Set([
  'equipBestToolFor',
  'isSafeToDig',
  'checkDigSafety',
  'digBlock',
  'placeBlockAt',
  'collectDropsNear',
  'gatherResource',
  'fellTree',
  'mineVein',
  'mineSession',
  'buildShelter',
  'buildBridge',
  'buildStairs',
  'buildWall',
  'placeTorchHere',
  'placeWorkstation',
  'inspectChest',
  'depositItems',
  'withdrawItems',
  'craftItem',
  'smeltItem',
  'achieveItem',
  'achieveFood'
])

function takesCtxFirst (name, fn) {
  if (CTX_FN_NAMES.has(name)) return true
  const src = Function.prototype.toString.call(fn)
  return /^(?:async\s+)?(?:function\s*\w*\s*)?\(\s*ctx\b/.test(src)
}

function enrichCtx (callerCtx, baseCtx) {
  if (!callerCtx || callerCtx === baseCtx) return baseCtx
  if (
    callerCtx.nav &&
    callerCtx.agency &&
    callerCtx.human &&
    callerCtx.memory &&
    callerCtx.survival &&
    callerCtx.combat &&
    callerCtx.skills
  ) {
    return callerCtx
  }
  return {
    ...baseCtx,
    ...callerCtx,
    nav: callerCtx.nav || baseCtx.nav,
    agency: callerCtx.agency || baseCtx.agency,
    human: callerCtx.human || baseCtx.human,
    memory: callerCtx.memory || baseCtx.memory,
    survival: callerCtx.survival || baseCtx.survival,
    combat: callerCtx.combat || baseCtx.combat,
    skills: callerCtx.skills || baseCtx.skills
  }
}

function createSkills (ctx) {
  const bot = ctx.bot
  const mods = ctx.modules || {}
  if (bot && typeof bot.setMaxListeners === 'function' && (!bot.getMaxListeners || bot.getMaxListeners() < 32)) {
    bot.setMaxListeners(32)
  }
  if (ctx.bus && typeof ctx.bus.setMaxListeners === 'function' && (!ctx.bus.getMaxListeners || ctx.bus.getMaxListeners() < 32)) {
    ctx.bus.setMaxListeners(32)
  }

  const resolveNav = () => ctx.nav || (mods.nav && mods.nav.api) || (bot && bot.pur && bot.pur.nav) || (bot && bot.nav) || null
  const resolveAgency = () => ctx.agency || (mods.agency && mods.agency.api) || (bot && bot.pur && bot.pur.agency) || (bot && bot.agency) || null
  const resolveHuman = () => {
    const ag = resolveAgency()
    return ctx.human || (mods.agency && mods.agency.human) || (ag && ag.human) || (bot && bot.pur && bot.pur.human) || (bot && (bot.human || bot._purHuman)) || null
  }
  const resolveMemory = () => {
    const ag = resolveAgency()
    return ctx.memory || (mods.agency && mods.agency.memory) || (ag && ag.memory) || (bot && bot.pur && bot.pur.memory) || (bot && bot.memory) || null
  }
  const resolveSurvival = () => ctx.survival || (mods.survival && mods.survival.api) || (bot && bot.pur && bot.pur.survival) || (bot && bot.survival) || null
  const resolveCombat = () => ctx.combat || (mods.combat && mods.combat.api) || (bot && bot.pur && bot.pur.combat) || (bot && (bot.combat || bot._purCombat)) || null

  const skills = {}
  const liveCtx = {
    ...ctx,
    get nav () { return resolveNav() },
    get agency () { return resolveAgency() },
    get human () { return resolveHuman() },
    get memory () { return resolveMemory() },
    get survival () { return resolveSurvival() },
    get combat () { return resolveCombat() },
    skills
  }

  const sources = [digMod, gatherMod, mineMod, buildMod, storageMod, namesMod, craftMod, smeltMod, plannerMod]
  for (const mod of sources) {
    if (!mod || typeof mod !== 'object') continue
    for (const [key, val] of Object.entries(mod)) {
      if (typeof val === 'function' && takesCtxFirst(key, val)) {
        skills[key] = function (...args) {
          if (args[0] && typeof args[0] === 'object' && args[0].bot) {
            return val(enrichCtx(args[0], liveCtx), ...args.slice(1))
          }
          return val(liveCtx, ...args)
        }
        skills[key].raw = val
      } else {
        skills[key] = val
      }
    }
  }

  ctx.skills = skills
  if (bot) {
    bot.skills = skills
    bot._purSkills = skills
    bot.pur = Object.assign(bot.pur || {}, {
      nav: resolveNav(),
      agency: resolveAgency(),
      human: resolveHuman(),
      memory: resolveMemory(),
      survival: resolveSurvival(),
      combat: resolveCombat(),
      skills
    })
  }

  return { skills, liveCtx }
}

module.exports = {
  name: 'skills',
  deps: ['nav', 'agency', 'survival', 'combat'],
  createSkills,
  init (ctx) {
    const { skills, liveCtx } = createSkills(ctx)
    return {
      api: skills,
      skills,
      ctx: liveCtx,
      stop () {}
    }
  }
}
