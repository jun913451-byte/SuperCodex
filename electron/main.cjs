delete process.env.ELECTRON_RUN_AS_NODE
const { app, BrowserWindow, ipcMain, dialog, shell, session } = require('electron')
// 让 Windows 开始菜单 / 搜索把便携版与安装版识别为同一个应用
app.setAppUserModelId('com.supercodex.desktop')
const { spawn, execSync } = require('child_process')
const path = require('path')
const fs = require('fs')
const os = require('os')
const net = require('net')
const http = require('http')
const { StandaloneChat } = require('./chat.cjs')
const setup = require('./setup.cjs')

// 后端随应用打包在 backend/ 目录，不依赖外部 .superagent 安装
const UNPACKED_BACKEND = path.join(process.resourcesPath || path.join(__dirname, '..', '..'), 'app.asar.unpacked', 'backend')
const BACKEND_DIR = fs.existsSync(UNPACKED_BACKEND) ? UNPACKED_BACKEND : path.join(__dirname, '..', 'backend')
const SUPERAGENT_SCRIPT = path.join(BACKEND_DIR, 'superagent.py')
const USER_AGENT_DIR = path.join(os.homedir(), '.superagent')

// Python 解释器由首次启动向导检测并记住，未记录时自动探测
let pythonExe = ''
function resolvePythonExe() {
  if (pythonExe) return pythonExe
  const found = setup.detectPython({ pythonPath: savedPythonPath })
  pythonExe = found.found ? found.path : 'python'
  return pythonExe
}

// 首次启动时把内置 schema 与默认配置初始化到用户目录（只补缺，不覆盖用户已有配置）
function ensureBackendAssets() {
  try {
    fs.mkdirSync(USER_AGENT_DIR, { recursive: true })
    const pairs = [
      ['router_schema.json', 'router_schema.json'],
      ['assess_schema.json', 'assess_schema.json'],
      ['wd_schema.json', 'wd_schema.json'],
      ['config.default.json', 'config.json'],
      ['policy.default.json', 'policy.json'],
    ]
    for (const [srcName, dstName] of pairs) {
      const src = path.join(BACKEND_DIR, srcName)
      const dst = path.join(USER_AGENT_DIR, dstName)
      if (fs.existsSync(src) && !fs.existsSync(dst)) fs.copyFileSync(src, dst)
    }
  } catch (e) {
    console.error('[Main] 初始化后端资源失败:', e)
  }
}

let mainWindow = null
let settingsPath = null
let isQuitting = false
let setupDone = false
let savedPythonPath = ''
let savedCodexPath = ''

// 多工作区并存：每个项目目录一个独立的 Python 后端进程（独立端口，互不干扰）
// key = projectPath (规范化小写比较用 keyOf)，value = { project, proc, port, status, logs: [], startedAt }
const backends = new Map()
let workspaces = [] // 持久化的工作区项目路径列表
let activeProject = '' // 当前选中的工作区路径

const keyOf = (p) => path.resolve(p).toLowerCase()

function getDefaultWorkspace() {
  const ws = path.join(os.homedir(), 'supercodex-workspace')
  if (!fs.existsSync(ws)) fs.mkdirSync(ws, { recursive: true })
  const readme = path.join(ws, 'README.md')
  if (!fs.existsSync(readme)) {
    fs.writeFileSync(readme, '# SuperCodex 默认工作区\n\n在这里可以直接让 SuperCodex 写网页、跑脚本或做实验。\n', 'utf8')
  }
  return ws
}

function saveSettings() {
  try {
    fs.writeFileSync(settingsPath, JSON.stringify({
      workspaces, activeProject, setupDone, pythonPath: savedPythonPath, codexPath: savedCodexPath,
    }, null, 2), 'utf8')
  } catch (_) {}
}

function loadSettings() {
  let list = []
  let active = ''
  try {
    const s = JSON.parse(fs.readFileSync(settingsPath, 'utf8'))
    if (Array.isArray(s.workspaces)) list = s.workspaces.filter((p) => typeof p === 'string' && fs.existsSync(p))
    if (s.activeProject && fs.existsSync(s.activeProject)) active = s.activeProject
    if (typeof s.setupDone === 'boolean') setupDone = s.setupDone
    if (typeof s.pythonPath === 'string') savedPythonPath = s.pythonPath
    if (typeof s.codexPath === 'string') savedCodexPath = s.codexPath
  } catch (_) {}
  if (!list.length) list = [getDefaultWorkspace()]
  if (!active || !list.some((p) => keyOf(p) === keyOf(active))) active = list[0]
  workspaces = list
  activeProject = path.resolve(active)
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.listen(0, '127.0.0.1', () => {
      const p = srv.address().port
      srv.close(() => resolve(p))
    })
    srv.on('error', reject)
  })
}

function checkHealth(port) {
  return new Promise((resolve) => {
    const req = http.get(`http://127.0.0.1:${port}/api/health`, { timeout: 1500 }, (res) => {
      let data = ''
      res.on('data', (c) => (data += c))
      res.on('end', () => {
        try {
          resolve(res.statusCode === 200 && JSON.parse(data).ok)
        } catch (_) {
          resolve(false)
        }
      })
    })
    req.on('error', () => resolve(false))
    req.on('timeout', () => { req.destroy(); resolve(false) })
  })
}

function killProcTree(pid) {
  if (!pid) return
  try {
    execSync(`taskkill /PID ${pid} /T /F`, { stdio: 'ignore', windowsHide: true })
  } catch (_) {}
}

function pushLog(entry, line) {
  entry.logs.push(line)
  if (entry.logs.length > 250) entry.logs = entry.logs.slice(-150)
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('backend-log', { project: entry.project, line })
  }
}

function broadcastState() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('workspaces-changed', buildWorkspacesPayload())
  }
}

function buildWorkspacesPayload() {
  return {
    activeProject,
    workspaces: workspaces.map((p) => {
      const b = backends.get(keyOf(p))
      return {
        project: p,
        status: b ? b.status : 'idle',
        port: b ? b.port : null,
        logs: b ? b.logs.slice(-80).join('\n') : '',
      }
    }),
  }
}

async function stopBackendFor(projectPath) {
  const k = keyOf(projectPath)
  const entry = backends.get(k)
  if (!entry) return
  backends.delete(k)
  const proc = entry.proc
  if (proc && proc.pid) {
    await new Promise((resolve) => {
      let done = false
      const finish = () => { if (!done) { done = true; resolve() } }
      proc.once('close', finish)
      killProcTree(proc.pid)
      setTimeout(() => { killProcTree(proc.pid); finish() }, 2000)
    })
  }
  broadcastState()
}

async function ensureBackendFor(projectPath) {
  ensureBackendAssets()
  const k = keyOf(projectPath)
  const existing = backends.get(k)
  if (existing && (existing.status === 'ready' || existing.status === 'starting')) {
    return existing
  }
  if (existing) await stopBackendFor(projectPath)
  if (!fs.existsSync(projectPath)) fs.mkdirSync(projectPath, { recursive: true })

  const port = await getFreePort()
  const entry = {
    project: projectPath, proc: null, port, status: 'starting', logs: [], startedAt: Date.now(),
  }
  backends.set(k, entry)
  broadcastState()

  const pyExe = resolvePythonExe()
  pushLog(entry, `[Main] 启动工作区后端: ${pyExe} --project ${projectPath} --port ${port}`)
  const proc = spawn(
    pyExe,
    [SUPERAGENT_SCRIPT, '--project', projectPath, '--serve', '--port', String(port)],
    {
      cwd: projectPath,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    }
  )
  entry.proc = proc

  proc.stdout.on('data', (d) => {
    for (const ln of String(d).split(/\r?\n/)) if (ln.trim()) pushLog(entry, ln)
  })
  proc.stderr.on('data', (d) => {
    for (const ln of String(d).split(/\r?\n/)) if (ln.trim()) pushLog(entry, '[stderr] ' + ln)
  })
  proc.on('exit', (code) => {
    pushLog(entry, `[Main] 后端进程退出 code=${code}`)
    if (!isQuitting && entry.proc === proc && backends.get(k) === entry) {
      entry.status = 'error'
      entry.port = null
      broadcastState()
    }
  })

  const deadline = Date.now() + 40000
  while (Date.now() < deadline) {
    if (backends.get(k) !== entry || entry.proc !== proc) return entry
    if (await checkHealth(port)) {
      entry.status = 'ready'
      broadcastState()
      return entry
    }
    await new Promise((r) => setTimeout(r, 300))
  }
  if (backends.get(k) === entry) {
    entry.status = 'error'
    pushLog(entry, '[Main] 后端启动超时（40秒）')
    broadcastState()
  }
  return entry
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1380,
    height: 900,
    minWidth: 1060,
    minHeight: 700,
    title: 'SuperCodex',
    icon: path.join(__dirname, '..', 'assets', 'icon.ico'),
    backgroundColor: '#181818',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  })

  mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html'))

  const idx = process.argv.indexOf('--screenshot')
  if (idx >= 0 && process.argv[idx + 1]) {
    const outPath = process.argv[idx + 1]
    const delayIdx = process.argv.indexOf('--delay')
    const delay = delayIdx >= 0 && process.argv[delayIdx + 1] ? parseInt(process.argv[delayIdx + 1], 10) : 9000
    setTimeout(async () => {
      try {
        if (process.argv.includes('--open-picker')) {
          await mainWindow.webContents.executeJavaScript("document.querySelectorAll('.mp-trigger')[0] && document.querySelectorAll('.mp-trigger')[0].click()")
          await new Promise((r) => setTimeout(r, 400))
        }
        const img = await mainWindow.webContents.capturePage()
        fs.writeFileSync(outPath, img.toPNG())
        console.log('SCREENSHOT_SAVED ' + outPath)
      } catch (e) {
        console.error('SCREENSHOT_ERR', e)
      }
    }, delay)
  }
}

app.whenReady().then(() => {
  // 允许本应用内语音识别使用麦克风（仅对 media 权限放行）
  session.defaultSession.setPermissionRequestHandler((_wc, permission, callback) => {
    callback(permission === 'media')
  })

  ipcMain.handle('pick-files', async () => {
    const res = await dialog.showOpenDialog(mainWindow, { properties: ['openFile', 'multiSelections'] })
    return res.canceled ? [] : res.filePaths
  })

  // Windows Explorer misparses /select when the legacy route quotes the whole argument.
  ipcMain.handle('reveal-spaced-file', (_event, file) => {
    if (typeof file !== 'string' || !path.isAbsolute(file) || !fs.existsSync(file)) return false
    shell.showItemInFolder(file)
    return true
  })

  ipcMain.handle('show-system-notify', (_event, { title, body }) => {
    const { Notification } = require('electron')
    if (!mainWindow || mainWindow.isDestroyed() || mainWindow.isFocused() || !Notification.isSupported()) return false
    if (process.platform === 'win32' && !app.isPackaged) app.setAppUserModelId(process.execPath)
    const notice = new Notification({ title: String(title).slice(0, 90), body: String(body).slice(0, 200) })
    notice.on('click', () => {
      if (!mainWindow || mainWindow.isDestroyed()) return
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    })
    return new Promise(resolve => {
      const timeout = setTimeout(() => resolve(false), 5000)
      notice.once('show', () => { clearTimeout(timeout); resolve(true) })
      notice.once('failed', (_event, reason) => {
        clearTimeout(timeout)
        console.warn('Desktop notification unavailable:', reason)
        resolve(false)
      })
      notice.show()
    })
  })

  // Windows 原生语音听写：聚焦窗口并发送 Win+H（用户说话后文字直接输入到焦点输入框）
  ipcMain.handle('open-external-url', async (_e, url) => {
    const s = String(url || '')
    if (/^https?:\/\//i.test(s)) await shell.openExternal(s)
    return { ok: true }
  })

  ipcMain.handle('start-system-dictation', async () => {
    try {
      if (mainWindow && !mainWindow.isDestroyed()) mainWindow.focus()
      const ps = `
$code = @"
using System;
using System.Runtime.InteropServices;
public class KeySender {
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  public static void WinH() {
    const byte VK_LWIN = 0x5B, H = 0x48;
    const uint KEYEVENTF_KEYUP = 0x0002;
    keybd_event(VK_LWIN, 0, 0, UIntPtr.Zero);
    keybd_event(H, 0, 0, UIntPtr.Zero);
    keybd_event(H, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
  }
}
"@
Add-Type -TypeDefinition $code
Start-Sleep -Milliseconds 150
[KeySender]::WinH()
`
      spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', ps], { windowsHide: true })
      return { ok: true }
    } catch (e) {
      return { ok: false, error: String(e) }
    }
  })

  ensureBackendAssets()
  settingsPath = path.join(app.getPath('userData'), 'supercodex-settings.json')
  loadSettings()
  if (savedCodexPath && fs.existsSync(savedCodexPath)) process.env.SUPERAGENT_CODEX_EXE = savedCodexPath

  // 首次启动初始化向导
  const sendSetupLog = (line) => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('setup-log', line)
  }
  ipcMain.handle('setup-status', () => ({ ok: true, setupDone }))
  ipcMain.handle('setup-detect', () => {
    try {
      const info = setup.detectAll({ pythonPath: savedPythonPath, codexPath: savedCodexPath })
      return { ok: true, ...info }
    } catch (e) {
      return { ok: false, error: e.message }
    }
  })
  ipcMain.handle('setup-install', async (_e, target) => {
    try {
      return await setup.installTool(target, sendSetupLog)
    } catch (e) {
      return { ok: false, error: e.message }
    }
  })
  ipcMain.handle('setup-save-provider', (_e, payload) => {
    try {
      const config = setup.saveProviderConfig(payload || {})
      return { ok: true, config }
    } catch (e) {
      return { ok: false, error: e.message }
    }
  })
  ipcMain.handle('setup-use-existing', () => {
    try {
      const cfg = setup.detectCodexConfig()
      if (!cfg.configured) return { ok: false, error: '未检测到完整的 Codex 配置（模型 / 服务商 / 密钥）' }
      const r = setup.applyExistingConfig()
      return { ok: true, config: r.config }
    } catch (e) {
      return { ok: false, error: e.message }
    }
  })
  ipcMain.handle('setup-complete', async (_e, payload = {}) => {
    try {
      if (payload.pythonPath && fs.existsSync(payload.pythonPath)) {
        savedPythonPath = payload.pythonPath
        pythonExe = payload.pythonPath
      }
      if (payload.codexPath && fs.existsSync(payload.codexPath)) {
        savedCodexPath = payload.codexPath
        process.env.SUPERAGENT_CODEX_EXE = payload.codexPath
      }
      if (payload.mode === 'existing') setup.applyExistingConfig()
      ensureBackendAssets()
      const entry = await ensureBackendFor(activeProject)
      if (!entry || entry.status !== 'ready') {
        return {
          ok: false,
          error: '后端未能通过健康检查',
          logs: ((entry && entry.logs) || []).slice(-30).join('\n') || '后端启动失败',
        }
      }
      setupDone = true
      saveSettings()
      return { ok: true, port: entry.port }
    } catch (e) {
      return { ok: false, error: e.message }
    }
  })

  ipcMain.handle('get-workspaces', () => buildWorkspacesPayload())
  ipcMain.handle('add-workspace', async () => {
    if (standalone) { await standalone.stop(); standalone = null }
    const res = await dialog.showOpenDialog(mainWindow, {
      title: '添加一个项目到工作区',
      defaultPath: activeProject || os.homedir(),
      properties: ['openDirectory', 'createDirectory'],
    })
    if (res.canceled || !res.filePaths.length) return buildWorkspacesPayload()
    const chosen = path.resolve(res.filePaths[0])
    if (!workspaces.some((p) => keyOf(p) === keyOf(chosen))) {
      workspaces.push(chosen)
    }
    activeProject = chosen
    saveSettings()
    ensureBackendFor(chosen)
    return buildWorkspacesPayload()
  })
  ipcMain.handle('select-workspace', async (_e, projectPath) => {
    if (standalone) { await standalone.stop(); standalone = null }
    if (projectPath && fs.existsSync(projectPath)) {
      activeProject = path.resolve(projectPath)
      saveSettings()
      ensureBackendFor(activeProject) // 若未启动则拉起，已在运行的直接复用（后台继续干活）
    }
    return buildWorkspacesPayload()
  })
  ipcMain.handle('remove-workspace', async (_e, projectPath) => {
    const target = path.resolve(projectPath)
    await stopBackendFor(target)
    workspaces = workspaces.filter((p) => keyOf(p) !== keyOf(target))
    if (keyOf(activeProject) === keyOf(target)) {
      if (!workspaces.length) workspaces = [getDefaultWorkspace()]
      activeProject = workspaces[0]
      ensureBackendFor(activeProject)
    }
    saveSettings()
    return buildWorkspacesPayload()
  })
  ipcMain.handle('restart-workspace', async (_e, projectPath) => {
    const target = path.resolve(projectPath || activeProject)
    await stopBackendFor(target)
    await ensureBackendFor(target)
    return buildWorkspacesPayload()
  })
  ipcMain.handle('open-folder', async (_e, projectPath) => {
    await shell.openPath(path.resolve(projectPath))
  })
  // 独立对话模式（不在项目中工作）：不启动 SuperAgent 后端，直连 Codex app-server 单模型聊天
  let standalone = null
  const getStandalone = () => {
    if (!standalone) {
      standalone = new StandaloneChat((ev) => {
        if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('chat-event', ev)
      })
    }
    return standalone
  }
  ipcMain.handle('chat-start', async () => {
    try { return await getStandalone().start() }
    catch (e) { return { ok: false, error: e.message } }
  })
  ipcMain.handle('chat-send', async (_e, { text, model, effort }) => {
    try { await getStandalone().sendText(text, model, effort); return { ok: true } }
    catch (e) { return { ok: false, error: e.message } }
  })
  ipcMain.handle('chat-stop', async () => {
    if (standalone) await standalone.stop()
    return { ok: true }
  })
  ipcMain.on('chat-exit', async () => {
    if (standalone) await standalone.stop()
    standalone = null
  })
  // 进入任何工作区时退出独立对话会话
  const origSelect = ipcMain.handle
  app.on('before-quit', () => { if (standalone) standalone.stop() })

  ipcMain.handle('quit-app', () => {
    app.quit()
  })

  createWindow()
  if (setupDone) ensureBackendFor(activeProject)

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
  })
})

app.on('before-quit', () => {
  isQuitting = true
  for (const entry of backends.values()) {
    if (entry.proc && entry.proc.pid) killProcTree(entry.proc.pid)
  }
})

app.on('window-all-closed', () => {
  app.quit()
})
