// Арбитр задач и режимов Пур: приоритетное вытеснение, авто-возобновление прерванных дел и координация простоя.
const { createHuman } = require('../core/human')
const { WorldMemory } = require('../core/memory')

const PRIORITY = Object.freeze({
  REFLEX: 100,
  COMBAT: 80,
  COMMAND: 50,
  NEED: 30,
  IDLE: 10
})

const VALID_MODES = new Set(['free', 'follow', 'stay', 'guard'])
const MAX_AUTO_RESUMES = 3

class TaskCancelledError extends Error {
  constructor (reason = 'Task cancelled') {
    super(typeof reason === 'string' ? reason : 'Task cancelled')
    this.name = 'TaskCancelledError'
    this.cancelled = true
    this.reason = this.message
  }
}

function makeSnapshot (entry) {
  if (!entry) return null
  return {
    id: entry.id,
    name: entry.name,
    priority: entry.priority,
    detail: entry.detail || '',
    startedAt: entry.startedAt,
    resumable: !!entry.resumable,
    preemptible: entry.preemptible !== false,
    resumeCount: entry.resumeCount || 0,
    meta: entry.meta ? { ...entry.meta } : {}
  }
}

module.exports = {
  name: 'agency',
  deps: ['nav'],
  PRIORITY,
  TaskCancelledError,

  init (ctx) {
    const bot = ctx.bot
    const bus = ctx.bus || null
    const log = ctx.log || (() => {})
    const nav = ctx.nav || (ctx.modules && ctx.modules.nav && ctx.modules.nav.api) || (bot && bot.nav) || null

    const human = ctx.human || (bot && (bot.human || bot._purHuman)) || createHuman({ ...ctx, nav }, { fast: !!(ctx.fastMode || (ctx.cfg && ctx.cfg.fastMode) || (bot && bot.fastMode)) })
    const memory = ctx.memory || (bot && (bot.memory || bot._purMemory)) || new WorldMemory((ctx.cfg && ctx.cfg.memoryFile) || undefined)

    let mode = 'free'
    let seq = 0
    let active = null
    let pumping = false
    let stopped = false
    let emittedBusy = false
    let externalExplore = { active: false, busy: false }

    const queue = [] // ожидающие задачи (по убыванию priority, затем FIFO)
    const paused = [] // вытесненные resumable-задачи

    const onExploreBus = (st) => {
      if (!st || st.source === 'agency') return
      externalExplore = { active: !!st.active, busy: !!st.busy }
    }
    if (bus && typeof bus.on === 'function') {
      bus.on('explore_state', onExploreBus)
    }

    const onOwnerMsg = ({ text }) => {
      const t = String(text || '').toLowerCase().replace(/[.!,]/g, '').trim()
      if (/^(за мной|следуй|иди за мной)$/.test(t)) setMode('follow', { source: 'chat' })
      else if (/^(стой|стоп|стоять)$/.test(t)) setMode('stay', { source: 'chat' })
      else if (/^(ко мне|иди сюда|сюда|беги ко мне|бегом ко мне|быстро ко мне|гуляй(?:\s+\d+)?)$/.test(t)) {
        if (mode === 'stay' || mode === 'follow') setMode('free', { source: 'chat' })
      }
    }
    if (bus && typeof bus.on === 'function') {
      bus.on('owner_message', onOwnerMsg)
    }

    function computeBusy () {
      if (active && active.priority >= PRIORITY.NEED) return true
      if (queue.some(q => q.priority >= PRIORITY.NEED)) return true
      return false
    }

    function syncBusyState () {
      const nowBusy = !stopped && computeBusy()
      if (nowBusy === emittedBusy) return
      emittedBusy = nowBusy
      const snap = nowBusy ? makeSnapshot(active || queue[0] || null) : null

      if (!nowBusy && nav && nav.head && typeof nav.head.heldUntil === 'number') {
        nav.head.heldUntil = 0
      }

      if (bot && typeof bot.emit === 'function') {
        bot.emit('explore_state', nowBusy)
        bot.emit('agency_busy', nowBusy, snap)
      }
      if (bus && typeof bus.emit === 'function') {
        if (nowBusy) {
          bus.emit('explore_state', { active: true, busy: true, source: 'agency' })
        } else {
          bus.emit('explore_state', { active: externalExplore.active, busy: externalExplore.busy, source: 'agency' })
        }
        bus.emit('agency_busy', { busy: nowBusy, current: snap })
      }
    }

    // Удерживаем внимание от случайных поворотов головы, пока выполняется осознанная задача на месте
    const onTick = () => {
      if (stopped || !bot || !bot.entity) return
      if (active && active.priority >= PRIORITY.NEED && !(active.meta && active.meta.allowAttention)) {
        if (nav && !nav.moving && nav.head && typeof nav.head.hold === 'function') {
          if (!nav.head.busyHolding || !nav.head.busyHolding()) {
            nav.head.hold(0.75)
          }
        }
      }
    }
    if (bot && typeof bot.on === 'function') {
      bot.on('physicsTick', onTick)
    }

    function insertQueue (entry) {
      let idx = queue.findIndex(q => q.priority < entry.priority)
      if (idx === -1) idx = queue.length
      queue.splice(idx, 0, entry)
    }

    function insertPaused (entry) {
      const existingIdx = paused.findIndex(p => p.id === entry.id)
      if (existingIdx !== -1) paused.splice(existingIdx, 1)
      let idx = paused.findIndex(p => p.priority < entry.priority)
      if (idx === -1) idx = paused.length
      paused.splice(idx, 0, entry)
    }

    function stopNavIfMoving () {
      if (nav && typeof nav.stop === 'function') {
        try { nav.stop() } catch (_) {}
      }
    }

    function createAct (entry, controller) {
      const check = () => {
        if (controller.signal.aborted) {
          throw new TaskCancelledError(entry.abortReason || 'Task cancelled')
        }
      }

      const sleep = (ms) => {
        check()
        if (!ms || ms <= 0) return Promise.resolve()
        return new Promise((resolve, reject) => {
          const onAbort = () => {
            clearTimeout(timer)
            reject(new TaskCancelledError(entry.abortReason || 'Task cancelled'))
          }
          const timer = setTimeout(() => {
            controller.signal.removeEventListener('abort', onAbort)
            if (controller.signal.aborted) {
              reject(new TaskCancelledError(entry.abortReason || 'Task cancelled'))
            } else {
              resolve()
            }
          }, ms)
          controller.signal.addEventListener('abort', onAbort, { once: true })
        })
      }

      const holdHead = (target, ms = 1200) => {
        if (!nav || !nav.head) return false
        if (typeof target === 'number') {
          if (typeof nav.head.hold === 'function') nav.head.hold(Math.max(0.1, target / 1000))
          return true
        }
        if (typeof nav.head.hold === 'function') nav.head.hold(Math.max(0.1, ms / 1000))
        if (target && human && typeof human.glanceAt === 'function') {
          human.glanceAt(target, ms)
        } else if (target && typeof nav.head.lookAtPoint === 'function') {
          const p = target.position ? target.position.offset(0, 0.5, 0) : target
          nav.head.lookAtPoint(p, 'normal')
        }
        return true
      }

      return {
        id: entry.id,
        name: entry.name,
        priority: entry.priority,
        meta: entry.meta,
        signal: controller.signal,
        cancelled: () => controller.signal.aborted,
        check,
        sleep,
        setDetail: (str) => { entry.detail = String(str || '') },
        holdHead
      }
    }

    function pickNextEntry () {
      const topQ = queue[0] || null
      const topP = paused[0] || null
      if (!topQ && !topP) return null

      // Прерванная задача возобновляется автоматически, как только очередь опустилась НИЖЕ её приоритета
      if (topP && (!topQ || topQ.priority < topP.priority)) {
        paused.shift()
        topP.resumeCount = (topP.resumeCount || 0) + 1
        topP.preemptedForResume = false
        topP.abortReason = null
        return topP
      }

      return queue.shift()
    }

    function abortActiveInternal (reason, forResume) {
      if (!active) return null
      const cur = active
      cur.abortReason = reason || (forResume ? 'Preempted by higher-priority task' : 'Task cancelled')
      cur.preemptedForResume = !!forResume
      stopNavIfMoving()
      if (cur.controller && !cur.controller.signal.aborted) {
        cur.controller.abort(cur.abortReason)
      }
      return cur.runDonePromise
    }

    async function pump () {
      if (pumping || stopped) return
      pumping = true
      try {
        while (!stopped) {
          // Проверяем, не нужно ли вытеснить текущую задачу более приоритетной из очереди
          if (active && queue.length > 0) {
            const candidate = queue[0]
            const shouldPreempt = (active.preemptible !== false) && (
              candidate.priority > active.priority ||
              (candidate.replace === true && candidate.priority >= active.priority)
            )
            if (shouldPreempt) {
              const canResume = active.resumable &&
                candidate.priority > active.priority &&
                (active.resumeCount || 0) < MAX_AUTO_RESUMES
              const waitTeardown = abortActiveInternal(
                `Preempted by ${candidate.name} (${candidate.priority})`,
                canResume
              )
              if (waitTeardown) {
                const graceMs = human.fast ? 15 : 80
                await Promise.race([
                  waitTeardown.catch(() => {}),
                  new Promise(r => setTimeout(r, graceMs))
                ])
              }
            }
          }

          if (active) break

          const next = pickNextEntry()
          if (!next) {
            syncBusyState()
            break
          }

          active = next
          active.startedAt = Date.now()
          active.detail = active.resumeCount > 0 ? `resumed (#${active.resumeCount})` : ''
          const controller = new AbortController()
          active.controller = controller
          const act = createAct(active, controller)

          syncBusyState()
          log('agency', `${active.resumeCount > 0 ? 'возобновляю' : 'запускаю'} [${active.name}] (p=${active.priority})`)

          let resolveRunDone
          active.runDonePromise = new Promise((r) => { resolveRunDone = r })

          // Запускаем задачу асинхронно, чтобы арбитр мог принимать вытесняющие задачи во время её работы
          ;(async () => {
            const entry = active
            try {
              const res = await entry.fn(act)
              if (entry.preemptedForResume) {
                insertPaused(entry)
              } else if (controller.signal.aborted) {
                entry.reject(new TaskCancelledError(entry.abortReason || 'Task cancelled'))
              } else {
                entry.resolve(res)
              }
            } catch (err) {
              if (entry.preemptedForResume) {
                insertPaused(entry)
              } else if (controller.signal.aborted || (err && err.cancelled)) {
                const cErr = (err && err.cancelled) ? err : new TaskCancelledError(entry.abortReason || (err && err.message) || 'Task cancelled')
                entry.reject(cErr)
              } else {
                entry.reject(err)
              }
            } finally {
              if (active === entry) {
                active = null
              }
              resolveRunDone()
              if (!stopped) {
                pump().catch(() => {})
              }
            }
          })()

          break
        }
      } finally {
        pumping = false
        syncBusyState()
      }
    }

    function run (spec = {}) {
      if (stopped) {
        const p = Promise.reject(new TaskCancelledError('Agency stopped'))
        p.catch(() => {})
        return p
      }
      if (typeof spec === 'function') {
        spec = { fn: spec }
      }
      if (!spec || typeof spec.fn !== 'function') {
        return Promise.reject(new Error('agency.run requires a task fn(act)'))
      }

      const id = spec.id ? String(spec.id) : `task-${++seq}`
      const name = spec.name ? String(spec.name) : id
      const priority = typeof spec.priority === 'number' ? spec.priority : PRIORITY.COMMAND
      const resumable = !!spec.resumable
      const preemptible = spec.preemptible !== false
      const replace = !!spec.replace
      const meta = (spec.meta && typeof spec.meta === 'object') ? { ...spec.meta } : {}

      // Защита от дублей одной и той же рефлекторной/фоновой задачи по id
      if (!replace && spec.id) {
        if (active && active.id === id && !active.controller?.signal?.aborted) {
          return active.outerPromise
        }
        const qExisting = queue.find(q => q.id === id)
        if (qExisting) return qExisting.outerPromise
      }

      let outerResolve, outerReject
      const outerPromise = new Promise((resolve, reject) => {
        outerResolve = resolve
        outerReject = reject
      })
      // Предотвращаем падение процесса от unhandledRejection при fire-and-forget вызовах, не скрывая ошибку у await-вызывающего
      outerPromise.catch(() => {})

      const entry = {
        id,
        name,
        priority,
        resumable,
        preemptible,
        replace,
        meta,
        fn: spec.fn,
        detail: '',
        startedAt: 0,
        resumeCount: 0,
        preemptedForResume: false,
        abortReason: null,
        controller: null,
        runDonePromise: null,
        outerPromise,
        resolve: outerResolve,
        reject: outerReject
      }

      // Если прежняя версия этой же задачи лежала в paused, заменяем её свежим запуском
      const pIdx = paused.findIndex(p => p.id === id)
      if (pIdx !== -1) {
        const old = paused.splice(pIdx, 1)[0]
        old.reject(new TaskCancelledError('Replaced by newer task with same id'))
      }

      insertQueue(entry)
      syncBusyState()
      pump().catch(() => {})
      return outerPromise
    }

    function cancelCurrent (reason = 'Cancelled current task') {
      if (!active) return false
      abortActiveInternal(reason, false)
      pump().catch(() => {})
      return true
    }

    function cancelAll (reason = 'Cancelled all tasks') {
      let count = 0
      while (queue.length > 0) {
        const q = queue.shift()
        q.reject(new TaskCancelledError(reason))
        count++
      }
      while (paused.length > 0) {
        const p = paused.shift()
        p.reject(new TaskCancelledError(reason))
        count++
      }
      if (active) {
        abortActiveInternal(reason, false)
        count++
      } else {
        stopNavIfMoving()
      }
      syncBusyState()
      return count > 0
    }

    function cancel (idOrReason = 'Cancelled') {
      if (typeof idOrReason === 'string') {
        // Если передан конкретный id активной/ожидающей/приостановленной задачи — отменяем именно её
        if (active && active.id === idOrReason && queue.length + paused.length > 0) {
          return cancelCurrent(`Cancelled task ${idOrReason}`)
        }
        const qIdx = queue.findIndex(q => q.id === idOrReason)
        if (qIdx !== -1) {
          const q = queue.splice(qIdx, 1)[0]
          q.reject(new TaskCancelledError(`Cancelled task ${idOrReason}`))
          syncBusyState()
          return true
        }
        const pIdx = paused.findIndex(p => p.id === idOrReason)
        if (pIdx !== -1) {
          const p = paused.splice(pIdx, 1)[0]
          p.reject(new TaskCancelledError(`Cancelled task ${idOrReason}`))
          syncBusyState()
          return true
        }
        if (active && active.id === idOrReason) {
          return cancelCurrent(`Cancelled task ${idOrReason}`)
        }
      }
      return cancelAll(typeof idOrReason === 'string' ? idOrReason : 'Cancelled')
    }

    function getMode () {
      return mode
    }

    function setMode (nextMode, opts = {}) {
      const m = String(nextMode || '').toLowerCase().trim()
      if (!VALID_MODES.has(m)) {
        throw new Error(`Invalid agency mode: ${nextMode}`)
      }
      const prev = mode
      mode = m
      if (m === 'stay' && opts.cancelTasks) {
        cancelAll('Mode switched to stay')
      }
      if (prev !== mode) {
        if (bot && typeof bot.emit === 'function') bot.emit('agency_mode', mode, opts)
        if (bus && typeof bus.emit === 'function') bus.emit('agency_mode', { mode, prev })
      }
      return mode
    }

    function busy (minPriority = PRIORITY.NEED) {
      return !!(active && active.priority >= minPriority)
    }

    function current () {
      return makeSnapshot(active)
    }

    function status () {
      return {
        mode,
        busy: busy(),
        current: current(),
        paused: paused.map(p => ({
          id: p.id,
          name: p.name,
          priority: p.priority,
          resumeCount: p.resumeCount || 0
        })),
        queueLength: queue.length
      }
    }

    const api = {
      PRIORITY,
      TaskCancelledError,
      human,
      memory,
      getMode,
      setMode,
      run,
      cancel,
      cancelCurrent,
      cancelAll,
      busy,
      current,
      status
    }

    ctx.human = human
    ctx.memory = memory
    ctx.agency = api

    if (bot) {
      bot.human = human
      bot._purHuman = human
      bot.memory = memory
      bot._purMemory = memory
      bot.agency = api
      bot._purAgency = api
      bot.pur = Object.assign(bot.pur || {}, { nav, human, memory, agency: api })
    }

    const stop = () => {
      stopped = true
      cancelAll('Module stopped')
      if (emittedBusy) {
        emittedBusy = false
        if (bot && typeof bot.emit === 'function') {
          bot.emit('explore_state', false)
          bot.emit('agency_busy', false, null)
        }
        if (bus && typeof bus.emit === 'function') {
          bus.emit('explore_state', { active: false, busy: false, source: 'agency' })
          bus.emit('agency_busy', { busy: false, current: null })
        }
      }
      try { memory.flush() } catch (_) {}
      if (bot && typeof bot.removeListener === 'function') {
        bot.removeListener('physicsTick', onTick)
      }
      if (bus && typeof bus.removeListener === 'function') {
        bus.removeListener('explore_state', onExploreBus)
        bus.removeListener('owner_message', onOwnerMsg)
      }
    }

    return {
      api,
      human,
      memory,
      PRIORITY,
      TaskCancelledError,
      stop
    }
  }
}
