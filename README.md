<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/icon.png" alt="SuperCodex Logo" width="108" />
</p>

<h1 align="center">SuperCodex</h1>

<p align="center">
  <strong>给 Codex 补上 SuperAgent 编排能力的本地 AI 编程工作台 —— 单一长期主会话统筹，多工人在隔离分支并行写代码，模仿 Codex 的操作习惯，无需另开 Codex</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-4F6BED" alt="Version" />
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-181717?logo=windows&logoColor=white" alt="Windows" />
  <img src="https://img.shields.io/badge/Electron-35.1-47848F?logo=electron&logoColor=white" alt="Electron" />
  <img src="https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white" alt="React" />
  <img src="https://img.shields.io/badge/Python-%E2%89%A5%203.10-3776AB?logo=python&logoColor=white" alt="Python" />
</p>

<p align="center">
  <a href="#-定位">定位</a> ·
  <a href="#-亮点">亮点</a> ·
  <a href="#-快速开始">快速开始</a> ·
  <a href="#-两种工作模式">两种工作模式</a> ·
  <a href="#-界面预览">界面预览</a> ·
  <a href="#-结构">结构</a> ·
  <a href="#-开发与打包">开发与打包</a> ·
  <a href="#-faq">FAQ</a>
</p>

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-main.png" alt="SuperCodex 主界面" width="100%" />
</p>

---

## 🎯 定位

**The harness of the harness。** Codex 提供了可靠的底层 Agent（`app-server` 的会话、工具、模型与沙箱），但没有把 SuperAgent 那一层多工人编排做成开箱即用的完整形态。SuperCodex 补齐这一层：后端通过 JSON-RPC 驱动本机 Codex `app-server`，前端提供属于这一层的桌面工作台。**装好后不需要另外开 Codex 客户端或终端，一个窗口完成所有操作。**

与 DSH 内置 SuperAgent 原型有意不同的取舍：

| DSH 原型 | SuperCodex | 原因 |
| --- | --- | --- |
| Ticket / Assignment + Review 人工卡位 | 内部记录、交付直接对话汇报；合并前提供非阻塞 Diff 查看 | 不让人工点通过卡住对话流 |
| 多会话列表 /「新会话」 | 每项目唯一长期主会话 Astra | 保持项目上下文连续，不管理会话堆 |
| 权限选择器 / 审批弹窗 | 默认 `full access` + 无人值守 | 避免误点降权导致工人写不了文件 |
| 内置终端、提交图、插件生态 | `任务 / 文件 / Git` 三页签 + 预览/编辑/搜索/右键菜单 + 只读 Diff | 先把高频的看结果/看文件/看变更做扎实 |
| 跨会话 `@` 引用、多模态图片输入 | 文件以本地绝对路径文本引用随消息发给模型 | 兼容现有文本协议，模型与工人本身能读本地文件 |
| 直连中转站拉全量模型 | 严格只读 Codex 配置目录注册的模型 | 未注册模型在 `app-server` 中跑不通 |

## ✨ 亮点

- 🧠 **长期主会话 Astra**：只读统筹，把写代码、改文件、跑测试派给最多 **4 个隔离 Git worktree 工人**，自己不直接修改项目文件。
- 🚦 **Queue / Steer**：普通输入持久化 FIFO 排队、重启不丢；紧急纠偏走 Codex 原生 `turn/steer` 插入当前轮。
- 🗂️ **多工作区后台并存**：切去别的项目查看时，原项目的主会话与工人继续在后台跑；关窗自动清理全部进程树。
- 🎛️ **router / worker 独立配置**：模型与推理等级各自选择、持久化保存，读 Codex 模型目录。
- 💬 **Codex 式选区批注与工作台**：圈选回复文字写评论（`N 条注释` 胶囊）；聊天文件链接左键预览、`Ctrl+左键` 默认应用打开；多标签预览、就地编辑、文件内 `Ctrl+F` 搜索、文件树多选与右键菜单、合并前 Diff。
- 🎙️ **语音与系统通知**：语音识别（网络受限自动回退 Windows 听写），后台任务完成或需要注意时弹 Windows 系统通知。

## 📦 快速开始

### 安装版（推荐）

从 [v0.1.0 Release](https://github.com/jun913451-byte/SuperCodex/releases/tag/v0.1.0) 下载任一 Windows x64 可执行文件，双击即用：

| 文件 | 说明 |
| --- | --- |
| `SuperCodex.Setup.0.1.0.exe` | 安装版：向导安装、桌面/开始菜单快捷方式、可卸载，可在 Windows 搜索中直接搜到「SuperCodex」 |
| `SuperCodex.Portable.0.1.0.exe` | 便携版：免安装，双击直接运行 |

> **首次启动初始化向导**：第一次打开应用会进入四步向导——① 欢迎说明；② 运行环境检测（自动探测 **Python 3.10+**、**Codex CLI**、Node.js/npm，缺失时可一键用 winget / npm 安装）；③ 模型服务配置（沿用本机已有的 Codex `config.toml` + `.env`，或填写自己的 Base URL、API Key 与模型名，写入 `~/.codex/`）；④ 初始化后端（把内置 schema 与默认配置补到 `~/.superagent/`，只补缺、不覆盖已有配置，并启动当前工作区的 Python 后端做 `/api/health` 健康检查）。完成后记录 `setupDone`，之后启动直接进入工作台。

### 源码启动

```powershell
cd C:\Users\Admin\SuperCodex
pnpm install
node start-desktop.mjs        # 或双击 启动桌面版.cmd，自动构建并启动
```

后端也可独立作为终端 CLI 使用：`python backend/superagent.py --project <目录>`（加 `--serve` 启动 HTTP 服务，`--self-test` 本地自检）。

## 🧭 两种工作模式

点左侧栏 **`＋`** 会进入**全屏居中启动页**（仿 DSH 新建会话）：标题居中、大输入框放在页面中间，输入框上方是一个下拉选择器——

- 下拉第一项 **`不在项目中工作（非superagent 仅单模型对话）`**：选中后即为**独立对话**——不启动 SuperAgent、不绑定项目目录，直连 Codex `app-server`，只有一个模型可选，纯聊天。
- 选中下方某个已有项目（或点「添加工作区…」）：在输入框写好需求回车，直接进入该项目的 **SuperAgent 编排**（主会话 + 工人 + 工作台）。

## 🖥️ 界面预览

左侧工作区栏与顶栏左右按钮均可折叠；对话气泡直接呈现内容，无冗余身份标注；提示条居中偏下显示。

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-preview.png" alt="多标签文件预览" width="100%" />
</p>

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-worker.png" alt="工人详情" width="100%" />
</p>

## 🏗️ 结构

```text
SuperCodex/
├── backend/            # 内置 SuperAgent 后端（随安装包分发，无需外部 ~/.superagent）
│   ├── superagent.py   # 核心调度、队列、Steer、工人、看门狗、合并闸门、CLI
│   ├── gui_api.py      # 本地 HTTP API（状态/消息/队列/文件/Git）
│   └── *.py, *.json    # store / outbox / policy_gate / bg_jobs / skill_manager / schema
├── electron/
│   ├── main.cjs        # 多工作区后端生命周期、窗口、系统 IPC、向导 IPC
│   ├── setup.cjs       # 首次启动向导：环境检测、依赖安装、模型服务配置、配置写入
│   ├── chat.cjs        # 独立对话模式的 Codex app-server stdio 客户端
│   └── preload.cjs     # window.saDesktop 安全桥接
├── src/                # React 19 前端（App / Onboarding / Workbench / FilePreview / Workers / Tool）
├── assets/             # 应用图标与文档截图
├── electron-builder.yml
└── 启动桌面版.cmd
```

数据在**项目目录**的 `.superagent/state.sqlite`，全局配置在 `~/.superagent/config.json`。

## 🛠️ 开发与打包

- 构建前端（不要用 `pnpm build`，须显式在工程目录执行）：
  ```powershell
  node node_modules\vite\bin\vite.js build
  ```
- 打包 Windows 安装版与便携版：
  ```powershell
  Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
  $env:ELECTRON_BUILDER_BINARIES_MIRROR = "https://npmmirror.com/mirrors/electron-builder-binaries/"
  .\node_modules\.bin\electron-builder.cmd --win --x64 --publish never
  ```
  产物在 `release/`。主进程与后端均不使用 `node_modules`，单个 exe 约 84 MB（主要是 Electron 运行时）。
- 样式分层：基础主题在 `src/styles.css`，扩展组件样式在 `src/extra-features.css` 与 `src/ui-refactor.css`，按引入顺序覆盖。
- 所有 `<ReactMarkdown>` 均保留 `urlTransform={passthroughUrl}`，否则 Windows 盘符路径 `C:/...` 会被误判为协议导致链接失效；链接点击回调必须 `e.preventDefault()` 防止窗口重载。

## ❓ FAQ

<details>
<summary>启动时报 <code>Cannot read properties of undefined (reading 'whenReady')</code></summary>

当前终端继承了其它 Electron 宿主注入的 `ELECTRON_RUN_AS_NODE=1`。双击 `启动桌面版.cmd` 或执行 `node start-desktop.mjs` 会自动清除；手动启动前请执行 `Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue`。

</details>

<details>
<summary><code>Ctrl + 左键</code> 打开 Markdown 时 Typora / VS Code 一闪而过</summary>

这类编辑器也是 Electron 应用，环境变量带 `ELECTRON_RUN_AS_NODE` 会静默退出。后端启动外部程序时已统一剔除该变量，并对 `.md` 直接定位 `Typora.exe` / `bin\typora.exe`，绕开部分机器注册表误指向无 `.exe` 脚本的问题。

</details>

<details>
<summary>改了 <code>backend/*.py</code> 后界面里没生效</summary>

每个项目的 Python 后端由 Electron 拉起后常驻内存。改完后端可在左侧项目 `⋯` 菜单点「重启该项目后端」，或重启整个窗口。

</details>

---

本项目暂未声明开源许可证（保留所有权利），供个人学习与本地使用；依赖的 Electron、React、Vite 与 Codex 遵循各自许可与条款。
