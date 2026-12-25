// 独立对话模式：直连 Codex app-server（stdio JSON-RPC），不启动 SuperAgent 后端，不绑定项目目录
const { spawn } = require('child_process')
const fs = require('fs')
const os = require('os')
const path = require('path')

function resolveCodexExe() {
  if (process.env.SUPERAGENT_CODEX_EXE && fs.existsSync(process.env.SUPERAGENT_CODEX_EXE)) {
    return process.env.SUPERAGENT_CODEX_EXE
  }
  const found = []
  const npmRoot = path.join(os.homedir(), 'AppData', 'Roaming', 'npm', 'node_modules', '@openai', 'codex')
  const candidates = [
    path.join(npmRoot, 'node_modules', '@openai', 'codex-win32-x64', 'vendor', 'x86_64-pc-windows-msvc', 'codex.exe'),
  ]
  if (fs.existsSync(npmRoot)) {
    const walk = (dir, depth) => {
      if (depth > 6 || !fs.existsSync(dir)) return
      for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
        const p = path.join(dir, e.name)
        if (e.isDirectory()) walk(p, depth + 1)
        else if (e.name.toLowerCase() === 'codex.exe') candidates.push(p)
      }
    }
    walk(npmRoot, 0)
  }
  for (const c of candidates) if (fs.existsSync(c)) return c
  return 'codex'
}

class StandaloneChat {
  constructor(onEvent) {
    this.onEvent = onEvent || (() => {})
    this.proc = null
    this.threadId = null
    this.turnId = null
    this.buf = ''
    this.pending = new Map()
    this.nextId = 1
    this.models = []
    this.busy = false
  }

  emit(type, payload = {}) {
    try { this.onEvent({ type, ...payload }) } catch (_) {}
  }

  send(obj) {
    if (!this.proc || !this.proc.stdin || this.proc.exitCode !== null) throw new Error('Codex 会话未就绪')
    this.proc.stdin.write(JSON.stringify(obj) + '\n')
  }

  call(method, params = {}, timeout = 30000) {
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(method + ' 超时'))
      }, timeout)
      this.pending.set(id, (msg) => {
        clearTimeout(timer)
        if (msg.error) reject(new Error(msg.error.message || 'Codex 请求失败'))
        else resolve(msg.result || {})
      })
      try { this.send({ jsonrpc: '2.0', id, method, params }) }
      catch (e) { clearTimeout(timer); this.pending.delete(id); reject(e) }
    })
  }

  async start() {
    this.stop()
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    const bin = resolveCodexExe()
    this.proc = spawn(bin, ['app-server'], {
      stdio: ['pipe', 'pipe', 'ignore'],
      env,
      windowsHide: true,
      cwd: os.homedir(),
    })
    this.proc.stdout.setEncoding('utf8')
    this.proc.stdout.on('data', (chunk) => this._onData(chunk))
    this.proc.on('exit', () => {
      this.emit('disconnected')
      this.proc = null
      this.threadId = null
    })
    await this.call('initialize', {
      clientInfo: { name: 'supercodex-chat', version: '0.1.0' },
      capabilities: { experimentalApi: true },
    }, 20000)
    this.send({ jsonrpc: '2.0', method: 'initialized' })
    // 读取配置里的模型目录（严格只列配置中有的模型）
    try {
      const catalog = path.join(os.homedir(), '.codex', 'relay-models.json')
      if (fs.existsSync(catalog)) {
        const j = JSON.parse(fs.readFileSync(catalog, 'utf8'))
        this.models = (j.models || []).map((m) => m.slug || m.id).filter(Boolean)
      }
    } catch (_) {}
    if (!this.models.length) {
      try {
        const res = await this.call('model/list', { limit: 100 }, 12000)
        this.models = (res.data || []).map((m) => m.model || m.id || m.slug).filter(Boolean)
      } catch (_) {}
    }
    const started = await this.call('thread/start', {
      sandbox: 'read-only',
      approvalPolicy: 'never',
    }, 25000)
    this.threadId = (started.thread && started.thread.id) || null
    return { ok: true, models: this.models, threadId: this.threadId }
  }

  _onData(chunk) {
    this.buf += chunk
    let idx
    while ((idx = this.buf.indexOf('\n')) >= 0) {
      const line = this.buf.slice(0, idx).trim()
      this.buf = this.buf.slice(idx + 1)
      if (!line) continue
      let msg
      try { msg = JSON.parse(line) } catch (_) { continue }
      this._onMessage(msg)
    }
  }

  _onMessage(msg) {
    if (msg.id != null && this.pending.has(msg.id)) {
      const cb = this.pending.get(msg.id)
      this.pending.delete(msg.id)
      cb(msg)
      return
    }
    const method = msg.method || ''
    const params = msg.params || {}
    if (method === 'item/completed' || method === 'item/updated') {
      const item = params.item || {}
      if (item.type === 'agentMessage' && item.text) {
        this.emit('delta', { text: item.text, itemId: item.id })
      }
    } else if (method === 'turn/completed') {
      const turn = params.turn || {}
      const texts = (turn.items || []).filter((it) => it.type === 'agentMessage').map((it) => it.text || '')
      this.busy = false
      this.turnId = null
      this.emit('done', { status: turn.status || 'completed', text: texts.join('\n') })
    } else if (method === 'error') {
      this.emit('error', { message: (msg.error && msg.error.message) || 'Codex 对话出错' })
    }
    // 服务端主动请求（审批等）：自动拒绝，保持纯聊天不写文件
    if (msg.id != null && method) {
      try {
        this.send({ jsonrpc: '2.0', id: msg.id, result: { decision: 'deny' } })
      } catch (_) {}
    }
  }

  async sendText(text, model, effort) {
    if (!this.threadId) await this.start()
    const params = {
      threadId: this.threadId,
      input: [{ type: 'text', text }],
      approvalPolicy: 'never',
      sandboxPolicy: { type: 'readOnly' },
    }
    if (model) params.model = model
    if (effort) params.effort = effort
    this.busy = true
    try {
      const res = await this.call('turn/start', params, 60000)
      this.turnId = (res.turn && res.turn.id) || null
      this.emit('started', { turnId: this.turnId })
    } catch (e) {
      this.busy = false
      this.emit('error', { message: e.message })
      throw e
    }
  }

  async stop() {
    if (this.threadId && this.turnId && this.proc && this.proc.exitCode === null) {
      try {
        await this.call('turn/interrupt', { threadId: this.threadId, turnId: this.turnId }, 5000)
      } catch (_) {}
    }
    this.turnId = null
    this.busy = false
    for (const [, cb] of this.pending) cb({ error: { message: '会话已结束' } })
    this.pending.clear()
    if (this.proc) {
      try { this.proc.kill() } catch (_) {}
      this.proc = null
    }
    this.threadId = null
  }
}

module.exports = { StandaloneChat, resolveCodexExe }
