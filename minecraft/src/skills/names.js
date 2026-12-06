'use strict'

const minecraftData = require('minecraft-data')

const MC_CACHE = new Map()

function getMcData (versionOrBot = '1.21.1') {
  if (!versionOrBot) versionOrBot = '1.21.1'
  if (typeof versionOrBot === 'object') {
    if (versionOrBot.itemsByName && versionOrBot.entitiesByName) return versionOrBot
    if (versionOrBot.registry && versionOrBot.registry.itemsByName) return versionOrBot.registry
    versionOrBot = versionOrBot.version || '1.21.1'
  }
  const ver = String(versionOrBot)
  if (!MC_CACHE.has(ver)) {
    MC_CACHE.set(ver, minecraftData(ver))
  }
  return MC_CACHE.get(ver)
}

const WOOD_TYPES = [
  'oak', 'spruce', 'birch', 'jungle', 'acacia',
  'dark_oak', 'mangrove', 'cherry', 'bamboo', 'crimson', 'warped'
]

const LOG_ITEMS = [
  'oak_log', 'birch_log', 'spruce_log', 'jungle_log',
  'acacia_log', 'dark_oak_log', 'mangrove_log', 'cherry_log',
  'crimson_stem', 'warped_stem', 'bamboo_block'
]

const PLANKS_ITEMS = WOOD_TYPES.map(w => `${w}_planks`)

const BOAT_ITEMS = [
  'oak_boat', 'spruce_boat', 'birch_boat', 'jungle_boat',
  'acacia_boat', 'dark_oak_boat', 'mangrove_boat', 'cherry_boat', 'bamboo_raft'
]

const DOOR_ITEMS = WOOD_TYPES.map(w => `${w}_door`)

const COLORS = [
  'white', 'light_gray', 'gray', 'black', 'brown', 'red', 'orange', 'yellow',
  'lime', 'green', 'cyan', 'light_blue', 'blue', 'purple', 'magenta', 'pink'
]

const WOOL_ITEMS = COLORS.map(c => `${c}_wool`)
const BED_ITEMS = COLORS.map(c => `${c}_bed`)

const STONE_TOOL_MATERIALS = ['cobblestone', 'cobbled_deepslate', 'blackstone']

const FOOD_ITEMS = [
  'cooked_beef', 'cooked_porkchop', 'cooked_mutton', 'cooked_chicken',
  'cooked_salmon', 'cooked_cod', 'cooked_rabbit', 'baked_potato',
  'bread', 'golden_carrot', 'golden_apple', 'enchanted_golden_apple',
  'apple', 'carrot', 'potato', 'beetroot', 'mushroom_stew', 'beetroot_soup',
  'dried_kelp', 'beef', 'porkchop', 'mutton', 'chicken', 'rabbit', 'cod', 'salmon'
]

const RU_NAMES = {
  // Брёвна и дерево
  oak_log: 'дубовое бревно',
  spruce_log: 'еловое бревно',
  birch_log: 'берёзовое бревно',
  jungle_log: 'тропическое бревно',
  acacia_log: 'акациевое бревно',
  dark_oak_log: 'бревно тёмного дуба',
  mangrove_log: 'мангровое бревно',
  cherry_log: 'вишнёвое бревно',
  crimson_stem: 'багровый стебель',
  warped_stem: 'искажённый стебель',
  bamboo_block: 'блок бамбука',
  bamboo: 'бамбук',

  // Доски и базовый крафт
  oak_planks: 'дубовые доски',
  spruce_planks: 'еловые доски',
  birch_planks: 'берёзовые доски',
  jungle_planks: 'тропические доски',
  acacia_planks: 'акациевые доски',
  dark_oak_planks: 'доски тёмного дуба',
  mangrove_planks: 'мангровые доски',
  cherry_planks: 'вишнёвые доски',
  bamboo_planks: 'бамбуковые доски',
  crimson_planks: 'багровые доски',
  warped_planks: 'искажённые доски',
  stick: 'палка',

  // Камень, блоки и руды
  cobblestone: 'булыжник',
  cobbled_deepslate: 'колотый глубинный сланец',
  deepslate: 'глубинный сланец',
  blackstone: 'чернит',
  stone: 'камень',
  smooth_stone: 'гладкий камень',
  dirt: 'земля',
  grass_block: 'дёрн',
  sand: 'песок',
  red_sand: 'красный песок',
  gravel: 'гравий',
  flint: 'кремень',
  clay_ball: 'глина',
  brick: 'кирпич',
  glass: 'стекло',
  obsidian: 'обсидиан',
  crying_obsidian: 'плачущий обсидиан',

  coal: 'уголь',
  charcoal: 'древесный уголь',
  coal_block: 'угольный блок',
  coal_ore: 'угольная руда',
  deepslate_coal_ore: 'угольная руда глубинного сланца',

  raw_iron: 'сырое железо',
  iron_ingot: 'железный слиток',
  iron_nugget: 'кусочек железа',
  iron_block: 'железный блок',
  iron_ore: 'железная руда',
  deepslate_iron_ore: 'железная руда глубинного сланца',

  raw_copper: 'сырая медь',
  copper_ingot: 'медный слиток',
  copper_block: 'медный блок',
  copper_ore: 'медная руда',
  deepslate_copper_ore: 'медная руда глубинного сланца',

  raw_gold: 'сырое золото',
  gold_ingot: 'золотой слиток',
  gold_nugget: 'кусочек золота',
  gold_block: 'золотой блок',
  gold_ore: 'золотая руда',
  deepslate_gold_ore: 'золотая руда глубинного сланца',

  diamond: 'алмаз',
  diamond_block: 'алмазный блок',
  diamond_ore: 'алмазная руда',
  deepslate_diamond_ore: 'алмазная руда глубинного сланца',

  emerald: 'изумруд',
  emerald_ore: 'изумрудная руда',
  deepslate_emerald_ore: 'изумрудная руда глубинного сланца',

  lapis_lazuli: 'лазурит',
  lapis_ore: 'лазуритовая руда',
  deepslate_lapis_ore: 'лазуритовая руда глубинного сланца',

  redstone: 'редстоун',
  redstone_ore: 'редстоуновая руда',
  deepslate_redstone_ore: 'редстоуновая руда глубинного сланца',

  quartz: 'кварц',
  nether_quartz_ore: 'незер-кварцевая руда',
  ancient_debris: 'древние обломки',
  netherite_scrap: 'незеритовый лом',
  netherite_ingot: 'незеритовый слиток',

  // Лут с мобов и растения
  string: 'нитка',
  cobweb: 'паутина',
  feather: 'перо',
  leather: 'кожа',
  bone: 'кость',
  bone_meal: 'костная мука',
  gunpowder: 'порох',
  ender_pearl: 'эндер-жемчуг',
  blaze_rod: 'огненный стержень',
  slime_ball: 'сгусток слизи',
  rotten_flesh: 'гнилая плоть',
  spider_eye: 'паучий глаз',
  sugar_cane: 'сахарный тростник',
  sugar: 'сахар',
  paper: 'бумага',
  book: 'книга',
  wheat: 'пшеница',
  wheat_seeds: 'семена пшеницы',
  kelp: 'ламинария',
  dried_kelp: 'сушёная ламинария',
  dried_kelp_block: 'блок сушёной ламинарии',

  // Станции и утилиты
  crafting_table: 'верстак',
  furnace: 'печка',
  smoker: 'коптильня',
  blast_furnace: 'плавильня',
  chest: 'сундук',
  trapped_chest: 'сундук-ловушка',
  barrel: 'бочка',
  anvil: 'наковальня',
  enchanting_table: 'стол зачарований',
  brewing_stand: 'варочная стойка',
  torch: 'факел',
  soul_torch: 'факел душ',
  lantern: 'фонарь',
  ladder: 'лестница',
  scaffolding: 'подмостки',
  oak_fence: 'дубовый забор',
  oak_trapdoor: 'дубовый люк',
  oak_sign: 'дубовая табличка',
  oak_door: 'дубовая дверь',
  spruce_door: 'еловая дверь',
  birch_door: 'берёзовая дверь',
  jungle_door: 'тропическая дверь',
  acacia_door: 'акациевая дверь',
  dark_oak_door: 'дверь тёмного дуба',
  mangrove_door: 'мангровая дверь',
  cherry_door: 'вишнёвая дверь',
  bamboo_door: 'бамбуковая дверь',
  crimson_door: 'багровая дверь',
  warped_door: 'искажённая дверь',
  iron_door: 'железная дверь',

  oak_boat: 'дубовая лодка',
  spruce_boat: 'еловая лодка',
  birch_boat: 'берёзовая лодка',
  jungle_boat: 'тропическая лодка',
  acacia_boat: 'акациевая лодка',
  dark_oak_boat: 'лодка тёмного дуба',
  mangrove_boat: 'мангровая лодка',
  cherry_boat: 'вишнёвая лодка',
  bamboo_raft: 'бамбуковый плот',

  // Снаряжение и утилиты
  shield: 'щит',
  bucket: 'ведро',
  water_bucket: 'ведро воды',
  lava_bucket: 'ведро лавы',
  milk_bucket: 'ведро молока',
  bow: 'лук',
  crossbow: 'арбалет',
  arrow: 'стрела',
  spectral_arrow: 'спектральная стрела',
  shears: 'ножницы',
  flint_and_steel: 'зажигалка',
  fishing_rod: 'удочка',
  lead: 'поводок',
  saddle: 'седло',
  compass: 'компас',
  clock: 'часы',
  spyglass: 'подзорная труба',
  totem_of_undying: 'тотем бессмертия',
  minecart: 'вагонетка',
  chest_minecart: 'грузовая вагонетка',
  rail: 'рельсы',
  powered_rail: 'энергорельсы',

  // Еда
  bread: 'хлеб',
  beef: 'сырая говядина',
  cooked_beef: 'стейк',
  porkchop: 'сырая свинина',
  cooked_porkchop: 'жареная свинина',
  mutton: 'сырая баранина',
  cooked_mutton: 'жареная баранина',
  chicken: 'сырая курица',
  cooked_chicken: 'жареная курица',
  rabbit: 'сырой кролик',
  cooked_rabbit: 'жареный кролик',
  cod: 'сырая треска',
  cooked_cod: 'жареная треска',
  salmon: 'сырой лосось',
  cooked_salmon: 'жареный лосось',
  potato: 'картофель',
  baked_potato: 'печёный картофель',
  carrot: 'морковь',
  golden_carrot: 'золотая морковь',
  beetroot: 'свёкла',
  beetroot_soup: 'свекольный суп',
  mushroom_stew: 'тушёные грибы',
  apple: 'яблоко',
  golden_apple: 'золотое яблоко',
  enchanted_golden_apple: 'зачарованное золотое яблоко',

  // Инструменты и оружие
  wooden_pickaxe: 'деревянная кирка',
  stone_pickaxe: 'каменная кирка',
  iron_pickaxe: 'железная кирка',
  golden_pickaxe: 'золотая кирка',
  diamond_pickaxe: 'алмазная кирка',
  netherite_pickaxe: 'незеритовая кирка',

  wooden_axe: 'деревянный топор',
  stone_axe: 'каменный топор',
  iron_axe: 'железный топор',
  golden_axe: 'золотой топор',
  diamond_axe: 'алмазный топор',
  netherite_axe: 'незеритовый топор',

  wooden_sword: 'деревянный меч',
  stone_sword: 'каменный меч',
  iron_sword: 'железный меч',
  golden_sword: 'золотой меч',
  diamond_sword: 'алмазный меч',
  netherite_sword: 'незеритовый меч',

  wooden_shovel: 'деревянная лопата',
  stone_shovel: 'каменная лопата',
  iron_shovel: 'железная лопата',
  golden_shovel: 'золотая лопата',
  diamond_shovel: 'алмазная лопата',
  netherite_shovel: 'незеритовая лопата',

  wooden_hoe: 'деревянная мотыга',
  stone_hoe: 'каменная мотыга',
  iron_hoe: 'железная мотыга',
  golden_hoe: 'золотая мотыга',
  diamond_hoe: 'алмазная мотыга',
  netherite_hoe: 'незеритовая мотыга',

  // Броня
  leather_helmet: 'кожаный шлем',
  leather_chestplate: 'кожаная куртка',
  leather_leggings: 'кожаные штаны',
  leather_boots: 'кожаные ботинки',

  chainmail_helmet: 'кольчужный шлем',
  chainmail_chestplate: 'кольчужный нагрудник',
  chainmail_leggings: 'кольчужные поножи',
  chainmail_boots: 'кольчужные ботинки',

  iron_helmet: 'железный шлем',
  iron_chestplate: 'железный нагрудник',
  iron_leggings: 'железные поножи',
  iron_boots: 'железные ботинки',

  golden_helmet: 'золотой шлем',
  golden_chestplate: 'золотой нагрудник',
  golden_leggings: 'золотые поножи',
  golden_boots: 'золотые ботинки',

  diamond_helmet: 'алмазный шлем',
  diamond_chestplate: 'алмазный нагрудник',
  diamond_leggings: 'алмазные поножи',
  diamond_boots: 'алмазные ботинки',

  netherite_helmet: 'незеритовый шлем',
  netherite_chestplate: 'незеритовый нагрудник',
  netherite_leggings: 'незеритовые поножи',
  netherite_boots: 'незеритовые ботинки'
}

const COLOR_RU = {
  white: ['белая', 'белую', 'белой', 'белый', 'белое', 'белые'],
  light_gray: ['светло серая', 'светло серую', 'светло серый'],
  gray: ['серая', 'серую', 'серой', 'серый', 'серое', 'серые'],
  black: ['черная', 'черную', 'черной', 'черный', 'черное', 'черные'],
  brown: ['коричневая', 'коричневую', 'коричневой', 'коричневый'],
  red: ['красная', 'красную', 'красной', 'красный', 'красное', 'красные'],
  orange: ['оранжевая', 'оранжевую', 'оранжевой', 'оранжевый'],
  yellow: ['желтая', 'желтую', 'желтой', 'желтый', 'желтое', 'желтые'],
  lime: ['лаймовая', 'лаймовую', 'лаймовый', 'салатовая', 'салатовый'],
  green: ['зеленая', 'зеленую', 'зеленой', 'зеленый', 'зеленые'],
  cyan: ['бирюзовая', 'бирюзовую', 'бирюзовый'],
  light_blue: ['голубая', 'голубую', 'голубой', 'голубые'],
  blue: ['синяя', 'синюю', 'синей', 'синий', 'синие'],
  purple: ['фиолетовая', 'фиолетовую', 'фиолетовый', 'пурпурный'],
  magenta: ['пурпурная', 'пурпурную', 'маджента'],
  pink: ['розовая', 'розовую', 'розовой', 'розовый', 'розовые']
}

for (const c of COLORS) {
  const adj = COLOR_RU[c][0]
  RU_NAMES[`${c}_wool`] = `${adj} шерсть`
  RU_NAMES[`${c}_bed`] = `${adj} кровать`
}

function normalizeRu (str) {
  if (str == null) return ''
  return String(str)
    .toLowerCase()
    .replace(/ё/g, 'е')
    .replace(/[_-]+/g, ' ')
    .replace(/[^\p{L}\p{N}\s]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

const STOP_WORDS = new Set([
  'мне', 'нам', 'себе', 'пожалуйста', 'плз', 'плиз', 'нужно', 'надо', 'сделай',
  'скрафти', 'крафт', 'добудь', 'собери', 'наруби', 'накопай', 'переплавь',
  'пожарь', 'приготовь', 'дай', 'скинь', 'выброси', 'возьми', 'достань',
  'штук', 'штуки', 'штуку', 'штука', 'шт', 'немного', 'чуть'
])

function stemRuWord (w) {
  if (!w || w.length <= 3) return w
  const endings = [
    'ыми', 'ими', 'ого', 'его', 'ому', 'ему', 'ами', 'ями', 'ов', 'ев', 'ей',
    'ая', 'яя', 'ое', 'ее', 'ые', 'ие', 'ой', 'ий', 'ый', 'ую', 'юю', 'ым', 'им',
    'ом', 'ем', 'ах', 'ях', 'ам', 'ям', 'у', 'ю', 'а', 'я', 'ы', 'и', 'е', 'о'
  ]
  for (const end of endings) {
    if (w.length - end.length >= 3 && w.endsWith(end)) {
      return w.slice(0, -end.length)
    }
  }
  return w
}

function makeItemResult (mcData, id, opts = {}) {
  const mc = getMcData(mcData)
  const item = mc.itemsByName[id]
  if (!item) return null
  const out = {
    id: item.name,
    name: item.name,
    numId: item.id,
    category: opts.category || inferItemCategory(item.name),
    generic: Boolean(opts.generic),
    displayRu: opts.displayRu || RU_NAMES[item.name] || item.displayName || item.name
  }
  if (opts.items) {
    out.items = opts.items.filter(n => Boolean(mc.itemsByName[n]))
  }
  return out
}

function inferItemCategory (name) {
  if (LOG_ITEMS.includes(name)) return 'log'
  if (PLANKS_ITEMS.includes(name)) return 'planks'
  if (WOOL_ITEMS.includes(name)) return 'wool'
  if (BED_ITEMS.includes(name)) return 'bed'
  if (BOAT_ITEMS.includes(name)) return 'boat'
  if (DOOR_ITEMS.includes(name) || name === 'iron_door') return 'door'
  if (/_(pickaxe|axe|shovel|hoe)$/.test(name) || name === 'shears' || name === 'flint_and_steel' || name === 'fishing_rod') return 'tool'
  if (/_(sword)$/.test(name) || name === 'bow' || name === 'crossbow') return 'weapon'
  if (/_(helmet|chestplate|leggings|boots)$/.test(name) || name === 'shield') return 'armor'
  if (['crafting_table', 'furnace', 'smoker', 'blast_furnace', 'chest', 'barrel', 'anvil', 'enchanting_table', 'brewing_stand'].includes(name)) return 'station'
  if (FOOD_ITEMS.includes(name)) return 'food'
  if (/_ore$/.test(name) || name.startsWith('raw_')) return 'ore'
  if (/_ingot$/.test(name) || ['diamond', 'emerald', 'coal', 'charcoal', 'lapis_lazuli', 'redstone', 'quartz'].includes(name)) return 'mineral'
  return 'material'
}

// Прямые фразы и синонимы (после normalizeRu)
const DIRECT_ITEM_ALIASES = new Map()
function addItemAliases (id, aliases, opts = {}) {
  for (const a of aliases) {
    DIRECT_ITEM_ALIASES.set(normalizeRu(a), { id, opts })
  }
}

// Наборы брони (полный сет)
const ARMOR_TIERS = [
  { prefix: 'leather', ru: 'кожаной', adjs: ['кожан'] },
  { prefix: 'chainmail', ru: 'кольчужной', adjs: ['кольчуж', 'кольчуг'] },
  { prefix: 'iron', ru: 'железной', adjs: ['желез'] },
  { prefix: 'golden', ru: 'золотой', adjs: ['золот'] },
  { prefix: 'diamond', ru: 'алмазной', adjs: ['алмаз'] },
  { prefix: 'netherite', ru: 'незеритовой', adjs: ['незерит'] }
]

for (const t of ARMOR_TIERS) {
  const setItems = [`${t.prefix}_helmet`, `${t.prefix}_chestplate`, `${t.prefix}_leggings`, `${t.prefix}_boots`]
  addItemAliases(`${t.prefix}_chestplate`, [
    `полный сет ${t.ru} брони`,
    `сет ${t.ru} брони`,
    `комплект ${t.ru} брони`,
    `full ${t.prefix} armor`,
    `${t.prefix} armor set`,
    `${t.prefix} armor`
  ], { category: 'armor_set', generic: false, items: setItems, displayRu: `полный сет ${t.ru} брони` })
}
addItemAliases('iron_chestplate', [
  'броня', 'броню', 'брони', 'сет брони', 'полный сет брони', 'комплект брони', 'armor', 'armor set'
], {
  category: 'armor_set',
  generic: true,
  items: ['iron_helmet', 'iron_chestplate', 'iron_leggings', 'iron_boots'],
  displayRu: 'полный сет железной брони'
})

// Дерево и доски
addItemAliases('oak_log', [
  'дерево', 'дерева', 'деревьев', 'бревно', 'бревна', 'бревен', 'древесина', 'древесину', 'древесины',
  'кругляк', 'ствол', 'log', 'logs', 'any log', 'wood'
], { category: 'log', generic: true, items: LOG_ITEMS, displayRu: 'бревно' })

addItemAliases('oak_log', ['дуб', 'дуба', 'дубовое бревно', 'дубовые бревна', 'дубового дерева'], { category: 'log', generic: false })
addItemAliases('birch_log', ['береза', 'березу', 'березы', 'березовое бревно', 'березовые бревна'], { category: 'log', generic: false })
addItemAliases('spruce_log', ['ель', 'ели', 'сосна', 'сосну', 'еловое бревно', 'еловые бревна'], { category: 'log', generic: false })
addItemAliases('jungle_log', ['тропическое дерево', 'тропическое бревно', 'джунглевое бревно'], { category: 'log', generic: false })
addItemAliases('acacia_log', ['акация', 'акацию', 'акации', 'акациевое бревно'], { category: 'log', generic: false })
addItemAliases('dark_oak_log', ['темный дуб', 'темного дуба', 'бревно темного дуба'], { category: 'log', generic: false })
addItemAliases('mangrove_log', ['мангровое дерево', 'мангровое бревно', 'мангры'], { category: 'log', generic: false })
addItemAliases('cherry_log', ['вишня', 'вишню', 'сакура', 'сакуру', 'вишневое бревно', 'вишневое дерево'], { category: 'log', generic: false })
addItemAliases('crimson_stem', ['багровый стебель', 'багровое дерево'], { category: 'log', generic: false })
addItemAliases('warped_stem', ['искаженный стебель', 'искаженное дерево'], { category: 'log', generic: false })
addItemAliases('bamboo', ['бамбук', 'бамбука'])

addItemAliases('oak_planks', [
  'доски', 'досок', 'доска', 'доску', 'дощечки', 'planks', 'plank', 'any planks', 'wooden planks'
], { category: 'planks', generic: true, items: PLANKS_ITEMS, displayRu: 'доски' })
addItemAliases('oak_planks', ['дубовые доски', 'дубовых досок'], { category: 'planks', generic: false })
addItemAliases('birch_planks', ['березовые доски', 'березовых досок'], { category: 'planks', generic: false })
addItemAliases('spruce_planks', ['еловые доски', 'еловых досок'], { category: 'planks', generic: false })
addItemAliases('jungle_planks', ['тропические доски'], { category: 'planks', generic: false })
addItemAliases('acacia_planks', ['акациевые доски'], { category: 'planks', generic: false })
addItemAliases('dark_oak_planks', ['доски темного дуба', 'темно дубовые доски'], { category: 'planks', generic: false })
addItemAliases('mangrove_planks', ['мангровые доски'], { category: 'planks', generic: false })
addItemAliases('cherry_planks', ['вишневые доски'], { category: 'planks', generic: false })
addItemAliases('bamboo_planks', ['бамбуковые доски'], { category: 'planks', generic: false })
addItemAliases('crimson_planks', ['багровые доски'], { category: 'planks', generic: false })
addItemAliases('warped_planks', ['искаженные доски'], { category: 'planks', generic: false })

// Палки, камень, руды, минералы
addItemAliases('stick', ['палка', 'палку', 'палки', 'палок', 'палочка', 'палочки', 'палочек', 'sticks'])
addItemAliases('cobblestone', [
  'булыжник', 'булыжника', 'булыжников', 'булыжники', 'булыга', 'булыгу', 'булыги',
  'камень', 'камня', 'камней', 'камни', 'cobble'
], { category: 'stone' })
addItemAliases('stone', ['обожженный камень', 'плавленый камень', 'чистый камень'])
addItemAliases('smooth_stone', ['гладкий камень', 'гладкого камня'])
addItemAliases('cobbled_deepslate', ['глубинный сланец', 'колотый глубинный сланец', 'сланец', 'сланца'])
addItemAliases('blackstone', ['чернит', 'чернита', 'черный камень'])

addItemAliases('coal', ['уголь', 'угля', 'углей', 'углем', 'каменный уголь', 'уголек'])
addItemAliases('charcoal', ['древесный уголь', 'древесного угля'])
addItemAliases('coal_block', ['угольный блок', 'блок угля'])
addItemAliases('coal_ore', ['угольная руда', 'угольную руду'])

addItemAliases('iron_ingot', [
  'железо', 'железа', 'железный слиток', 'железного слитка', 'железные слитки', 'железных слитков',
  'слиток железа', 'слитки железа', 'iron'
])
addItemAliases('raw_iron', ['сырое железо', 'сырого железа', 'рудное железо'])
addItemAliases('iron_ore', ['железная руда', 'железную руду', 'железной руды'])
addItemAliases('iron_block', ['железный блок', 'блок железа'])
addItemAliases('iron_nugget', ['кусочек железа', 'железный самородок'])

addItemAliases('copper_ingot', ['медь', 'меди', 'медный слиток', 'медные слитки', 'слиток меди', 'copper'])
addItemAliases('raw_copper', ['сырая медь', 'сырой меди', 'сырую медь'])
addItemAliases('copper_ore', ['медная руда', 'медную руду', 'медной руды'])

addItemAliases('gold_ingot', ['золото', 'золота', 'золотой слиток', 'золотые слитки', 'слиток золота', 'gold'])
addItemAliases('raw_gold', ['сырое золото', 'сырого золота'])
addItemAliases('gold_ore', ['золотая руда', 'золотую руду', 'золотой руды'])

addItemAliases('diamond', ['алмаз', 'алмаза', 'алмазы', 'алмазов', 'алмазик', 'алмазики', 'diamonds'])
addItemAliases('diamond_ore', ['алмазная руда', 'алмазную руду', 'алмазной руды'])
addItemAliases('emerald', ['изумруд', 'изумруда', 'изумруды', 'изумрудов', 'эмеральд'])
addItemAliases('lapis_lazuli', ['лазурит', 'лазурита', 'ляпис', 'lapis'])
addItemAliases('redstone', ['редстоун', 'редстоуна', 'красная пыль', 'красную пыль', 'красный камень'])
addItemAliases('quartz', ['кварц', 'кварца', 'незер кварц'])
addItemAliases('netherite_ingot', ['незерит', 'незерита', 'незеритовый слиток', 'слиток незерита', 'netherite'])
addItemAliases('netherite_scrap', ['незеритовый лом', 'лом незерита'])
addItemAliases('ancient_debris', ['древние обломки', 'древний обломок'])

// Поверхностные ресурсы и моб-дроп
addItemAliases('flint', ['кремень', 'кремня', 'кремни'])
addItemAliases('gravel', ['гравий', 'гравия'])
addItemAliases('sand', ['песок', 'песка', 'песочек'])
addItemAliases('glass', ['стекло', 'стекла', 'стекол'])
addItemAliases('dirt', ['земля', 'землю', 'земли', 'грязь', 'грунт'])
addItemAliases('clay_ball', ['глина', 'глину', 'глины', 'комок глины', 'комочек глины', 'clay'])
addItemAliases('brick', ['кирпич', 'кирпича', 'кирпичи', 'кирпичей'])
addItemAliases('obsidian', ['обсидиан', 'обсидиана'])

addItemAliases('string', ['нитка', 'нитку', 'нитки', 'ниток', 'нить', 'нити', 'нейлон', 'леска', 'паутина', 'паутину', 'паутины', 'паутинка', 'паутинку', 'strings'])
addItemAliases('cobweb', ['блок паутины', 'паутинная сеть'])
addItemAliases('feather', ['перо', 'пера', 'перья', 'перьев', 'перышко', 'перышки', 'feathers'])
addItemAliases('leather', ['кожа', 'кожу', 'кожи', 'шкура', 'шкуру', 'шкуры'])
addItemAliases('bone', ['кость', 'кости', 'костей', 'косточка', 'косточки', 'bones'])
addItemAliases('bone_meal', ['костная мука', 'костную муку'])
addItemAliases('gunpowder', ['порох', 'пороха'])
addItemAliases('ender_pearl', ['эндер жемчуг', 'жемчуг эндера', 'эндер перл', 'перл', 'перлы', 'жемчужина эндера'])
addItemAliases('blaze_rod', ['огненный стержень', 'огненные стержни', 'стержень ифрита', 'стержни ифрита'])
addItemAliases('slime_ball', ['слизь', 'слизи', 'сгусток слизи', 'шарик слизи'])
addItemAliases('rotten_flesh', ['гнилая плоть', 'гнилую плоть', 'мертвечина'])
addItemAliases('spider_eye', ['паучий глаз', 'паучьи глаза', 'глаз паука'])

// Шерсть и кровати
addItemAliases('white_wool', [
  'шерсть', 'шерсти', 'шерстка', 'wool', 'any wool'
], { category: 'wool', generic: true, items: WOOL_ITEMS, displayRu: 'шерсть' })

addItemAliases('white_bed', [
  'кровать', 'кровати', 'кроватку', 'кроватка', 'койка', 'койку', 'постель', 'bed', 'any bed'
], { category: 'bed', generic: true, items: BED_ITEMS, displayRu: 'кровать' })

for (const c of COLORS) {
  for (const adj of COLOR_RU[c]) {
    addItemAliases(`${c}_wool`, [`${adj} шерсть`], { category: 'wool', generic: false })
    addItemAliases(`${c}_bed`, [`${adj} кровать`, `${adj} кроватку`], { category: 'bed', generic: false })
  }
}

// Станции, освещение, утилиты
addItemAliases('crafting_table', ['верстак', 'верстака', 'верстаки', 'стол крафта', 'рабочий стол', 'table', 'workbench'])
addItemAliases('furnace', ['печка', 'печку', 'печки', 'печек', 'печь', 'печи', 'каменная печь'])
addItemAliases('smoker', ['коптильня', 'коптильню', 'коптильни', 'коптилка', 'коптилку'])
addItemAliases('blast_furnace', ['плавильня', 'плавильню', 'доменная печь', 'доменную печь', 'домна'])
addItemAliases('chest', ['сундук', 'сундука', 'сундуки', 'сундуков', 'сундучок', 'ящик'])
addItemAliases('barrel', ['бочка', 'бочку', 'бочки', 'бочек'])
addItemAliases('anvil', ['наковальня', 'наковальню', 'наковальни'])
addItemAliases('enchanting_table', ['стол зачарований', 'чаровальня', 'чаровалка'])
addItemAliases('brewing_stand', ['варочная стойка', 'зельеварка'])

addItemAliases('torch', ['факел', 'факела', 'факелы', 'факелов', 'факелок', 'torches'])
addItemAliases('soul_torch', ['факел душ', 'факелы душ'])
addItemAliases('lantern', ['фонарь', 'фонаря', 'фонари'])

addItemAliases('shield', ['щит', 'щита', 'щиты'])
addItemAliases('bucket', ['ведро', 'ведра', 'ведерко', 'пустое ведро'])
addItemAliases('water_bucket', ['ведро воды', 'ведро с водой', 'вода в ведре', 'воду в ведре'])
addItemAliases('lava_bucket', ['ведро лавы', 'ведро с лавой', 'лава в ведре'])
addItemAliases('milk_bucket', ['ведро молока', 'ведро с молоком', 'молоко'])
addItemAliases('bow', ['лук', 'лука'])
addItemAliases('crossbow', ['арбалет', 'арбалета'])
addItemAliases('arrow', ['стрела', 'стрелу', 'стрелы', 'стрел', 'arrows'])
addItemAliases('shears', ['ножницы', 'ножниц'])
addItemAliases('flint_and_steel', ['зажигалка', 'зажигалку', 'зажигалки', 'огниво', 'кресало'])
addItemAliases('fishing_rod', ['удочка', 'удочку', 'удочки'])
addItemAliases('oak_boat', ['лодка', 'лодку', 'лодки', 'лодок', 'boat', 'any boat'], {
  category: 'boat',
  generic: true,
  items: BOAT_ITEMS,
  displayRu: 'лодка'
})
addItemAliases('oak_door', ['дверь', 'двери', 'дверей', 'деревянная дверь', 'деревянную дверь', 'door', 'any door'], {
  category: 'door',
  generic: true,
  items: DOOR_ITEMS,
  displayRu: 'дверь'
})
addItemAliases('iron_door', ['железная дверь', 'железную дверь'])
addItemAliases('ladder', ['лестница', 'лестницу', 'лестницы', 'лестниц', 'приставная лестница'])
addItemAliases('oak_fence', ['забор', 'забора', 'заборы'])
addItemAliases('oak_trapdoor', ['люк', 'люка', 'люки'])
addItemAliases('oak_sign', ['табличка', 'табличку', 'таблички'])
addItemAliases('totem_of_undying', ['тотем', 'тотем бессмертия', 'тотемы'])
addItemAliases('compass', ['компас', 'компаса'])
addItemAliases('clock', ['часы', 'часов'])
addItemAliases('lead', ['поводок', 'поводка'])
addItemAliases('saddle', ['седло', 'седла'])

// Еда и ферма
addItemAliases('bread', ['хлеб', 'хлеба', 'хлебушек', 'буханка', 'буханку', 'батон'])
addItemAliases('wheat', ['пшеница', 'пшеницу', 'пшеницы', 'колоски'])
addItemAliases('wheat_seeds', ['семена', 'семена пшеницы', 'семечки'])
addItemAliases('sugar_cane', ['тростник', 'тростника', 'сахарный тростник'])
addItemAliases('sugar', ['сахар', 'сахара'])
addItemAliases('paper', ['бумага', 'бумагу', 'бумаги'])
addItemAliases('book', ['книга', 'книгу', 'книги', 'книжка'])

addItemAliases('cooked_beef', [
  'еда', 'еду', 'еды', 'хавчик', 'поесть', 'провизия', 'food', 'any food'
], { category: 'food', generic: true, items: FOOD_ITEMS, displayRu: 'еда' })

addItemAliases('cooked_beef', ['стейк', 'стейка', 'стейки', 'стейков', 'жареная говядина', 'жареную говядину', 'жареное мясо', 'мясо', 'мяса', 'steak'])
addItemAliases('beef', ['сырая говядина', 'сырую говядину', 'говядина', 'говядину', 'сырое мясо', 'raw beef'])
addItemAliases('porkchop', ['сырая свинина', 'сырую свинину', 'свинина', 'свинину', 'raw porkchop'])
addItemAliases('cooked_porkchop', ['жареная свинина', 'жареную свинину', 'свиной стейк', 'отбивная'])
addItemAliases('mutton', ['сырая баранина', 'сырую баранину', 'баранина', 'баранину', 'raw mutton'])
addItemAliases('cooked_mutton', ['жареная баранина', 'жареную баранину'])
addItemAliases('chicken', ['сырая курица', 'сырую курицу', 'сырая курятина', 'курятина', 'курятину', 'raw chicken'])
addItemAliases('cooked_chicken', ['жареная курица', 'жареную курицу', 'жареная курятина', 'курица гриль'])
addItemAliases('rabbit', ['сырой кролик', 'крольчатина', 'сырая крольчатина', 'raw rabbit'])
addItemAliases('cooked_rabbit', ['жареный кролик', 'жареная крольчатина'])
addItemAliases('cod', ['треска', 'треску', 'сырая треска', 'сырую треску', 'рыба', 'рыбу', 'сырая рыба', 'raw cod'])
addItemAliases('cooked_cod', ['жареная треска', 'жареную треску', 'жареная рыба', 'жареную рыбу'])
addItemAliases('salmon', ['лосось', 'лосося', 'сырой лосось', 'семга', 'raw salmon'])
addItemAliases('cooked_salmon', ['жареный лосось', 'жареного лосося', 'жареная семга'])
addItemAliases('potato', ['картошка', 'картошку', 'картошки', 'картофель', 'сырая картошка', 'potatoes'])
addItemAliases('baked_potato', ['печеная картошка', 'печеную картошку', 'печеный картофель', 'жареная картошка'])
addItemAliases('carrot', ['морковь', 'моркови', 'морковка', 'морковку', 'carrots'])
addItemAliases('golden_carrot', ['золотая морковь', 'золотую морковь', 'золотая морковка'])
addItemAliases('beetroot', ['свекла', 'свеклу', 'свеклы', 'буряк', 'beetroots'])
addItemAliases('beetroot_soup', ['свекольный суп', 'борщ'])
addItemAliases('mushroom_stew', ['тушеные грибы', 'грибной суп'])
addItemAliases('apple', ['яблоко', 'яблока', 'яблоки', 'яблок', 'яблочко'])
addItemAliases('golden_apple', ['золотое яблоко', 'золотые яблоки', 'гепл', 'гэпл'])
addItemAliases('kelp', ['ламинария', 'ламинарию', 'водоросли'])
addItemAliases('dried_kelp', ['сушеная ламинария', 'сушеную ламинарию'])
addItemAliases('dried_kelp_block', ['блок сушеной ламинарии'])

// Базовые инструменты/оружие без указания материала -> стартовый или стандартный тир
addItemAliases('wooden_pickaxe', ['кирка', 'кирку', 'кирки', 'кирок', 'киркой', 'pickaxe'], { category: 'tool', generic: true })
addItemAliases('wooden_axe', ['топор', 'топора', 'топоры', 'топоров', 'топорик', 'axe'], { category: 'tool', generic: true })
addItemAliases('wooden_sword', ['меч', 'меча', 'мечи', 'мечей', 'клинок', 'sword'], { category: 'weapon', generic: true })
addItemAliases('wooden_shovel', ['лопата', 'лопату', 'лопаты', 'лопат', 'лопатка', 'shovel'], { category: 'tool', generic: true })
addItemAliases('wooden_hoe', ['мотыга', 'мотыгу', 'мотыги', 'мотыг', 'тяпка', 'hoe'], { category: 'tool', generic: true })

addItemAliases('iron_helmet', ['шлем', 'шлема', 'шлемы', 'каска', 'каску', 'шапка', 'шапку', 'helmet'], { category: 'armor', generic: true })
addItemAliases('iron_chestplate', ['нагрудник', 'нагрудника', 'кираса', 'кирасу', 'броник', 'chestplate'], { category: 'armor', generic: true })
addItemAliases('iron_leggings', ['поножи', 'поножей', 'штаны', 'штанов', 'брюки', 'leggings'], { category: 'armor', generic: true })
addItemAliases('iron_boots', ['ботинки', 'ботинок', 'сапоги', 'сапог', 'обувь', 'boots'], { category: 'armor', generic: true })

// Композиционный разбор материал + тип экипировки (любые падежи!)
const GEAR_MATS = [
  { prefix: 'wooden', roots: ['дерев', 'дубов', 'березов', 'елов', 'wood', 'wooden'] },
  { prefix: 'stone', roots: ['камен', 'булыж', 'stone'] },
  { prefix: 'iron', roots: ['желез', 'iron'] },
  { prefix: 'golden', roots: ['золот', 'gold', 'golden'] },
  { prefix: 'diamond', roots: ['алмаз', 'алм', 'diamond'] },
  { prefix: 'netherite', roots: ['незерит', 'незер', 'netherite'] },
  { prefix: 'leather', roots: ['кожан', 'кожа', 'leather'] },
  { prefix: 'chainmail', roots: ['кольчуж', 'кольчуг', 'chain', 'chainmail'] }
]

const GEAR_KINDS = [
  { suffix: 'pickaxe', roots: ['кирк', 'кирок', 'pickaxe', 'pick'] },
  { suffix: 'axe', roots: ['топор', 'axe'] },
  { suffix: 'sword', roots: ['меч', 'клинк', 'клинок', 'sword'] },
  { suffix: 'shovel', roots: ['лопат', 'shovel', 'spade'] },
  { suffix: 'hoe', roots: ['мотыг', 'тяпк', 'hoe'] },
  { suffix: 'helmet', roots: ['шлем', 'шапк', 'каск', 'helmet', 'cap'] },
  { suffix: 'chestplate', roots: ['нагрудник', 'кирас', 'куртк', 'броник', 'chestplate', 'tunic'] },
  { suffix: 'leggings', roots: ['понож', 'штан', 'брюк', 'leggings', 'pants'] },
  { suffix: 'boots', roots: ['ботин', 'сапог', 'boots'] }
]

// Индекс основ для нечёткого поиска по одному/нескольким словам
const STEM_INDEX = new Map()
for (const [phrase, entry] of DIRECT_ITEM_ALIASES.entries()) {
  const stemmed = phrase.split(' ').map(stemRuWord).join(' ')
  if (!STEM_INDEX.has(stemmed)) STEM_INDEX.set(stemmed, entry)
}

function resolveGearComposition (tokens, mc) {
  let mat = null
  let kind = null
  let hasSetWord = false
  let hasArmorWord = false

  for (const tok of tokens) {
    if (['сет', 'сета', 'комплект', 'фулл', 'фул', 'полный', 'полную', 'всю', 'set', 'full'].includes(tok)) {
      hasSetWord = true
    }
    if (tok.startsWith('брон') || tok === 'armor' || tok === 'armour') {
      hasArmorWord = true
    }
    if (!mat) {
      for (const m of GEAR_MATS) {
        if (m.roots.some(r => tok.startsWith(r))) { mat = m; break }
      }
    }
    if (!kind) {
      for (const k of GEAR_KINDS) {
        if (k.roots.some(r => tok.startsWith(r))) { kind = k; break }
      }
    }
  }

  if (mat && (hasArmorWord || (hasSetWord && !kind))) {
    const armorTier = ARMOR_TIERS.find(t => t.prefix === mat.prefix)
    if (armorTier) {
      const setItems = [`${armorTier.prefix}_helmet`, `${armorTier.prefix}_chestplate`, `${armorTier.prefix}_leggings`, `${armorTier.prefix}_boots`]
      return makeItemResult(mc, `${armorTier.prefix}_chestplate`, {
        category: 'armor_set',
        generic: false,
        items: setItems,
        displayRu: `полный сет ${armorTier.ru} брони`
      })
    }
  }

  if (mat && kind) {
    const candidate = `${mat.prefix}_${kind.suffix}`
    if (mc.itemsByName[candidate]) {
      return makeItemResult(mc, candidate, { generic: false })
    }
  }
  return null
}

function resolveItem (query, mcData) {
  if (!query) return null
  const mc = getMcData(mcData)
  const raw = String(query).trim()
  if (!raw) return null

  // 1. Точное совпадение с minecraft-data itemsByName (включая minecraft: префикс)
  const cleanId = raw.toLowerCase().replace(/^minecraft:/, '').trim()
  if (mc.itemsByName[cleanId]) {
    return makeItemResult(mc, cleanId, { generic: false })
  }

  // 2. Прямой словарь нормализованных RU/EN фраз и алиасов (any_bed, raw_beef и т.д.)
  const norm = normalizeRu(cleanId)
  if (!norm) return null
  if (DIRECT_ITEM_ALIASES.has(norm)) {
    const hit = DIRECT_ITEM_ALIASES.get(norm)
    return makeItemResult(mc, hit.id, hit.opts)
  }

  // Поддержка underscore-варианта английского названия ("iron pickaxe" -> "iron_pickaxe")
  const underscored = norm.replace(/\s+/g, '_')
  if (mc.itemsByName[underscored]) {
    return makeItemResult(mc, underscored, { generic: false })
  }

  // Очистка от служебных слов ("сделай пожалуйста железную кирку" -> "железную кирку")
  const rawTokens = norm.split(' ').filter(Boolean)
  const tokens = rawTokens.filter(w => !STOP_WORDS.has(w))
  if (!tokens.length) return null

  const filteredPhrase = tokens.join(' ')
  if (DIRECT_ITEM_ALIASES.has(filteredPhrase)) {
    const hit = DIRECT_ITEM_ALIASES.get(filteredPhrase)
    return makeItemResult(mc, hit.id, hit.opts)
  }
  const filteredUnderscored = filteredPhrase.replace(/\s+/g, '_')
  if (mc.itemsByName[filteredUnderscored]) {
    return makeItemResult(mc, filteredUnderscored, { generic: false })
  }

  // 3. Композиционный разбор брони/инструментов/оружия ("алмазную кирку", "кожаные сапоги", "железная броня")
  const gearRes = resolveGearComposition(tokens, mc)
  if (gearRes) return gearRes

  // 4. Поиск по морфологическим основам (стемминг)
  const stemmedPhrase = tokens.map(stemRuWord).join(' ')
  if (STEM_INDEX.has(stemmedPhrase)) {
    const hit = STEM_INDEX.get(stemmedPhrase)
    return makeItemResult(mc, hit.id, hit.opts)
  }

  // 5. Подстрочный/однословный поиск по основам (от более длинных подфраз к одиночным токенам)
  for (let len = Math.min(tokens.length, 3); len >= 1; len--) {
    for (let i = 0; i + len <= tokens.length; i++) {
      const sub = tokens.slice(i, i + len)
      const subNorm = sub.join(' ')
      if (DIRECT_ITEM_ALIASES.has(subNorm)) {
        const hit = DIRECT_ITEM_ALIASES.get(subNorm)
        return makeItemResult(mc, hit.id, hit.opts)
      }
      const subStem = sub.map(stemRuWord).join(' ')
      if (STEM_INDEX.has(subStem)) {
        const hit = STEM_INDEX.get(subStem)
        return makeItemResult(mc, hit.id, hit.opts)
      }
    }
  }

  return null
}

// Словарь мобов (все ID строго из minecraft-data 1.21.1 entitiesByName)
const MOB_DEFS = [
  { id: 'zombie', hostile: true, ru: 'зомби', aliases: ['зомби', 'зомбака', 'зомбак', 'мертвец', 'zombies'] },
  { id: 'zombie_villager', hostile: true, ru: 'зомби-житель', aliases: ['зомби житель', 'зомби жителя'] },
  { id: 'husk', hostile: true, ru: 'кадавр', aliases: ['хаск', 'хаска', 'кадавр', 'кадавра', 'пустынный зомби'] },
  { id: 'drowned', hostile: true, ru: 'утопленник', aliases: ['утопленник', 'утопленника', 'утопленники'] },
  { id: 'skeleton', hostile: true, ru: 'скелет', aliases: ['скелет', 'скелета', 'скелеты', 'скелетов', 'лучник', 'skeletons'] },
  { id: 'stray', hostile: true, ru: 'зимогор', aliases: ['зимогор', 'зимогора'] },
  { id: 'bogged', hostile: true, ru: 'болотник', aliases: ['болотник', 'болотника'] },
  { id: 'wither_skeleton', hostile: true, ru: 'визер-скелет', aliases: ['визер скелет', 'скелет иссушитель'] },
  { id: 'creeper', hostile: true, ru: 'крипер', aliases: ['крипер', 'крипера', 'криперы', 'криперов', 'creepers'] },
  { id: 'spider', hostile: true, ru: 'паук', aliases: ['паук', 'паука', 'пауки', 'пауков', 'spiders'] },
  { id: 'cave_spider', hostile: true, ru: 'пещерный паук', aliases: ['пещерный паук', 'пещерного паука'] },
  { id: 'enderman', hostile: true, ru: 'эндермен', aliases: ['эндермен', 'эндермена', 'эндермены', 'странник края', 'эндер'] },
  { id: 'witch', hostile: true, ru: 'ведьма', aliases: ['ведьма', 'ведьму', 'ведьмы', 'ведьм', 'колдунья', 'witches'] },
  { id: 'slime', hostile: true, ru: 'слизень', aliases: ['слизень', 'слизня', 'слизни', 'слайм', 'slimes'] },
  { id: 'phantom', hostile: true, ru: 'фантом', aliases: ['фантом', 'фантома', 'фантомы'] },
  { id: 'pillager', hostile: true, ru: 'разбойник', aliases: ['разбойник', 'разбойника', 'мародер', 'мародера'] },
  { id: 'vindicator', hostile: true, ru: 'поборник', aliases: ['поборник', 'поборника'] },
  { id: 'evoker', hostile: true, ru: 'вызыватель', aliases: ['вызыватель', 'вызывателя'] },
  { id: 'ravager', hostile: true, ru: 'разоритель', aliases: ['разоритель', 'разорителя'] },
  { id: 'blaze', hostile: true, ru: 'ифрит', aliases: ['ифрит', 'ифрита', 'ифриты', 'сполох', 'сполоха'] },
  { id: 'ghast', hostile: true, ru: 'гаст', aliases: ['гаст', 'гаста', 'гасты'] },
  { id: 'magma_cube', hostile: true, ru: 'магмовый куб', aliases: ['магмовый куб', 'лавовый куб'] },
  { id: 'piglin', hostile: true, ru: 'пиглин', aliases: ['пиглин', 'пиглина', 'пиглины'] },
  { id: 'piglin_brute', hostile: true, ru: 'брутальный пиглин', aliases: ['брутальный пиглин', 'жестокий пиглин'] },
  { id: 'zombified_piglin', hostile: false, ru: 'зомбифицированный пиглин', aliases: ['зомбифицированный пиглин', 'свинозомби'] },
  { id: 'hoglin', hostile: true, ru: 'хоглин', aliases: ['хоглин', 'хоглина', 'хоглины'] },
  { id: 'warden', hostile: true, ru: 'хранитель', aliases: ['хранитель', 'варден', 'вардена'] },
  { id: 'breeze', hostile: true, ru: 'вихрь', aliases: ['вихрь', 'бриз', 'бриза'] },
  { id: 'guardian', hostile: true, ru: 'страж', aliases: ['страж', 'стража'] },
  { id: 'elder_guardian', hostile: true, ru: 'древний страж', aliases: ['древний страж'] },
  { id: 'silverfish', hostile: true, ru: 'чешуйница', aliases: ['чешуйница', 'чешуйницу'] },
  { id: 'endermite', hostile: true, ru: 'эндермит', aliases: ['эндермит', 'эндермита'] },
  { id: 'shulker', hostile: true, ru: 'шалкер', aliases: ['шалкер', 'шалкера'] },
  { id: 'wither', hostile: true, ru: 'иссушитель', aliases: ['иссушитель', 'визер'] },
  { id: 'ender_dragon', hostile: true, ru: 'дракон Края', aliases: ['дракон', 'дракона', 'эндер дракон', 'дракон края'] },

  { id: 'sheep', hostile: false, ru: 'овца', aliases: ['овца', 'овцу', 'овцы', 'овец', 'овечка', 'овечку', 'баран', 'барана'] },
  { id: 'cow', hostile: false, ru: 'корова', aliases: ['корова', 'корову', 'коровы', 'коров', 'буренка', 'cows'] },
  { id: 'mooshroom', hostile: false, ru: 'грибная корова', aliases: ['грибная корова', 'грибную корову', 'муухомор'] },
  { id: 'chicken', hostile: false, ru: 'курица', aliases: ['курица', 'курицу', 'курицы', 'кур', 'курочка', 'курочку', 'петух', 'chickens'] },
  { id: 'pig', hostile: false, ru: 'свинья', aliases: ['свинья', 'свинью', 'свиньи', 'свиней', 'свинка', 'хрюшка', 'кабан', 'pigs'] },
  { id: 'rabbit', hostile: false, ru: 'кролик', aliases: ['кролик', 'кролика', 'кролики', 'кроликов', 'заяц', 'зайца', 'rabbits'] },
  { id: 'horse', hostile: false, ru: 'лошадь', aliases: ['лошадь', 'лошади', 'лошадей', 'конь', 'коня', 'horses'] },
  { id: 'donkey', hostile: false, ru: 'осёл', aliases: ['осел', 'осла', 'ослик'] },
  { id: 'llama', hostile: false, ru: 'лама', aliases: ['лама', 'ламу', 'ламы'] },
  { id: 'wolf', hostile: false, ru: 'волк', aliases: ['волк', 'волка', 'волки', 'волков', 'собака', 'пес', 'wolves'] },
  { id: 'cat', hostile: false, ru: 'кошка', aliases: ['кошка', 'кошку', 'кошки', 'кот', 'кота', 'cats'] },
  { id: 'fox', hostile: false, ru: 'лиса', aliases: ['лиса', 'лису', 'лисы', 'лисица'] },
  { id: 'goat', hostile: false, ru: 'коза', aliases: ['коза', 'козу', 'козы', 'козел'] },
  { id: 'frog', hostile: false, ru: 'лягушка', aliases: ['лягушка', 'лягушку', 'жаба'] },
  { id: 'camel', hostile: false, ru: 'верблюд', aliases: ['верблюд', 'верблюда'] },
  { id: 'armadillo', hostile: false, ru: 'броненосец', aliases: ['броненосец', 'броненосца'] },
  { id: 'villager', hostile: false, ru: 'житель', aliases: ['житель', 'жителя', 'жители', 'крестьянин', 'жителей'] },
  { id: 'wandering_trader', hostile: false, ru: 'странствующий торговец', aliases: ['торговец', 'странствующий торговец'] },
  { id: 'iron_golem', hostile: false, ru: 'железный голем', aliases: ['железный голем', 'железного голема', 'голем', 'голема'] },
  { id: 'snow_golem', hostile: false, ru: 'снежный голем', aliases: ['снежный голем', 'снеговик'] },
  { id: 'bee', hostile: false, ru: 'пчела', aliases: ['пчела', 'пчелу', 'пчелы', 'пчел', 'bees'] },
  { id: 'panda', hostile: false, ru: 'панда', aliases: ['панда', 'панду', 'панды'] },
  { id: 'polar_bear', hostile: false, ru: 'белый медведь', aliases: ['белый медведь', 'белого медведя', 'медведь'] },
  { id: 'turtle', hostile: false, ru: 'черепаха', aliases: ['черепаха', 'черепаху', 'черепахи'] },
  { id: 'squid', hostile: false, ru: 'спрут', aliases: ['спрут', 'спрута', 'кальмар'] },
  { id: 'glow_squid', hostile: false, ru: 'светящийся спрут', aliases: ['светящийся спрут'] },
  { id: 'dolphin', hostile: false, ru: 'дельфин', aliases: ['дельфин', 'дельфина'] },
  { id: 'axolotl', hostile: false, ru: 'аксолотль', aliases: ['аксолотль', 'аксолотля'] },
  { id: 'cod', hostile: false, ru: 'треска', aliases: ['рыба треска'] },
  { id: 'salmon', hostile: false, ru: 'лосось', aliases: ['рыба лосось'] }
]

const MOB_ALIAS_MAP = new Map()
const MOB_STEM_MAP = new Map()
const MOB_BY_ID = new Map()

for (const m of MOB_DEFS) {
  MOB_BY_ID.set(m.id, m)
  MOB_ALIAS_MAP.set(normalizeRu(m.id), m)
  for (const a of m.aliases) {
    const na = normalizeRu(a)
    MOB_ALIAS_MAP.set(na, m)
    const st = na.split(' ').map(stemRuWord).join(' ')
    if (!MOB_STEM_MAP.has(st)) MOB_STEM_MAP.set(st, m)
  }
}

function makeMobResult (mc, defOrEntity) {
  const id = defOrEntity.id || defOrEntity.name
  const ent = mc.entitiesByName[id]
  if (!ent) return null
  const def = MOB_BY_ID.get(ent.name)
  const hostile = def ? def.hostile : (ent.category === 'Hostile mobs' || ent.type === 'hostile')
  return {
    id: ent.name,
    name: ent.name,
    numId: ent.id,
    category: hostile ? 'hostile' : 'passive',
    hostile,
    displayRu: (def && def.ru) || ent.displayName || ent.name
  }
}

function resolveMob (query, mcData) {
  if (!query) return null
  const mc = getMcData(mcData)
  const clean = String(query).trim().toLowerCase().replace(/^minecraft:/, '')
  if (!clean) return null

  if (mc.entitiesByName[clean]) {
    return makeMobResult(mc, { id: clean })
  }

  const norm = normalizeRu(clean)
  if (!norm) return null
  if (MOB_ALIAS_MAP.has(norm)) {
    return makeMobResult(mc, MOB_ALIAS_MAP.get(norm))
  }

  const underscored = norm.replace(/\s+/g, '_')
  if (mc.entitiesByName[underscored]) {
    return makeMobResult(mc, { id: underscored })
  }

  const tokens = norm.split(' ').filter(w => w && !STOP_WORDS.has(w) && w !== 'на')
  if (!tokens.length) return null

  const phrase = tokens.join(' ')
  if (MOB_ALIAS_MAP.has(phrase)) return makeMobResult(mc, MOB_ALIAS_MAP.get(phrase))

  const stemmed = tokens.map(stemRuWord).join(' ')
  if (MOB_STEM_MAP.has(stemmed)) return makeMobResult(mc, MOB_STEM_MAP.get(stemmed))

  for (const tok of tokens) {
    if (MOB_ALIAS_MAP.has(tok)) return makeMobResult(mc, MOB_ALIAS_MAP.get(tok))
    const st = stemRuWord(tok)
    if (MOB_STEM_MAP.has(st)) return makeMobResult(mc, MOB_STEM_MAP.get(st))
  }

  return null
}

const NUMBER_WORDS = new Map([
  ['один', 1], ['одна', 1], ['одну', 1], ['одно', 1],
  ['два', 2], ['две', 2], ['пару', 2], ['пара', 2],
  ['три', 3], ['четыре', 4], ['пять', 5], ['шесть', 6],
  ['семь', 7], ['восемь', 8], ['девять', 9], ['десять', 10],
  ['двенадцать', 12], ['шестнадцать', 16], ['двадцать', 20],
  ['полстака', 32], ['стак', 64], ['стака', 64]
])

function parseItemAndCount (text, mcData) {
  const mc = getMcData(mcData)
  const raw = String(text || '').trim()
  if (!raw) return { query: '', resolved: null, count: 1 }

  let count = 1
  let cleaned = raw

  // Поддержка "16 факелов", "x16 факелов", "факелы 32", "факелов x32", "2 стака факелов"
  const stackMatch = /(?:^|\s)(\d+)\s*стак(?:а|ов)?(?:\s|$)/i.exec(cleaned)
  if (stackMatch) {
    count = Math.max(1, parseInt(stackMatch[1], 10) * 64)
    cleaned = cleaned.replace(stackMatch[0], ' ')
  } else {
    const leadNum = /^\s*[xх×*]?\s*(\d+)\s*(?:шт(?:ук|уки|ука)?\.?\s+)?(.+)$/i.exec(cleaned)
    const trailNum = /^(.+?)\s+[xх×*]?\s*(\d+)\s*(?:шт(?:ук|уки|ука)?\.?)?\s*$/i.exec(cleaned)
    if (leadNum) {
      count = Math.max(1, parseInt(leadNum[1], 10))
      cleaned = leadNum[2]
    } else if (trailNum) {
      count = Math.max(1, parseInt(trailNum[2], 10))
      cleaned = trailNum[1]
    } else {
      const words = normalizeRu(cleaned).split(' ').filter(Boolean)
      if (words.length >= 2 && NUMBER_WORDS.has(words[0])) {
        count = NUMBER_WORDS.get(words[0])
        cleaned = words.slice(1).join(' ')
      } else if (words.length >= 2 && NUMBER_WORDS.has(words[words.length - 1])) {
        count = NUMBER_WORDS.get(words[words.length - 1])
        cleaned = words.slice(0, -1).join(' ')
      }
    }
  }

  const query = cleaned
    .replace(/\b(?:шт|штук|штуки|штуку|штука)\b\.?/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  const resolved = resolveItem(query, mc)
  return { query, resolved, count }
}

function ruName (idOrItem, mcData) {
  if (idOrItem == null) return ''
  const mc = getMcData(mcData)
  let name = null
  if (typeof idOrItem === 'object') {
    name = idOrItem.name || idOrItem.id
  } else if (typeof idOrItem === 'number') {
    const it = mc.items[idOrItem]
    name = it ? it.name : String(idOrItem)
  } else {
    name = String(idOrItem).toLowerCase().replace(/^minecraft:/, '').trim()
  }
  if (!name) return ''
  if (RU_NAMES[name]) return RU_NAMES[name]
  if (MOB_BY_ID.has(name)) return MOB_BY_ID.get(name).ru
  if (mc.itemsByName[name]) return mc.itemsByName[name].displayName || name.replace(/_/g, ' ')
  if (mc.entitiesByName[name]) return mc.entitiesByName[name].displayName || name.replace(/_/g, ' ')
  return name.replace(/_/g, ' ')
}

module.exports = {
  getMcData,
  normalizeRu,
  stemRuWord,
  resolveItem,
  resolveMob,
  parseItemAndCount,
  ruName,
  RU_NAMES,
  DIRECT_ITEM_ALIASES,
  MOB_DEFS,
  WOOD_TYPES,
  LOG_ITEMS,
  PLANKS_ITEMS,
  BOAT_ITEMS,
  DOOR_ITEMS,
  WOOL_ITEMS,
  BED_ITEMS,
  STONE_TOOL_MATERIALS,
  FOOD_ITEMS
}
