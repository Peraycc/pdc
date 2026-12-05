// Что за клетка для навигации. Работает с любым источником блоков (живой бот или тестовая карта).
// Узел пути = клетка, где находятся «ноги» (на суше) или тело (в воде).

// THIN — тонкий блок (капельник, бамбук): клетка не пустая, но тело (0,6) пролезает рядом с ним
const K = { UNKNOWN: 0, AIR: 1, WATER: 2, CLIMB: 3, DOOR: 4, SOLID: 5, TALL: 6, LAVA: 7, HURT: 8, THIN: 9 }

const AIR = new Set(['air', 'cave_air', 'void_air'])
const WATERISH = new Set(['water', 'bubble_column', 'kelp', 'kelp_plant', 'seagrass', 'tall_seagrass'])
const CLIMB = new Set(['ladder', 'vine', 'weeping_vines', 'weeping_vines_plant', 'twisting_vines', 'twisting_vines_plant', 'cave_vines', 'cave_vines_plant'])
// капельник сюда не входит: ранит только при падении на него, а пройти рядом можно (он тонкий)
const HURT = new Set(['fire', 'soul_fire', 'magma_block', 'cactus', 'sweet_berry_bush', 'cobweb', 'powder_snow', 'wither_rose',
  'campfire', 'soul_campfire'])

function props (b) {
  try { return b.getProperties ? b.getProperties() : {} } catch (e) { return {} }
}

function classify (b) {
  if (!b) return K.UNKNOWN
  const n = b.name
  if (AIR.has(n)) return K.AIR
  if (n === 'lava') return K.LAVA
  if (WATERISH.has(n)) return K.WATER
  if (HURT.has(n)) return K.HURT
  if (CLIMB.has(n)) return K.CLIMB
  if (n.endsWith('_door') || n.endsWith('_fence_gate')) return n.startsWith('iron_') ? K.SOLID : K.DOOR
  if (n.endsWith('_fence') || n.endsWith('_wall')) return K.TALL
  const shapes = b.shapes || []
  if (!shapes.length) return props(b).waterlogged === true ? K.WATER : K.AIR // трава, цветы, факелы, таблички
  const top = Math.max(...shapes.map(s => s[4]))
  if (top <= 0.2) return K.AIR // ковёр, тонкий снег: проходим, стоим на блоке под ним
  if (shapes.every(s => s[3] - s[0] <= 0.5 && s[5] - s[2] <= 0.5)) return K.THIN
  return K.SOLID
}

// Пузырьковый столб: 'up' (песок душ), 'down' (магма) или null
function bubble (b) {
  if (!b || b.name !== 'bubble_column') return null
  return props(b).drag === true || props(b).drag === 'true' ? 'down' : 'up'
}

const passable = (k) => k === K.AIR || k === K.WATER || k === K.CLIMB || k === K.DOOR || k === K.THIN

class World {
  // get(x, y, z) → блок или null; blocked: Map 'x,y,z' → до какого времени клетка запрещена
  constructor (get, opts = {}) {
    this.get = get
    this.blocked = opts.blocked || new Map()
    this.now = opts.now || Date.now
    this.cache = new Map()
  }

  k (x, y, z) {
    const key = x + ',' + y + ',' + z
    let v = this.cache.get(key)
    if (v === undefined) {
      v = classify(this.get(x, y, z))
      const until = this.blocked.get(key)
      if (until && until > this.now() && passable(v)) v = K.HURT
      this.cache.set(key, v)
    }
    return v
  }

  block (x, y, z) { return this.get(x, y, z) }
  pass (x, y, z) { return passable(this.k(x, y, z)) }
  ground (x, y, z) { return this.k(x, y, z) === K.SOLID }
  water (x, y, z) { return this.k(x, y, z) === K.WATER }
  // текущая вода (не источник): течение толкает, плыть/брести против него медленно
  flowing (x, y, z) {
    const b = this.get(x, y, z)
    if (!b || b.name !== 'water') return false
    const lv = Number(props(b).level)
    return lv > 0
  }

  // голова над водой: глаза (≈ ноги + 1,6) в воздухе
  surface (x, y, z) { return this.water(x, y, z) && !this.water(x, y + 1, z) && this.pass(x, y + 1, z) }
  // под водой с головой
  under (x, y, z) { return this.water(x, y, z) && this.water(x, y + 1, z) }

  // Можно ли тут быть телом (ноги/тело в клетке и есть опора или вода/лестница)
  standable (x, y, z) {
    const f = this.k(x, y, z)
    if (!passable(f) || !this.pass(x, y + 1, z)) return false
    if (f === K.WATER || f === K.CLIMB) return true
    return this.ground(x, y - 1, z) || this.k(x, y - 1, z) === K.CLIMB
  }

  thin (x, y, z) { return this.k(x, y, z) === K.THIN }

  // Помещается ли тело (0,6 × 1,8) ногами в точке (x, y, z) — по настоящим формам блоков
  bodyFits (x, y, z) {
    const x0 = x - 0.3; const x1 = x + 0.3; const y0 = y + 0.01; const y1 = y + 1.79; const z0 = z - 0.3; const z1 = z + 0.3
    for (let cx = Math.floor(x0); cx <= Math.floor(x1); cx++) {
      for (let cy = Math.floor(y0); cy <= Math.floor(y1); cy++) {
        for (let cz = Math.floor(z0); cz <= Math.floor(z1); cz++) {
          const kind = this.k(cx, cy, cz)
          if (kind === K.HURT || kind === K.LAVA || kind === K.UNKNOWN) return false
          if (kind === K.AIR || kind === K.WATER || kind === K.CLIMB) continue
          const b = this.get(cx, cy, cz)
          for (const s of (b && b.shapes) || []) {
            if (x1 > cx + s[0] && x0 < cx + s[3] && y1 > cy + s[1] && y0 < cy + s[4] && z1 > cz + s[2] && z0 < cz + s[5]) return false
          }
        }
      }
    }
    return true
  }

  // Есть ли в клетке (или над ней, на уровне головы) тонкий блок
  thinCol (x, y, z) { return this.thin(x, y, z) || this.thin(x, y + 1, z) }

  // Коридор мимо тонких блоков по прямой из клетки (x,y,z) в соседнюю (tx,y,tz): боковое смещение от центра
  // (шаг 1/40), при котором тело везде помещается, — ближайшее к центру. null — не пролезть. Кэшируется.
  passThin (x, y, z, tx, tz) {
    const key = `t${x},${y},${z}>${tx},${tz}`
    let v = this.cache.get(key)
    if (v !== undefined) return v
    const dx = tx - x; const dz = tz - z
    v = null
    if (Math.abs(dx) + Math.abs(dz) === 1) {
      const fits = (o) => {
        for (let s = 0; s <= 1.0001; s += 0.1) {
          if (!this.bodyFits(x + 0.5 + dx * s + (dz ? o : 0), y, z + 0.5 + dz * s + (dx ? o : 0))) return false
        }
        return true
      }
      for (let i = 0; i <= 20 && v === null; i++) {
        for (const o of i ? [i / 40, -i / 40] : [0]) if (v === null && fits(o)) v = o
      }
    }
    this.cache.set(key, v)
    return v
  }

  // Есть ли рядом лава (дорогая клетка)
  nearLava (x, y, z) {
    return this.k(x + 1, y, z) === K.LAVA || this.k(x - 1, y, z) === K.LAVA || this.k(x, y, z + 1) === K.LAVA ||
      this.k(x, y, z - 1) === K.LAVA || this.k(x, y - 1, z) === K.LAVA
  }
}

module.exports = { K, World, classify, bubble, passable }
