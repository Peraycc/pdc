// Долговременная память мира: именованные места, содержимое сундуков и точка последней гибели.
const fs = require('fs')
const path = require('path')

const DEFAULT_WORLD_FILE = path.join(__dirname, '..', '..', 'data', 'world.json')

const HOME_GROUP = new Set(['дом', 'база', 'home', 'base'])

const PLACE_STEMS = new Map([
  ['дом', 'дом'],
  ['домой', 'дом'],
  ['дома', 'дом'],
  ['дому', 'дом'],
  ['домом', 'дом'],
  ['мой дом', 'дом'],
  ['хата', 'дом'],
  ['хату', 'дом'],
  ['жилище', 'дом'],
  ['убежище', 'дом'],
  ['база', 'база'],
  ['базу', 'база'],
  ['базе', 'база'],
  ['базы', 'база'],
  ['базой', 'база'],
  ['моя база', 'база'],
  ['лагерь', 'база'],
  ['home', 'home'],
  ['house', 'home'],
  ['base', 'base'],
  ['camp', 'base'],
  ['шахта', 'шахта'],
  ['шахту', 'шахта'],
  ['шахте', 'шахта'],
  ['шахты', 'шахта'],
  ['рудник', 'шахта'],
  ['mine', 'шахта'],
  ['ферма', 'ферма'],
  ['ферму', 'ферма'],
  ['ферме', 'ферма'],
  ['фермы', 'ферма'],
  ['огород', 'ферма'],
  ['farm', 'ферма'],
  ['склад', 'склад'],
  ['склада', 'склад'],
  ['складе', 'склад'],
  ['складу', 'склад'],
  ['storage', 'склад'],
  ['деревня', 'деревня'],
  ['деревню', 'деревня'],
  ['деревне', 'деревня'],
  ['деревни', 'деревня'],
  ['village', 'деревня'],
  ['портал', 'портал'],
  ['портала', 'портал'],
  ['порталу', 'портал'],
  ['portal', 'портал'],
  ['спавн', 'спавн'],
  ['спавна', 'спавн'],
  ['спавне', 'спавн'],
  ['spawn', 'спавн']
])

function normalizeDimension (dim) {
  if (!dim) return 'overworld'
  const s = String(dim).trim().toLowerCase().replace(/^minecraft:/, '')
  return s || 'overworld'
}

function normalizePlaceKey (rawName) {
  if (rawName == null) return ''
  let s = String(rawName).trim().toLowerCase().replace(/[.!,?«»"']/g, '').replace(/\s+/g, ' ')
  s = s.replace(/^(на|в|во|к|ко|у|из|до|около|возле)\s+/, '').trim()
  if (!s) return ''
  return PLACE_STEMS.get(s) || s
}

function cleanCoords (pos) {
  if (!pos || typeof pos.x !== 'number' || typeof pos.y !== 'number' || typeof pos.z !== 'number') {
    throw new Error('WorldMemory: invalid position')
  }
  return {
    x: Math.round(pos.x * 100) / 100,
    y: Math.round(pos.y * 100) / 100,
    z: Math.round(pos.z * 100) / 100
  }
}

function chestKey (pos, dimension) {
  return `${normalizeDimension(dimension)}:${Math.floor(pos.x)},${Math.floor(pos.y)},${Math.floor(pos.z)}`
}

function dist3d (a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z)
}

class WorldMemory {
  constructor (filePathOrOpts = DEFAULT_WORLD_FILE) {
    if (typeof filePathOrOpts === 'string') {
      this.filePath = filePathOrOpts
      this.debounceMs = 120
    } else {
      const o = filePathOrOpts || {}
      this.filePath = o.filePath || DEFAULT_WORLD_FILE
      this.debounceMs = typeof o.debounceMs === 'number' ? o.debounceMs : 120
    }
    this._saveTimer = null
    this._dirty = false
    this.data = {
      version: 1,
      places: {},
      chests: {},
      deaths: []
    }
    this.load()
  }

  load () {
    try {
      if (this.filePath && fs.existsSync(this.filePath)) {
        const raw = JSON.parse(fs.readFileSync(this.filePath, 'utf8'))
        if (raw && typeof raw === 'object') {
          this.data = {
            version: 1,
            places: (raw.places && typeof raw.places === 'object') ? raw.places : {},
            chests: (raw.chests && typeof raw.chests === 'object') ? raw.chests : {},
            deaths: Array.isArray(raw.deaths) ? raw.deaths : []
          }
        }
      }
    } catch (_) {
      // Битый или ещё не записанный файл не должен ронять бота
    }
    return this
  }

  _scheduleSave () {
    this._dirty = true
    if (this.debounceMs <= 0) {
      this.flush()
      return
    }
    if (this._saveTimer) return
    this._saveTimer = setTimeout(() => {
      this._saveTimer = null
      this.flush()
    }, this.debounceMs)
    if (this._saveTimer && typeof this._saveTimer.unref === 'function') {
      this._saveTimer.unref()
    }
  }

  flush () {
    if (this._saveTimer) {
      clearTimeout(this._saveTimer)
      this._saveTimer = null
    }
    if (!this.filePath) return false
    const dir = path.dirname(this.filePath)
    fs.mkdirSync(dir, { recursive: true })
    const payload = JSON.stringify(this.data, null, 2)
    const tmpPath = `${this.filePath}.${process.pid}.${Date.now()}.tmp`
    try {
      fs.writeFileSync(tmpPath, payload, 'utf8')
      try {
        fs.renameSync(tmpPath, this.filePath)
      } catch (_) {
        fs.writeFileSync(this.filePath, payload, 'utf8')
        try { fs.unlinkSync(tmpPath) } catch (__) {}
      }
      this._dirty = false
      return true
    } catch (err) {
      try { fs.unlinkSync(tmpPath) } catch (_) {}
      throw err
    }
  }

  // ---------- Места ----------
  setPlace (name, pos, dimension = 'overworld', meta = {}) {
    const rawLabel = String(name || '').trim()
    const key = normalizePlaceKey(rawLabel)
    if (!key) throw new Error('WorldMemory.setPlace: empty place name')
    const coords = cleanCoords(pos)
    const dim = normalizeDimension(dimension)
    const entry = {
      ...(meta && typeof meta === 'object' ? meta : {}),
      key,
      name: rawLabel || key,
      x: coords.x,
      y: coords.y,
      z: coords.z,
      pos: { x: coords.x, y: coords.y, z: coords.z },
      dimension: dim,
      updatedAt: Date.now()
    }
    this.data.places[key] = entry
    this._scheduleSave()
    return { ...entry, pos: { ...entry.pos } }
  }

  _resolveStoredPlaceKey (name) {
    const key = normalizePlaceKey(name)
    if (!key) return null
    if (this.data.places[key]) return key
    if (HOME_GROUP.has(key)) {
      let bestKey = null
      let bestAt = -1
      for (const candidate of HOME_GROUP) {
        const p = this.data.places[candidate]
        if (p && (p.updatedAt || 0) >= bestAt) {
          bestAt = p.updatedAt || 0
          bestKey = candidate
        }
      }
      if (bestKey) return bestKey
    }
    // Поиск по сохранённому пользовательскому имени без учёта регистра
    const lower = String(name || '').trim().toLowerCase()
    for (const [k, v] of Object.entries(this.data.places)) {
      if (v && String(v.name || '').toLowerCase() === lower) return k
    }
    return null
  }

  getPlace (name) {
    const k = this._resolveStoredPlaceKey(name)
    if (!k) return null
    const p = this.data.places[k]
    return p ? { ...p, pos: { x: p.x, y: p.y, z: p.z } } : null
  }

  listPlaces () {
    return Object.values(this.data.places)
      .filter(Boolean)
      .map(p => ({ ...p, pos: { x: p.x, y: p.y, z: p.z } }))
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
  }

  removePlace (name) {
    const k = this._resolveStoredPlaceKey(name)
    if (!k || !this.data.places[k]) return false
    delete this.data.places[k]
    this._scheduleSave()
    return true
  }

  nearestPlace (pos, dimension = 'overworld') {
    if (!pos || typeof pos.x !== 'number') return null
    const dim = dimension ? normalizeDimension(dimension) : null
    let best = null
    for (const p of Object.values(this.data.places)) {
      if (!p) continue
      if (dim && normalizeDimension(p.dimension) !== dim) continue
      const distance = dist3d(pos, p)
      if (!best || distance < best.distance) {
        best = { ...p, pos: { x: p.x, y: p.y, z: p.z }, distance }
      }
    }
    return best
  }

  // ---------- Сундуки и бочки ----------
  recordChest (pos, dimension = 'overworld', items = []) {
    if (!pos || typeof pos.x !== 'number') return null
    const x = Math.floor(pos.x)
    const y = Math.floor(pos.y)
    const z = Math.floor(pos.z)
    const dim = normalizeDimension(dimension)
    const merged = new Map()
    for (const it of (items || [])) {
      if (!it || !it.name) continue
      const cleanName = String(it.name).replace(/^minecraft:/, '')
      const count = typeof it.count === 'number' ? it.count : 0
      if (count <= 0) continue
      merged.set(cleanName, (merged.get(cleanName) || 0) + count)
    }
    const normalizedItems = [...merged.entries()].map(([name, count]) => ({ name, count }))
    const k = chestKey({ x, y, z }, dim)
    const entry = {
      x,
      y,
      z,
      pos: { x, y, z },
      dimension: dim,
      items: normalizedItems,
      updatedAt: Date.now()
    }
    this.data.chests[k] = entry
    this._scheduleSave()
    return { ...entry, items: entry.items.map(i => ({ ...i })) }
  }

  findChestsWithItem (itemNameOrPred, originPos = null, dimension = 'overworld', maxDist = 96) {
    if (!itemNameOrPred) return []
    const pred = typeof itemNameOrPred === 'function'
      ? itemNameOrPred
      : (it) => it && String(it.name).replace(/^minecraft:/, '') === String(itemNameOrPred).replace(/^minecraft:/, '')
    const dim = dimension ? normalizeDimension(dimension) : null

    const matches = []
    for (const ch of Object.values(this.data.chests)) {
      if (!ch || !Array.isArray(ch.items)) continue
      if (dim && normalizeDimension(ch.dimension) !== dim) continue
      let matchCount = 0
      for (const it of ch.items) {
        if (it && it.count > 0 && pred(it)) matchCount += it.count
      }
      if (matchCount <= 0) continue
      const distance = (originPos && typeof originPos.x === 'number')
        ? dist3d(originPos, ch)
        : 0
      if (originPos && typeof maxDist === 'number' && distance > maxDist) continue
      matches.push({
        x: ch.x,
        y: ch.y,
        z: ch.z,
        pos: { x: ch.x, y: ch.y, z: ch.z },
        dimension: ch.dimension,
        items: ch.items.map(i => ({ ...i })),
        matchCount,
        distance,
        updatedAt: ch.updatedAt
      })
    }

    matches.sort((a, b) => {
      if (originPos) return a.distance - b.distance || b.matchCount - a.matchCount
      return b.matchCount - a.matchCount || (b.updatedAt || 0) - (a.updatedAt || 0)
    })
    return matches
  }

  forgetChest (pos, dimension = 'overworld') {
    if (!pos || typeof pos.x !== 'number') return false
    const k = chestKey(pos, dimension)
    if (!this.data.chests[k]) return false
    delete this.data.chests[k]
    this._scheduleSave()
    return true
  }

  listChests (dimension) {
    const dim = dimension ? normalizeDimension(dimension) : null
    return Object.values(this.data.chests)
      .filter(ch => ch && (!dim || normalizeDimension(ch.dimension) === dim))
      .map(ch => ({
        x: ch.x,
        y: ch.y,
        z: ch.z,
        pos: { x: ch.x, y: ch.y, z: ch.z },
        dimension: ch.dimension,
        items: (ch.items || []).map(i => ({ ...i })),
        updatedAt: ch.updatedAt
      }))
  }

  // ---------- Память о смерти (возврат вещей до деспавна за 4.5 мин) ----------
  recordDeath (pos, dimension = 'overworld', cause = 'unknown', nowMs = Date.now()) {
    if (!pos || typeof pos.x !== 'number') return null
    const coords = cleanCoords(pos)
    const entry = {
      x: Math.floor(coords.x),
      y: Math.floor(coords.y),
      z: Math.floor(coords.z),
      pos: { x: coords.x, y: coords.y, z: coords.z },
      dimension: normalizeDimension(dimension),
      cause: String(cause || 'unknown'),
      at: nowMs,
      recovered: false
    }
    this.data.deaths.push(entry)
    if (this.data.deaths.length > 25) {
      this.data.deaths = this.data.deaths.slice(-25)
    }
    this._scheduleSave()
    return { ...entry, pos: { ...entry.pos } }
  }

  latestRecoverableDeath (nowMs = Date.now(), maxAgeMs = 270000) {
    for (let i = this.data.deaths.length - 1; i >= 0; i--) {
      const d = this.data.deaths[i]
      if (!d || d.recovered) continue
      const age = nowMs - d.at
      if (age <= maxAgeMs && age >= -5000) {
        return { ...d, pos: { x: d.pos ? d.pos.x : d.x, y: d.pos ? d.pos.y : d.y, z: d.pos ? d.pos.z : d.z } }
      }
    }
    return null
  }

  markDeathRecovered () {
    let changed = false
    for (let i = this.data.deaths.length - 1; i >= 0; i--) {
      const d = this.data.deaths[i]
      if (d && !d.recovered) {
        d.recovered = true
        d.recoveredAt = Date.now()
        changed = true
        break
      }
    }
    if (changed) this._scheduleSave()
    return changed
  }
}

module.exports = {
  WorldMemory,
  DEFAULT_WORLD_FILE,
  normalizePlaceKey,
  normalizeDimension
}
