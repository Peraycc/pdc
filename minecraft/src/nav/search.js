// A* по клеткам. Считает кусками по времени (step), чтобы не подвешивать физику бота:
// пока идёт поиск, бот продолжает двигаться и смотреть по сторонам.
const { expand, AIR_MAX } = require('./moves')

class Heap {
  constructor () { this.a = [] }
  get size () { return this.a.length }
  push (v) {
    const a = this.a
    a.push(v)
    let i = a.length - 1
    while (i > 0) {
      const p = (i - 1) >> 1
      if (a[p].f <= a[i].f) break
      ;[a[p], a[i]] = [a[i], a[p]]
      i = p
    }
  }

  pop () {
    const a = this.a
    const top = a[0]
    const last = a.pop()
    if (a.length) {
      a[0] = last
      let i = 0
      for (;;) {
        const l = 2 * i + 1; const r = l + 1
        let m = i
        if (l < a.length && a[l].f < a[m].f) m = l
        if (r < a.length && a[r].f < a[m].f) m = r
        if (m === i) break
        ;[a[m], a[i]] = [a[i], a[m]]
        i = m
      }
    }
    return top
  }
}

const key = (x, y, z) => x + ',' + y + ',' + z

class Search {
  // w — World; start {x,y,z}; goal {h(x,y,z), isEnd(x,y,z)}; opt {maxNodes, radius, air, jumpCheck, maxDrop}
  constructor (w, start, goal, opt = {}) {
    this.w = w; this.goal = goal; this.opt = opt
    this.maxNodes = opt.maxNodes || 30000
    this.radius = opt.radius || 128
    this.sx = start.x; this.sz = start.z
    this.nodes = new Map()
    this.open = new Heap()
    this.count = 0
    const h = goal.h(start.x, start.y, start.z)
    const s = { x: start.x, y: start.y, z: start.z, g: 0, h, f: h, parent: null, move: 'start', air: opt.air ?? AIR_MAX, closed: false }
    this.start = s
    this.best = s
    this.nodes.set(key(s.x, s.y, s.z), s)
    this.open.push(s)
    this.done = false
    this.result = null
  }

  // Работать не дольше budgetMs. true — поиск закончен (результат в this.result).
  step (budgetMs = 10) {
    if (this.done) return true
    const t0 = Date.now()
    let iter = 0
    while (this.open.size) {
      const n = this.open.pop()
      if (n.closed || n.stale) continue
      n.closed = true
      if (this.goal.isEnd(n.x, n.y, n.z)) return this.finish(n, true)
      if (n.h < this.best.h - 1e-6 || (Math.abs(n.h - this.best.h) < 1e-6 && n.g < this.best.g)) this.best = n
      if (++this.count > this.maxNodes) break
      expand(this.w, n, (x, y, z, cost, move, extra) => {
        if (Math.abs(x - this.sx) > this.radius || Math.abs(z - this.sz) > this.radius) return
        // у ступеньки (up) узлов несколько — по направлению запрыгивания: разбег на прыжок со ступеньки зависит от него
        const k = extra && extra.rk ? key(x, y, z) + '#' + extra.rk : key(x, y, z)
        const g = n.g + cost
        const m = this.nodes.get(k)
        if (m && (m.closed || g >= m.g)) return
        if (m) m.stale = true // старую запись в куче пропустим
        const h = m ? m.h : this.goal.h(x, y, z)
        const node = { x, y, z, g, h, f: g + h, parent: n, move, closed: false, used: n.used || 0, ...extra }
        this.nodes.set(k, node)
        this.open.push(node)
      }, this.opt)
      if ((++iter & 31) === 0 && Date.now() - t0 > budgetMs) return false
    }
    return this.finish(this.best, false) // цель недостижима или далеко — идём к ближайшей точке
  }

  finish (n, found) {
    const path = []
    for (let c = n; c; c = c.parent) path.push({ x: c.x, y: c.y, z: c.z, move: c.move, jump: c.jump, air: c.air, used: c.used })
    path.reverse()
    this.done = true
    this.result = { path, found, partial: !found && n !== this.start, expanded: this.count }
    return true
  }
}

function findPath (w, start, goal, opt) {
  const s = new Search(w, start, goal, opt)
  while (!s.step(1e9)) { /* до конца */ }
  return s.result
}

module.exports = { Search, findPath }
