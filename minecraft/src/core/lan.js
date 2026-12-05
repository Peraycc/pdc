// Поиск открытого LAN-мира: Minecraft шлёт в мультикаст 224.0.2.60:4445 "[MOTD]…[/MOTD][AD]порт[/AD]".
const dgram = require('dgram')

function findLanWorld (timeoutMs = 20000) {
  return new Promise((resolve, reject) => {
    const sock = dgram.createSocket({ type: 'udp4', reuseAddr: true })
    const timer = setTimeout(() => { sock.close(); reject(new Error('LAN-мир не найден')) }, timeoutMs)
    sock.on('message', (buf, rinfo) => {
      const t = buf.toString('utf8')
      const port = /\[AD\](\d+)\[\/AD\]/.exec(t)
      if (!port) return
      clearTimeout(timer)
      sock.close()
      const motd = /\[MOTD\](.*?)\[\/MOTD\]/.exec(t)
      resolve({ host: rinfo.address, port: Number(port[1]), motd: motd ? motd[1] : '' })
    })
    sock.on('error', (e) => { clearTimeout(timer); sock.close(); reject(e) })
    sock.bind(4445, () => {
      try { sock.addMembership('224.0.2.60') } catch (e) { /* без мультикаста ждём широковещательные */ }
    })
  })
}

module.exports = { findLanWorld }
