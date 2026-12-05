// Чтение настроек из корневого ../.env и слежение за родительским процессом ядра PUR
const fs = require('fs')
const path = require('path')

function loadRootEnv () {
  const envPath = path.join(__dirname, '..', '..', '..', '.env')
  const out = {}
  if (!fs.existsSync(envPath)) return out
  try {
    const raw = fs.readFileSync(envPath, 'utf8').replace(/^\uFEFF/, '')
    for (const line of raw.split(/\r?\n/)) {
      const s = line.trim()
      if (!s || s.startsWith('#') || !s.includes('=')) continue
      const idx = s.indexOf('=')
      const k = s.slice(0, idx).trim()
      const v = s.slice(idx + 1).trim().replace(/^["']|["']$/g, '')
      out[k] = v
    }
  } catch (e) {}
  return out
}

function applyEnv (cfg) {
  const fileEnv = loadRootEnv()
  const get = (k) => (process.env[k] != null && process.env[k] !== '' ? process.env[k] : fileEnv[k])

  const botName = get('MC_BOT_NAME')
  if (botName) cfg.username = botName

  const owner = get('OWNER_MC')
  if (owner) cfg.owner = owner

  cfg.core = Object.assign({ url: '' }, cfg.core || {})
  const coreUrl = get('MC_CORE_URL')
  if (coreUrl) {
    cfg.core.url = coreUrl
  } else if (!cfg.core.url) {
    const port = get('MC_PORT') || '8788'
    const mcOn = get('MINECRAFT')
    if (mcOn === '1' || fs.existsSync(path.join(__dirname, '..', '..', '..', '.env'))) {
      cfg.core.url = `ws://127.0.0.1:${port}/ws`
    }
  }

  const token = get('MC_BRIDGE_TOKEN')
  if (token) cfg.core.token = token
  if (get('MC_DEV_INBOX') === '1') cfg.dev = Object.assign({}, cfg.dev, { inbox: true })
  return cfg
}

function watchParent (onExit, log) {
  const parentPid = Number(process.env.PUR_PARENT_PID || 0)
  if (!parentPid) return null
  const timer = setInterval(() => {
    try {
      process.kill(parentPid, 0)
    } catch (e) {
      if (log) log('пур', 'ядро PUR закрыто — выхожу')
      clearInterval(timer)
      if (onExit) onExit()
    }
  }, 10000)
  if (timer.unref) timer.unref()
  return timer
}

module.exports = { loadRootEnv, applyEnv, watchParent }
