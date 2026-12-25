// 首次启动初始化向导：环境检测、依赖安装、模型服务配置、后端目录初始化
const { spawn, execFileSync } = require('child_process')
const fs = require('fs')
const os = require('os')
const path = require('path')

function cleanEnv() {
  const env = { ...process.env }
  delete env.ELECTRON_RUN_AS_NODE
  return env
}

function getHome() {
  return process.env.SUPERCODEX_HOME || os.homedir()
}

function escapeRe(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function runCapture(exe, args, timeout = 8000) {
  try {
    const out = execFileSync(exe, args, {
      timeout, windowsHide: true, encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'], env: cleanEnv(),
    })
    return { ok: true, output: String(out || '').trim() }
  } catch (e) {
    const out = String((e.stdout || '') + (e.stderr || '')).trim()
    return { ok: false, output: out, error: e.message }
  }
}

function pythonFromOutput(r) {
  if (!r.ok) return null
  const lines = r.output.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)
  if (lines.length < 2 || !/^\d+\.\d+/.test(lines[1])) return null
  const [maj, min] = lines[1].split('.').map(Number)
  if (maj < 3 || (maj === 3 && min < 10)) return null
  return { found: true, path: lines[0], version: lines[1] }
}

function detectPython(settings = {}) {
  const candidates = []
  if (settings.pythonPath && fs.existsSync(settings.pythonPath)) candidates.push(settings.pythonPath)
  try {
    const base = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Python')
    if (fs.existsSync(base)) {
      for (const d of fs.readdirSync(base).sort().reverse()) {
        const exe = path.join(base, d, 'python.exe')
        if (fs.existsSync(exe) && !candidates.includes(exe)) candidates.push(exe)
      }
    }
  } catch (_) {}
  candidates.push('python', 'python3')
  for (const c of candidates) {
    if (c !== 'python' && c !== 'python3' && !fs.existsSync(c)) continue
    const r = runCapture(c, ['-c', 'import sys; print(sys.executable); print(sys.version.split()[0])'])
    const ok = pythonFromOutput(r)
    if (ok) return ok
  }
  try {
    const r = runCapture('py', ['-3', '-c', 'import sys; print(sys.executable); print(sys.version.split()[0])'])
    const ok = pythonFromOutput(r)
    if (ok) return ok
  } catch (_) {}
  return { found: false, path: '', version: '' }
}

function detectCodex(settings = {}) {
  const candidates = []
  if (settings.codexPath && fs.existsSync(settings.codexPath)) candidates.push(settings.codexPath)
  if (process.env.SUPERAGENT_CODEX_EXE && fs.existsSync(process.env.SUPERAGENT_CODEX_EXE)) {
    candidates.push(process.env.SUPERAGENT_CODEX_EXE)
  }
  try {
    const { resolveCodexExe } = require('./chat.cjs')
    const bin = resolveCodexExe()
    if (bin && bin !== 'codex' && fs.existsSync(bin)) candidates.push(bin)
  } catch (_) {}
  try {
    const npmRoot = path.join(process.env.APPDATA || '', 'npm', 'node_modules', '@openai', 'codex')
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
  } catch (_) {}
  for (const c of candidates) {
    if (!fs.existsSync(c)) continue
    const r = runCapture(c, ['--version'])
    if (r.ok) {
      const version = r.output.split(/\r?\n/)[0].trim()
      return { found: true, path: c, version }
    }
  }
  try {
    const w = runCapture('where', ['codex'])
    if (w.ok) {
      const first = w.output.split(/\r?\n/).map((x) => x.trim()).find((x) => x.toLowerCase().endsWith('.exe') && fs.existsSync(x))
      if (first) {
        const r = runCapture(first, ['--version'])
        if (r.ok) return { found: true, path: first, version: r.output.split(/\r?\n/)[0].trim() }
      }
    }
  } catch (_) {}
  return { found: false, path: '', version: '' }
}

function detectNodeNpm() {
  const node = runCapture('node', ['--version'])
  const npm = runCapture('cmd', ['/d', '/s', '/c', 'npm --version'])
  return {
    node: { found: node.ok, version: node.ok ? node.output.split(/\r?\n/)[0].trim() : '' },
    npm: { found: npm.ok, version: npm.ok ? npm.output.split(/\r?\n/)[0].trim() : '' },
  }
}

function detectCodexConfig() {
  const home = getHome()
  const cfgPath = path.join(home, '.codex', 'config.toml')
  const envPath = path.join(home, '.codex', '.env')
  const catalogPath = path.join(home, '.codex', 'relay-models.json')
  const info = {
    exists: false, model: '', provider: '', providers: [], models: [],
    envKeys: [], configured: false, baseUrl: '', envKey: '', wireApi: 'responses',
  }
  try {
    if (fs.existsSync(cfgPath)) {
      info.exists = true
      const text = fs.readFileSync(cfgPath, 'utf8')
      const modelM = text.match(/^\s*model\s*=\s*["']([^"']+)["']/m)
      const provM = text.match(/^\s*model_provider\s*=\s*["']([^"']+)["']/m)
      info.model = modelM ? modelM[1] : ''
      info.provider = provM ? provM[1] : ''
      const re = /^\[model_providers\.([^\]\s]+)\]\s*$/gm
      let m
      while ((m = re.exec(text))) info.providers.push(m[1])
      if (info.provider) {
        const secRe = new RegExp('\\[model_providers\\.' + escapeRe(info.provider) + '\\]([\\s\\S]*?)(?=\\n\\[|$)')
        const sec = text.match(secRe)
        if (sec) {
          const bm = sec[1].match(/^\s*base_url\s*=\s*["']([^"']+)["']/m)
          const em = sec[1].match(/^\s*env_key\s*=\s*["']([^"']+)["']/m)
          const wm = sec[1].match(/^\s*wire_api\s*=\s*["']([^"']+)["']/m)
          info.baseUrl = bm ? bm[1] : ''
          info.envKey = em ? em[1] : ''
          info.wireApi = wm ? wm[1] : 'responses'
        }
      }
    }
  } catch (_) {}
  try {
    if (fs.existsSync(envPath)) {
      for (const ln of fs.readFileSync(envPath, 'utf8').split(/\r?\n/)) {
        const t = ln.trim()
        if (!t || t.startsWith('#')) continue
        const eq = t.indexOf('=')
        if (eq > 0) info.envKeys.push(t.slice(0, eq).trim())
      }
    }
  } catch (_) {}
  try {
    if (fs.existsSync(catalogPath)) {
      const j = JSON.parse(fs.readFileSync(catalogPath, 'utf8'))
      info.models = (j.models || []).map((x) => x.slug || x.id).filter(Boolean)
    }
  } catch (_) {}
  const keyReady = !info.envKey || info.envKeys.includes(info.envKey) || !!process.env[info.envKey]
  const providerKnown = info.provider === 'openai' || info.provider === 'oss' || info.providers.includes(info.provider)
  info.configured = !!(info.model && info.provider && providerKnown && keyReady)
  return info
}

function detectAll(settings = {}) {
  const { node, npm } = detectNodeNpm()
  const agentDir = path.join(getHome(), '.superagent')
  return {
    python: detectPython(settings),
    codex: detectCodex(settings),
    node, npm,
    codexConfig: detectCodexConfig(),
    agentDir,
    agentConfigExists: fs.existsSync(path.join(agentDir, 'config.json')),
    home: getHome(),
  }
}

function upsertTopLevelKey(text, key, valueLine) {
  const re = new RegExp('^' + escapeRe(key) + '\\s*=.*$', 'm')
  if (re.test(text)) return text.replace(re, valueLine)
  return valueLine + '\n' + text
}

function saveProviderConfig(payload = {}) {
  const providerId = String(payload.providerId || 'custom').trim().replace(/[^A-Za-z0-9_-]/g, '') || 'custom'
  const baseUrl = String(payload.baseUrl || '').trim()
  const wireApi = String(payload.wireApi || 'responses').trim()
  const envKey = String(payload.envKey || (providerId.toUpperCase().replace(/[^A-Z0-9]/g, '_') + '_API_KEY')).trim()
  const apiKey = String(payload.apiKey || '').trim()
  const routerModel = String(payload.routerModel || '').trim()
  const workerModel = String(payload.workerModel || routerModel).trim()
  if (!baseUrl) throw new Error('请填写模型服务的 Base URL')
  if (!routerModel) throw new Error('请填写主会话模型名')

  const codexDir = path.join(getHome(), '.codex')
  fs.mkdirSync(codexDir, { recursive: true })
  const cfgPath = path.join(codexDir, 'config.toml')
  const catalogPath = path.join(codexDir, 'relay-models.json')
  let toml = fs.existsSync(cfgPath) ? fs.readFileSync(cfgPath, 'utf8') : ''

  let catalog = { models: [] }
  if (fs.existsSync(catalogPath)) {
    try { catalog = JSON.parse(fs.readFileSync(catalogPath, 'utf8')) } catch (_) {}
  }
  if (!Array.isArray(catalog.models)) catalog.models = []
  const ensureModel = (slug) => {
    if (!slug || catalog.models.some((m) => (m.slug || m.id) === slug)) return
    catalog.models.push({
      slug,
      display_name: slug,
      description: `${providerId} relay: ${slug}`,
      default_reasoning_level: 'high',
      supported_reasoning_levels: [
        { effort: 'low', description: 'Fast responses with lighter reasoning' },
        { effort: 'medium', description: 'Balances speed and reasoning depth for everyday tasks' },
        { effort: 'high', description: 'Greater reasoning depth for complex problems' },
        { effort: 'xhigh', description: 'Extra high reasoning depth for the hardest tasks' },
        { effort: 'max', description: 'Maximum reasoning depth' },
        { effort: 'ultra', description: 'Ultra reasoning depth' },
      ],
    })
  }
  ensureModel(routerModel)
  ensureModel(workerModel)
  fs.writeFileSync(catalogPath, JSON.stringify(catalog, null, 2) + '\n', 'utf8')

  toml = upsertTopLevelKey(toml, 'model', `model = ${JSON.stringify(routerModel)}`)
  toml = upsertTopLevelKey(toml, 'model_provider', `model_provider = ${JSON.stringify(providerId)}`)
  toml = upsertTopLevelKey(toml, 'model_catalog_json', `model_catalog_json = '${catalogPath.replace(/\\/g, '\\')}'`)

  const secBody = `[model_providers.${providerId}]\nname = ${JSON.stringify(providerId)}\nbase_url = ${JSON.stringify(baseUrl)}\nwire_api = ${JSON.stringify(wireApi)}\nenv_key = ${JSON.stringify(envKey)}\n`
  const secRe = new RegExp('^\\[model_providers\\.' + escapeRe(providerId) + '\\]\\s*$', 'm')
  const m = secRe.exec(toml)
  if (m) {
    const start = m.index
    const rest = toml.slice(m.index + m[0].length)
    const nextIdx = rest.search(/\n\[/)
    const end = nextIdx >= 0 ? m.index + m[0].length + nextIdx + 1 : toml.length
    toml = toml.slice(0, start) + secBody + (end < toml.length ? toml.slice(end) : '')
  } else {
    if (toml && !toml.endsWith('\n')) toml += '\n'
    toml += '\n' + secBody
  }
  fs.writeFileSync(cfgPath, toml, 'utf8')

  if (apiKey) {
    const envPath = path.join(codexDir, '.env')
    let envText = fs.existsSync(envPath) ? fs.readFileSync(envPath, 'utf8') : ''
    const lineRe = new RegExp('^' + escapeRe(envKey) + '\\s*=.*$', 'm')
    const newLine = `${envKey}=${apiKey}`
    if (lineRe.test(envText)) envText = envText.replace(lineRe, newLine)
    else envText = (envText && !envText.endsWith('\n') ? envText + '\n' : envText) + newLine + '\n'
    fs.writeFileSync(envPath, envText, 'utf8')
    process.env[envKey] = apiKey
  }

  const agentDir = path.join(getHome(), '.superagent')
  fs.mkdirSync(agentDir, { recursive: true })
  const agentCfgPath = path.join(agentDir, 'config.json')
  let agentCfg = {}
  if (fs.existsSync(agentCfgPath)) {
    try { agentCfg = JSON.parse(fs.readFileSync(agentCfgPath, 'utf8')) } catch (_) {}
  }
  agentCfg.router_model = routerModel
  agentCfg.worker_model = workerModel
  fs.writeFileSync(agentCfgPath, JSON.stringify(agentCfg, null, 2) + '\n', 'utf8')

  return detectCodexConfig()
}

function applyExistingConfig() {
  const cfg = detectCodexConfig()
  const models = cfg.models.length ? cfg.models : (cfg.model ? [cfg.model] : [])
  const routerModel = cfg.model || models[0] || ''
  const workerModel = models.find((m) => m !== routerModel) || routerModel
  if (routerModel) {
    const agentDir = path.join(getHome(), '.superagent')
    fs.mkdirSync(agentDir, { recursive: true })
    const agentCfgPath = path.join(agentDir, 'config.json')
    let agentCfg = {}
    if (fs.existsSync(agentCfgPath)) {
      try { agentCfg = JSON.parse(fs.readFileSync(agentCfgPath, 'utf8')) } catch (_) {}
    }
    agentCfg.router_model = routerModel
    agentCfg.worker_model = workerModel
    fs.writeFileSync(agentCfgPath, JSON.stringify(agentCfg, null, 2) + '\n', 'utf8')
  }
  return { ok: true, config: detectCodexConfig() }
}

function runStreaming(cmd, args, onLine, timeoutMs = 600000) {
  return new Promise((resolve) => {
    let done = false
    let child
    const finish = (res) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(res)
    }
    const timer = setTimeout(() => {
      try { if (child) child.kill() } catch (_) {}
      finish({ ok: false, code: -1, error: '安装超时（10 分钟）' })
    }, timeoutMs)
    try {
      child = spawn(cmd, args, { windowsHide: true, env: cleanEnv() })
    } catch (e) {
      finish({ ok: false, code: -1, error: e.message })
      return
    }
    const handle = (buf) => {
      for (const ln of String(buf).split(/\r?\n/)) {
        const s = ln.trim()
        if (s && onLine) onLine(s)
      }
    }
    if (child.stdout) child.stdout.on('data', handle)
    if (child.stderr) child.stderr.on('data', handle)
    child.on('error', (e) => finish({ ok: false, code: -1, error: e.message }))
    child.on('close', (code) => finish({ ok: code === 0, code }))
  })
}

async function installTool(target, onLine) {
  const say = (s) => { if (onLine) onLine(s) }
  if (target === 'python') {
    say('> winget install -e --id Python.Python.3.12')
    const r = await runStreaming('winget', [
      'install', '-e', '--id', 'Python.Python.3.12',
      '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
    ], say)
    return { ...r, target }
  }
  if (target === 'node') {
    say('> winget install -e --id OpenJS.NodeJS.LTS')
    const r = await runStreaming('winget', [
      'install', '-e', '--id', 'OpenJS.NodeJS.LTS',
      '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
    ], say)
    return { ...r, target }
  }
  if (target === 'codex') {
    const npmCheck = runCapture('cmd', ['/d', '/s', '/c', 'npm --version'])
    if (!npmCheck.ok) {
      say('未检测到 npm，请先安装 Node.js（或手动执行 npm install -g @openai/codex）')
      return { ok: false, code: -1, error: '未检测到 npm', target }
    }
    say('> npm install -g @openai/codex')
    const r = await runStreaming('cmd', ['/d', '/s', '/c', 'npm install -g @openai/codex'], say)
    return { ...r, target }
  }
  return { ok: false, code: -1, error: '未知安装目标', target }
}

module.exports = {
  detectAll, detectPython, detectCodex, detectCodexConfig, saveProviderConfig, applyExistingConfig, installTool,
}
