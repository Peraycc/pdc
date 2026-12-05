// Тестовый мир в памяти: блоки prismarine-block, физика prismarine-physics — как у живого бота.
const { Vec3 } = require('vec3')
const registry = require('prismarine-registry')('1.21.1')
const Block = require('prismarine-block')(registry)
const { Physics } = require('prismarine-physics')
const { fixShapes } = require('../src/nav/offsets')

class FakeWorld {
  constructor (background = (x, y, z) => (y <= 0 ? 'stone' : 'air')) {
    this.background = background
    this.set = new Map() // 'x,y,z' → строка блока
    this.cache = new Map()
  }

  put (x, y, z, str) { this.set.set(x + ',' + y + ',' + z, str); this.cache.delete(x + ',' + y + ',' + z) }

  apply (ops) {
    for (const op of ops) {
      if (op[0] === 'set') { this.put(op[1], op[2], op[3], op[4]); continue }
      const [, x1, y1, z1, x2, y2, z2, b] = op
      for (let x = Math.min(x1, x2); x <= Math.max(x1, x2); x++) {
        for (let y = Math.min(y1, y2); y <= Math.max(y1, y2); y++) {
          for (let z = Math.min(z1, z2); z <= Math.max(z1, z2); z++) this.put(x, y, z, b)
        }
      }
    }
    return this
  }

  block (x, y, z) {
    const k = x + ',' + y + ',' + z
    let b = this.cache.get(k)
    if (!b) {
      const str = this.set.get(k) || this.background(x, y, z)
      b = Block.fromString('minecraft:' + str, 0)
      b.position = new Vec3(x, y, z)
      fixShapes(b) // как на сервере: случайный сдвиг формы (капельник)
      this.cache.set(k, b)
    }
    return b
  }

  // интерфейс мира для prismarine-physics
  get physicsWorld () { return { getBlock: (p) => this.block(Math.floor(p.x), Math.floor(p.y), Math.floor(p.z)) } }
}

const physicsFor = (fw) => Physics(registry, fw.physicsWorld)

module.exports = { FakeWorld, physicsFor, registry, Block }
