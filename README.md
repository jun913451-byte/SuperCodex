<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/icon.png" alt="SuperCodex Logo" width="116" />
</p>

<h1 align="center">SuperCodex</h1>

<p align="center">
  <strong>给 Codex 补上 SuperAgent 编排能力的本地 AI 编程工作台 —— 单一长期主会话统筹，多工人在隔离分支并行写代码，无需另开 Codex</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-4F6BED" alt="Version" />
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-181717?logo=windows&logoColor=white" alt="Platform" />
  <img src="https://img.shields.io/badge/Electron-35.1-47848F?logo=electron&logoColor=white" alt="Electron" />
  <img src="https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white" alt="React" />
  <img src="https://img.shields.io/badge/Python-%E2%89%A5%203.10-3776AB?logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/Backend-Codex%20app--server-000000?logo=openai&logoColor=white" alt="Codex app-server" />
</p>

<p align="center">
  <a href="#-简介">简介</a> ·
  <a href="#-定位与边界">定位与边界</a> ·
  <a href="#-核心亮点">核心亮点</a> ·
  <a href="#-快速开始">快速开始</a> ·
  <a href="#-交互模型">交互模型</a> ·
  <a href="#-界面与工作台">界面与工作台</a> ·
  <a href="#-快捷键与命令">快捷键与命令</a> ·
  <a href="#-架构设计">架构设计</a> ·
  <a href="#-http-api-参考">HTTP API</a> ·
  <a href="#-常见问题-faq">FAQ</a>
</p>

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-main.png" alt="SuperCodex 主界面" width="100%" />
</p>

<hr />

## ✨ 简介

> 把需求交给一个持续记得项目脉络的负责人，让它把写代码、改文件、跑测试拆给隔离分支里的工人去执行。

**SuperCodex** 是一个运行在本地桌面端的 AI 编程 Agent 工作台。它不走“一问一答用完即走”的多会话堆叠路线，而是采用 **单一长期主会话 + 后台并行工人** 的协作模型。项目整体由两部分组成：

- **桌面工作台（本仓库，`Electron + React 19 + Vite`）**
  负责多工作区进程管理、实时对话流、多标签文件预览与内嵌编辑、合并前 Diff 查看、选区批注、语音输入等交互。前端直接请求本地 Python HTTP 接口，低延迟、无额外转发层。
- **SuperAgent 后端引擎（`C:\Users\Admin\.superagent\superagent.py`）**
  通过 JSON-RPC 驱动 Codex `app-server` 会话。主会话 **Astra** 只读统筹（不直接修改项目文件），按需向最多 **4 个独立 Git worktree 工人** 派发或追加任务，内置持久化 FIFO 队列、`turn/steer` 原生插话、看门狗防卡死、合并前闸门与 Outbox 对话汇报。

---

## 🎯 定位与边界

> **The harness of the harness** —— 给 Codex 套上一层它自己没有做完整的 SuperAgent 编排层。

### 为什么做这个项目

Codex 本身提供了可靠的底层 Agent 能力（`app-server` 的会话、工具调用、模型与推理强度、沙箱与审批策略），但它并没有把 **SuperAgent 那一套多工人编排** 做成开箱即用的完整形态：没有「一个长期主负责人 + 严格 FIFO 队列 + 原生插话 + 多工人 Git worktree 并行 + 看门狗 + 合并闸门 + 对话式交付」这一整层。

SuperCodex 做的正是**补齐这一层**：后端通过 JSON-RPC 直接驱动本机的 Codex `app-server`，前端提供属于这一层的桌面工作台。因此：

- **不需要额外打开 Codex**：只要本机装好 Codex CLI 并配置好模型，所有使用都在 SuperCodex 一个窗口里完成——不需要同时开 Codex 终端、Codex 桌面版或 DSH；
- 底层推理与工具执行仍由 Codex 完成，SuperCodex 不重复造模型运行时，只负责调度、交互与工作台。

### 复原了哪些 Codex 的操作

在交互与协议层面，尽可能沿用 Codex 的原生操作习惯：

- **原生会话协议**：`turn/start`（带 `model`、`effort`、`sandboxPolicy`、`approvalPolicy`）、`turn/steer`、`turn/interrupt` 与持久化 `thread` 会话；
- **模型与推理强度**：`router`（主会话）与 `worker`（工人）各自独立选择模型与思考强度，配置写回本地并沿用 Codex 模型目录；
- **桌面操作习惯**：`Enter` 排队发送、`Ctrl + Enter` 插话纠偏、`/` 技能菜单、选中助手回复文字做批注、聊天文件链接左键预览 / `Ctrl + 左键` 用系统默认应用打开、多标签文件预览与编辑、文件树多选与右键菜单、`Ctrl + F` 文件内查找、Git 变更列表与合并前 Diff。

### 没有复现 DSH SuperAgent 原型的部分，以及实现方式与原因

本项目**不是 DSH 内置 SuperAgent 的逐项克隆**。以下是有意与 DSH 原型不同、或暂未复现的部分，以及背后的取舍：

| DSH SuperAgent 原型 | 本项目的实现 | 不同 / 未复现的原因 |
| --- | --- | --- |
| **Ticket / Assignment 工单状态机 + Review 人工卡位验收** | Ticket / Assignment 仅作后台内部记录，交付直接走 Outbox 对话汇报（`review_required = False`）；合并前提供**非阻塞 Diff 查看**与合并闸门（禁改 `.git`、行数上限、可选测试命令） | 避免“人工点通过之前 Astra 停摆”的阻塞体验，让对话流保持连续；把审阅权交给用户，但不卡住后续任务 |
| **多会话切换 / 侧栏会话列表 /「新会话」** | 每个项目**唯一一个长期主会话 Astra**，左栏只列项目工作区 | 目标是让主会话持续累积项目脉络，而不是让用户管理一堆会话；因此不提供多开主会话 |
| **权限状态选择器、审批确认弹窗、桌面菜单栏** | 默认 `full access` + `unattended: True` 无人值守，隐藏菜单栏，无权限下拉 | 减少误点降权导致工人写不了文件的排查成本；审批与提问由后端自动应答，界面收敛到核心工作流 |
| **内置终端、Git 提交图、完整 IDE 式侧栏、插件体系** | 右侧只做 `任务 / 文件 / Git` 三个工作台页签 + 文件预览/内嵌编辑/搜索/右键菜单 + 只读 Git 状态与 Diff | 优先把“看结果、看文件、看变更、合并”这条高频路径做扎实，不引入终端与提交图等重型组件 |
| **跨会话 `@` 引用、`.cluepack` 资料包、多模态图片输入** | 附件以「本地文件绝对路径引用」拼入消息文本（`@路径` / `【附带材料文件】`），不把图片字节送进多模态协议 | 保持与现有 `/api/send` 文本协议兼容；模型与工人本身具备读本地文件的能力，无需改动底层多模态传输 |
| **跨工单经验记忆** | `memory_store.py` 已实现但默认 `memory_enabled = False`（在主配置中可开启） | 一期优先保证队列、插话与并行调度的稳定性；主会话本身仍保留长期上下文记忆 |
| **侧栏独立「最近项目」区、通知中心、直方图面板** | 左栏单一项目列表自带相对时间与 📌 置顶；任务完成 / 需要注意时通过 **Windows 系统通知**提醒，不做独立通知列表 | 避免与左侧工作区栏、对话里的交付卡片重复；系统通知在切去别的窗口时更实用 |
| **直连中转站拉取全量模型列表** | 模型下拉**只读 Codex 配置目录**（`relay-models.json` / `model/list`）中注册的模型 | 未注册到 Codex 模型目录的模型无法在 `app-server` 中正常跑通，与其列出点不动的模型，不如严格以配置为准 |
| **Electron 主进程转发所有后端请求** | 前端直接 `fetch` 本地 Python HTTP 接口，主进程只管多工作区后端生命周期与系统 IPC | 少一层转发、延迟更低；每个项目独立端口并存，切项目后台继续跑 |

> 除此之外，CLI 侧只保留 9 条极简命令（`/help`、`/queue`、`/steer`、`/workers`、`/stop`、`/merge`、`/model`、`/skill`、`/quit`），旧版管理命令已收敛到后台自动处理。

---

## 🚀 核心亮点

- 🧠 **单一长期主会话（Astra）** —— 每个项目只有一个主会话，持续累积项目上下文；不裂变主会话、不需要手动挑选历史会话。
- 🚦 **Queue 排队 + Steer 插话双模输入** —— 普通回车进入严格 FIFO 队列按顺序执行、重启不丢；紧急纠偏使用 `Steer` 原生插入当前思考轮次。
- 👷 **多工人隔离并行开发** —— 写代码的任务分派给独立 Git worktree 中的工人执行，互不污染工作区；支持继续指派、单工人停止与合并回主分支。
- 🗂️ **多工作区后台并存** —— 同时添加多个项目目录，切去别的项目查看时，原项目的主会话和工人**继续在后台跑**；关窗时自动清理全部后端进程树。
- 🎛️ **模型与推理强度独立调节** —— `router`（主会话）和 `worker`（工人）各自绑定模型与思考强度，读 Codex 模型目录、互不串扰。
- 💬 **原生选区批注** —— 圈选 Astra 回复中的任意文字即可针对它写评论，以「`N 条注释`」胶囊收纳，发送时连同原文与批注意见结构化交给模型。
- 🗃️ **全能右侧工作台** —— 聊天里的文件链接左键直通预览、`Ctrl + 左键` 调系统默认程序打开；多标签、就地编辑保存、文件内搜索、文件树多选与右键菜单。
- 🎙️ **语音输入** —— 支持麦克风实时语音识别，网络受限时自动回退调用 Windows 系统听写（`Win + H`），离线也能输入中文。

### 功能一览

| 模块 | 能力 |
| --- | --- |
| **对话与队列** | 严格 FIFO 持久化队列、队列条编辑/删除/立即插话、`Steer` 原生插话、全停不打断退出、交付结果直接对话汇报 |
| **工人协作** | 最多 4 个并行 worktree 工人、实时工具活动流、工人详情面板、单工人停止、合并代码、非阻塞合并前 Diff 查看 |
| **文件预览** | 聊天链接点击预览、行内路径点击预览、多标签页（保留草稿与滚动位置）、左边缘拖拽调宽、最大化铺满、预览内搜索（`Ctrl + F`）、预览历史前进/后退 |
| **文件与 Git 管理** | 侧栏文件树（普通左键打开 / `Ctrl` 多选 / `Shift` 连选）、丰富右键菜单（预览/打开/编辑器/复制路径/复制内容/@引用）、Git 分支与变更状态列表 |
| **模型与技能** | `router` / `worker` 独立模型与推理等级弹窗选择、输入 `/` 模糊搜索本地技能库挂载技能芯片、手敲 `/技能名 需求` 自动加载 |

---

## 📦 快速开始

### 环境要求

- **操作系统**：Windows 10 / 11（桌面端与进程管理针对 Windows 深度适配）
- **Node.js**：`>= 20`（推荐 Node 22+），包管理器推荐 `pnpm`（也兼容 `npm`）
- **Python**：`>= 3.10`（开发环境为 Python 3.13）
- **Codex 后端**：已安装 Codex CLI（含 `app-server`），并在 `~/.codex/config.toml` 中完成模型与鉴权配置（支持 OpenAI 官方登录或自定义中转 `model_provider` / `model_catalog_json`）

> **当前路径约定**
> 后端脚本默认位于 **`C:\Users\Admin\.superagent\superagent.py`**；`electron/main.cjs` 按顺序查找 Python：`C:\Users\Admin\AppData\Local\Programs\Python\Python313\python.exe` → 系统 `PATH` 中的 `python`。
> 如果你的后端路径不同，修改 `electron/main.cjs` 顶部的 `SUPERAGENT_SCRIPT` 与 `PYTHON_CANDIDATES` 即可。

### 1. 直接下载安装包（推荐）

[v0.1.0 Release](https://github.com/jun913451-byte/SuperCodex/releases/tag/v0.1.0) 提供两个 Windows x64 可执行文件，双击即可运行：

| 文件 | 说明 |
| --- | --- |
| `SuperCodex.Setup.0.1.0.exe` | **安装版**：带安装向导，可自定义安装目录，自动创建桌面与开始菜单快捷方式，支持卸载 |
| `SuperCodex.Portable.0.1.0.exe` | **便携版**：免安装，双击直接启动，适合放在 U 盘或临时目录使用 |

> **运行前提（如实说明）**：安装包内是 Electron 桌面工作台，SuperAgent 后端引擎（`C:\Users\Admin\.superagent\superagent.py` 与 Python 3.10+）需要在同一台机器上另行部署。桌面端按 `electron/main.cjs` 顶部 `SUPERAGENT_SCRIPT` 与 `PYTHON_CANDIDATES` 的路径约定自动拉起后端；换机器部署时，请同步部署后端目录，并按实际路径修改这两处常量后重新打包。若直接从源码运行，也需满足下述开发要求。

### 2. 从源码安装依赖

仓库 `.npmrc` 已预置 npmmirror 镜像与 Electron 二进制镜像，国内可直接拉取：

```powershell
cd C:\Users\Admin\SuperCodex
pnpm install
```

<details>
<summary>如果提示 Electron 二进制未下载（构建脚本被拦截）</summary>

在工程根目录执行以下 PowerShell 命令，手动触发 Electron 自带的安装脚本补下二进制：

```powershell
$installer = Get-ChildItem ".\node_modules\.pnpm" -Filter "install.js" -Recurse |
  Where-Object { $_.FullName -like "*electron*\install.js" } | Select-Object -First 1
if ($installer) { node $installer.FullName }
```

</details>

### 3. 启动桌面应用（从源码，推荐）

**方式一：一键启动脚本（最省事）**

双击项目根目录下的 `启动桌面版.cmd`。它会自动清除 `ELECTRON_RUN_AS_NODE`、执行 `vite build` 并打开桌面窗口。

**方式二：命令行启动（自动构建最新前端）**

```powershell
node start-desktop.mjs
```

`start-desktop.mjs` 会先清除可能从其它 Electron 宿主（如 DSH、VS Code 终端）继承的 `ELECTRON_RUN_AS_NODE`，完成构建后再拉起 Electron 窗口。

### 4. 终端 CLI 模式（纯文本交互，无 GUI）

后端本身也是一个完整的终端客户端，支持脱离桌面软件独立运行：

```powershell
# 进入交互式终端（默认项目为当前目录）
python C:\Users\Admin\.superagent\superagent.py --project "D:\your-project"

# 指定项目并启动本地 HTTP 后端服务（供桌面端或第三方工具连接）
python C:\Users\Admin\.superagent\superagent.py --project "D:\your-project" --serve --port 8765

# 不调用模型、不花 Token 的本地自检
python C:\Users\Admin\.superagent\superagent.py --self-test
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--project <目录>` | 指定工作区项目目录（默认当前工作目录） |
| `--serve` | 启动 HTTP API 服务而不进入终端交互输入循环 |
| `--host` / `--port` | `--serve` 模式的监听地址与端口（默认 `127.0.0.1:8765`） |
| `--self-test` | 运行本地自检流程（不请求大模型） |

---

## 🧭 交互模型

理解这三条规则，就能用得又稳又快：

### 1. 普通发送 = 持久化 FIFO 排队（Queue）

- 按 **`Enter`** 发送，消息写入项目内的统一状态库（`.superagent/state.sqlite`），状态机为 `queued → running → done / cancelled / unavailable`。
- Astra 正在处理上一条需求时，新消息**不会打断它**，而是排队等待；一次只从队首取出一条处理。
- **重启恢复**：关掉窗口再打开，未处理完的队列会保留并继续调度。
- 输入框上方的排队条会显示待执行消息，支持 **取回编辑（`✎`）**、**删除（`🗑`）** 和 **立即插话发送（`↑`）**。

### 2. 紧急纠偏 = Steer 插话

- 按 **`Ctrl + Enter`**（或输入 `/steer <内容>`、点击排队条的 `↑`）触发 `Steer`：
  - **Astra 忙时**：通过 Codex 原生 `turn/steer` 直接把指令插进它当前正在进行的这一轮，立刻纠偏；
  - **Astra 空闲时**：跳过所有排队消息直接插队首，优先执行。
- 停止操作分两种：
  - **`/stop`（不带编号 / 忙碌时点红色停止按钮）**：打断 Astra 当前思考、停掉所有正在跑的工人和后台任务、清空排队队列，**但不退出软件、不丢历史记忆**；之后再发新需求可随时接着干。
  - **停止单个工人**：在右侧工人卡片或详情面板点「停止」，只停这一个工人，其它工人和主会话照常运行，该工人之后仍可继续接新任务。

### 3. 主会话统筹，工人写码，Diff 把关合并

- **Astra（主会话）**：默认只读权限，负责理解需求、拆任务、派工、根据工人汇报向你汇报最终结果，**不会自己直接改项目文件**。
- **工人（Worker）**：每个工人都在自己独立的 Git 工作目录和分支里写代码、跑测试；通过后台 `bg_run` / `bg_manage` 动态工具支持长耗时命令异步执行（超过数秒自动转后台，不卡死会话）。
- **合并与质量闸门**：
  - 工人在右侧「任务」面板完成后，可点「合并代码」将其改动合回主项目；
  - 合并前可先点 **「变更 (Diff)」** 查看具体增删行（红删绿增，含未跟踪新文件），**只看不卡流程**，不影响 Astra 继续回复；
  - 后端内置合并前检查闸门（`merge_gate_enabled`），默认禁止触碰 `.git`、单次合并默认最大增删行数 `500` 行，也支持配置合并前测试命令 `merge_test_command`。
- **交付直接对话汇报**：`review_required = False`，交付结果直接以对话汇报（📦 交付结果卡片）展示给你，无需逐条敲验收命令。

### 模型与推理强度独立设置

点击底部工具栏右侧的 **`router · 模型名 ▾`** 或 **`worker · 模型名 ▾`** 按钮，弹出两行菜单：

- **`模型 ›`**：悬停展开配置目录中的模型列表（严格读取 Codex `relay-models.json` / `model/list`，两个下拉各自完整显示所有配置内模型）。
- **`推理等级 ›`**：悬停展开思考强度档位（`Default`、`low`、`medium`、`high`、`xhigh` 等，读取模型支持的档位列表），`Default` 表示使用模型自带默认强度，其他档位在下一轮 `turn/start` 中通过 `effort` 参数下发并写回配置文件持久保存。

---

## 🖥️ 界面与工作台

### 左侧：工作区栏（支持顶栏左上角按钮折叠）

- 保持简洁的**单项目列表**：状态圆点、项目名、最近活动时间（如 `刚刚`、`2小时`）、📌 置顶与 `⋯` 操作菜单（切换、资源管理器打开、重启该项目后端、移除出列表）。
- **多项目并存**：点「`+ 添加项目目录`」添加新项目；切换项目时只为尚未运行的项目拉起后端，已运行的项目后端继续驻留后台。
- 列表支持右上角 🔍 搜索项目名、＋ 添加项目；工作区与当前选中项目持久化保存在系统用户数据目录的 `supercodex-settings.json` 中。

### 选中文字批注（`N 条注释`）

1. 用鼠标在 **Astra 的回复气泡** 里选中一段文字（选中自己的气泡不会弹按钮）；
2. 在选区上方点击 **`添加到对话`**；
3. 原位输入框填写可选评论（`添加可选评论...`），按 **`Enter` 或点右侧白圆勾** 确认（`Esc` 取消）；
4. 输入框上方收起为一个紧凑胶囊 **`💬 N 条注释 ×`**：
   - **鼠标悬停**：弹出所选文本详情卡，每条显示 `序号。所选文本`，右上角支持 **`✎` 编辑评论** 与 **`🗑` 单条删除**；
   - **点胶囊右侧 `×`**：一键清空全部批注。
5. 发送消息时，模型会收到「原文引用 + 你的逐条批注评论 + 你的补充消息」结构化文本，定向回应你的意见。

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-preview.png" alt="多标签文件预览工作台" width="100%" />
</p>

### 右侧：工作台与文件预览

右侧栏顶部包含 **`任务` / `文件` / `Git`** 三个页签；一旦点击聊天中的文件链接，立即切换为文件预览视图。

- **聊天链接直通预览**：
  - **左键点击** Markdown 链接或带文件扩展名的行内代码路径 → 直接在右侧预览（自动识别项目相对路径、绝对路径、`file://` 链接，找不到相对文件时还会在项目内按文件名查找）；
  - **`Ctrl + 左键`** 点击 → 直接用系统默认应用打开（`.md` 自动拉起 Typora，不受环境变量干扰）；
  - **右键链接**：弹出快捷菜单（预览、默认打开、资源管理器定位、编辑器打开、复制路径、添加到对话）。
- **多标签与预览管理**：多个文件并排为标签页，切换保留滚动位置与未保存草稿；标签栏提供 **`‹` `›` 预览历史前进/后退** 和 **最大化/还原** 按钮。
- **格式支持**：
  - Markdown 文档默认渲染标题、列表、表格与代码块，可用 `预览 | 源码` 切换；
  - 代码文件带左侧行号，支持自动换行开关，点 **`编辑`** 可就地修改并 **`Ctrl + S` 保存** 到磁盘；
  - 图片文件直接展示原图预览，点击可用系统看图工具打开。
- **文件内查找**：预览中按 **`Ctrl + F`** 打开搜索浮条，实时高亮匹配文本、显示 `当前/总数`、支持回车与上下按钮跳转，`Esc` 清除退出。
- **文件树与右键菜单（「文件」页签）**：
  - 普通左键：打开文件预览或展开/收起目录，并清除多选；
  - **`Ctrl + 左键`**：切换该行选中状态（不打开文件、不展开目录），底部出现批量「添加到对话」操作条；
  - **`Shift + 左键`**：按可见顺序区间连选；
  - **右键**：打开文件、在资源管理器中显示并选中、在编辑器打开（优先 VS Code，兜底记事本）、复制完整/相对路径、复制文件内容、`@路径` 插入输入框。所有文件接口均有项目目录沙箱校验（聊天预览另支持绝对路径解析）。

### 技能与语音

- **技能芯片**：在输入框敲 `/`（如 `/play`）弹出技能搜索菜单，支持 `↑ ↓` 选择、`Enter / Tab` 确认、`Esc` 关闭。选中后作为 `⚡ 技能名 ×` 芯片挂在输入框上方，随消息注入指令；也可以直接敲 `/playwright 帮我测一下登录流程` 发送，自动识别并加载同名技能。
- **语音转文字**：点输入框右下方麦克风图标开始/停止语音识别（说话时图标显示红色脉冲）。若浏览器在线语音识别网络不可用，会自动调用 Windows 原生听写工具条（`Win + H`），文字直接进入输入框。

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/jun913451-byte/SuperCodex@main/assets/screenshot-worker.png" alt="工人详情与实时活动" width="100%" />
</p>

---

## ⌨️ 快捷键与命令

### 桌面端快捷键

| 快捷键 | 作用 |
| --- | --- |
| `Enter` | 排队发送（Queue），写入 FIFO 队列 |
| `Ctrl + Enter` / `Cmd + Enter` | Steer 插话发送，立即纠偏或插队优先执行 |
| `Shift + Enter` | 换行 |
| `/`（输入框内） | 打开技能搜索菜单；`↑ ↓` 选择、`Enter` / `Tab` 确认、`Esc` 关闭 |
| `Ctrl + F` / `Cmd + F` | 在当前右侧文件预览中打开查找框 |
| `Enter`（查找框内） / `Shift + Enter` | 下一个匹配 / 上一个匹配 |
| `Ctrl + S` / `Cmd + S` | 在预览编辑模式下保存文件 |
| `Esc` | 依次关闭菜单、关闭查找条、退出预览最大化 |
| `左键` 文件链接 / 代码路径 | 在右侧预览该文件 |
| `Ctrl + 左键` / `Cmd + 左键` 文件链接 | 用系统默认应用打开该文件（`.md` 走 Typora） |

### 终端 CLI 命令（9 条极简命令）

| 命令 | 说明 |
| --- | --- |
| `/help` | 查看全部命令与使用说明 |
| `/queue` | 查看当前排队等待处理的提示词队列 |
| `/steer <内容>` | 立即插话引导 Astra（忙时插入当前轮，闲时插队首优先处理） |
| `/workers` | 查看工人状态：谁闲着、谁在忙、在干什么活、在哪个目录 |
| `/stop [编号]` | 不带编号：全停（打断 Astra、停所有工人与后台任务、清空队列，不退出）；带编号：只停该工人 |
| `/merge <编号>` | 将指定工人的代码合并回主项目 |
| `/model [router\|worker [<模型名>]]` | 查看或切换主会话 / 工人模型 |
| `/skill [off <名称>]` | 查看或加载技能；加 `off` 卸载指定技能 |
| `/quit` | 退出整个 SuperAgent 程序（同 `/exit`） |

> 终端中直接输入自然语言默认按 `queue` 排队发送；旧版管理命令若被手动输入，程序会提示相关管理已转为后台自动处理。

---

## 🏗️ 架构设计

### 运行架构

```text
┌────────────────────────────────────────────────────────────────────┐
│                     Electron 桌面应用 (本仓库)                      │
│                                                                    │
│  React 19 UI (src/App.jsx, Workbench, FilePreview, Workers)        │
│    │  定时轮询 /api/state · 增量拉取 /api/messages                  │
│    │  发送 POST /api/send (mode: queue | steer)                     │
│    ▼                         ▲                                     │
│  Electron 主进程 (main.cjs) ──┼────────────────────────────────┐    │
│    │ 多工作区 backends Map   │ 直接 fetch (CORS *)             │    │
│    │ 每项目分配独立空闲端口   │                                 │    │
│    │ 关闭窗口清理全部进程树   │                                 │    │
└────┼─────────────────────────┼─────────────────────────────────┼────┘
     │ spawn (windowsHide)     │ HTTP (127.0.0.1:<动态端口>)       │
     ▼                         ▼                                 │
┌────────────────────────────────────────────────────────────────────┐
│        Python SuperAgent 后端 (C:\Users\Admin\.superagent\)        │
│                                                                    │
│  gui_api.py (ThreadingHTTPServer) ──► superagent.py 核心协调循环    │
│                                        │                           │
│  ┌───────────────────┐  ┌──────────────┴──────────┐  ┌──────────┐ │
│  │ user_queue /      │  │ 主会话 Astra（只读统筹）│  │ Workers  │ │
│  │ user_inputs 状态机│  │ turn/start (model,      │  │ (最多4个)│ │
│  │ (.superagent/     │  │  effort, sandboxPolicy) │  │ worktree │ │
│  │  state.sqlite)    │  │ turn/steer · interrupt  │  │ 分支隔离 │ │
│  └───────────────────┘  └──────────┬──────────────┘  └────┬─────┘ │
│                                    │ JSON-RPC (stdio/WS)   │       │
│  store.py / policy_gate.py         ▼                      ▼       │
│  bg_jobs.py / memory_store.py   Codex app-server（模型推理与工具）  │
│  outbox.py（回执/交付/提醒可靠投递）                               │
└────────────────────────────────────────────────────────────────────┘
```

### 目录结构

**桌面工程（本仓库）**

```text
SuperCodex/
├── assets/                     # 应用图标 (icon.png / icon.ico) 与文档截图
├── dist/                       # Vite 构建产物（Electron 直接加载 dist/index.html）
├── electron/
│   ├── main.cjs                # 主进程：多工作区后端生命周期、窗口、系统通知/听写/对话框 IPC
│   └── preload.cjs             # contextBridge 暴露 window.saDesktop 安全桥接接口
├── public/
│   └── icon.png                # 界面左上角与 favicon 引用的图标
├── src/
│   ├── main.jsx                # React 入口（按序引入 styles.css 与 extra-features.css）
│   ├── App.jsx                 # 主界面状态、消息流、批注、技能、语音、链接拦截与右键菜单
│   ├── Workbench.jsx           # 右侧工作台容器：标签页 reducer、拖拽调宽、最大化与历史栈
│   ├── FilePreview.jsx         # 文件预览与编辑器、Markdown/代码视图、文件内搜索
│   ├── Workers.jsx             # 工人列表、工人详情视图与 Diff 弹窗渲染
│   ├── Tool.jsx                # 统一细线 SVG 图标按钮组件
│   ├── copyText.js             # 剪贴板复制辅助
│   ├── updates.js              # 消息/工人状态观察器（后台任务完成或需关注时触发系统通知）
│   ├── styles.css              # 全局主题变量与基础组件样式
│   └── extra-features.css      # 扩展工作台/预览/批注/文件树等增量样式
├── index.html                  # Vite HTML 入口
├── package.json                # 包配置与脚本
├── pnpm-workspace.yaml         # pnpm 工作区与构建白名单（electron、esbuild）
├── start-desktop.mjs           # 一键「清环境变量 + 构建 + 启动」脚本
└── 启动桌面版.cmd               # Windows 双击启动批处理
```

**后端核心模块（位于 `C:\Users\Admin\.superagent\`）**

| 文件 | 职责 |
| --- | --- |
| `superagent.py` | 核心入口与调度：主会话循环、FIFO 队列状态机、Steer 插话、工人生命周期、看门狗巡检、合并闸门、CLI 与 `--self-test` |
| `gui_api.py` | 本地 HTTP 服务封装，向桌面 GUI 提供状态、消息、队列、模型、技能、文件与 Git 接口 |
| `store.py` | 项目级统一 SQLite 持久化（`<项目>/.superagent/state.sqlite`），支持嵌套原子事务 |
| `outbox.py` | 出站消息队列（确认回执、交付结果、需要注意提醒），支持去重与可靠重试 |
| `policy_gate.py` | 执行策略与权限配置存储（`~/.superagent/policy.json`） |
| `bg_jobs.py` | 后台长命令管理（`bg_run` / `bg_manage` 动态工具支撑） |
| `skill_manager.py` | 扫描 `~/.agents/skills` 与 `~/.codex/skills`（含 `.system`，去重排序）供技能菜单与 CLI 加载 |
| `memory_store.py` | 跨工单经验记忆存储（默认 `memory_enabled: false` 关闭，可在配置中开启） |

配置文件默认位置：
- 全局配置：`~/.superagent/config.json`（含 `router_model`、`worker_model`、`router_effort`、`worker_effort`、看门狗与合并闸门阈值等）
- 模型目录：`~/.codex/relay-models.json`（可选，供模型下拉与推理强度列表读取）

---

## 🔌 HTTP API 参考

`--serve` 模式下后端默认监听 `127.0.0.1`，支持 CORS `*` 跨域访问，请求与响应均为 JSON。

### GET 接口

| 路径 | 参数 | 说明 |
| --- | --- | --- |
| `/api/health` | 无 | 健康检查（Electron 拉起后端后轮询此接口直到就绪） |
| `/api/state` | 无 | 获取项目路径、工人列表（含 `recent_activity`）、队列摘要、模型、技能、忙闲状态与思考强度 |
| `/api/messages` | `since_id`（可选） | 不传返回最近 50 条 Outbox 消息；传入返回 `id > since_id` 的增量消息 |
| `/api/skills` | 无 | 扫描并返回技能列表（名称、描述、来源、是否选中） |
| `/api/models` | 无 | 返回配置中的可用模型列表、当前 router/worker 模型及推理强度选项 |
| `/api/fs/list` | `path` | 列出指定目录下的子项（排除 `node_modules`、`.git` 等） |
| `/api/fs/read` | `path` | 读取文件文本内容（截断保护 200 KB，二进制文件提示不支持文本预览） |
| `/api/fs/resolve` | `path` | 解析链接路径（支持绝对路径、相对路径、`file://`、URL 编码及按文件名查找），返回元信息 |
| `/api/fs/raw` | `path` | 读取原始二进制流（用于图片预览） |
| `/api/git/status` | 无 | 返回是否为 Git 仓库、当前分支及未提交变更列表 |
| `/api/git/diff` | `worker_id` | 返回指定工人分支/工作目录的合并前 Unified Diff（含未跟踪文件，只读不改 index） |

### POST 接口

| 路径 | 请求体 | 说明 |
| --- | --- | --- |
| `/api/send` | `{ text, mode }` | 发送消息，`mode` 为 `"queue"`（默认排队）或 `"steer"`（立即插话） |
| `/api/queue/remove` | `{ id }` | 删除指定队列项并标记取消 |
| `/api/queue/edit` | `{ id, text }` | 修改队列中指定项的文本 |
| `/api/queue/steer` | `{ id }` | 将队列中指定项取出并立即走 Steer 发送 |
| `/api/stop` | `{ target }` | `target` 为空时全停并清空队列；传工人编号字符串时只停该工人 |
| `/api/merge` | `{ worker_id }` | 合并指定工人代码（经过合并闸门检查） |
| `/api/model` | `{ role, model }` | 设置 `router` 或 `worker` 模型并持久化到配置文件 |
| `/api/effort` | `{ role, effort }` | 设置 `router` 或 `worker` 的思考强度（`effort` 为空字符串恢复 `Default`） |
| `/api/sandbox` | `{ mode }` | 切换工人沙箱模式（`"web"`/`"workspace"` 为目录写沙箱，其余恢复全权限） |
| `/api/skills` | `{ action, target }` | 技能操作：`"add"` 加载、`"off"` 卸载、`"clear"` 清空已选 |
| `/api/fs/write` | `{ path, content }` | 保存文本文件内容（最大 1 MB） |
| `/api/fs/open` | `{ path }` | 用系统默认应用打开（`.md` 优先 Typora，自动清理 Electron 环境变量） |
| `/api/fs/reveal` | `{ path }` | 在 Windows 资源管理器中定位并选中该文件/目录 |
| `/api/fs/editor` | `{ path }` | 在代码编辑器中打开（优先 VS Code，回退记事本） |
| `/api/quit` | `{}` | 请求后端安全退出并释放资源 |

---

## ❓ 常见问题 FAQ

<details>
<summary>启动时报错 <code>Cannot read properties of undefined (reading 'whenReady')</code></summary>

**原因**：当前终端环境继承了其它 Electron 应用（如 DSH、VS Code）设置的 `ELECTRON_RUN_AS_NODE=1`，导致 Electron 退化为纯 Node.js 运行，没有加载内置 `electron` 模块。

**解决**：优先双击 `启动桌面版.cmd` 或执行 `node start-desktop.mjs`（两者都会自动清除该变量）。若在终端手动启动 `electron .`，请先执行：

```powershell
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
```

</details>

<details>
<summary><code>Ctrl + 左键</code> 打开 Markdown 时 Typora / VS Code 一闪而过没反应</summary>

**原因**：Typora、VS Code 等也是 Electron 应用，若启动它们时环境里带着 `ELECTRON_RUN_AS_NODE`，它们也会静默以纯 Node 方式退出。此外，部分机器上 Typora 注册表关联指向无 `.exe` 后缀的 `bin\typora` 脚本也会导致 `startfile` 静默失败。

**解决**：新版后端已统一在拉起外部程序时剔除 `ELECTRON_RUN_AS_NODE` 变量，并对 `.md` 文件直接定位 `Typora.exe` / `bin\typora.exe` 启动。若路径不在默认位置，可直接在预览面板点「在编辑器中打开」或「打开（默认程序）」菜单排查。

</details>

<details>
<summary>执行 <code>pnpm build</code> 报错，或者提示依赖安装脚本未运行</summary>

部分 pnpm 安全配置会拦截生命周期脚本。请直接使用 Node 调用本地 Vite 入口构建（务必在工程根目录执行）：

```powershell
node node_modules/vite/bin/vite.js build
```

</details>

<details>
<summary>修改了 <code>gui_api.py</code> 或后端 Python 代码后，界面里调用接口没变化</summary>

每个项目的 Python 后端由 Electron 在启动该工作区时拉起并常驻内存。修改 `gui_api.py` 后，需要在左侧工作区 `⋯` 菜单点击 **「重启该项目后端」**，或重启整个桌面窗口，新代码才会被加载。

</details>

<details>
<summary>如何关闭跨工单经验记忆 / 配置合并前自动跑测试？</summary>

编辑全局配置文件 `~/.superagent/config.json`：

- `memory_enabled`：默认 `false`（关闭跨工单经验记忆），改为 `true` 可开启；主会话本身仍保留同一长期会话的上下文记忆。
- `merge_test_command`：例如填 `"npm test"` 或 `"pytest -q"`，工人代码合并前会自动执行该命令，失败则拦截合并。
- `max_workers`：默认最多 `4` 个并行工人，可按机器性能调整。

</details>

---

## 🛠️ 开发与构建约定

- **构建产物**：桌面端加载的是 `dist/` 构建结果，不是 Vite 热更新开发服务器。修改 `src/` 后需重新运行 `node node_modules/vite/bin/vite.js build` 再启动（`start-desktop.mjs` 已自动包含构建步骤）。
- **样式分层**：全局主题变量与基础组件样式在 `src/styles.css`；批注、预览、工作台标签、Diff、文件树等扩展组件样式集中在 `src/extra-features.css`，并在 `src/main.jsx` 中后引入以正确覆盖基础样式。
- **Markdown 安全渲染注意**：所有渲染消息与预览的 `<ReactMarkdown>` 均带有 `urlTransform={passthroughUrl}`。Windows 盘符路径 `C:/...` 若被默认 URL 过滤判为非白名单协议会丢失 `href`，因此修改 Markdown 组件时务必保留该属性，并在链接点击回调中调用 `e.preventDefault()` 防止桌面窗口重载。
- **打包 Windows 安装包**：使用 `electron-builder@25.1.8`（配置见 `electron-builder.yml`），同时产出 NSIS 安装版与便携版：

```powershell
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
$env:ELECTRON_BUILDER_BINARIES_MIRROR = "https://npmmirror.com/mirrors/electron-builder-binaries/"
node node_modules\vite\bin\vite.js build
.\node_modules\.bin\electron-builder.cmd --win --x64 --publish never
```

产物位于 `release/`：`SuperCodex Setup 0.1.0.exe`（安装版）、`SuperCodex Portable 0.1.0.exe`（便携版）、`win-unpacked/`（免压缩目录）。主进程与 preload 仅用 Node 内置模块，因此不携带 `node_modules`，单个 exe 约 84 MB（主要是 Electron 运行时）。

- **自动化窗口截图**：主进程内置了截图参数支持（不影响正常功能），可用于 UI 回归检查：

```powershell
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
.\node_modules\.pnpm\electron@35.1.5\node_modules\electron\dist\electron.exe . --screenshot "$PWD\ui-check.png" --delay 10000
```

---

## 📄 许可说明

本项目当前未声明开源许可证（保留所有权利），供个人学习与本地使用。所依赖的 Electron、React、Vite 及 OpenAI Codex 等组件遵循其各自的开源许可证与使用条款。
