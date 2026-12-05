// Исправления описания протокола в minecraft-data, которые ещё не попали в пакет.
// Вызывать до mineflayer.createBot.
const minecraftData = require('minecraft-data')

function apply (version) {
  const mc = minecraftData(version)
  if (!mc) return

  if (version === '1.21.1') {
    // Список рецептов с сервера (declare_recipes, ~100 КБ) боту не нужен:
    // его описание в minecraft-data для 1.21.1 неверно и давало PartialReadError … ItemBlockPredicate при входе.
    // Читаем пакет «как есть», не разбирая.
    mc.protocol.play.toClient.types.packet_declare_recipes = ['container', [{ name: 'raw', type: 'restBuffer' }]]
    // В minecraft-data материал отделки брони описан по формату 1.21.4+.
    // Из-за расхождения ломалось чтение предметов с отделкой (PartialReadError … ArmorTrimMaterial).
    mc.protocol.types.ArmorTrimMaterial = ['container', [
      { name: 'assetName', type: 'string' },
      { name: 'ingredientId', type: 'varint' },
      { name: 'itemModelIndex', type: 'f32' },
      {
        name: 'overrideArmorMaterials',
        type: ['array', { countType: 'varint', type: ['container', [
          { name: 'key', type: 'varint' },
          { name: 'value', type: 'string' }
        ]] }]
      },
      { name: 'description', type: 'anonymousNbt' }
    ]]

    // Предикат блока (компоненты can_place_on / can_break) в 1.21.1:
    // min/max — Optional<String>, nbt — Optional<CompoundTag>.
    mc.protocol.types.ItemBlockProperty = ['container', [
      { name: 'name', type: 'string' },
      { name: 'isExactMatch', type: 'bool' },
      {
        name: 'value',
        type: ['switch', {
          compareTo: 'isExactMatch',
          fields: {
            true: ['container', [{ name: 'exactValue', type: 'string' }]],
            false: ['container', [{ name: 'minValue', type: ['option', 'string'] }, { name: 'maxValue', type: ['option', 'string'] }]]
          }
        }]
      }
    ]]
    const bp = mc.protocol.types.ItemBlockPredicate
    if (Array.isArray(bp) && Array.isArray(bp[1])) {
      const nbt = bp[1].find(f => f.name === 'nbt')
      if (nbt) nbt.type = ['option', 'anonymousNbt']
    }
  }
}

// Диагностика: если пакет не читается, сохраняем его байты в data/packet-error-N.hex. Не больше 5 файлов.
function probe (dir) {
  try {
    const fs = require('fs')
    const path = require('path')
    const { CompiledProtodef } = require('protodef/src/compiler')
    if (CompiledProtodef.prototype.__purProbe) return
    CompiledProtodef.prototype.__purProbe = true
    const orig = CompiledProtodef.prototype.parsePacketBuffer
    let n = 0
    CompiledProtodef.prototype.parsePacketBuffer = function (type, buffer, offset) {
      try { return orig.call(this, type, buffer, offset) } catch (e) {
        if (n < 5 && buffer && /PartialRead|Read error/.test(String(e.name) + e.message)) {
          n++
          try {
            fs.mkdirSync(dir, { recursive: true })
            fs.writeFileSync(path.join(dir, `packet-error-${n}.hex`), `${type}\n${e.message}\n${buffer.toString('hex')}\n`)
          } catch (_) { /* не критично */ }
        }
        throw e
      }
    }
  } catch (_) { /* не критично */ }
}

module.exports = { apply, probe }
