// Человекоподобный бой, тактическая защита, стрельба из лука и охота для Пур (MC 1.21.1).
// Никакой киллауры и 20 CPS: плавный взгляд через nav.head, выдержка КД 1.9+,
// проверка дистанции <= 3.15 м и прямой видимости, тактика по типам мобов, щит и отступление.
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')
const { isOwner, ownerEntity } = require('../core/owner')
const { GoalNear, GoalFollow } = require('../nav/goals')
const { keysFor, wrap } = require('../nav/head')

const DEFAULT_VERSION = '1.21.1'
let cachedMcData = null
function getMcData (version = DEFAULT_VERSION) {
  if (!cachedMcData || cachedMcData.version?.minecraftVersion !== version) {
    cachedMcData = minecraftData(version)
  }
  return cachedMcData
}

const rand = (a, b) => a + Math.random() * (b - a)

// Все ID строго из minecraft-data('1.21.1').entitiesByName
const HOSTILE_MOBS = new Set([
  'zombie', 'zombie_villager', 'husk', 'drowned',
  'skeleton', 'stray', 'bogged', 'wither_skeleton',
  'creeper', 'spider', 'cave_spider', 'enderman', 'endermite',
  'witch', 'slime', 'magma_cube', 'blaze', 'ghast',
  'hoglin', 'zoglin', 'piglin_brute', 'zombified_piglin', 'piglin',
  'phantom', 'silverfish', 'pillager', 'vindicator', 'evoker',
  'illusioner', 'ravager', 'vex', 'warden', 'breeze',
  'guardian', 'elder_guardian', 'shulker'
])

// Нейтральные мобы из HOSTILE_MOBS, которых не трогаем в пассивной охране без провокации
const NEUTRAL_UNTIL_PROVOKED = new Set(['enderman', 'zombified_piglin', 'piglin'])

// Стрелки и огненные мобы: сближение и бой со щитом по таймингу выстрела
const RANGED_MOBS = new Set([
  'skeleton', 'stray', 'bogged', 'pillager', 'blaze', 'illusioner'
])

// Летающие/труднодоступные мобы, против которых предпочитаем лук
const FLYING_MOBS = new Set(['ghast', 'blaze', 'phantom'])

// Мирные животные (детёнышей metadata[16] === true на охоте не трогаем — с них нет дропа)
const PASSIVE_ANIMALS = new Set([
  'sheep', 'cow', 'mooshroom', 'pig', 'chicken', 'rabbit'
])

// Безусловно мирные жители/торговцы/питомцы, которых нельзя бить никогда
const STRICT_PEACEFUL = new Set([
  'villager', 'wandering_trader', 'allay', 'cat', 'snow_golem'
])

// Снаряды (источник урона перенаправляется на стрелка, сам снаряд мечом не бьём)
const PROJECTILE_ENTITIES = new Set([
  'arrow', 'spectral_arrow', 'trident', 'fireball', 'small_fireball',
  'dragon_fireball', 'wind_charge', 'wither_skull', 'shulker_bullet', 'llama_spit'
])

// Оружие ближнего боя (1.21.1 itemsByName): мечи предпочтительнее топоров (DPS + sweep)
const WEAPON_SCORES = {
  netherite_sword: 160,
  diamond_sword: 150,
  iron_sword: 140,
  stone_sword: 130,
  wooden_sword: 120,
  golden_sword: 115,
  netherite_axe: 95,
  diamond_axe: 90,
  iron_axe: 85,
  stone_axe: 80,
  wooden_axe: 75,
  golden_axe: 70
}

// Базовая перезарядка удара 1.9+ (мс)
const WEAPON_COOLDOWN_MS = {
  sword: 625,
  axe: 1050,
  trident: 900,
  other_tool: 850,
  hand: 260
}

// Стрелы (1.21.1 itemsByName)
const ARROW_ITEMS = new Set(['arrow', 'spectral_arrow', 'tipped_arrow'])

// Все 16 цветов шерсти в 1.21.1
const WOOL_ITEMS = new Set([
  'white_wool', 'orange_wool', 'magenta_wool', 'light_blue_wool',
  'yellow_wool', 'lime_wool', 'pink_wool', 'gray_wool',
  'light_gray_wool', 'cyan_wool', 'purple_wool', 'blue_wool',
  'brown_wool', 'green_wool', 'red_wool', 'black_wool'
])

// Еда для экстренного лечения при отступлении (1.21.1 itemsByName)
const HEAL_FOOD_SCORES = {
  enchanted_golden_apple: 1000,
  golden_apple: 900,
  golden_carrot: 120,
  cooked_beef: 110,
  cooked_porkchop: 110,
  cooked_mutton: 95,
  cooked_salmon: 95,
  baked_potato: 85,
  bread: 85,
  cooked_chicken: 80,
  cooked_rabbit: 80,
  cooked_cod: 75,
  apple: 55,
  carrot: 50,
  melon_slice: 40,
  sweet_berries: 35,
  beef: 30,
  porkchop: 30,
  mutton: 28,
  rabbit: 25
}

// Высоты сущностей (резерв, если entity.height не заполнен в тестовом моке)
const ENTITY_HEIGHTS = {
  enderman: 2.9,
  wither_skeleton: 2.4,
  iron_golem: 2.7,
  ravager: 2.2,
  zombie: 1.95,
  skeleton: 1.99,
  stray: 1.99,
  bogged: 1.99,
  pillager: 1.95,
  vindicator: 1.95,
  blaze: 1.8,
  creeper: 1.7,
  cow: 1.4,
  mooshroom: 1.4,
  sheep: 1.3,
  pig: 0.9,
  spider: 0.9,
  wolf: 0.85,
  chicken: 0.7,
  cave_spider: 0.5,
  rabbit: 0.5,
  silverfish: 0.3,
  endermite: 0.3,
  ghast: 4.0,
  phantom: 0.5
}

// Русско-английские алиасы мобов для боя и охоты
const MOB_ALIASES = new Map([
  ['зомби', 'zombie'], ['зомбаря', 'zombie'], ['зомбака', 'zombie'],
  ['скелет', 'skeleton'], ['скелета', 'skeleton'], ['скелетов', 'skeleton'],
  ['зимогор', 'stray'], ['зимогора', 'stray'],
  ['болотник', 'bogged'], ['болотника', 'bogged'],
  ['визер-скелет', 'wither_skeleton'], ['иссушающий скелет', 'wither_skeleton'],
  ['крипер', 'creeper'], ['крипера', 'creeper'], ['криперов', 'creeper'],
  ['паук', 'spider'], ['паука', 'spider'], ['пауков', 'spider'],
  ['пещерный паук', 'cave_spider'], ['пещерного паука', 'cave_spider'],
  ['эндермен', 'enderman'], ['эндермена', 'enderman'], ['странник края', 'enderman'],
  ['ведьма', 'witch'], ['ведьму', 'witch'],
  ['слизень', 'slime'], ['слизня', 'slime'], ['слизней', 'slime'],
  ['ифрит', 'blaze'], ['ифрита', 'blaze'], ['всполох', 'blaze'],
  ['гаст', 'ghast'], ['гаста', 'ghast'],
  ['фантом', 'phantom'], ['фантома', 'phantom'],
  ['разбойник', 'pillager'], ['разбойника', 'pillager'], ['мародёр', 'pillager'],
  ['поборник', 'vindicator'], ['поборника', 'vindicator'],
  ['вызыватель', 'evoker'], ['разоритель', 'ravager'],
  ['утопленник', 'drowned'], ['утопленника', 'drowned'],
  ['кадавр', 'husk'], ['хаск', 'husk'],
  ['хоглин', 'hoglin'], ['хоглина', 'hoglin'],
  ['овца', 'sheep'], ['овцу', 'sheep'], ['овец', 'sheep'], ['овечка', 'sheep'], ['овечку', 'sheep'],
  ['корова', 'cow'], ['корову', 'cow'], ['коров', 'cow'],
  ['курица', 'chicken'], ['курицу', 'chicken'], ['куриц', 'chicken'], ['кура', 'chicken'],
  ['свинья', 'pig'], ['свинью', 'pig'], ['свиней', 'pig'], ['свинка', 'pig'],
  ['кролик', 'rabbit'], ['кролика', 'rabbit'], ['кроликов', 'rabbit']
])

// Таблица охоты: мобы и целевые предметы дропа (все ID в 1.21.1)
const DROP_HUNT_SPECS = [
  {
    keys: ['wool', '_wool', 'any_wool', '*_wool', 'шерсть', 'шерсти', 'овечья шерсть'],
    mobs: ['sheep'],
    dropItem: 'white_wool',
    byDrop: true,
    matchItem: (name) => WOOL_ITEMS.has(name)
  },
  {
    keys: ['string', 'strings', 'нитка', 'нитки', 'ниток', 'нить', 'паутина'],
    mobs: ['spider', 'cave_spider'],
    dropItem: 'string',
    byDrop: true,
    matchItem: (name) => name === 'string'
  },
  {
    keys: ['feather', 'feathers', 'перо', 'перья', 'перьев'],
    mobs: ['chicken'],
    dropItem: 'feather',
    byDrop: true,
    matchItem: (name) => name === 'feather'
  },
  {
    keys: ['leather', 'кожа', 'кожу', 'кожи'],
    mobs: ['cow', 'mooshroom', 'hoglin'],
    dropItem: 'leather',
    byDrop: true,
    matchItem: (name) => name === 'leather'
  },
  {
    keys: ['bone', 'bones', 'кость', 'кости', 'костей'],
    mobs: ['skeleton', 'stray', 'bogged', 'wither_skeleton'],
    dropItem: 'bone',
    byDrop: true,
    matchItem: (name) => name === 'bone'
  },
  {
    keys: ['beef', 'raw_beef', 'cooked_beef', 'steak', 'говядина', 'говядину', 'сырая говядина'],
    mobs: ['cow', 'mooshroom'],
    dropItem: 'beef',
    byDrop: true,
    matchItem: (name) => name === 'beef' || name === 'cooked_beef'
  },
  {
    keys: ['mutton', 'raw_mutton', 'cooked_mutton', 'баранина', 'баранину', 'сырая баранина'],
    mobs: ['sheep'],
    dropItem: 'mutton',
    byDrop: true,
    matchItem: (name) => name === 'mutton' || name === 'cooked_mutton'
  },
  {
    keys: ['porkchop', 'raw_porkchop', 'cooked_porkchop', 'pork', 'свинина', 'свинину', 'сырая свинина'],
    mobs: ['pig', 'hoglin'],
    dropItem: 'porkchop',
    byDrop: true,
    matchItem: (name) => name === 'porkchop' || name === 'cooked_porkchop'
  },
  {
    keys: ['raw_chicken', 'cooked_chicken', 'курятина', 'курятину', 'сырая курица'],
    mobs: ['chicken'],
    dropItem: 'chicken',
    byDrop: true,
    matchItem: (name) => name === 'chicken' || name === 'cooked_chicken'
  },
  {
    keys: ['raw_rabbit', 'cooked_rabbit', 'крольчатина'],
    mobs: ['rabbit'],
    dropItem: 'rabbit',
    byDrop: true,
    matchItem: (name) => name === 'rabbit' || name === 'cooked_rabbit'
  },
  {
    keys: ['meat', 'food', 'мясо', 'мяса', 'еда', 'еду'],
    mobs: ['cow', 'pig', 'sheep', 'chicken', 'mooshroom', 'rabbit'],
    dropItem: 'beef',
    byDrop: true,
    matchItem: (name) => [
      'beef', 'cooked_beef', 'porkchop', 'cooked_porkchop',
      'mutton', 'cooked_mutton', 'chicken', 'cooked_chicken',
      'rabbit', 'cooked_rabbit'
    ].includes(name)
  },
  {
    keys: ['gunpowder', 'порох', 'пороха'],
    mobs: ['creeper', 'ghast', 'witch'],
    dropItem: 'gunpowder',
    byDrop: true,
    matchItem: (name) => name === 'gunpowder'
  },
  {
    keys: ['ender_pearl', 'жемчуг эндера', 'эндер-жемчуг', 'перл'],
    mobs: ['enderman'],
    dropItem: 'ender_pearl',
    byDrop: true,
    matchItem: (name) => name === 'ender_pearl'
  },
  {
    keys: ['blaze_rod', 'огненный стержень', 'стержень ифрита'],
    mobs: ['blaze'],
    dropItem: 'blaze_rod',
    byDrop: true,
    matchItem: (name) => name === 'blaze_rod'
  },
  {
    keys: ['rotten_flesh', 'гнилая плоть'],
    mobs: ['zombie', 'husk', 'drowned', 'zombie_villager'],
    dropItem: 'rotten_flesh',
    byDrop: true,
    matchItem: (name) => name === 'rotten_flesh'
  },
  {
    keys: ['slime_ball', 'слизь', 'шарик слизи', 'сгусток слизи'],
    mobs: ['slime'],
    dropItem: 'slime_ball',
    byDrop: true,
    matchItem: (name) => name === 'slime_ball'
  },
  {
    keys: ['spider_eye', 'паучий глаз', 'паучьи глаза'],
    mobs: ['spider', 'cave_spider', 'witch'],
    dropItem: 'spider_eye',
    byDrop: true,
    matchItem: (name) => name === 'spider_eye'
  }
]

const MOB_DEFAULT_DROPS = {
  sheep: { dropItem: 'white_wool', matchItem: (n) => WOOL_ITEMS.has(n) || n === 'mutton' || n === 'cooked_mutton' },
  cow: { dropItem: 'beef', matchItem: (n) => n === 'beef' || n === 'cooked_beef' || n === 'leather' },
  mooshroom: { dropItem: 'beef', matchItem: (n) => n === 'beef' || n === 'cooked_beef' || n === 'leather' },
  chicken: { dropItem: 'chicken', matchItem: (n) => n === 'chicken' || n === 'cooked_chicken' || n === 'feather' },
  pig: { dropItem: 'porkchop', matchItem: (n) => n === 'porkchop' || n === 'cooked_porkchop' },
  rabbit: { dropItem: 'rabbit', matchItem: (n) => n === 'rabbit' || n === 'cooked_rabbit' || n === 'rabbit_hide' },
  spider: { dropItem: 'string', matchItem: (n) => n === 'string' },
  cave_spider: { dropItem: 'string', matchItem: (n) => n === 'string' },
  skeleton: { dropItem: 'bone', matchItem: (n) => n === 'bone' || n === 'arrow' },
  stray: { dropItem: 'bone', matchItem: (n) => n === 'bone' || n === 'arrow' },
  bogged: { dropItem: 'bone', matchItem: (n) => n === 'bone' || n === 'arrow' },
  zombie: { dropItem: 'rotten_flesh', matchItem: (n) => n === 'rotten_flesh' },
  creeper: { dropItem: 'gunpowder', matchItem: (n) => n === 'gunpowder' },
  enderman: { dropItem: 'ender_pearl', matchItem: (n) => n === 'ender_pearl' },
  blaze: { dropItem: 'blaze_rod', matchItem: (n) => n === 'blaze_rod' }
}

function normalizeQuery (q) {
  return String(q || '')
    .toLowerCase()
    .replace(/^minecraft:/, '')
    .replace(/ё/g, 'е')
    .replace(/[.!,?]/g, '')
    .trim()
}

// Разбор цели охоты (имя моба RU/EN ИЛИ имя дропа RU/EN, включая *_wool и chicken)
function resolveHuntTarget (targetOrDropName, mcData = getMcData()) {
  const raw = normalizeQuery(targetOrDropName)
  if (!raw) return null

  // Конкретный цвет шерсти (white_wool, blue_wool и т.д.) -> овца + любая шерсть (для кровати подходит любая)
  if (WOOL_ITEMS.has(raw) || raw.endsWith('_wool')) {
    return {
      query: raw,
      mobs: ['sheep'],
      dropItem: raw.endsWith('_wool') && WOOL_ITEMS.has(raw) ? raw : 'white_wool',
      byDrop: true,
      matchItem: (name) => WOOL_ITEMS.has(name)
    }
  }

  // chicken / rabbit / cod / salmon в 1.21.1 — одновременно и моб, и предмет сырого мяса/рыбы!
  const AMBIGUOUS_MOB_AND_ITEM = {
    chicken: (name) => name === 'chicken' || name === 'cooked_chicken',
    rabbit: (name) => name === 'rabbit' || name === 'cooked_rabbit',
    cod: (name) => name === 'cod' || name === 'cooked_cod',
    salmon: (name) => name === 'salmon' || name === 'cooked_salmon'
  }
  if (AMBIGUOUS_MOB_AND_ITEM[raw]) {
    return {
      query: raw,
      mobs: [raw],
      dropItem: raw,
      byDrop: true,
      ambiguousMobAndDrop: true,
      matchItem: AMBIGUOUS_MOB_AND_ITEM[raw]
    }
  }

  for (const spec of DROP_HUNT_SPECS) {
    if (spec.keys.includes(raw)) {
      return {
        query: raw,
        mobs: [...spec.mobs],
        dropItem: spec.dropItem,
        byDrop: spec.byDrop,
        matchItem: spec.matchItem
      }
    }
  }

  const aliasedMob = MOB_ALIASES.get(raw) || raw
  if (mcData.entitiesByName[aliasedMob]) {
    const def = MOB_DEFAULT_DROPS[aliasedMob]
    return {
      query: raw,
      mobs: [aliasedMob],
      dropItem: def ? def.dropItem : null,
      byDrop: false,
      matchItem: def ? def.matchItem : () => false
    }
  }

  return null
}

// Оценка остатка прочности для 1.21.1 (maxDurability/durabilityUsed + components damage/max_damage)
function remainingDurabilityLocal (item, mcData = getMcData()) {
  if (!item || !item.name) return Infinity
  if (typeof item.remainingDurability === 'number') return item.remainingDurability
  if (typeof item.durabilityLeft === 'number') return item.durabilityLeft

  const def = mcData.itemsByName[item.name]
  let maxDur = typeof item.maxDurability === 'number'
    ? item.maxDurability
    : (def && typeof def.maxDurability === 'number' ? def.maxDurability : null)
  let used = typeof item.durabilityUsed === 'number' ? item.durabilityUsed : null

  const comps = item.components
  if (Array.isArray(comps)) {
    for (const c of comps) {
      if (!c) continue
      const t = String(c.type || '').replace(/^minecraft:/, '')
      if (t === 'max_damage' && typeof c.data === 'number') maxDur = c.data
      if (t === 'damage' && typeof c.data === 'number') used = c.data
    }
  } else if (comps && typeof comps === 'object') {
    const md = comps.max_damage ?? comps['minecraft:max_damage']
    const dm = comps.damage ?? comps['minecraft:damage']
    if (typeof md === 'number') maxDur = md
    if (typeof dm === 'number') used = dm
  }

  if (used == null && item.nbt?.value?.Damage?.value != null) {
    used = Number(item.nbt.value.Damage.value)
  }

  if (maxDur == null) return Infinity
  return Math.max(0, maxDur - (used || 0))
}

function isNearBreakLocal (item, mcData = getMcData(), floor = 2) {
  const rem = remainingDurabilityLocal(item, mcData)
  return Number.isFinite(rem) && rem <= floor
}

// Проверка приручённости волка/кошки/лошади (1.21.1 metadata[17] flags & 0x04, metadata[18] owneruuid)
function isTamedPet (entity) {
  if (!entity) return false
  if (entity.tamed === true || entity.isTamed === true) return true
  if (entity.owner || entity.ownerUuid || entity.ownerUUID) return true
  if (entity.name === 'cat') return true
  if (entity.name === 'wolf' || entity.name === 'parrot' || entity.name === 'horse' || entity.name === 'donkey' || entity.name === 'mule' || entity.name === 'llama') {
    const md = entity.metadata
    if (md && typeof md === 'object') {
      if (typeof md[17] === 'number' && (md[17] & 0x04) !== 0) return true
      if (md[18] != null && md[18] !== '' && md[18] !== false) return true
    }
  }
  return false
}

// Проверка защиты цели: НИКОГДА не атакуем хозяина, жителей, приручённых питомцев и мирных железных големов
function isProtectedEntity (entity, cfg, bot, provokedGolems = null) {
  if (!entity || entity.isValid === false) return true
  if (bot && (entity === bot.entity || (bot.username && entity.username === bot.username))) return true
  if (entity.username && isOwner(cfg, entity.username)) return true
  if (entity.name && isOwner(cfg, entity.name)) return true
  if (entity.type === 'player' && isOwner(cfg, entity.username || entity.displayName)) return true
  if (STRICT_PEACEFUL.has(entity.name)) return true
  if (PROJECTILE_ENTITIES.has(entity.name)) return true
  if (entity.name === 'item' || entity.kind === 'drops' || entity.name === 'experience_orb') return true
  if (isTamedPet(entity)) return true
  if (entity.name === 'iron_golem') {
    if (provokedGolems && entity.id != null && provokedGolems.has(entity.id)) return false
    if (entity.attackingPur === true) return false
    return true
  }
  return false
}

// Раздувается ли крипер (1.21.1 metadata[16] swell_dir > 0, metadata[18] is_ignited === true)
function isCreeperSwelling (entity) {
  if (!entity || entity.name !== 'creeper') return false
  if (entity.fusing === true || entity.swelling === true || entity.ignited === true) return true
  if (typeof entity.swellDir === 'number' && entity.swellDir > 0) return true
  const md = entity.metadata
  if (md && typeof md === 'object') {
    if (typeof md[16] === 'number' && md[16] > 0) return true
    if (md[18] === true || md[18] === 1) return true
  }
  return false
}

// Агрессивен ли эндермен (1.21.1 metadata[17] creepy, metadata[18] stared_at)
function isEndermanAggroed (entity, aggroSet = null) {
  if (!entity || entity.name !== 'enderman') return false
  if (entity.aggro === true || entity.screaming === true || entity.creepy === true) return true
  if (aggroSet && entity.id != null && aggroSet.has(entity.id)) return true
  const md = entity.metadata
  if (md && typeof md === 'object') {
    if (md[17] === true || md[17] === 1 || md[18] === true || md[18] === 1) return true
  }
  return false
}

function isBabyAnimal (entity) {
  if (!entity || !PASSIVE_ANIMALS.has(entity.name)) return false
  if (entity.baby === true || entity.isBaby === true) return true
  const md = entity.metadata
  return !!(md && (md[16] === true || md[16] === 1))
}

// Проверка прямой видимости луча (не бьём и не стреляем сквозь сплошные блоки!)
function hasLineOfSight (bot, fromVec, toVec) {
  if (!bot || typeof bot.blockAt !== 'function' || !fromVec || !toVec) return true
  const delta = toVec.minus(fromVec)
  const total = delta.norm()
  if (total <= 0.35) return true
  const dir = delta.scaled(1 / total)
  const end = Math.max(0.3, total - 0.25)

  for (let d = 0.25; d < end; d += 0.2) {
    const p = fromVec.plus(dir.scaled(d))
    const bx = Math.floor(p.x)
    const by = Math.floor(p.y)
    const bz = Math.floor(p.z)
    const b = bot.blockAt(new Vec3(bx, by, bz), false)
    if (!b || b.name === 'air' || b.name === 'cave_air' || b.name === 'void_air') continue
    if (b.boundingBox === 'empty' || !b.boundingBox) continue
    if (Array.isArray(b.shapes) && b.shapes.length > 0) {
      const lx = p.x - bx
      const ly = p.y - by
      const lz = p.z - bz
      for (const s of b.shapes) {
        if (lx >= s[0] && lx <= s[3] && ly >= s[1] && ly <= s[4] && lz >= s[2] && lz <= s[5]) {
          return false
        }
      }
      continue
    }
    if (b.boundingBox === 'block') return false
  }
  return true
}

// Баллистическая поправка лука по гравитации стрелы + плавное упреждение и лёгкий человеческий разброс
function ballisticAim (eyePos, targetPos, targetVel = null, { jitter = true } = {}) {
  const vx = targetVel ? (targetVel.x || 0) : 0
  const vy = targetVel ? (targetVel.y || 0) : 0
  const vz = targetVel ? (targetVel.z || 0) : 0

  const rawHoriz = Math.hypot(targetPos.x - eyePos.x, targetPos.z - eyePos.z)
  const leadTicks = Math.min(24, rawHoriz / 2.6) // стрела при полном натяжении ~2.6-3.0 бл/тик
  const tx = targetPos.x + vx * leadTicks * 0.65
  const ty = targetPos.y + vy * leadTicks * 0.35
  const tz = targetPos.z + vz * leadTicks * 0.65

  const dx = tx - eyePos.x
  const dz = tz - eyePos.z
  const horizontalDist = Math.hypot(dx, dz)
  const dy = ty - eyePos.y

  // Гравитационная дуга: dy + 0.05 * horizontalDist + квадратичная поправка на дальних дистанциях
  const gravityLift = 0.05 * horizontalDist + 0.0009 * horizontalDist * horizontalDist
  const effectiveDy = dy + gravityLift

  const spreadYaw = jitter ? rand(-0.012, 0.012) : 0
  const spreadPitch = jitter ? rand(-0.01, 0.01) : 0

  const yaw = wrap(Math.atan2(-dx, -dz) + spreadYaw)
  const pitch = Math.max(-1.48, Math.min(1.48, Math.atan2(effectiveDy, Math.max(0.1, horizontalDist)) + spreadPitch))
  return { yaw, pitch, horizontalDist, effectiveDy, gravityLift }
}

function weaponKind (item) {
  if (!item || !item.name) return 'hand'
  if (item.name.endsWith('_sword')) return 'sword'
  if (item.name.endsWith('_axe')) return 'axe'
  if (item.name === 'trident') return 'trident'
  if (/_(pickaxe|shovel|hoe)$/.test(item.name)) return 'other_tool'
  return 'hand'
}

function weaponCooldownMs (item, withJitter = true) {
  const kind = weaponKind(item)
  const base = WEAPON_COOLDOWN_MS[kind] || WEAPON_COOLDOWN_MS.hand
  if (!withJitter) return base
  if (kind === 'hand') return Math.max(215, Math.round(base + rand(-30, 45)))
  return Math.max(base - 45, Math.round(base + rand(-35, 45)))
}

module.exports = {
  name: 'combat',
  deps: ['nav', 'agency'],
  HOSTILE_MOBS,
  RANGED_MOBS,
  FLYING_MOBS,
  PASSIVE_ANIMALS,
  WEAPON_COOLDOWN_MS,
  resolveHuntTarget,
  isProtectedEntity,
  isCreeperSwelling,
  isEndermanAggroed,
  hasLineOfSight,
  ballisticAim,
  remainingDurabilityLocal,
  isNearBreakLocal,

  init (ctx) {
    const { bot, cfg, log = () => {} } = ctx
    const mcData = getMcData((cfg && cfg.version) || bot.version || DEFAULT_VERSION)

    const getNav = () => ctx.nav || (ctx.modules && ctx.modules.nav && ctx.modules.nav.api) || bot.nav || (bot.pur && bot.pur.nav)
    const getAgency = () => ctx.agency || (ctx.modules && ctx.modules.agency && ctx.modules.agency.api) || bot.agency || (bot.pur && bot.pur.agency)
    const getHuman = () => ctx.human || (ctx.modules && ctx.modules.agency && ctx.modules.agency.human) || (getAgency() && getAgency().human) || bot.human || (bot.pur && bot.pur.human)
    const getPriority = (key, fallback) => {
      const ag = getAgency()
      const modAg = ctx.modules && ctx.modules.agency
      const table = (ag && ag.PRIORITY) || (modAg && modAg.PRIORITY)
      return (table && typeof table[key] === 'number') ? table[key] : fallback
    }

    const provokedGolems = new Set()
    const aggroedEndermen = new Set()
    const recentSwings = new Map() // entityId -> { entity, at }
    const archerCadence = new Map() // entityId -> { lastShotAt, shots }

    let fighting = false
    let activeCombatPriority = 0
    let currentTarget = null
    let currentTactic = 'idle'
    let shieldUp = false
    let drawingBow = false
    let retreating = false
    let huntTargetName = null
    let guardActive = false
    let guardRadius = 12
    let activeAbort = null
    let activeSession = null
    let lastAttackAt = 0
    let nextAllowedAttackAt = 0
    let lastLowHpEventAt = 0
    let lastOwnerReactAt = 0
    let lastGuardTriggerAt = 0
    let lastPhysicsTickAt = 0
    let ownerReactTimers = []
    let stopped = false

    const mePos = () => bot.entity && bot.entity.position
    const eyePos = () => bot.entity ? bot.entity.position.offset(0, 1.62, 0) : null

    function isNearBreak (item, floor = 2) {
      if (!item) return false
      const human = getHuman()
      if (human && typeof human.isNearBreak === 'function') {
        return human.isNearBreak(item, mcData, floor)
      }
      return isNearBreakLocal(item, mcData, floor)
    }

    function getInventoryItems () {
      if (!bot.inventory || typeof bot.inventory.items !== 'function') {
        return Array.isArray(bot.items) ? bot.items.filter(i => i && i.count > 0) : []
      }
      return (bot.inventory.items() || []).filter(i => i && i.count > 0)
    }

    function getOffhandItem () {
      if (bot.inventory && Array.isArray(bot.inventory.slots) && bot.inventory.slots[45]) {
        return bot.inventory.slots[45]
      }
      return bot.offHandItem || bot._offhandItem || null
    }

    function isOwnerEntity (entity) {
      if (!entity) return false
      const own = ownerEntity(bot, cfg)
      if (own && entity === own) return true
      return isOwner(cfg, entity.username) || isOwner(cfg, entity.name)
    }

    // Полная очистка всех клавиш движения и предмета в руках/щите (вызывается в finally)
    function clearCombatControls () {
      const keys = ['forward', 'back', 'left', 'right', 'sprint', 'jump', 'sneak']
      for (const k of keys) {
        try { bot.setControlState(k, false) } catch (_) {}
      }
      if (shieldUp || drawingBow) {
        try { if (typeof bot.deactivateItem === 'function') bot.deactivateItem() } catch (_) {}
      } else {
        try { if (typeof bot.deactivateItem === 'function') bot.deactivateItem() } catch (_) {}
      }
      shieldUp = false
      drawingBow = false
    }

    function raiseShield () {
      const off = getOffhandItem()
      if (!off || off.name !== 'shield' || isNearBreak(off, 2)) return false
      if (!shieldUp) {
        if (drawingBow) {
          try { bot.deactivateItem() } catch (_) {}
          drawingBow = false
        }
        try { bot.activateItem(true) } catch (_) {}
        shieldUp = true
      }
      return true
    }

    function lowerShield () {
      if (!shieldUp) return
      try { bot.deactivateItem() } catch (_) {}
      shieldUp = false
    }

    async function ensureOffhandShield () {
      const cur = getOffhandItem()
      if (cur && cur.name === 'shield' && !isNearBreak(cur, 2)) return true
      const items = getInventoryItems()
      const shield = items.find(i => i.name === 'shield' && !isNearBreak(i, 2))
      if (!shield || typeof bot.equip !== 'function') return false
      const prevMain = bot.heldItem
      try {
        await bot.equip(shield, 'off-hand')
        bot._offhandItem = shield
        // FakeBot.equip(item) не различает 'off-hand' и кладёт предмет в heldItem — сохраняем меч в правой руке
        if ((!bot.inventory || !Array.isArray(bot.inventory.slots)) && prevMain && prevMain !== shield && bot.heldItem === shield) {
          bot.heldItem = prevMain
        }
        return true
      } catch (_) {
        return false
      }
    }

    // Выбор лучшего оружия ближнего боя (меч > топор), не ломая оружие с прочностью <= 2
    function pickBestMeleeWeapon () {
      const items = getInventoryItems()
      const held = bot.heldItem
      const pool = held && !items.includes(held) ? [held, ...items] : items
      let best = null
      let bestScore = -1
      for (const it of pool) {
        if (!it || !it.name) continue
        const base = WEAPON_SCORES[it.name]
        if (!base) continue
        if (isNearBreak(it, 2)) continue
        if (base > bestScore) {
          bestScore = base
          best = it
        }
      }
      return best
    }

    async function ensureMeleeWeapon () {
      const best = pickBestMeleeWeapon()
      if (best) {
        if (!bot.heldItem || (bot.heldItem !== best && bot.heldItem.name !== best.name) || isNearBreak(bot.heldItem, 2)) {
          lowerShield()
          try {
            await bot.equip(best, 'hand')
            nextAllowedAttackAt = Math.max(nextAllowedAttackAt, Date.now() + weaponCooldownMs(best, true))
          } catch (_) {}
        }
        return best
      }
      // Если в руке хрупкий инструмент/оружие (<= 2 прочности), убираем его, чтобы не сломать ударом!
      if (bot.heldItem && isNearBreak(bot.heldItem, 2)) {
        lowerShield()
        try {
          if (typeof bot.unequip === 'function') await bot.unequip('hand')
          else bot.heldItem = null
        } catch (_) {
          bot.heldItem = null
        }
      }
      return null
    }

    function hasBowAndArrows () {
      const items = getInventoryItems()
      const held = bot.heldItem
      const pool = held && !items.includes(held) ? [held, ...items] : items
      const bow = pool.find(i => i && i.name === 'bow' && !isNearBreak(i, 2))
      const arrow = pool.find(i => i && ARROW_ITEMS.has(i.name) && i.count > 0)
      return (bow && arrow) ? { bow, arrow } : null
    }

    function pickHealingFood () {
      const items = getInventoryItems()
      const held = bot.heldItem
      const pool = held && !items.includes(held) ? [held, ...items] : items
      const foodLvl = bot.food ?? 20
      const hp = bot.health ?? 20
      const human = getHuman()
      let best = null
      let bestScore = -Infinity

      for (const it of pool) {
        if (!it || !it.name || it.count <= 0) continue
        const isGap = it.name === 'golden_apple' || it.name === 'enchanted_golden_apple'
        if (!isGap && foodLvl >= 20) continue
        let score = HEAL_FOOD_SCORES[it.name]
        if (score == null && human && typeof human.scoreFood === 'function') {
          const s = human.scoreFood(it, hp, foodLvl, mcData)
          if (typeof s === 'number' && s > 0) score = s
        }
        if (score != null && score > bestScore) {
          bestScore = score
          best = it
        }
      }
      return best
    }

    // Точка прицеливания на мобе (у неагрессивного эндермена — строго ноги/нижний торс y + 0.85, НЕ глаза!)
    function getAimPoint (target, microOffset = 0) {
      const p = target.position
      if (target.name === 'enderman') {
        const yOff = isEndermanAggroed(target, aggroedEndermen) ? 1.0 : 0.85
        return new Vec3(p.x + microOffset, p.y + yOff, p.z - microOffset)
      }
      const h = target.height || ENTITY_HEIGHTS[target.name] || 1.8
      const yOff = Math.max(0.25, Math.min(h * 0.72, 1.38))
      return new Vec3(p.x + microOffset, p.y + yOff, p.z - microOffset)
    }

    // Плавное наведение головы через nav.head и проверка конуса ~28°
    function aimHeadAt (point, speed = 'fast', holdSec = 0.6) {
      const nav = getNav()
      const head = nav && nav.head
      const eye = eyePos()
      if (!eye) return { aligned: false, err: Math.PI }

      const dx = point.x - eye.x
      const dy = point.y - eye.y
      const dz = point.z - eye.z
      const wantYaw = Math.atan2(-dx, -dz)
      const wantPitch = Math.atan2(dy, Math.hypot(dx, dz))

      if (head) {
        if (typeof head.hold === 'function') head.hold(holdSec)
        if (typeof head.lookAtPoint === 'function') head.lookAtPoint(point, speed)
        else if (typeof head.aim === 'function') head.aim(wantYaw, wantPitch, speed)
        // Если physicsTick сейчас не крутит Nav.tick() (например, в офлайн-тесте), плавно двигаем голову на 1 шаг
        if (typeof head.tick === 'function' && (!nav.onTick || Date.now() - lastPhysicsTickAt > 45)) {
          head.tick()
        }
      } else {
        const curYaw = bot.entity.yaw || 0
        const curPitch = bot.entity.pitch || 0
        const step = speed === 'fast' ? 0.55 : 0.3
        const ny = wrap(curYaw + Math.max(-step, Math.min(step, wrap(wantYaw - curYaw) * 0.5)))
        const np = Math.max(-1.5, Math.min(1.5, curPitch + Math.max(-step, Math.min(step, (wantPitch - curPitch) * 0.5))))
        bot.look(ny, np, true)
      }

      const curYaw = head ? head.yaw : (bot.entity.yaw || 0)
      const curPitch = head ? head.pitch : (bot.entity.pitch || 0)
      const yawErr = Math.abs(wrap(wantYaw - curYaw))
      const pitchErr = Math.abs(wantPitch - curPitch)
      const err = Math.hypot(yawErr, pitchErr)
      const maxConeRad = (28 * Math.PI) / 180 // ~0.4887 рад (~28°)
      return { aligned: err <= maxConeRad, err, wantYaw, wantPitch, curYaw, curPitch }
    }

    // Расстояние досягаемости удара <= 3.15 м
    function getMeleeReach (target, aimPoint) {
      const pos = mePos()
      const eye = eyePos()
      if (!pos || !eye || !target || !target.position) return Infinity
      const horiz = Math.hypot(target.position.x - pos.x, target.position.z - pos.z)
      const centerDist = pos.distanceTo(target.position)
      const eyeDist = eye.distanceTo(aimPoint || getAimPoint(target, 0))
      // Для низких мобов (паук, курица) глаза выше цели, но ноги рядом; ограничиваем оба измерения <= 3.15 м
      return Math.max(horiz, Math.min(centerDist, eyeDist))
    }

    // Безопасен ли шаг в сторону (dx, dz) — не в лаву/огонь/кактус и не с обрыва > 2 блоков
    function isStepSafe (dx, dz, dist = 1.15) {
      const pos = mePos()
      if (!pos || typeof bot.blockAt !== 'function') return true
      const len = Math.hypot(dx, dz)
      if (len < 1e-5) return true
      const nx = pos.x + (dx / len) * dist
      const nz = pos.z + (dz / len) * dist
      const bx = Math.floor(nx)
      const by = Math.floor(pos.y)
      const bz = Math.floor(nz)

      for (const dy of [0, 1]) {
        const b = bot.blockAt(new Vec3(bx, by + dy, bz), false)
        if (!b) continue
        if (/lava|fire|cactus|sweet_berry_bush|powder_snow/.test(b.name)) return false
        if (dy === 1 && b.boundingBox === 'block') return false
      }
      let hasFloor = false
      for (let drop = 1; drop <= 3; drop++) {
        const below = bot.blockAt(new Vec3(bx, by - drop, bz), false)
        if (!below) continue
        if (/lava|fire|magma|cactus/.test(below.name)) return false
        if (below.boundingBox === 'block' || below.name === 'water') {
          hasFloor = true
          break
        }
      }
      return hasFloor
    }

    function applyMoveVector (dx, dz, { sprint = false, jump = false, sneak = false } = {}) {
      const nav = getNav()
      const yaw = (nav && nav.head) ? nav.head.yaw : (bot.entity.yaw || 0)
      const keys = keysFor(dx, dz, yaw)
      for (const k of ['forward', 'back', 'left', 'right']) {
        bot.setControlState(k, !!keys[k])
      }
      const canSprint = sprint && keys.forward && !keys.back && !sneak && !shieldUp && !drawingBow && (bot.food ?? 20) > 6
      bot.setControlState('sprint', !!canSprint)
      bot.setControlState('jump', !!jump)
      bot.setControlState('sneak', !!sneak)
    }

    function countHostilesNear (radius = 4.5) {
      const pos = mePos()
      if (!pos || !bot.entities) return []
      const res = []
      for (const e of Object.values(bot.entities)) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        if (!HOSTILE_MOBS.has(e.name)) continue
        if (e.name === 'enderman' && !isEndermanAggroed(e, aggroedEndermen)) continue
        if (isProtectedEntity(e, cfg, bot, provokedGolems)) continue
        const d = e.position.distanceTo(pos)
        if (d <= radius) res.push({ entity: e, dist: d })
      }
      res.sort((a, b) => a.dist - b.dist)
      return res
    }

    function countArchersNear (radius = 16) {
      const pos = mePos()
      if (!pos || !bot.entities) return 0
      let n = 0
      for (const e of Object.values(bot.entities)) {
        if (!e || e.isValid === false || !e.position) continue
        if (RANGED_MOBS.has(e.name) && e.position.distanceTo(pos) <= radius) n++
      }
      return n
    }

    function isCorneredAgainst (threat) {
      const pos = mePos()
      if (!pos || !threat || !threat.position) return false
      const d = pos.distanceTo(threat.position)
      if (d > 3.2) return false
      const awayX = pos.x - threat.position.x
      const awayZ = pos.z - threat.position.z
      if (bot.entity.isCollidedHorizontally && !isStepSafe(awayX, awayZ, 1.0)) return true
      // Проверяем веер отхода назад (±45°)
      const baseAng = Math.atan2(awayZ, awayX)
      let escapeRoutes = 0
      for (const off of [0, -0.7, 0.7]) {
        const ax = Math.cos(baseAng + off)
        const az = Math.sin(baseAng + off)
        const bx = Math.floor(pos.x + ax * 1.1)
        const by = Math.floor(pos.y)
        const bz = Math.floor(pos.z + az * 1.1)
        const feet = bot.blockAt ? bot.blockAt(new Vec3(bx, by, bz), false) : null
        const headB = bot.blockAt ? bot.blockAt(new Vec3(bx, by + 1, bz), false) : null
        const blocked = (feet && feet.boundingBox === 'block') || (headB && headB.boundingBox === 'block')
        if (!blocked && isStepSafe(ax, az, 1.1)) escapeRoutes++
      }
      return escapeRoutes === 0
    }

    async function sleepStep (act, ms) {
      if (stopped) throw Object.assign(new Error('combat stopped'), { cancelled: true })
      if (act && typeof act.check === 'function') act.check()
      if (act && typeof act.sleep === 'function') {
        await act.sleep(ms)
      } else {
        await new Promise((resolve) => setTimeout(resolve, ms))
      }
      if (stopped) throw Object.assign(new Error('combat stopped'), { cancelled: true })
      if (act && typeof act.check === 'function') act.check()
    }

    // Человеческая реакция на случайный удар хозяина: посмотреть в глаза + короткий присед/отшаг БЕЗ ответного удара!
    function reactToOwnerHit (ownerEnt) {
      const now = Date.now()
      if (now - lastOwnerReactAt < 1200 || fighting) return
      lastOwnerReactAt = now

      const nav = getNav()
      const head = nav && nav.head
      const pos = mePos()
      if (!pos || !ownerEnt || !ownerEnt.position) return

      log('бой', 'ой! хозяин случайно задел — не отвечаю ударом')
      const ownerEye = ownerEnt.position.offset(0, 1.62, 0)
      if (head) {
        if (typeof head.hold === 'function') head.hold(1.3)
        if (typeof head.lookAtPoint === 'function') head.lookAtPoint(ownerEye, 'fast')
        if (typeof head.tick === 'function' && (!nav.onTick || Date.now() - lastPhysicsTickAt > 45)) {
          head.tick()
        }
      }

      const d = pos.distanceTo(ownerEnt.position)
      const awayX = pos.x - ownerEnt.position.x
      const awayZ = pos.z - ownerEnt.position.z

      if (d < 2.2 && isStepSafe(awayX, awayZ, 1.0)) {
        // Короткий отшаг на ~1 м + мирный присед
        applyMoveVector(awayX, awayZ, { sneak: true })
      } else {
        bot.setControlState('sneak', true)
      }

      const t1 = setTimeout(() => {
        for (const k of ['forward', 'back', 'left', 'right']) {
          try { bot.setControlState(k, false) } catch (_) {}
        }
        try { bot.setControlState('sneak', false) } catch (_) {}
      }, 240)
      if (t1.unref) t1.unref()
      ownerReactTimers.push(t1)
    }

    // Стрельба из лука: баллистика + натяжение 1.0–1.15 с + отпускание тетивы
    async function performBowShot (act, target, bowGear) {
      const nav = getNav()
      if (nav && nav.moving) nav.stop()
      lowerShield()

      if (!bot.heldItem || bot.heldItem.name !== 'bow') {
        await bot.equip(bowGear.bow, 'hand')
      }

      const eye = eyePos()
      if (!eye || !target || target.isValid === false) return false
      const targetCenter = target.position.offset(0, (target.height || ENTITY_HEIGHTS[target.name] || 1.8) * 0.6, 0)
      if (!hasLineOfSight(bot, eye, targetCenter)) {
        // Небольшой стрейф вбок, чтобы выйти на линию огня
        const perpX = -(target.position.z - eye.z)
        const perpZ = target.position.x - eye.x
        if (isStepSafe(perpX, perpZ, 1.2)) {
          applyMoveVector(perpX, perpZ, { sprint: false })
          await sleepStep(act, 180)
          clearCombatControls()
        }
        if (!hasLineOfSight(bot, eyePos(), targetCenter)) return false
      }

      currentTactic = 'bow_shot'
      const chargeTargetMs = Math.round(rand(1000, 1150))
      const chargeStart = Date.now()
      drawingBow = true
      bot.activateItem()

      try {
        while (Date.now() - chargeStart < chargeTargetMs) {
          if (!target || target.isValid === false || (typeof target.health === 'number' && target.health <= 0)) {
            return false
          }
          if ((bot.health ?? 20) <= 7) return false
          const curEye = eyePos()
          const aimBase = target.position.offset(0, (target.height || ENTITY_HEIGHTS[target.name] || 1.8) * 0.6, 0)
          const bal = ballisticAim(curEye, aimBase, target.velocity, { jitter: true })
          const head = nav && nav.head
          if (head) {
            if (typeof head.hold === 'function') head.hold(0.5)
            head.aim(bal.yaw, bal.pitch, 'fast')
            if (typeof head.tick === 'function' && (!nav.onTick || Date.now() - lastPhysicsTickAt > 45)) {
              head.tick()
            }
          } else {
            bot.look(bal.yaw, bal.pitch, true)
          }
          const rem = chargeTargetMs - (Date.now() - chargeStart)
          if (rem <= 0) break
          await sleepStep(act, Math.max(5, Math.min(50, rem)))
        }

        // Финальная доводка дуги перед спуском тетивы
        const finalEye = eyePos()
        const finalBase = target.position.offset(0, (target.height || ENTITY_HEIGHTS[target.name] || 1.8) * 0.6, 0)
        const finalBal = ballisticAim(finalEye, finalBase, target.velocity, { jitter: true })
        const head = nav && nav.head
        if (head) {
          head.aim(finalBal.yaw, finalBal.pitch, 'fast')
          if (typeof head.tick === 'function' && (!nav.onTick || Date.now() - lastPhysicsTickAt > 45)) {
            head.tick()
          }
        } else {
          bot.look(finalBal.yaw, finalBal.pitch, true)
        }

        bot.deactivateItem()
        drawingBow = false
        await sleepStep(act, Math.round(rand(140, 230)))
        return true
      } finally {
        if (drawingBow) {
          try { bot.deactivateItem() } catch (_) {}
          drawingBow = false
        }
      }
    }

    // Тактическое отступление при низком ХП (bot.health <= 7)
    async function performLowHpRetreat (act, threat, opts = {}) {
      retreating = true
      currentTactic = 'low_hp_retreat'
      const nav = getNav()
      if (nav && nav.moving) nav.stop()

      const now = Date.now()
      if (now - lastLowHpEventAt >= 12000) {
        lastLowHpEventAt = now
        bot.emit('pur_event', { kind: 'low_hp', health: Math.round((bot.health ?? 0) * 10) / 10 })
      }

      const hasShield = await ensureOffhandShield()
      const own = ownerEntity(bot, cfg)

      // 1. Отступаем со щитом к хозяину или прочь от угрозы
      const retreatMs = opts.retreatMs ?? 750
      const rStart = Date.now()
      while (Date.now() - rStart < retreatMs) {
        const pos = mePos()
        if (!pos) break
        const threatAlive = threat && threat.isValid !== false && (typeof threat.health !== 'number' || threat.health > 0)
        const dist = threatAlive ? pos.distanceTo(threat.position) : 99
        if (dist >= 7.0) break

        let moveX = threatAlive ? (pos.x - threat.position.x) : 0
        let moveZ = threatAlive ? (pos.z - threat.position.z) : 1
        if (own && own.position && own.position.distanceTo(pos) > 2.5 && own.position.distanceTo(pos) <= 28) {
          const toOwnX = own.position.x - pos.x
          const toOwnZ = own.position.z - pos.z
          // Идём к хозяину, если моб не стоит прямо между нами
          if (!threatAlive || (toOwnX * moveX + toOwnZ * moveZ) >= -0.2) {
            moveX = toOwnX
            moveZ = toOwnZ
          }
        }

        if (threatAlive && hasShield && dist <= 5.5) {
          aimHeadAt(getAimPoint(threat, 0), 'fast', 0.5)
          raiseShield()
          applyMoveVector(moveX, moveZ, { sprint: false })
        } else {
          lowerShield()
          if (Math.hypot(moveX, moveZ) > 0.1) {
            const targetPoint = new Vec3(pos.x + moveX * 3, pos.y + 1.5, pos.z + moveZ * 3)
            aimHeadAt(targetPoint, 'fast', 0.4)
            applyMoveVector(moveX, moveZ, { sprint: true })
          }
        }
        await sleepStep(act, 50)
      }

      // 2. Едим золотое яблоко или лучшую еду, если есть
      const foodItem = pickHealingFood()
      if (foodItem) {
        lowerShield()
        for (const k of ['forward', 'back', 'left', 'right', 'sprint', 'jump']) {
          bot.setControlState(k, false)
        }
        try {
          await bot.equip(foodItem, 'hand')
          const eatMs = opts.eatMs ?? 1650
          const eatStart = Date.now()
          bot.activateItem()
          try {
            while (Date.now() - eatStart < eatMs) {
              const pos = mePos()
              if (pos && threat && threat.isValid !== false && threat.position) {
                const awayX = pos.x - threat.position.x
                const awayZ = pos.z - threat.position.z
                if (pos.distanceTo(threat.position) < 5.5 && isStepSafe(awayX, awayZ, 1.0)) {
                  applyMoveVector(awayX, awayZ, { sprint: false })
                }
              }
              await sleepStep(act, 50)
            }
          } finally {
            try { bot.deactivateItem() } catch (_) {}
          }
        } catch (_) {}
      }

      clearCombatControls()
      const recovered = (bot.health ?? 20) > 7
      const cornered = threat && threat.isValid !== false && isCorneredAgainst(threat)
      if (recovered || cornered) {
        retreating = false
        return { reengage: true, recovered, cornered }
      }
      return { reengage: false, recovered: false, cornered: false }
    }

    // Бой с конкретной целью до её гибели, потери актуальности или тактического отступления
    async function engageSingleTarget (act, target, opts = {}) {
      if (!target || target.isValid === false) {
        return { ok: false, killed: false, reason: 'invalid_target' }
      }
      if (isProtectedEntity(target, cfg, bot, provokedGolems)) {
        log('бой', 'цель под защитой — атака отклонена: ' + (target.username || target.name))
        return { ok: false, killed: false, reason: 'protected_target', targetName: target.username || target.name }
      }

      const nav = getNav()
      const maxDurationMs = opts.maxDurationMs ?? 45000
      const startedAt = Date.now()
      const targetName = target.name || target.username || 'mob'

      currentTarget = target
      retreating = false

      let navChasing = false
      let navFailedCount = 0
      let creeperRetreating = false
      let strafeDir = Math.random() < 0.5 ? 1 : -1
      let nextStrafeFlipAt = Date.now() + rand(1100, 2200)
      let microAim = rand(-0.05, 0.05)
      let nextMicroAimAt = Date.now() + 450
      let critJumpStartedAt = 0
      let corneredAllowance = false

      const stopNavChase = () => {
        if (navChasing) {
          navChasing = false
          if (nav && nav.moving) nav.stop()
        }
      }

      const isTargetDead = () => {
        if (!target || target.isValid === false) return true
        if (typeof target.health === 'number' && target.health <= 0) return true
        if (bot.entities && target.id != null && !bot.entities[target.id] && target !== currentTarget) return true
        return false
      }

      await ensureOffhandShield()

      try {
        while (!isTargetDead()) {
          if (Date.now() - startedAt > maxDurationMs) {
            stopNavChase()
            return { ok: false, killed: false, targetName, reason: 'timeout' }
          }
          const pos = mePos()
          if (!pos) return { ok: false, killed: false, targetName, reason: 'no_bot_entity' }

          // Повторная проверка безопасности на каждом шаге (например, если волка приручили прямо в бою)
          if (isProtectedEntity(target, cfg, bot, provokedGolems)) {
            stopNavChase()
            return { ok: false, killed: false, targetName, reason: 'protected_target' }
          }

          // 1. Тактическое отступление при низком ХП (<= 7)
          if ((bot.health ?? 20) <= 7 && !corneredAllowance) {
            stopNavChase()
            const r = await performLowHpRetreat(act, target, opts)
            if (!r.reengage) {
              return { ok: false, killed: false, retreated: true, targetName, reason: 'low_hp' }
            }
            if (r.cornered && !r.recovered) corneredAllowance = true
          } else if ((bot.health ?? 20) > 9) {
            corneredAllowance = false
          }

          const now = Date.now()
          if (now >= nextMicroAimAt) {
            microAim = rand(-0.055, 0.055)
            nextMicroAimAt = now + rand(350, 650)
          }
          if (now >= nextStrafeFlipAt) {
            strafeDir = -strafeDir
            nextStrafeFlipAt = now + rand(1100, 2400)
          }

          const dist = pos.distanceTo(target.position)
          if (dist > (opts.maxChaseDistance ?? 36)) {
            stopNavChase()
            return { ok: false, killed: false, targetName, reason: 'out_of_range' }
          }

          // 2. Дальний бой из лука против летающих/труднодоступных целей или при opts.preferBow
          const bowGear = hasBowAndArrows()
          const wantBow = !!bowGear && (
            opts.preferBow === true ||
            FLYING_MOBS.has(target.name) ||
            (navFailedCount >= 2 && dist > 4.8)
          ) && dist > 3.5

          if (wantBow) {
            stopNavChase()
            await performBowShot(act, target, bowGear)
            continue
          }

          // Экипируем лучшее оружие ближнего боя (с защитой прочности <= 2)
          await ensureMeleeWeapon()
          const hasShield = !!(getOffhandItem() && getOffhandItem().name === 'shield' && !isNearBreak(getOffhandItem(), 2))
          const aimPoint = getAimPoint(target, microAim)
          const eye = eyePos()
          const reach = getMeleeReach(target, aimPoint)
          const cooldownReady = now >= nextAllowedAttackAt

          // 3. ТАКТИКА ПРОТИВ КРИПЕРА: удар с разбега (~2.8–3.1 м) -> немедленный отход >= 6 м + щит при раздувании / <= 4.5 м!
          if (target.name === 'creeper') {
            currentTactic = 'creeper_kite'
            const swelling = isCreeperSwelling(target)

            if (swelling || (creeperRetreating && dist < 6.0)) {
              stopNavChase()
              const awayX = pos.x - target.position.x
              const awayZ = pos.z - target.position.z
              if (hasShield && (swelling || dist <= 4.5)) {
                aimHeadAt(aimPoint, 'fast', 0.6)
                raiseShield()
                applyMoveVector(awayX, awayZ, { sprint: false })
              } else {
                lowerShield()
                const runPoint = new Vec3(pos.x + awayX * 3, pos.y + 1.5, pos.z + awayZ * 3)
                aimHeadAt(runPoint, 'fast', 0.5)
                applyMoveVector(awayX, awayZ, { sprint: true })
              }
              await sleepStep(act, 50)
              continue
            }

            if (dist >= 6.0) creeperRetreating = false

            // Сближаемся для одного спринт-удара на границе досягаемости (~2.8–3.15 м)
            if (!cooldownReady && dist <= 4.5) {
              stopNavChase()
              const awayX = pos.x - target.position.x
              const awayZ = pos.z - target.position.z
              if (hasShield) {
                aimHeadAt(aimPoint, 'fast', 0.5)
                raiseShield()
                applyMoveVector(awayX, awayZ, { sprint: false })
              } else {
                applyMoveVector(awayX, awayZ, { sprint: true })
              }
              await sleepStep(act, 50)
              continue
            }

            lowerShield()
            const gaze = aimHeadAt(aimPoint, 'fast', 0.6)
            if (reach <= 3.15 && cooldownReady && gaze.aligned && hasLineOfSight(bot, eye, aimPoint)) {
              stopNavChase()
              // Короткий спринт-импульс для усиленного отбрасывания крипера
              const toX = target.position.x - pos.x
              const toZ = target.position.z - pos.z
              applyMoveVector(toX, toZ, { sprint: true })
              bot.attack(target, false)
              if (typeof bot.swingArm === 'function') bot.swingArm()
              lastAttackAt = Date.now()
              nextAllowedAttackAt = lastAttackAt + weaponCooldownMs(bot.heldItem, true)
              creeperRetreating = true

              // Сразу начинаем отход и поднимаем щит, пока ближе 4.5 м
              const awayX = pos.x - target.position.x
              const awayZ = pos.z - target.position.z
              if (hasShield && dist <= 4.5) raiseShield()
              applyMoveVector(awayX, awayZ, { sprint: !shieldUp })
              await sleepStep(act, 50)
              continue
            }

            // Подходим к криперу на спринте до ~2.9 м
            if (dist > 3.4 && nav && typeof nav.goto === 'function') {
              if (!navChasing) {
                navChasing = true
                nav.goto(new GoalFollow(target, 2.3), { sprint: true, hurry: true })
                  .catch(() => { navFailedCount++ })
                  .finally(() => { navChasing = false })
              }
              if (!nav.moving) {
                applyMoveVector(target.position.x - pos.x, target.position.z - pos.z, { sprint: true })
              }
            } else {
              stopNavChase()
              applyMoveVector(target.position.x - pos.x, target.position.z - pos.z, { sprint: true })
            }
            await sleepStep(act, 50)
            continue
          }

          // 4. ТАКТИКА ПРОТИВ ТОЛПЫ (3+ враждебных моба в радиусе 4.5 м): отступаем спиной (funnel-kite)
          const nearbySwarm = countHostilesNear(4.5)
          if (nearbySwarm.length >= 3) {
            currentTactic = 'swarm_kite'
            stopNavChase()
            let cx = 0; let cz = 0
            for (const h of nearbySwarm) { cx += h.entity.position.x; cz += h.entity.position.z }
            cx /= nearbySwarm.length; cz /= nearbySwarm.length
            const awayX = pos.x - cx
            const awayZ = pos.z - cz

            const frontMob = nearbySwarm[0].entity
            const frontAim = getAimPoint(frontMob, microAim)
            const gaze = aimHeadAt(frontAim, 'fast', 0.6)
            const frontReach = getMeleeReach(frontMob, frontAim)

            if (cooldownReady && frontReach <= 3.15 && gaze.aligned && hasLineOfSight(bot, eye, frontAim)) {
              lowerShield()
              bot.attack(frontMob, false)
              if (typeof bot.swingArm === 'function') bot.swingArm()
              lastAttackAt = Date.now()
              nextAllowedAttackAt = lastAttackAt + weaponCooldownMs(bot.heldItem, true)
            } else if (hasShield && !cooldownReady && nearbySwarm[0].dist < 2.6) {
              raiseShield()
            } else {
              lowerShield()
            }

            if (isStepSafe(awayX, awayZ, 1.15)) {
              applyMoveVector(awayX, awayZ, { sprint: false })
            } else {
              // Упёрлись спиной — уходим по касательной вбок
              const sideX = -awayZ * strafeDir
              const sideZ = awayX * strafeDir
              applyMoveVector(sideX, sideZ, { sprint: false })
            }
            await sleepStep(act, 50)
            continue
          }

          // 5. ТАКТИКА ПРОТИВ СТРЕЛКОВ (скелет, разбойник, зимогор, ифрит) И ЭНДЕРМЕНА
          const isRanged = RANGED_MOBS.has(target.name)
          const isEnderman = target.name === 'enderman'
          const archersCount = isRanged ? countArchersNear(16) : 0
          let wantShieldBlock = false

          if (hasShield && (isRanged || isEnderman || corneredAllowance)) {
            if (isRanged) {
              currentTactic = 'archer_shield'
              const rec = archerCadence.get(target.id)
              const hasRecentRec = rec && (now - rec.lastShotAt) < 2400
              const cyclePos = hasRecentRec ? (now - rec.lastShotAt) : ((now - startedAt + 900) % 1900)
              // Ожидаем выстрел каждые ~1.4–2.0 с: поднимаем щит перед выстрелом и во время перезарядки оружия
              const shotImminent = cyclePos >= 1150 && cyclePos <= 2150
              if (dist > 3.35 && shotImminent) wantShieldBlock = true
              else if (!cooldownReady && (shotImminent || archersCount >= 2 || dist <= 4.5)) wantShieldBlock = true
              else if (archersCount >= 2 && reach > 3.0 && cyclePos >= 650) wantShieldBlock = true
            } else if (isEnderman) {
              currentTactic = 'enderman_low_gaze'
              if (!cooldownReady && dist <= 4.2) wantShieldBlock = true
            } else if (corneredAllowance && !cooldownReady) {
              wantShieldBlock = true
            }
          } else {
            currentTactic = 'melee'
          }

          // 6. Сближение на дистанции > 3.4 м через nav.goto(new GoalFollow(target, 2.3), { sprint: true })
          if (dist > 3.4) {
            const gaze = aimHeadAt(aimPoint, 'normal', 0.5)
            if (wantShieldBlock && gaze.err < 0.9) {
              if (nav && nav.moving) stopNavChase()
              raiseShield()
              applyMoveVector(target.position.x - pos.x, target.position.z - pos.z, { sprint: false })
            } else {
              lowerShield()
              if (nav && typeof nav.goto === 'function') {
                if (!navChasing) {
                  navChasing = true
                  nav.goto(new GoalFollow(target, 2.3), { sprint: true, hurry: true })
                    .catch(() => { navFailedCount++ })
                    .finally(() => { navChasing = false })
                }
                if (!nav.moving) {
                  applyMoveVector(target.position.x - pos.x, target.position.z - pos.z, { sprint: true })
                }
              } else {
                applyMoveVector(target.position.x - pos.x, target.position.z - pos.z, { sprint: true })
              }
            }
            await sleepStep(act, 50)
            continue
          }

          // 7. Ближний бой (<= 3.4 м): стрейф по дуге, спринт-ресет, прыжок-крит и удар по КД
          stopNavChase()
          const gaze = aimHeadAt(aimPoint, 'fast', 0.6)

          const toX = target.position.x - pos.x
          const toZ = target.position.z - pos.z
          const horizLen = Math.max(0.01, Math.hypot(toX, toZ))
          const normX = toX / horizLen
          const normZ = toZ / horizLen
          const tangX = -normZ * strafeDir
          const tangZ = normX * strafeDir

          // Радиальная поправка: держим комфортные ~2.0–2.65 м, чтобы тангенциальный стрейф не уводил за 3.15 м
          let radial = 0
          if (dist > 2.55) radial = 0.65
          else if (dist < 1.65) radial = -0.75

          let moveX = normX * radial + tangX * 0.75
          let moveZ = normZ * radial + tangZ * 0.75
          if (!isStepSafe(moveX, moveZ, 1.15)) {
            strafeDir = -strafeDir
            moveX = normX * radial - tangX * 0.75
            moveZ = normZ * radial - tangZ * 0.75
            if (!isStepSafe(moveX, moveZ, 1.15)) {
              moveX = radial > 0 ? normX : 0
              moveZ = radial > 0 ? normZ : 0
            }
          }

          // Прыжок для крит-удара на падении (vel.y < -0.08), когда ХП > 12 и ровный безопасный пол
          let triggerJump = false
          const canCrit = (bot.health ?? 20) > 12 &&
            !isEnderman &&
            !wantShieldBlock &&
            bot.entity.onGround &&
            !bot.entity.isInWater &&
            isStepSafe(moveX, moveZ, 1.0) &&
            hasClearHeadroom()

          // Прыжок рассчитываем заранее (~340–420 мс до готовности КД), чтобы фаза падения (vel.y < -0.08 через ~350 мс)
          // совпала точно с моментом полной перезарядки меча/топора, как у опытного игрока!
          const remCd = nextAllowedAttackAt - now
          if (canCrit && reach <= 3.0 && !critJumpStartedAt && remCd >= 310 && remCd <= 420 && Math.random() < 0.28) {
            triggerJump = true
            critJumpStartedAt = now
          }
          if (critJumpStartedAt && ((bot.entity.onGround && now - critJumpStartedAt > 180) || now - critJumpStartedAt > 500)) {
            critJumpStartedAt = 0
          }

          // Ждём падения для крита (vel.y < -0.08), но не задерживаем готовый удар больше чем на 65 мс после КД
          const velY = bot.entity.velocity ? (bot.entity.velocity.y || 0) : 0
          const waitingForCritApex = critJumpStartedAt > 0 &&
            !bot.entity.onGround &&
            velY >= -0.08 &&
            (now - nextAllowedAttackAt) < 65

          if (wantShieldBlock && !cooldownReady) {
            raiseShield()
            applyMoveVector(moveX, moveZ, { sprint: false, jump: false })
            await sleepStep(act, 50)
            continue
          }

          // Наносим удар только при полной перезарядке, в конусе взгляда <= 28°, досягаемости <= 3.15 м и чистой видимости!
          if (cooldownReady && !waitingForCritApex && reach <= 3.15 && gaze.aligned && hasLineOfSight(bot, eye, aimPoint)) {
            if (shieldUp) {
              lowerShield()
              // Короткая человеческая заминка опускания щита перед взмахом
              await sleepStep(act, 55)
            }
            // Спринт-ресет на входе в удар
            const sprintStrike = !critJumpStartedAt && velY >= -0.08 && dist >= 2.1
            applyMoveVector(normX, normZ, { sprint: sprintStrike, jump: false })

            bot.attack(target, false)
            if (typeof bot.swingArm === 'function') bot.swingArm()
            if (isEnderman) aggroedEndermen.add(target.id)
            lastAttackAt = Date.now()
            nextAllowedAttackAt = lastAttackAt + weaponCooldownMs(bot.heldItem, true)
            critJumpStartedAt = 0

            // Сброс спринта после удара (W-tap), против нескольких лучников — сразу возвращаем щит
            bot.setControlState('sprint', false)
            if (hasShield && isRanged && archersCount >= 2) {
              raiseShield()
            }
            await sleepStep(act, 50)
            continue
          }

          // Если прямой видимости нет на близкой дистанции — обходим препятствие через nav
          if (!hasLineOfSight(bot, eye, aimPoint) && nav && typeof nav.goto === 'function') {
            lowerShield()
            if (!navChasing) {
              navChasing = true
              nav.goto(new GoalFollow(target, 1.8), { sprint: true, hurry: true })
                .catch(() => { navFailedCount++ })
                .finally(() => { navChasing = false })
            }
            await sleepStep(act, 50)
            continue
          }

          lowerShield()
          applyMoveVector(moveX, moveZ, { sprint: radial > 0, jump: triggerJump })
          await sleepStep(act, 50)
        }

        stopNavChase()
        return { ok: true, killed: true, targetName }
      } finally {
        stopNavChase()
        clearCombatControls()
      }
    }

    function hasClearHeadroom () {
      const pos = mePos()
      if (!pos || typeof bot.blockAt !== 'function') return true
      const bx = Math.floor(pos.x)
      const by = Math.floor(pos.y)
      const bz = Math.floor(pos.z)
      for (const dy of [2, 3]) {
        const b = bot.blockAt(new Vec3(bx, by + dy, bz), false)
        if (b && b.boundingBox === 'block') return false
      }
      return true
    }

    // Поиск цели по объекту Entity, ID или имени RU/EN
    function resolveTargetEntity (targetOrQuery, maxDist = 28) {
      const pos = mePos()
      if (!pos || !bot.entities) return null

      if (targetOrQuery && typeof targetOrQuery === 'object' && targetOrQuery.position) {
        if (targetOrQuery.isValid === false) return null
        return targetOrQuery
      }

      if (typeof targetOrQuery === 'number') {
        const byId = bot.entities[targetOrQuery]
        return (byId && byId.isValid !== false) ? byId : null
      }

      const q = normalizeQuery(targetOrQuery)
      const wantAnyHostile = !q || q === 'nearest' || q === 'hostile' || q === 'моб' || q === 'враг'
      const aliased = MOB_ALIASES.get(q) || q

      let best = null
      let bestDist = Infinity
      for (const e of Object.values(bot.entities)) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        if (typeof e.health === 'number' && e.health <= 0) continue
        if (isProtectedEntity(e, cfg, bot, provokedGolems)) continue
        const d = e.position.distanceTo(pos)
        if (d > maxDist) continue
        if (wantAnyHostile) {
          if (!HOSTILE_MOBS.has(e.name)) continue
          if (e.name === 'enderman' && !isEndermanAggroed(e, aggroedEndermen)) continue
        } else {
          const eName = String(e.name || '').toLowerCase()
          const uName = String(e.username || '').toLowerCase()
          if (eName !== aliased && eName !== q && uName !== q) continue
        }
        if (d < bestDist) {
          bestDist = d
          best = e
        }
      }
      return best
    }

    // Обёртка запуска боевой задачи: поддерживает переданный opts.act (без самоблокировки очереди agency!) и автономный agency.run
    async function runWithAgency (meta, opts, workerFn) {
      let cancelledLocally = false
      const localAbort = () => { cancelledLocally = true }
      const prevAbort = activeAbort
      activeAbort = () => {
        cancelledLocally = true
        if (prevAbort) prevAbort()
      }

      const wrapAct = (baseAct) => ({
        id: (baseAct && baseAct.id) || meta.id,
        name: (baseAct && baseAct.name) || meta.name,
        priority: (baseAct && baseAct.priority) || meta.priority,
        signal: baseAct && baseAct.signal,
        cancelled: () => cancelledLocally || stopped || !!(baseAct && baseAct.cancelled && baseAct.cancelled()),
        check: () => {
          if (cancelledLocally || stopped) {
            throw Object.assign(new Error('combat cancelled'), { cancelled: true })
          }
          if (baseAct && typeof baseAct.check === 'function') baseAct.check()
        },
        sleep: async (ms) => {
          if (cancelledLocally || stopped) {
            throw Object.assign(new Error('combat cancelled'), { cancelled: true })
          }
          if (baseAct && typeof baseAct.sleep === 'function') {
            await baseAct.sleep(ms)
          } else {
            await new Promise((r) => setTimeout(r, ms))
          }
          if (cancelledLocally || stopped) {
            throw Object.assign(new Error('combat cancelled'), { cancelled: true })
          }
        },
        setDetail: (s) => { if (baseAct && typeof baseAct.setDetail === 'function') baseAct.setDetail(s) },
        holdHead: (t, ms) => { if (baseAct && typeof baseAct.holdHead === 'function') return baseAct.holdHead(t, ms) }
      })

      try {
        // Если вызывающий код (planner, gather, commands) уже передал свой act — исполняем прямо внутри него
        if (opts && opts.act) {
          return await workerFn(wrapAct(opts.act))
        }
        const agency = getAgency()
        if (agency && typeof agency.run === 'function') {
          return await agency.run({
            id: meta.id,
            name: meta.name,
            priority: meta.priority,
            replace: !!meta.replace,
            preemptible: true,
            resumable: false,
            meta,
            fn: async (act) => workerFn(wrapAct(act))
          })
        }
        return await workerFn(wrapAct(null))
      } catch (err) {
        if (err && err.cancelled) {
          return { ok: false, cancelled: true, reason: 'cancelled' }
        }
        throw err
      } finally {
        if (activeAbort !== localAbort) activeAbort = null
        clearCombatControls()
      }
    }

    // Публичный метод: атаковать цель
    async function attackTarget (targetOrQuery, opts = {}) {
      const target = resolveTargetEntity(targetOrQuery, opts.maxDistance ?? 32)
      if (!target) {
        // Если передали защищённую сущность напрямую — явно вернём отказ по защите
        if (targetOrQuery && typeof targetOrQuery === 'object' && isProtectedEntity(targetOrQuery, cfg, bot, provokedGolems)) {
          return { ok: false, killed: false, reason: 'protected_target', targetName: targetOrQuery.username || targetOrQuery.name }
        }
        return { ok: false, killed: false, reason: 'no_target' }
      }
      if (isProtectedEntity(target, cfg, bot, provokedGolems)) {
        return { ok: false, killed: false, reason: 'protected_target', targetName: target.username || target.name }
      }

      const prio = opts.priority ?? getPriority('COMBAT', 80)
      return runWithAgency(
        { id: 'combat:attack', name: `бой: ${target.name || 'цель'}`, priority: prio, replace: true },
        opts,
        async (act) => {
          fighting = true
          activeCombatPriority = (act && act.priority) || prio
          try {
            const human = getHuman()
            if (human && typeof human.reactionDelay === 'function' && !opts.skipReaction) {
              const delay = Math.min(260, human.reactionDelay('combat'))
              if (delay > 0) await sleepStep(act, delay)
            }
            return await engageSingleTarget(act, target, opts)
          } finally {
            fighting = false
            activeCombatPriority = 0
            currentTarget = null
            currentTactic = 'idle'
            retreating = false
            clearCombatControls()
          }
        }
      )
    }

    function countMatchingItems (matchFn) {
      let sum = 0
      for (const it of getInventoryItems()) {
        if (matchFn(it.name)) sum += (it.count || 0)
      }
      return sum
    }

    // Подойти к месту гибели моба и собрать выпавший лут
    async function collectLootAt (act, deathPos, opts = {}) {
      if (!deathPos || !mePos()) return
      const nav = getNav()
      currentTactic = 'loot_pickup'

      // Ищем ближайшие сущности дропа рядом с точкой гибели моба
      const findNearbyDropPos = () => {
        if (!bot.entities) return null
        let best = null
        let bestD = Infinity
        for (const e of Object.values(bot.entities)) {
          if (!e || e.isValid === false || !e.position) continue
          if (e.name !== 'item' && e.kind !== 'drops') continue
          const d = e.position.distanceTo(deathPos)
          if (d <= 5.5 && d < bestD) {
            bestD = d
            best = e.position.clone()
          }
        }
        return best
      }

      // Короткая пауза, чтобы сервер успел создать сущность предмета после смерти моба
      await sleepStep(act, opts.lootSpawnWaitMs ?? 120)

      for (let pass = 0; pass < 3; pass++) {
        const targetSpot = findNearbyDropPos() || (pass === 0 ? deathPos : null)
        if (!targetSpot) break
        const pos = mePos()
        if (!pos) break

        aimHeadAt(targetSpot.offset(0, 0.3, 0), 'normal', 0.6)
        const d = Math.hypot(targetSpot.x - pos.x, targetSpot.z - pos.z)

        if (d > 1.15) {
          if (nav && typeof nav.goto === 'function') {
            try {
              await nav.goto(new GoalNear(targetSpot.x, targetSpot.y + 0.5, targetSpot.z, 0.9), {
                timeoutMs: opts.lootGotoTimeoutMs ?? 5000,
                hurry: false
              })
            } catch (_) {}
          }
          // Если мок-nav не сдвинул позицию или осталось ~1–3 м — мягко дошагиваем ногами
          const walkStart = Date.now()
          while (mePos() && Math.hypot(targetSpot.x - mePos().x, targetSpot.z - mePos().z) > 1.0 && Date.now() - walkStart < 1200) {
            const cur = mePos()
            aimHeadAt(targetSpot.offset(0, 0.3, 0), 'normal', 0.4)
            applyMoveVector(targetSpot.x - cur.x, targetSpot.z - cur.z, { sprint: false })
            await sleepStep(act, 50)
          }
          clearCombatControls()
        }

        // Даём серверу подобрать предмет в радиусе 1 м
        if (typeof bot.emit === 'function') {
          bot.emit('combat_loot_step', targetSpot)
        }
        await sleepStep(act, opts.lootPickupWaitMs ?? 150)
        if (!findNearbyDropPos()) break
      }
    }

    // Охота: поддержка имён мобов И имён дропа (wool, string, feather, leather, bone, beef, mutton, porkchop, chicken...)
    async function hunt (targetOrDropName, count = 1, opts = {}) {
      const targetCount = Math.max(1, Number(count) || 1)
      const spec = resolveHuntTarget(targetOrDropName, mcData)
      if (!spec) {
        return {
          ok: false,
          gained: 0,
          hunted: 0,
          kills: 0,
          item: null,
          mob: null,
          reason: 'unknown_hunt_target'
        }
      }

      const prio = opts.priority ?? getPriority('COMMAND', 50)
      return runWithAgency(
        { id: 'combat:hunt', name: `охота: ${spec.query} x${targetCount}`, priority: prio, replace: true },
        opts,
        async (act) => {
          fighting = true
          activeCombatPriority = (act && act.priority) || prio
          huntTargetName = spec.query
          const startCount = countMatchingItems(spec.matchItem)
          const timeoutMs = opts.timeoutMs ?? 90000
          const maxAttempts = opts.maxAttempts ?? Math.max(targetCount * 4, 8)
          const searchRadius = opts.maxDistance ?? 48
          const startedAt = Date.now()

          let kills = 0
          let attempts = 0
          let sawAnyDrops = false

          try {
            while (attempts < maxAttempts && Date.now() - startedAt < timeoutMs) {
              const gainedNow = Math.max(0, countMatchingItems(spec.matchItem) - startCount)
              if (gainedNow > 0) sawAnyDrops = true
              if (spec.byDrop && gainedNow >= targetCount) break
              if (!spec.byDrop && kills >= targetCount) break
              if (spec.ambiguousMobAndDrop && (opts.countByKills || !sawAnyDrops) && kills >= targetCount) break

              // Находим ближайшего подходящего взрослого моба
              const pos = mePos()
              if (!pos) break
              let prey = null
              let preyDist = Infinity
              for (const e of Object.values(bot.entities || {})) {
                if (!e || e === bot.entity || e.isValid === false || !e.position) continue
                if (typeof e.health === 'number' && e.health <= 0) continue
                if (!spec.mobs.includes(e.name)) continue
                if (isBabyAnimal(e)) continue
                if (isProtectedEntity(e, cfg, bot, provokedGolems)) continue
                const d = e.position.distanceTo(pos)
                if (d <= searchRadius && d < preyDist) {
                  preyDist = d
                  prey = e
                }
              }

              if (!prey) {
                const finalGained = Math.max(0, countMatchingItems(spec.matchItem) - startCount)
                const satisfied = spec.byDrop ? finalGained >= targetCount : kills >= targetCount
                return {
                  ok: satisfied,
                  gained: finalGained,
                  hunted: kills,
                  kills,
                  target: spec.query,
                  dropItem: spec.dropItem,
                  item: spec.dropItem,
                  mob: spec.mobs[0],
                  reason: satisfied ? undefined : 'no_mobs_nearby'
                }
              }

              attempts++
              let lastKnownPos = prey.position.clone()
              const trackPos = () => {
                if (prey && prey.position) lastKnownPos = prey.position.clone()
              }
              bot.on('physicsTick', trackPos)
              let fightRes
              try {
                fightRes = await engageSingleTarget(act, prey, {
                  ...opts,
                  maxDistance: searchRadius + 8,
                  maxDurationMs: opts.perMobTimeoutMs ?? 30000
                })
              } finally {
                bot.removeListener('physicsTick', trackPos)
              }

              if (prey && prey.position) lastKnownPos = prey.position.clone()

              if (fightRes && fightRes.retreated) {
                const gainedAfterRetreat = Math.max(0, countMatchingItems(spec.matchItem) - startCount)
                return {
                  ok: false,
                  gained: gainedAfterRetreat,
                  hunted: kills,
                  kills,
                  target: spec.query,
                  dropItem: spec.dropItem,
                  item: spec.dropItem,
                  mob: spec.mobs[0],
                  reason: 'low_hp'
                }
              }

              if (fightRes && fightRes.killed) {
                kills++
                const hadDropEntity = Object.values(bot.entities || {}).some(
                  e => e && e.isValid !== false && (e.name === 'item' || e.kind === 'drops')
                )
                if (hadDropEntity) sawAnyDrops = true
                await collectLootAt(act, lastKnownPos, opts)
                if (countMatchingItems(spec.matchItem) > startCount) sawAnyDrops = true
              }
            }

            const totalGained = Math.max(0, countMatchingItems(spec.matchItem) - startCount)
            const ok = spec.byDrop
              ? (totalGained >= targetCount || (spec.ambiguousMobAndDrop && (opts.countByKills || !sawAnyDrops) && kills >= targetCount))
              : kills >= targetCount

            return {
              ok,
              gained: totalGained,
              hunted: kills,
              kills,
              target: spec.query,
              dropItem: spec.dropItem,
              item: spec.dropItem,
              mob: spec.mobs[0],
              reason: ok ? undefined : (Date.now() - startedAt >= timeoutMs ? 'timeout' : 'insufficient_drops')
            }
          } finally {
            fighting = false
            activeCombatPriority = 0
            currentTarget = null
            currentTactic = 'idle'
            huntTargetName = null
            clearCombatControls()
          }
        }
      )
    }

    // Автоматический запуск обороны (самооборона, защита хозяина, периметр guard)
    function triggerAutoDefense (attacker, reason) {
      if (stopped || !attacker || attacker.isValid === false) return
      if (isProtectedEntity(attacker, cfg, bot, provokedGolems)) return

      // Если уже идёт авто-защита — добавляем угрозу в очередь текущей сессии без сброса тайминга удара
      if (activeSession) {
        if (!activeSession.queue.includes(attacker) && attacker !== currentTarget) {
          activeSession.queue.push(attacker)
        }
        return
      }
      const prio = getPriority('COMBAT', 80)
      // Если уже идёт бой равного или более высокого приоритета — не перебиваем, а охоту (COMMAND=50) самооборона вытеснит!
      if (fighting && activeCombatPriority >= prio) return

      const session = { reason, queue: [attacker] }
      activeSession = session

      runWithAgency(
        { id: 'combat:defense', name: `защита (${reason})`, priority: prio, replace: false },
        {},
        async (act) => {
          fighting = true
          activeCombatPriority = prio
          try {
            const human = getHuman()
            if (human && typeof human.reactionDelay === 'function') {
              const delay = Math.min(240, human.reactionDelay('reflex'))
              if (delay > 0) await sleepStep(act, delay)
            }

            while (session.queue.length > 0) {
              const nextMob = session.queue.shift()
              if (!nextMob || nextMob.isValid === false) continue
              if (typeof nextMob.health === 'number' && nextMob.health <= 0) continue
              if (isProtectedEntity(nextMob, cfg, bot, provokedGolems)) continue
              const res = await engageSingleTarget(act, nextMob, { maxDistance: 26 })
              if (res && res.retreated) break

              // Проверяем, не остался ли рядом ещё агрессор в режиме охраны
              if (session.queue.length === 0 && isGuardEnabled()) {
                const extra = findGuardThreat()
                if (extra) session.queue.push(extra)
              }
            }
            return { ok: true }
          } finally {
            activeSession = null
            fighting = false
            activeCombatPriority = 0
            currentTarget = null
            currentTactic = 'idle'
            retreating = false
            clearCombatControls()
          }
        }
      ).catch((e) => {
        activeSession = null
        if (!e || !e.cancelled) log('ошибка', 'combat defense: ' + (e ? e.message : ''))
      })
    }

    function isGuardEnabled () {
      const agency = getAgency()
      const mode = agency && typeof agency.getMode === 'function' ? agency.getMode() : null
      return guardActive || mode === 'guard'
    }

    function findGuardThreat () {
      const pos = mePos()
      if (!pos || !bot.entities) return null
      const own = ownerEntity(bot, cfg)
      let best = null
      let bestDist = Infinity
      for (const e of Object.values(bot.entities)) {
        if (!e || e === bot.entity || e.isValid === false || !e.position) continue
        if (typeof e.health === 'number' && e.health <= 0) continue
        if (!HOSTILE_MOBS.has(e.name)) continue
        if (NEUTRAL_UNTIL_PROVOKED.has(e.name) && !(e.name === 'enderman' && isEndermanAggroed(e, aggroedEndermen))) continue
        if (isProtectedEntity(e, cfg, bot, provokedGolems)) continue

        const dBot = e.position.distanceTo(pos)
        const dOwn = (own && own.position) ? e.position.distanceTo(own.position) : Infinity
        const d = Math.min(dBot, dOwn)
        if (d <= guardRadius && dBot <= 20 && d < bestDist) {
          bestDist = d
          best = e
        }
      }
      return best
    }

    // Определение реального атакующего по событию entityHurt (с поддержкой снарядов и пакетов без source)
    function resolveAttackerFor (victim, source) {
      if (!victim || !victim.position) return null

      if (source && source.isValid !== false) {
        if (PROJECTILE_ENTITIES.has(source.name)) {
          if (source.shooter && source.shooter.isValid !== false) return source.shooter
          // Ищем ближайшего стрелка в радиусе 22 м
          let shooter = null
          let bestD = Infinity
          for (const e of Object.values(bot.entities || {})) {
            if (!e || e.isValid === false || !e.position) continue
            if (RANGED_MOBS.has(e.name) || e.name === 'ghast') {
              const d = e.position.distanceTo(victim.position)
              if (d <= 22 && d < bestD) { bestD = d; shooter = e }
            }
          }
          return shooter
        }
        return source
      }

      // Если сервер прислал анимацию урона без source — проверяем недавние взмахи и ближайших врагов
      const now = Date.now()
      const own = ownerEntity(bot, cfg)
      if (victim === bot.entity && own && own.position && own.id != null) {
        const sw = recentSwings.get(own.id)
        if (sw && now - sw.at <= 450 && own.position.distanceTo(victim.position) <= 4.5) {
          // Убедимся, что вплотную нет враждебного моба
          const nearMob = Object.values(bot.entities || {}).some(
            e => e && e.isValid !== false && HOSTILE_MOBS.has(e.name) && e.position && e.position.distanceTo(victim.position) <= 3.6
          )
          if (!nearMob) return own
        }
      }

      let best = null
      let bestScore = Infinity
      for (const e of Object.values(bot.entities || {})) {
        if (!e || e === bot.entity || e === victim || e.isValid === false || !e.position) continue
        if (!HOSTILE_MOBS.has(e.name)) continue
        if (e.name === 'enderman' && !isEndermanAggroed(e, aggroedEndermen)) continue
        const d = e.position.distanceTo(victim.position)
        const maxR = RANGED_MOBS.has(e.name) ? 16 : 4.5
        if (d <= maxR && d < bestScore) {
          bestScore = d
          best = e
        }
      }
      return best
    }

    const onEntitySwingArm = (entity) => {
      if (!entity || entity.id == null) return
      const now = Date.now()
      recentSwings.set(entity.id, { entity, at: now })
      if (recentSwings.size > 32) {
        for (const [k, v] of recentSwings) {
          if (now - v.at > 2500) recentSwings.delete(k)
        }
      }
    }

    const onEntitySpawn = (entity) => {
      if (!entity || !entity.position || !PROJECTILE_ENTITIES.has(entity.name)) return
      const now = Date.now()
      // Если рядом со стрелком появилась стрела/файрбол — обновляем ритм его стрельбы
      for (const e of Object.values(bot.entities || {})) {
        if (!e || e.isValid === false || !e.position || e.id == null) continue
        if (RANGED_MOBS.has(e.name) && e.position.distanceTo(entity.position) <= 2.5) {
          const prev = archerCadence.get(e.id)
          archerCadence.set(e.id, { lastShotAt: now, shots: (prev ? prev.shots : 0) + 1 })
        }
      }
    }

    const onEntityHurt = (hurtEntity, source) => {
      if (stopped || !bot.entity || !hurtEntity || hurtEntity.isValid === false || !hurtEntity.position) return
      const pos = mePos()
      const own = ownerEntity(bot, cfg)
      const now = Date.now()

      // 1. Ранили саму Пур -> самооборона (или мирная реакция, если случайно задел хозяин!)
      if (hurtEntity === bot.entity) {
        const attacker = resolveAttackerFor(bot.entity, source)
        if (!attacker || attacker === bot.entity) return

        // КРИТИЧЕСКАЯ ЗАЩИТА ХОЗЯИНА: НИКОГДА не отвечаем ударом хозяину!
        if (isOwnerEntity(attacker)) {
          reactToOwnerHit(attacker)
          return
        }

        if (attacker.name === 'iron_golem' && attacker.id != null) {
          provokedGolems.add(attacker.id)
        }
        if (attacker.name === 'enderman' && attacker.id != null) {
          aggroedEndermen.add(attacker.id)
        }
        if (RANGED_MOBS.has(attacker.name) && attacker.id != null) {
          const prev = archerCadence.get(attacker.id)
          archerCadence.set(attacker.id, { lastShotAt: now, shots: (prev ? prev.shots : 0) + 1 })
        }

        if (isProtectedEntity(attacker, cfg, bot, provokedGolems)) return
        if (attacker.position && attacker.position.distanceTo(pos) <= 16) {
          triggerAutoDefense(attacker, 'self_defense')
        }
        return
      }

      // 2. Враждебный моб ранил хозяина в пределах 18 м -> защита напарника!
      if (own && hurtEntity === own) {
        const attacker = resolveAttackerFor(own, source)
        if (!attacker || attacker === bot.entity || isOwnerEntity(attacker)) return
        if (isProtectedEntity(attacker, cfg, bot, provokedGolems)) return
        if (attacker.position && attacker.position.distanceTo(pos) <= 18) {
          if (RANGED_MOBS.has(attacker.name) && attacker.id != null) {
            archerCadence.set(attacker.id, { lastShotAt: now, shots: 1 })
          }
          triggerAutoDefense(attacker, 'owner_hurt')
        }
        return
      }

      // 3. Хозяин атаковал моба в пределах 18 м -> помогаем хозяину в бою!
      if (own && hurtEntity !== own && hurtEntity !== bot.entity) {
        let byOwner = !!(source && isOwnerEntity(source))
        if (!byOwner && !source && own.id != null && own.position) {
          const sw = recentSwings.get(own.id)
          if (sw && now - sw.at <= 650 && own.position.distanceTo(hurtEntity.position) <= 4.8) {
            byOwner = true
          }
        }
        if (byOwner && !isProtectedEntity(hurtEntity, cfg, bot, provokedGolems)) {
          if (hurtEntity.position.distanceTo(pos) <= 18) {
            if (hurtEntity.name === 'enderman' && hurtEntity.id != null) {
              aggroedEndermen.add(hurtEntity.id)
            }
            triggerAutoDefense(hurtEntity, 'owner_attack')
          }
        }
      }
    }

    let guardTickCounter = 0
    const onPhysicsTick = () => {
      lastPhysicsTickAt = Date.now()
      if (stopped || !bot.entity) return
      if (++guardTickCounter % 5 !== 0) return
      if (fighting || !isGuardEnabled()) return
      if (Date.now() - lastGuardTriggerAt < 600) return

      const threat = findGuardThreat()
      if (threat) {
        lastGuardTriggerAt = Date.now()
        triggerAutoDefense(threat, 'guard_perimeter')
      }
    }

    const onDeath = () => {
      stopCombat('death')
    }

    function guard (opts = {}) {
      guardRadius = Math.max(4, Math.min(24, Number(opts.radius) || 12))
      guardActive = opts.enabled !== false
      const agency = getAgency()
      if (guardActive && agency && typeof agency.setMode === 'function') {
        agency.setMode('guard', opts)
      }
      const threat = guardActive ? findGuardThreat() : null
      if (threat && !fighting) {
        triggerAutoDefense(threat, 'guard_perimeter')
      }
      return { ok: true, mode: guardActive ? 'guard' : 'free', radius: guardRadius }
    }

    function stopCombat (reason = 'stopped') {
      if (reason === 'stop' || reason === 'cancel' || reason === 'stopped') {
        guardActive = false
      }
      if (activeAbort) {
        const fn = activeAbort
        activeAbort = null
        fn()
      }
      activeSession = null
      const agency = getAgency()
      if (agency && typeof agency.current === 'function') {
        const cur = agency.current()
        if (cur && typeof cur.id === 'string' && cur.id.startsWith('combat:')) {
          if (typeof agency.cancelCurrent === 'function') agency.cancelCurrent(reason)
          else if (typeof agency.cancel === 'function') agency.cancel(reason)
        }
      }
      const nav = getNav()
      if (fighting && nav && nav.moving) nav.stop()
      fighting = false
      activeCombatPriority = 0
      currentTarget = null
      currentTactic = 'idle'
      retreating = false
      huntTargetName = null
      clearCombatControls()
    }

    function isFighting () {
      return !!fighting
    }

    function status () {
      const pos = mePos()
      return {
        fighting: !!fighting,
        guard: isGuardEnabled(),
        guardRadius,
        tactic: currentTactic,
        shieldUp: !!shieldUp,
        retreating: !!retreating,
        huntTarget: huntTargetName,
        target: currentTarget && currentTarget.position ? {
          id: currentTarget.id,
          name: currentTarget.name || currentTarget.username,
          dist: pos ? Math.round(pos.distanceTo(currentTarget.position) * 10) / 10 : null
        } : null
      }
    }

    bot.on('entitySwingArm', onEntitySwingArm)
    bot.on('entitySpawn', onEntitySpawn)
    bot.on('entityHurt', onEntityHurt)
    bot.on('physicsTick', onPhysicsTick)
    bot.on('death', onDeath)

    const api = {
      attackTarget,
      hunt,
      guard,
      stopCombat,
      isFighting,
      status
    }

    ctx.combat = api
    bot.combat = api
    bot._purCombat = api
    if (bot.pur && typeof bot.pur === 'object') {
      bot.pur.combat = api
    }

    const stop = () => {
      stopped = true
      stopCombat('module_stop')
      for (const t of ownerReactTimers) clearTimeout(t)
      ownerReactTimers = []
      bot.removeListener('entitySwingArm', onEntitySwingArm)
      bot.removeListener('entitySpawn', onEntitySpawn)
      bot.removeListener('entityHurt', onEntityHurt)
      bot.removeListener('physicsTick', onPhysicsTick)
      bot.removeListener('death', onDeath)
    }

    return { api, stop }
  }
}
