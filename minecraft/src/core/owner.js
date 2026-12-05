// Регистронезависимое определение хозяина по config.json
function isOwner (cfg, name) {
  return !!name && !!cfg && !!cfg.owner && String(name).toLowerCase() === String(cfg.owner).toLowerCase()
}

function ownerEntity (bot, cfg) {
  if (!bot || !bot.players || !cfg || !cfg.owner) return null
  const direct = bot.players[cfg.owner]
  if (direct && direct.entity && direct.entity.isValid !== false) return direct.entity
  for (const pl of Object.values(bot.players)) {
    if (pl && isOwner(cfg, pl.username) && pl.entity && pl.entity.isValid !== false) return pl.entity
  }
  return null
}

module.exports = { isOwner, ownerEntity }
