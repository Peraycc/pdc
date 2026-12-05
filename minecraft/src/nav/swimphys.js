// Спринт-плавание (1.13+), которого нет в prismarine-physics. Правила взяты из ванильного клиента:
//   LivingEntity.travel в воде: торможение по горизонтали 0.9 при спринте (иначе 0.8), без «тяжести» воды;
//   Player.travel при плавании: вертикаль тянется к направлению взгляда (0.085, если смотрим вниз круче −0.2, иначе 0.06).
// Сервер сам переводит игрока в позу пловца, когда он спринтует в воде (mineflayer шлёт start_sprinting).
// Обёртка ставится один раз на объект физики — и для движения бота, и для симуляций «в уме».

const WATER = new Set(['water', 'bubble_column', 'kelp', 'kelp_plant', 'seagrass', 'tall_seagrass'])

function patch (physics) {
  if (!physics || physics.__purSwim) return physics
  const orig = physics.simulatePlayer
  physics.simulatePlayer = (s, world) => {
    const swim = s.isInWater && !s.isInLava && s.control.sprint && s.control.forward
    orig(s, world)
    s.swimming = !!(swim && s.isInWater)
    if (!s.swimming) return s
    s.vel.x *= 0.9 / 0.8
    s.vel.z *= 0.9 / 0.8
    s.vel.y += physics.waterGravity // при спринте вода не тянет вниз
    const look = Math.sin(s.pitch || 0) // у mineflayer pitch > 0 — взгляд вверх
    const above = world.getBlock(s.pos.offset(0, 0.9, 0))
    const waterAbove = above && (WATER.has(above.name) || above.isWaterlogged)
    if (look <= 0 || s.control.jump || waterAbove) s.vel.y += (look - s.vel.y) * (look < -0.2 ? 0.085 : 0.06)
    return s
  }
  physics.__purSwim = true
  return physics
}

module.exports = { patch }
