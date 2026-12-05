// Мост к ядру PUR (WebSocket): отправка состояния мира и чата, приём реплик и команд движения.
const { HOSTILE, PASSIVE } = require('../modules/attention')

const CMD_MAP = {
  come: () => 'ко мне',
  rush: () => 'беги ко мне',
  follow: () => 'за мной',
  stop: () => 'стой',
  explore: (m) => 'гуляй' + (m.radius ? ' ' + m.radius : ''),
  goto: (m) => `иди ${Math.round(m.x)} ${Math.round(m.y)} ${Math.round(m.z)}`
}

// Короткие локальные команды управления движением/полигоном — выполняются сразу без LLM
function isLocalCommand (text) {
  const t = String(text || '').toLowerCase().replace(/[.!,]/g, '').trim()
  if (!t) return false
  if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне)$/.test(t)) return true
  if (/^(за мной|следуй|иди за мной)$/.test(t)) return true
  if (/^(стой|стоп|стоять)$/.test(t)) return true
  if (/^гуляй(?:\s+\d+)?$/.test(t)) return true
  if (/^иди\s+-?\d+\s+-?\d+\s+-?\d+$/.test(t)) return true
  if (/^(снимок|состояние|полигон строй|полигон список|трассы)$/.test(t)) return true
  if (/^(трасса|скажи)\s+.+$/.test(t)) return true
  return false
}

class CoreBridge {
  constructor (cfg, log) {
    this.cfg = cfg
    this.log = log || (() => {})
    this.url = cfg.core && cfg.core.enabled !== false ? (cfg.core.url || '') : ''
    this.token = (cfg.core && cfg.core.token) || ''
    this.ws = null
    this.connected = false
    this.stopped = false
    this.bot = null
    this.bus = null
    this.mods = null
    this.worldName = ''
    this.outQ = []
    this.outBusy = false
    this._stateTimer = null
    this._reconnectTimer = null
    this._unsubChat = null
    this._everFailed = false
  }

  start () {
    if (!this.url || this.stopped || typeof WebSocket !== 'function') return
    this.connect()
    this._stateTimer = setInterval(() => this.sendState(), 4000)
    if (this._stateTimer.unref) this._stateTimer.unref()
  }

  stop () {
    this.stopped = true
    clearInterval(this._stateTimer)
    clearTimeout(this._reconnectTimer)
    this.detachBot()
    if (this.ws) {
      try { this.ws.close() } catch (e) {}
      this.ws = null
    }
  }

  setWorld (name) {
    this.worldName = name || ''
  }

  attachBot (bot, bus, mods) {
    this.detachBot()
    this.bot = bot
    this.bus = bus
    this.mods = mods
    const onChat = ({ player, text, dm, test }) => {
      if (!player || !text) return
      if (bot.username && player.toLowerCase() === bot.username.toLowerCase()) return
      const isOwner = this.cfg.owner && player.toLowerCase() === String(this.cfg.owner).toLowerCase()
      if (isOwner && isLocalCommand(text)) return
      const playersCount = Object.keys(bot.players || {}).length || 1
      this.send({
        type: 'chat',
        player,
        text,
        dm: !!dm,
        test: !!test,
        players_count: playersCount,
        world: this.worldName
      })
    }
    bus.on('chat', onChat)
    this._unsubChat = () => bus.removeListener('chat', onChat)
    this.sendState()
  }

  detachBot () {
    if (this._unsubChat) { this._unsubChat(); this._unsubChat = null }
    this.bot = null
    this.bus = null
    this.mods = null
    this.outQ = []
    this.sendState()
  }

  connect () {
    if (this.stopped || !this.url) return
    let target = this.url
    if (this.token) {
      target += (target.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(this.token)
    }
    let ws
    try {
      ws = new WebSocket(target)
    } catch (e) {
      this._scheduleReconnect()
      return
    }
    this.ws = ws
    ws.addEventListener('open', () => {
      if (this.ws !== ws) return
      this.connected = true
      this._everFailed = false
      this.log('ядро', 'подключилась к ядру PUR')
      this.send({
        type: 'hello',
        bot: (this.bot && this.bot.username) || this.cfg.username,
        in_world: !!(this.bot && this.bot.entity),
        world: this.worldName,
        state: this.snapshot()
      })
    })
    ws.addEventListener('message', (ev) => {
      let msg
      try { msg = JSON.parse(String(ev.data)) } catch (e) { return }
      this.handleIncoming(msg)
    })
    ws.addEventListener('close', () => {
      if (this.ws !== ws) return
      const was = this.connected
      this.connected = false
      this.ws = null
      if (was) this.log('ядро', 'связь с ядром потеряна — жду')
      this._scheduleReconnect()
    })
    ws.addEventListener('error', () => {
      if (!this._everFailed) {
        this._everFailed = true
        this.log('ядро', 'ядро PUR пока недоступно, работаю автономно')
      }
    })
  }

  _scheduleReconnect () {
    if (this.stopped) return
    clearTimeout(this._reconnectTimer)
    this._reconnectTimer = setTimeout(() => this.connect(), 5000)
  }

  send (obj) {
    if (!this.ws || this.ws.readyState !== 1) return false
    try {
      this.ws.send(JSON.stringify(obj))
      return true
    } catch (e) {
      return false
    }
  }

  snapshot () {
    const bot = this.bot
    if (!bot || !bot.entity) return {}
    const p = bot.entity.position
    const tod = bot.time && typeof bot.time.timeOfDay === 'number' ? bot.time.timeOfDay % 24000 : null
    const time = tod === null ? '' : (tod >= 12500 && tod < 23500 ? 'ночь' : 'день')
    const nav = this.mods && this.mods.get('nav') && this.mods.get('nav').api
    let activity = 'стоит'
    if (nav && nav.moving) activity = nav.waiting ? 'ждёт рядом' : 'идёт'
    const nearby = []
    for (const [name, pl] of Object.entries(bot.players || {})) {
      if (name === bot.username || !pl || !pl.entity) continue
      const d = pl.entity.position.distanceTo(p)
      if (d <= 24) nearby.push(`${name} (${Math.round(d)}м)`)
    }
    for (const e of Object.values(bot.entities || {})) {
      if (!e || e === bot.entity || e.isValid === false) continue
      if (!HOSTILE.has(e.name) && !PASSIVE.has(e.name)) continue
      const d = e.position.distanceTo(p)
      if (d <= 16) nearby.push(`${e.name} (${Math.round(d)}м)`)
      if (nearby.length >= 6) break
    }
    return {
      hp: Math.round(bot.health ?? 20),
      food: Math.round(bot.food ?? 20),
      pos: [Math.round(p.x), Math.round(p.y), Math.round(p.z)],
      dim: (bot.game && bot.game.dimension) || '',
      time,
      activity,
      nearby
    }
  }

  sendState () {
    this.send({
      type: 'world_state',
      bot: (this.bot && this.bot.username) || this.cfg.username,
      in_world: !!(this.bot && this.bot.entity),
      world: this.worldName,
      state: this.snapshot()
    })
  }

  handleIncoming (msg) {
    if (!msg || !this.bot) return
    if (msg.type === 'say' && msg.text) {
      const text = String(msg.text).trim()
      if (!text) return
      const line = msg.dm_to ? `/msg ${msg.dm_to} ${text}` : text
      this.outQ.push(line.slice(0, 250))
      this._pumpOut()
      return
    }
    if (msg.type === 'command' && this.bus) {
      const fn = CMD_MAP[String(msg.cmd || '').toLowerCase()]
      if (!fn) return
      const text = fn(msg)
      this.log('ядро', 'команда → ' + text)
      this.bus.emit('owner_message', { text, from: this.cfg.owner, fromCore: true })
    }
  }

  _pumpOut () {
    if (this.outBusy || !this.outQ.length) return
    this.outBusy = true
    const step = () => {
      const line = this.outQ.shift()
      if (!line || !this.bot) {
        this.outBusy = false
        return
      }
      try { this.bot.chat(line) } catch (e) {}
      setTimeout(step, 850)
    }
    step()
  }
}

module.exports = { CoreBridge, isLocalCommand }
