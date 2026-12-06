// Мост к ядру PUR (WebSocket): отправка обогащённого состояния мира, событий и чата, приём реплик и команд.
const { HOSTILE, PASSIVE } = require('../modules/attention')
const { isOwnerCommandText, ALLOWED_CORE_CMDS } = require('../modules/commands')

const CMD_MAP = {
  come: () => 'ко мне',
  rush: () => 'беги ко мне',
  follow: () => 'за мной',
  stop: () => 'стой',
  explore: (m) => 'гуляй' + (m.radius ? ' ' + m.radius : ''),
  goto: (m) => `иди ${Math.round(m.x)} ${Math.round(m.y)} ${Math.round(m.z)}`
}

const EVENT_COOLDOWN_MS = {
  death: 5000,
  low_hp: 15000,
  task_done: 1500,
  task_failed: 1500,
  chest_found: 8000,
  owner_stop: 0,
  station_inspected: 2000
}

// Локальные команды управления движением/навыками/полигоном — выполняются сразу без LLM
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
  if (isOwnerCommandText(text)) return true
  return false
}

function normalizePos (pos) {
  if (!pos) return undefined
  if (Array.isArray(pos) && pos.length >= 3) {
    return [Math.round(pos[0]), Math.round(pos[1]), Math.round(pos[2])]
  }
  if (typeof pos === 'object' && pos.x != null && pos.y != null && pos.z != null) {
    return [Math.round(pos.x), Math.round(pos.y), Math.round(pos.z)]
  }
  return undefined
}

class CoreBridge {
  constructor (cfg, log) {
    this.cfg = cfg || {}
    this.log = log || (() => {})
    this.url = this.cfg.core && this.cfg.core.enabled !== false ? (this.cfg.core.url || '') : ''
    this.token = (this.cfg.core && this.cfg.core.token) || ''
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
    this._unsubPurEvent = null
    this._unsubSkillResult = null
    this._eventSentAt = new Map()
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

    const onPurEvent = (ev) => {
      this.sendEvent(ev)
    }

    const onSkillResult = (res) => {
      this.sendSkillResult(res)
    }

    if (bus && typeof bus.on === 'function') {
      bus.on('chat', onChat)
      this._unsubChat = () => bus.removeListener('chat', onChat)
    }
    if (bot && typeof bot.on === 'function') {
      bot.on('pur_event', onPurEvent)
      this._unsubPurEvent = () => bot.removeListener('pur_event', onPurEvent)
      bot.on('pur_skill_result', onSkillResult)
      this._unsubSkillResult = () => bot.removeListener('pur_skill_result', onSkillResult)
      bot.bridge = this
    }
    this.sendState()
  }

  detachBot () {
    if (this._unsubChat) { this._unsubChat(); this._unsubChat = null }
    if (this._unsubPurEvent) { this._unsubPurEvent(); this._unsubPurEvent = null }
    if (this._unsubSkillResult) { this._unsubSkillResult(); this._unsubSkillResult = null }
    if (this.bot && this.bot.bridge === this) this.bot.bridge = null
    this.bot = null
    this.bus = null
    this.mods = null
    this.outQ = []
    this.sendState()
  }

  isConnected () {
    return Boolean(this.connected || (this.ws && this.ws.readyState === 1))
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
      if (was) {
        this.log('ядро', 'связь с ядром потеряна — жду')
        if (this.bot && typeof this.bot.emit === 'function') {
          this.bot.emit('core_cancel', { type: 'cancel', reason: 'ws_closed' })
        }
      }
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

  sendEvent (ev) {
    if (!ev || typeof ev !== 'object') return false
    const kind = String(ev.kind || '').trim().toLowerCase()
    if (!kind) return false
    const now = Date.now()
    const customCd = this.cfg.core && typeof this.cfg.core.eventCooldownMs === 'number'
      ? this.cfg.core.eventCooldownMs
      : null
    const cd = kind === 'owner_stop' ? 0 : (customCd != null ? customCd : (EVENT_COOLDOWN_MS[kind] ?? 3000))
    const last = this._eventSentAt.get(kind) || 0
    if (cd > 0 && now - last < cd) return false
    this._eventSentAt.set(kind, now)

    const payload = {
      type: 'event',
      bot: (this.bot && this.bot.username) || this.cfg.username,
      world: this.worldName,
      ...ev,
      kind
    }
    const pos = normalizePos(ev.pos)
    if (pos) payload.pos = pos
    return this.send(payload)
  }

  sendSkillResult (res) {
    if (!res || typeof res !== 'object') return false
    const payload = {
      type: 'skill_result',
      id: String(res.id || ''),
      ok: !!res.ok,
      status: String(res.status || (res.ok ? 'done' : 'failed')),
      summary: String(res.summary || ''),
      obs: (res.obs && typeof res.obs === 'object') ? res.obs : this.snapshot()
    }
    return this.send(payload)
  }

  _resolveSkillRpc () {
    const m = this.mods && this.mods.get && this.mods.get('skill_rpc')
    return (m && m.api) || (this.bot && this.bot.pur && this.bot.pur.skillRpc) || (this.bot && this.bot.skillRpc) || null
  }

  _resolveAgency () {
    const m = this.mods && this.mods.get && this.mods.get('agency')
    return (m && m.api) || (this.bot && this.bot.pur && this.bot.pur.agency) || (this.bot && this.bot.agency) || null
  }

  _resolveMemory () {
    const m = this.mods && this.mods.get && this.mods.get('agency')
    const ag = this._resolveAgency()
    return (m && m.memory) || (ag && ag.memory) || (this.bot && this.bot.pur && this.bot.pur.memory) || (this.bot && this.bot.memory) || null
  }

  snapshot () {
    const bot = this.bot
    if (!bot || !bot.entity) return {}
    const p = bot.entity.position
    const tod = bot.time && typeof bot.time.timeOfDay === 'number' ? bot.time.timeOfDay % 24000 : null
    const isNight = tod !== null ? (tod >= 12500 && tod < 23500) : false
    const time = tod === null ? '' : (isNight ? 'ночь' : 'день')
    const dimension = (bot.game && bot.game.dimension) || 'overworld'
    const weather = bot.thunderState > 0 ? 'thunder' : (bot.isRaining ? 'rain' : 'clear')

    const nav = this.mods && this.mods.get && this.mods.get('nav') && this.mods.get('nav').api
    const agency = this._resolveAgency()
    const memory = this._resolveMemory()

    const mode = (agency && typeof agency.getMode === 'function' && agency.getMode()) || 'free'
    const curTask = agency && typeof agency.current === 'function' ? agency.current() : null
    let task = null
    if (curTask) {
      task = typeof curTask === 'object'
        ? { name: curTask.name || curTask.id || 'task', detail: curTask.detail || '' }
        : { name: String(curTask), detail: '' }
    }

    let activity = 'стоит'
    if (task && task.name) activity = task.detail ? `${task.name} (${task.detail})` : task.name
    else if (nav && nav.moving) activity = nav.waiting ? 'ждёт рядом' : 'идёт'

    const slots = (bot.inventory && Array.isArray(bot.inventory.slots)) ? bot.inventory.slots : []
    const armor = [slots[5], slots[6], slots[7], slots[8]].filter(Boolean).map(s => s.name)
    const offhand = (slots[45] && slots[45].name) || null
    const hand = (bot.heldItem && bot.heldItem.name) || null
    const equipped = { hand, offhand, armor }

    const invMap = new Map()
    const invItems = (bot.inventory && typeof bot.inventory.items === 'function') ? bot.inventory.items() : []
    for (const it of invItems) {
      if (it && it.name && it.count > 0) invMap.set(it.name, (invMap.get(it.name) || 0) + it.count)
    }
    const inventory = [...invMap.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 16)
      .map(([name, count]) => ({ name, count }))

    const nearby = []
    const threats = []
    let minThreatDist = Infinity
    for (const [name, pl] of Object.entries(bot.players || {})) {
      if (name === bot.username || !pl || !pl.entity) continue
      const d = pl.entity.position.distanceTo(p)
      if (d <= 24) nearby.push(`${name} (${Math.round(d)}м)`)
    }
    for (const e of Object.values(bot.entities || {})) {
      if (!e || e === bot.entity || e.isValid === false || !e.position) continue
      const d = e.position.distanceTo(p)
      if (HOSTILE.has(e.name) && d <= 16) {
        if (d < minThreatDist) minThreatDist = d
        threats.push(`${e.name} (${Math.round(d)}м)`)
        if (nearby.length < 6) nearby.push(`${e.name} (${Math.round(d)}м)`)
      } else if (PASSIVE.has(e.name) && d <= 16 && nearby.length < 6) {
        nearby.push(`${e.name} (${Math.round(d)}м)`)
      }
    }

    let places = []
    let recoverableDeath = null
    if (memory) {
      if (typeof memory.listPlaces === 'function') {
        places = (memory.listPlaces() || []).slice(0, 12).map(pl => pl.name || pl.key).filter(Boolean)
      }
      if (typeof memory.latestRecoverableDeath === 'function') {
        const d = memory.latestRecoverableDeath()
        if (d) {
          const dPos = normalizePos(d.pos || d)
          recoverableDeath = {
            pos: dPos || [0, 0, 0],
            dimension: d.dimension || dimension
          }
        }
      }
    }

    const hp = Math.round(bot.health ?? 20)
    const food = Math.round(bot.food ?? 20)
    const oxygen = Math.round(bot.oxygenLevel ?? 20)
    const pos = [Math.round(p.x), Math.round(p.y), Math.round(p.z)]
    const skillRpc = this._resolveSkillRpc()
    const activeSkill = (skillRpc && typeof skillRpc.activeSkill === 'function') ? skillRpc.activeSkill() : null
    const threatDist = Number.isFinite(minThreatDist) ? Math.round(minThreatDist * 10) / 10 : null

    return {
      hp,
      health: hp,
      food,
      oxygen,
      pos,
      dim: dimension,
      dimension,
      isNight,
      time,
      weather,
      mode,
      task,
      active_skill: activeSkill,
      activity,
      equipped,
      inventory,
      threats: threats.slice(0, 6),
      threat_dist: threatDist,
      nearby,
      places,
      recoverableDeath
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
    if (msg.type === 'command') {
      const cmd = String(msg.cmd || '').trim().toLowerCase()
      if (!ALLOWED_CORE_CMDS.has(cmd)) return
      this.log('ядро', 'команда → ' + cmd)
      if (typeof this.bot.listenerCount === 'function' && this.bot.listenerCount('core_command') > 0) {
        this.bot.emit('core_command', msg)
        return
      }
      // Обратная совместимость для минимальных стендов без загруженного модуля commands
      const fn = CMD_MAP[cmd]
      if (fn && this.bus) {
        const text = fn(msg)
        this.bus.emit('owner_message', { text, from: this.cfg.owner, fromCore: true })
      }
      return
    }
    if (msg.type === 'skill') {
      this.log('ядро', 'навык → ' + String(msg.name || ''))
      if (typeof this.bot.listenerCount === 'function' && this.bot.listenerCount('core_skill') > 0) {
        this.bot.emit('core_skill', msg)
        return
      }
      const skillRpc = this._resolveSkillRpc()
      if (skillRpc && typeof skillRpc.handleSkill === 'function') {
        skillRpc.handleSkill(msg)
        return
      }
      this.sendSkillResult({
        id: msg.id || '',
        ok: false,
        status: 'failed',
        summary: 'модуль skill_rpc не загружен',
        obs: this.snapshot()
      })
      return
    }
    if (msg.type === 'cancel') {
      this.log('ядро', 'отмена навыка → ' + String(msg.id || 'all'))
      if (typeof this.bot.listenerCount === 'function' && this.bot.listenerCount('core_cancel') > 0) {
        this.bot.emit('core_cancel', msg)
        return
      }
      const skillRpc = this._resolveSkillRpc()
      if (skillRpc && typeof skillRpc.handleCancel === 'function') {
        skillRpc.handleCancel(msg)
        return
      }
      const agency = this._resolveAgency()
      if (agency) {
        if (msg.id && typeof agency.cancel === 'function') agency.cancel(msg.id)
        else if (typeof agency.cancelAll === 'function') agency.cancelAll('core_cancel')
      }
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
