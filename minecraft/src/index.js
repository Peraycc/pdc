// Пур v2: подключение к миру + загрузка модулей + мост к ядру PUR.
const fs = require('fs')
const path = require('path')
const EventEmitter = require('events')
const mineflayer = require('mineflayer')
const log = require('./core/log')
const { findLanWorld } = require('./core/lan')
const { loadAll } = require('./core/modules')
const protocolFix = require('./core/protocol-fix')
const { applyEnv, watchParent } = require('./core/env')
const { CoreBridge } = require('./core/bridge')

const cfgPath = path.join(__dirname, '..', 'config.json')
const fileCfg = fs.existsSync(cfgPath) ? JSON.parse(fs.readFileSync(cfgPath, 'utf8')) : {}
const cfg = applyEnv(Object.assign(
  { username: 'Pur', owner: '', host: 'localhost', port: 0, version: '1.21.1', reconnectSeconds: 5, dev: { inbox: false }, core: { url: '' } },
  fileCfg
))
if (!cfg.owner) {
  console.error('Нет owner — укажи OWNER_MC в ../.env или owner в config.json')
  process.exit(2)
}
const version = require('../package.json').version

// Защита от второго экземпляра бота (иначе оба выбивают друг друга с duplicate_login)
const dataDir = path.join(__dirname, '..', 'data')
const pidFile = path.join(dataDir, 'pur2.pid')
fs.mkdirSync(dataDir, { recursive: true })
try {
  const prevPid = Number(fs.readFileSync(pidFile, 'utf8').trim())
  if (prevPid && prevPid !== process.pid) {
    process.kill(prevPid, 0)
    log('пур', `уже запущен другой экземпляр (pid ${prevPid}) — выхожу`)
    process.exit(0)
  }
} catch (e) { /* старый pid мёртв или файла нет */ }
fs.writeFileSync(pidFile, String(process.pid))
const removePid = () => {
  try {
    if (Number(fs.readFileSync(pidFile, 'utf8').trim()) === process.pid) fs.unlinkSync(pidFile)
  } catch (e) {}
}

protocolFix.apply(cfg.version)
protocolFix.probe(dataDir)

const bridge = new CoreBridge(cfg, log)
bridge.start()

let activeBot = null
let activeMods = new Map()

const flushMemory = (bot, mods) => {
  try {
    const ag = mods && mods.get && mods.get('agency')
    const mem = (ag && ag.memory) || (bot && bot.pur && bot.pur.memory) || (bot && bot.memory)
    if (mem && typeof mem.flush === 'function') mem.flush()
  } catch (e) {}
}

const shutdown = () => {
  for (const m of activeMods.values()) { try { if (m.stop) m.stop() } catch (e) {} }
  flushMemory(activeBot, activeMods)
  bridge.stop()
  removePid()
  process.exit(0)
}
process.on('exit', removePid)
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
watchParent(shutdown, log)

let retrying = false
let lanMisses = 0
let dupKick = false
function retry () {
  if (retrying) return
  retrying = true
  const sec = dupKick ? Math.max(30, cfg.reconnectSeconds) : cfg.reconnectSeconds
  dupKick = false
  setTimeout(() => { retrying = false; start() }, sec * 1000)
}

async function start () {
  let { host, port } = cfg
  if (!port) {
    try {
      const w = await findLanWorld()
      lanMisses = 0
      if (cfg.host === 'localhost') host = w.host
      port = w.port
      bridge.setWorld(w.motd || '')
      log('пур', `нашла мир «${w.motd}» ${host}:${port}`)
    } catch (e) {
      if (lanMisses++ % 10 === 0) log('пур', 'жду LAN-мир…')
      return retry()
    }
  }

  const bot = mineflayer.createBot({ host, port, username: cfg.username, auth: 'offline', version: cfg.version })
  const bus = new EventEmitter()
  if (typeof bot.setMaxListeners === 'function') bot.setMaxListeners(32)
  bus.setMaxListeners(32)
  let mods = new Map()
  activeBot = bot
  activeMods = mods

  bot.once('spawn', () => {
    log('пур', `запускаю Пур ${version}, вошла как ${bot.username}`)
    mods = loadAll({ bot, cfg, bus, log, bridge })
    activeMods = mods
    bridge.attachBot(bot, bus, mods)
    log('пур', 'модули:', [...mods.keys()].join(', ') || 'нет')
  })
  bot.on('messagestr', (text) => log('чат', text))
  bot.on('kicked', (r) => {
    const msg = typeof r === 'string' ? r : JSON.stringify(r)
    if (msg.includes('duplicate_login')) dupKick = true
    log('пур', 'кикнули:', msg)
  })
  bot.on('error', (e) => log('ошибка', e.message))
  bot.on('end', (r) => {
    log('пур', 'отключилась:', r)
    bridge.detachBot()
    for (const m of mods.values()) { try { if (m.stop) m.stop() } catch (e) { /* модуль уже мёртв */ } }
    flushMemory(bot, mods)
    retry()
  })
}

process.on('uncaughtException', (e) => log('ошибка', 'uncaught', e.stack || e.message))
process.on('unhandledRejection', (e) => log('ошибка', 'unhandled', (e && e.stack) || String(e)))
start()
