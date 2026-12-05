// Случайный сдвиг формы блока по горизонтали (ванильный OffsetType.XZ): у капельника он свой в каждой позиции,
// до ±0,125 блока по X и Z. prismarine-block этого не знает (форма с одним и тем же сдвигом −0,125), поэтому
// бот «видел» щели между капельниками не там, где они на сервере. Считаем как в игре (Mth.getSeed) и подставляем
// настоящую форму в bot.blockAt — её видят и поиск пути, и физика бота.

// максимальный сдвиг и поправка к форме prismarine (её базовая форма уже сдвинута на −0,125)
const OFFSET = {
  pointed_dripstone: { max: 0.125, base: 0.125 }
}

// long-арифметика Java: Mth.getSeed(x, y, z)
function seed (x, y, z) {
  let l = BigInt.asIntN(64, BigInt(Math.imul(x, 3129871)) ^ (BigInt(z) * 116129781n) ^ BigInt(y))
  l = BigInt.asIntN(64, l * l * 42317861n + l * 11n)
  return l >> 16n
}

// Сдвиг (ox, oz) блока с именем name в позиции (x, z) — или null, если у блока его нет
function offsetOf (name, x, z) {
  const o = OFFSET[name]
  if (!o) return null
  const s = seed(x, 0, z)
  const clamp = (v) => Math.max(-o.max, Math.min(o.max, v))
  const ox = clamp((Number(s & 15n) / 15 - 0.5) * 0.5)
  const oz = clamp((Number((s >> 8n) & 15n) / 15 - 0.5) * 0.5)
  return { ox: ox + o.base, oz: oz + o.base }
}

// Поправить формы блока b (позиция b.position) — на месте; возвращает b
function fixShapes (b) {
  if (!b || !b.position || !OFFSET[b.name] || b.__purOffset) return b
  const off = offsetOf(b.name, b.position.x, b.position.z)
  b.shapes = (b.shapes || []).map(s => [s[0] + off.ox, s[1], s[2] + off.oz, s[3] + off.ox, s[4], s[5] + off.oz])
  b.__purOffset = true
  return b
}

// Обернуть bot.blockAt (физика mineflayer берёт блоки через него же)
function patchBot (bot) {
  if (bot.__purOffsets) return
  const orig = bot.blockAt.bind(bot)
  bot.blockAt = (p, extra) => fixShapes(orig(p, extra))
  bot.__purOffsets = true
}

module.exports = { offsetOf, fixShapes, patchBot }
