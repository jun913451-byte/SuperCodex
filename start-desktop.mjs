import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const require = createRequire(import.meta.url)
const electronExe = require('electron')

// 清除从其他 Electron 宿主（如 DSH）继承来的运行模式变量，确保以桌面窗口启动
delete process.env.ELECTRON_RUN_AS_NODE

// 先构建最新前端
await new Promise((resolve, reject) => {
  const b = spawn(process.execPath, [path.join(__dirname, 'node_modules', 'vite', 'bin', 'vite.js'), 'build'], {
    cwd: __dirname,
    stdio: 'inherit',
    env: { ...process.env },
  })
  b.on('exit', (code) => (code === 0 ? resolve() : reject(new Error('Vite build failed: ' + code))))
})

const proc = spawn(electronExe, [__dirname], {
  cwd: __dirname,
  stdio: 'inherit',
  env: { ...process.env },
})

proc.on('exit', (code) => process.exit(code || 0))
