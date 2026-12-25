import Workers from './Workers'
import { observeUpdates } from './updates'
import { Tool } from './Tool'
import { copyText } from './copyText'
import Workbench from './Workbench'
import React, { useState, useEffect, useRef, useCallback } from 'react'
import ReactMarkdown from 'react-markdown'

const fileName = path => path.split(/[\\/]/).pop()

const DEFAULT_STATE = {
  workers: [],
  queue: { running: [], queued: [], queue_length: 0 },
  models: { router: '', worker: '' },
  active_skills: [],
  router_busy: false,
  paused: false,
  first_prompt: '',
  last_user_at: 0,
  worker_sandbox: 'danger_full_access',
}

function projectName(p) {
  if (!p) return ''
  return p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p
}

function relativeTime(secondsOrMs) {
  if (!secondsOrMs) return ''
  const now = Date.now() / 1000
  const ts = secondsOrMs > 1e11 ? secondsOrMs / 1000 : secondsOrMs
  const diff = Math.max(0, now - ts)
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟`
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时`
  return `${Math.floor(diff / 86400)}天`
}

function ModelEffortPicker({ roleLabel, bare = false, modelValue, effortValue, modelOptions, effortOptions, open, onToggle, onClose, onModelChange, onEffortChange }) {
  const effortsWithDefault = ['', ...effortOptions.filter((e) => e)]
  return (
    <div className="mp-wrap" onMouseLeave={() => open && onClose()}>
      <button className={`mp-trigger ${open ? 'active' : ''}`} onClick={(e) => { e.stopPropagation(); onToggle() }} title={`${roleLabel} 模型与推理等级设置`}>
        <span className="mp-trigger-text">{bare ? (modelValue || '选择') : `${roleLabel} · ${modelValue || '选择'}`}</span>
        <span className="mp-caret">▾</span>
      </button>
      {open && (
        <div className="mp-pop" onClick={(e) => e.stopPropagation()}>
          <div className="mp-row">
            <span className="mp-label">模型</span>
            <span className="mp-val">{modelValue || '选择'} <i className="mp-gt">›</i></span>
            <div className="mp-fly">
              {modelOptions.map((m) => (
                <button key={m} className={`mp-opt ${m === modelValue ? 'sel' : ''}`} onClick={() => { onModelChange(m); onClose() }}>
                  <span>{m}</span>{m === modelValue && <b className="chk">✓</b>}
                </button>
              ))}
            </div>
          </div>
          <div className="mp-row">
            <span className="mp-label">推理等级</span>
            <span className="mp-val">{effortValue || 'Default'} <i className="mp-gt">›</i></span>
            <div className="mp-fly">
              {effortsWithDefault.map((ef) => {
                const txt = ef || 'Default'
                const sel = (effortValue || '') === ef
                return (
                  <button key={txt} className={`mp-opt ${sel ? 'sel' : ''}`} onClick={() => { onEffortChange(ef); onClose() }}>
                    <span>{txt}</span>{sel && <b className="chk">✓</b>}
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function FileTreePanel({ baseUrl, onNodeMenu, onMultiMenu, onPreview, onInsertMany }) {
  const [dirs, setDirs] = useState({})
  const [openDirs, setOpenDirs] = useState({ '': true })
  const [loading, setLoading] = useState(false)
  const [selected, setSelected] = useState({})
  const [anchorRel, setAnchorRel] = useState(null)

  const loadDir = async (rel) => {
    if (!baseUrl) return
    try {
      const r = await fetch(`${baseUrl}/api/fs/list?path=${encodeURIComponent(rel || '')}`)
      const d = await r.json()
      if (d.ok) setDirs((prev) => ({ ...prev, [rel || '']: d.items || [] }))
    } catch (_) {}
  }

  useEffect(() => {
    setSelected({})
    setOpenDirs({ '': true })
    loadDir('')
  }, [baseUrl])

  const refreshAll = async () => {
    setLoading(true)
    const openKeys = Object.keys(openDirs).filter((k) => openDirs[k])
    await Promise.all(openKeys.map(loadDir))
    setLoading(false)
  }

  const toggleDir = (rel) => {
    const isOpen = !!openDirs[rel]
    setOpenDirs((prev) => ({ ...prev, [rel]: !prev[rel] }))
    if (!isOpen && !dirs[rel]) loadDir(rel)
  }

  // 计算当前可见展开顺序的平铺列表，供 Shift 连选按可见顺序取区间
  const getFlatVisible = (dMap = dirs, oMap = openDirs) => {
    const out = []
    const walk = (parent) => {
      for (const it of (dMap[parent] || [])) {
        out.push(it)
        if (it.is_dir && oMap[it.rel]) walk(it.rel)
      }
    }
    walk('')
    return out
  }

  // 完全对齐「文件菜单增强」的点击规则：
  // 1. 普通左键：清空多选 -> 执行官方默认（目录展开/收起，文件打开预览）
  // 2. Ctrl/Cmd + 左键：只切换这一行的选中态，不打开文件也不展开目录
  // 3. Shift + 左键：从上次锚点行到当前行整段选中，不打开
  const handleRowClick = (e, it) => {
    if (e.ctrlKey || e.metaKey) {
      setSelected((prev) => ({ ...prev, [it.rel]: !prev[it.rel] }))
      setAnchorRel(it.rel)
      return
    }
    if (e.shiftKey && anchorRel) {
      const flat = getFlatVisible()
      const i1 = flat.findIndex((x) => x.rel === anchorRel)
      const i2 = flat.findIndex((x) => x.rel === it.rel)
      if (i1 >= 0 && i2 >= 0) {
        const [lo, hi] = i1 < i2 ? [i1, i2] : [i2, i1]
        const nextSel = {}
        for (let k = lo; k <= hi; k++) nextSel[flat[k].rel] = true
        setSelected(nextSel)
      }
      return
    }
    setSelected({})
    setAnchorRel(it.rel)
    if (it.is_dir) toggleDir(it.rel)
    else onPreview(it)
  }

  const selCount = Object.values(selected).filter(Boolean).length
  const getSelectedItems = () => getFlatVisible().filter((x) => selected[x.rel])

  const renderDir = (rel, depth) => {
    const items = dirs[rel] || []
    return items.map((it) => {
      const isOpen = !!openDirs[it.rel]
      const isSel = !!selected[it.rel]
      return (
        <React.Fragment key={it.rel}>
          <div
            className={`ft-node ${isSel ? 'sel' : ''}`}
            data-rel={it.rel}
            style={{ paddingLeft: `${8 + depth * 13}px` }}
            title={it.rel}
            onClick={(e) => handleRowClick(e, it)}
            onContextMenu={(e) => {
              e.preventDefault()
              e.stopPropagation()
              if (selCount > 1 && selected[it.rel]) onMultiMenu(e, getSelectedItems())
              else {
                if (selCount > 0) setSelected({})
                onNodeMenu(e, it)
              }
            }}
          >
            <span className="ft-ic">{isSel ? '✓' : (it.is_dir ? (isOpen ? '▾' : '▸') : '·')}</span>
            <span className="ft-name">{it.name}</span>
          </div>
          {it.is_dir && isOpen && renderDir(it.rel, depth + 1)}
        </React.Fragment>
      )
    })
  }

  return (
    <div className="rp-section ft-panel">
      <div className="rp-title">
        <span>文件树</span>
        <button className="mini-btn" onClick={refreshAll}>{loading ? '刷新中' : '刷新'}</button>
      </div>
      <div className="ft-help-tip">左键打开/展开 · Ctrl+左键多选 · Shift+左键连选 · 右键菜单</div>
      <div className="ft-tree-scroll" onClick={(e) => { if (e.target === e.currentTarget) setSelected({}) }}>
        {(dirs[''] || []).length === 0 && <div className="empty-hint">目录为空或加载中…</div>}
        {renderDir('', 0)}
      </div>
      {selCount > 0 && (
        <div className="ft-sel-bar">
          <span>已选 {selCount} 项</span>
          <button className="mini-btn primary" onClick={() => onInsertMany(getSelectedItems())}>添加到对话</button>
          <button className="mini-btn" onClick={() => setSelected({})}>取消</button>
        </div>
      )}
    </div>
  )
}

function GitStatusPanel({ baseUrl, onNodeMenu, onPreview }) {
  const [data, setData] = useState(null)
  const load = async () => {
    if (!baseUrl) return
    try {
      const r = await fetch(`${baseUrl}/api/git/status`)
      const d = await r.json()
      if (d.ok) setData(d)
    } catch (_) {}
  }
  useEffect(() => { load() }, [baseUrl])

  return (
    <div className="rp-section">
      <div className="rp-title">
        <span>Git 源代码管理</span>
        <button className="mini-btn" onClick={load}>刷新</button>
      </div>
      {!data ? (
        <div className="empty-hint">加载中…</div>
      ) : !data.is_git ? (
        <div className="empty-hint">当前项目目录还不是 Git 仓库。<br />在项目里执行 <code>git init</code> 后这里会显示分支与变更文件。</div>
      ) : (
        <>
          <div className="git-branch-bar">🌿 分支：<b>{data.branch}</b> ｜ 变更 {data.changes.length} 项</div>
          {data.changes.length === 0 ? (
            <div className="empty-hint">工作区干净，没有未提交改动。</div>
          ) : (
            data.changes.map((c) => (
              <div key={c.path} className="git-change-row" title={c.abs}
                onClick={() => onPreview({ name: c.path.split('/').pop(), rel: c.rel, abs: c.abs })}
                onContextMenu={(e) => { e.preventDefault(); e.stopPropagation(); onNodeMenu(e, { name: c.path.split('/').pop(), rel: c.rel, abs: c.abs, is_dir: false }) }}>
                <span className={`git-st st-${c.status.replace(' ', '')}`}>{c.status}</span>
                <span className="git-path">{c.path}</span>
              </div>
            ))
          )}
        </>
      )}
    </div>
  )
}

const passthroughUrl = (u) => u

function flattenChildText(ch) {
  if (ch == null || typeof ch === "boolean") return ""
  if (typeof ch === "string" || typeof ch === "number") return String(ch)
  if (Array.isArray(ch)) return ch.map(flattenChildText).join("")
  if (ch.props && ch.props.children) return flattenChildText(ch.props.children)
  return ""
}

function isFileLikeText(s) {
  const v = String(s || '').trim()
  if (!v || v.length > 500 || /\s/.test(v) && !/^[A-Za-z]:[\\/]/.test(v)) return false
  if (/^file:\/\//i.test(v)) return true
  if (/^[A-Za-z]:[\\/]/.test(v)) return true
  if (/\.(md|markdown|txt|py|js|jsx|ts|tsx|json|html?|css|scss|cjs|mjs|sh|ps1|bat|cmd|yml|yaml|toml|ini|cfg|xml|csv|sql|go|rs|java|c|h|cpp|hpp|vue|svelte|png|jpe?g|gif|webp|svg|ico|pdf)$/i.test(v)) return true
  if (/[\\/]/.test(v) && /\.[a-z0-9]{1,6}$/i.test(v)) return true
  return false
}

export default function App() {
  const [wsData, setWsData] = useState({ activeProject: '', workspaces: [] })
  const [stateData, setStateData] = useState(DEFAULT_STATE)
  const [chatMap, setChatMap] = useState({})
  const [inputText, setInputText] = useState('')
  // 选中文字“添加到对话”的浮动按钮与待发送引用
  const [quotePop, setQuotePop] = useState(null)
  const [annotations, setAnnotations] = useState([])
  const [commentDraft, setCommentDraft] = useState('')
  const [rpTab, setRpTab] = useState('task') // 'task' | 'file' | 'git'
  const [ctxMenu, setCtxMenu] = useState(null)
  const bench = useRef(null)
  const chatLinkOpenRef = useRef(null)
  const chatLinkMenuRef = useRef(null)
  const [mdComponents] = useState(() => ({
    a: (props) => {
      const { href = '', children, node, ...rest } = props
      const raw = String(href || '')
      const txt = flattenChildText(children).trim()
      const cand = raw || txt // href 被清空时兜底取链接文字
      if (/^https?:\/\//i.test(cand)) {
        return (
          <a href={cand} className="chat-file-link" title="在系统浏览器中打开"
            onClick={(e) => { e.preventDefault(); e.stopPropagation(); if (window.saDesktop && window.saDesktop.openExternalUrl) window.saDesktop.openExternalUrl(cand) }}
            {...rest}>{children}</a>
        )
      }
      if (isFileLikeText(cand)) {
        return (
          <a href={raw || cand} className="chat-file-link" title="左键在右侧预览 · Ctrl+左键用默认应用打开"
            onClick={(e) => {
              e.preventDefault()
              e.stopPropagation()
              if (chatLinkOpenRef.current) chatLinkOpenRef.current(cand, !!(e.ctrlKey || e.metaKey))
            }}
            onContextMenu={(e) => { if (chatLinkMenuRef.current) chatLinkMenuRef.current(e, cand) }}
            {...rest}>{children}</a>
        )
      }
      return <a href={raw} onClick={(e) => e.preventDefault()} {...rest}>{children}</a>
    },
    code: (props) => {
      const { children, className, node, ...rest } = props
      const txt = String(Array.isArray(children) ? children.join('') : children || '').replace(/\n$/, '')
      // 仅行内代码（无 language- 前缀类名且无换行）且像文件路径才变成可点链接
      const isInline = !className && !txt.includes('\n')
      if (isInline && isFileLikeText(txt)) {
        return (
          <code className="chat-code-file" title="左键在右侧预览 · Ctrl+左键用默认应用打开"
            onClick={(e) => {
              e.preventDefault()
              e.stopPropagation()
              if (chatLinkOpenRef.current) chatLinkOpenRef.current(txt, !!(e.ctrlKey || e.metaKey))
            }}
            onContextMenu={(e) => { if (chatLinkMenuRef.current) chatLinkMenuRef.current(e, txt) }}
            {...rest}>{children}</code>
        )
      }
      return <code className={className} {...rest}>{children}</code>
    },
  }))
  const commentInputRef = useRef(null)
  const [annHover, setAnnHover] = useState(false)
  const [editAnnId, setEditAnnId] = useState(null)
  const [editAnnDraft, setEditAnnDraft] = useState('')
  const annHoverTimer = useRef(null)
  // 语音转文字状态
  const [listening, setListening] = useState(false)
  const recogRef = useRef(null)
  const [sending, setSending] = useState(false)
  const [theme, setTheme] = useState('dark')
  const [toast, setToast] = useState(null)
  const [mergingId, setMergingId] = useState(null)
  const [rightOpen, setRightOpen] = useState(true)
  const [leftOpen, setLeftOpen] = useState(true)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchText, setSearchText] = useState('')
  const [menuFor, setMenuFor] = useState(null)
  const [openModelMenu, setOpenModelMenu] = useState(null) // 'router' | 'worker' | null
  const [pinned, setPinned] = useState({})
  const [availableModels, setAvailableModels] = useState([])
  const [effortOptions, setEffortOptions] = useState([])
  const [wsTimestamps, setWsTimestamps] = useState({})
  // 独立对话模式（不在项目中工作）与项目选择弹窗
  const [standalone, setStandalone] = useState(false)
  const [chatMessages, setChatMessages] = useState([])
  const [chatModels, setChatModels] = useState([])
  const [chatModel, setChatModel] = useState('')
  const [chatEffort, setChatEffort] = useState('')
  const [chatBusy, setChatBusy] = useState(false)
  const [launchScreen, setLaunchScreen] = useState(false)
  const [launchWorkspace, setLaunchWorkspace] = useState('__none__')
  const [launchWsOpen, setLaunchWsOpen] = useState(false)
  const [launchModeOpen, setLaunchModeOpen] = useState(false)
  const [launchSearch, setLaunchSearch] = useState('')
  const launchWsRef = useRef(null)

  // 输入框内 / 触发技能菜单
  const [allSkills, setAllSkills] = useState([])
  const [slashOpen, setSlashOpen] = useState(false)
  const [slashQuery, setSlashQuery] = useState('')
  const [slashIndex, setSlashIndex] = useState(0)

  const msgsEndRef = useRef(null)
  const inputRef = useRef(null)
  const messagesRef = useRef(null)
  const toastTimerRef = useRef(null)
  const chatMapRef = useRef(chatMap)
  useEffect(() => { chatMapRef.current = chatMap }, [chatMap])

  const showToast = useCallback((text, kind = 'info') => {
    setToast({ text, kind })
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current)
    toastTimerRef.current = setTimeout(() => setToast(null), 4500)
  }, [])

  useEffect(() => {
    const api = window.saDesktop
    if (!api) return
    const offChat = api.onChatEvent && api.onChatEvent((ev) => {
      if (ev.type === 'delta') {
        setChatMessages((prev) => {
          const next = [...prev]
          const last = next[next.length - 1]
          if (last && last.role === 'assistant' && last.streaming) {
            next[next.length - 1] = { ...last, text: ev.text }
          } else {
            next.push({ role: 'assistant', text: ev.text, streaming: true })
          }
          return next
        })
      } else if (ev.type === 'done') {
        setChatBusy(false)
        setChatMessages((prev) => prev.map((m, i) => (i === prev.length - 1 && m.role === 'assistant' ? { ...m, streaming: false } : m)))
      } else if (ev.type === 'error') {
        setChatBusy(false)
        setChatMessages((prev) => [...prev, { role: 'error', text: ev.message }])
        showToast(ev.message, 'error')
      }
    })
    api.getWorkspaces().then(setWsData)
    const off = api.onWorkspacesChanged((d) => setWsData(d))
    return () => { off(); offChat && offChat() }
  }, [])

  const activeWs = wsData.workspaces.find((w) => w.project === wsData.activeProject) || wsData.workspaces[0]
  const activePort = activeWs && activeWs.status === 'ready' ? activeWs.port : null
  const baseUrl = activePort ? `http://127.0.0.1:${activePort}` : null
  const activeKey = wsData.activeProject || '__default__'

  // 拉取技能全量列表供 / 菜单使用
  useEffect(() => {
    if (!baseUrl) return
    let alive = true
    fetch(`${baseUrl}/api/skills`)
      .then((r) => r.json())
      .then((d) => { if (alive && d.ok) setAllSkills(d.skills || []) })
      .catch(() => {})
    return () => { alive = false }
  }, [baseUrl])

  useEffect(() => {
    if (!baseUrl || !activeKey) return
    let alive = true
    setStateData(DEFAULT_STATE)

    const updates = observeUpdates(projectName(activeKey))
    const loadState = async () => {
      try {
        const r = await fetch(`${baseUrl}/api/state`)
        const d = await r.json()
        if (alive && d.ok) {
          updates.workers(d.workers)
          setStateData(d)
          if (d.last_user_at) setWsTimestamps((prev) => ({ ...prev, [activeKey]: Math.max(prev[activeKey] || 0, d.last_user_at * 1000) }))
        }
      } catch (_) {}
    }

    const loadMessages = async () => {
      try {
        const prevLast = (chatMapRef.current[activeKey] && chatMapRef.current[activeKey].lastId) || 0
        const url = prevLast > 0 ? `${baseUrl}/api/messages?since_id=${prevLast}` : `${baseUrl}/api/messages`
        const r = await fetch(url)
        const d = await r.json()
        if (!alive || !d.ok || !d.messages) return
        const list = d.messages
        updates.messages(list)
        setChatMap((prev) => {
          const cur = prev[activeKey] || { server: [], local: [], lastId: 0 }
          if (cur.lastId > 0) {
            const seen = new Set(cur.server.map((m) => m.id))
            const fresh = list.filter((m) => !seen.has(m.id))
            const nextLast = list.length ? Math.max(cur.lastId, list[list.length - 1].id) : cur.lastId
            return { ...prev, [activeKey]: { ...cur, server: fresh.length ? [...cur.server, ...fresh] : cur.server, lastId: nextLast } }
          }
          const maxId = list.length ? list[list.length - 1].id : 0
          return { ...prev, [activeKey]: { ...cur, server: list, lastId: maxId } }
        })
      } catch (_) {}
    }

    const loadModels = async () => {
      try {
        const r = await fetch(`${baseUrl}/api/models`)
        const d = await r.json()
        if (alive && d.ok) {
          if (d.available && d.available.length) setAvailableModels(d.available)
          if (d.efforts && d.efforts.length) setEffortOptions(d.efforts)
        }
      } catch (_) {}
    }

    loadState()
    loadMessages()
    loadModels()
    const tRetry = setTimeout(loadModels, 2000)
    const t1 = setInterval(loadState, 1000)
    const t2 = setInterval(loadMessages, 800)
    return () => { alive = false; clearTimeout(tRetry); clearInterval(t1); clearInterval(t2) }
  }, [baseUrl, activeKey])

  useEffect(() => {
    if (msgsEndRef.current) msgsEndRef.current.scrollIntoView({ behavior: 'smooth' })
  }, [chatMap, activeKey])

  useEffect(() => {
    const h = () => setMenuFor(null)
    if (menuFor) window.addEventListener('click', h)
    return () => window.removeEventListener('click', h)
  }, [menuFor])

  useEffect(() => {
    const h = () => setOpenModelMenu(null)
    if (openModelMenu) window.addEventListener('click', h)
    return () => window.removeEventListener('click', h)
  }, [openModelMenu])

  // 处理输入内容，检测是否正在输入 /xxx 唤起技能菜单
  const handleInputChange = (e) => {
    const val = e.target.value
    setInputText(val)
    const caret = e.target.selectionStart ?? val.length
    const beforeCaret = val.slice(0, caret)
    const m = /(?:^|\s)\/([^\s/]*)$/.exec(beforeCaret)
    if (m) {
      setSlashOpen(true)
      setSlashQuery(m[1].toLowerCase())
      setSlashIndex(0)
    } else {
      setSlashOpen(false)
    }
  }

  const filteredSkills = (() => {
    if (!slashOpen) return []
    const q = slashQuery.trim()
    return allSkills
      .filter((s) => !q || s.name.toLowerCase().includes(q) || (s.description || '').toLowerCase().includes(q))
      .slice(0, 8)
  })()

  const skillToggleApi = async (action, target) => {
    if (!baseUrl) return false
    const r = await fetch(`${baseUrl}/api/skills`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, target }),
    })
    const d = await r.json()
    if (d.ok) setStateData((prev) => ({ ...prev, active_skills: d.active_skills || [] }))
    return d.ok
  }

  const pickSkillFromSlash = async (skill) => {
    if (!skill) return
    // 从输入框里去掉刚输入的 /xxx 片段，技能改以标签形式挂在输入框上方
    const el = inputRef.current
    const caret = el ? (el.selectionStart ?? inputText.length) : inputText.length
    const before = inputText.slice(0, caret)
    const after = inputText.slice(caret)
    const cleanedBefore = before.replace(/(?:^|\s)\/[^\s/]*$/, (match) => (match.startsWith(' ') ? ' ' : ''))
    setInputText(cleanedBefore + after)
    setSlashOpen(false)
    setSlashQuery('')
    if (!(stateData.active_skills || []).some((k) => k.toLowerCase() === skill.name.toLowerCase())) {
      await skillToggleApi('add', skill.name)
      showToast(`已加载技能：${skill.name}`)
    }
    setTimeout(() => {
      if (inputRef.current) inputRef.current.focus()
    }, 20)
  }

  const removeSkillChip = async (name) => {
    await skillToggleApi('off', name)
  }

  // 聊天链接点击处理：普通左键在右侧预览，Ctrl+左键直接默认应用打开
  const handleChatLinkOpen = async (raw, openDefault) => {
    if (!baseUrl || !raw) return
    if (openDefault) {
      const d = await postAction('/api/fs/open', { path: raw })
      if (d && d.ok) showToast('已用默认应用打开')
      else showToast('打开失败：' + ((d && d.error) || '文件不存在'), 'error')
      return
    }
    const target = bench.current
    try {
      const r = await fetch(`${baseUrl}/api/fs/resolve?path=${encodeURIComponent(raw)}`)
      const d = await r.json()
      if (d.ok && target && target === bench.current) {
        target.open(d)
        setRightOpen(true)
      }
    } catch (e) {
      showToast('无法定位文件：' + e.message, 'error')
    }
  }
  chatLinkOpenRef.current = handleChatLinkOpen

  const handleChatLinkMenu = async (e, raw) => {
    e.preventDefault()
    e.stopPropagation()
    let info = { abs: raw, name: raw, rel: raw }
    try {
      const r = await fetch(`${baseUrl}/api/fs/resolve?path=${encodeURIComponent(raw)}`)
      const d = await r.json()
      if (d.ok) info = { abs: d.abs, name: d.name, rel: d.input || raw }
    } catch (_) {}
    const items = [
      { icon: '👁', label: '在右侧预览', onClick: () => handleChatLinkOpen(raw, false) },
      { icon: '↗', label: '用默认应用打开', onClick: () => handleChatLinkOpen(raw, true) },
      { icon: '📂', label: '在资源管理器中显示', onClick: () => postAction('/api/fs/reveal', { path: raw }) },
      { icon: '⌨', label: '在编辑器中打开', onClick: () => postAction('/api/fs/editor', { path: raw }) },
      { divider: true },
      { icon: '📋', label: '复制完整路径', onClick: () => copyText(info.abs || raw).then(() => showToast('已复制完整路径')) },
      { icon: '💬', label: '添加到对话', onClick: () => insertFileRefToChat(info.abs || raw) },
    ]
    const estH = items.length * 35 + 16
    setCtxMenu({ x: Math.min(e.clientX, window.innerWidth - 240), y: Math.max(12, Math.min(e.clientY, window.innerHeight - estH - 12)), items })
  }
  chatLinkMenuRef.current = handleChatLinkMenu

  // Codex 式批注：只允许选中 AI 助手气泡里的文字，选中用户/系统文字不弹按钮
  const handleMsgMouseUp = () => {
    setTimeout(() => {
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        if (!quotePop || quotePop.step !== 'edit') setQuotePop(null)
        return
      }
      const txt = sel.toString().trim()
      const anchorNode = sel.getRangeAt(0).commonAncestorContainer
      const elNode = anchorNode.nodeType === 3 ? anchorNode.parentElement : anchorNode
      const inAssistant = elNode && elNode.closest && elNode.closest('.msg-row.assistant')
      if (!txt || !inAssistant) {
        if (!quotePop || quotePop.step !== 'edit') setQuotePop(null)
        return
      }
      const rect = sel.getRangeAt(0).getBoundingClientRect()
      const x = Math.min(Math.max(rect.left + rect.width / 2 - 52, 12), window.innerWidth - 132)
      const y = Math.max(rect.top - 44, 54)
      setQuotePop({ text: txt, x, y, step: 'pick' })
    }, 10)
  }

  useEffect(() => {
    const onSelChange = () => {
      const sel = window.getSelection()
      if ((!sel || sel.isCollapsed) && (!quotePop || quotePop.step !== 'edit')) setQuotePop(null)
    }
    document.addEventListener('selectionchange', onSelChange)
    return () => document.removeEventListener('selectionchange', onSelChange)
  }, [quotePop])

  useEffect(() => {
    if (quotePop && quotePop.step === 'edit' && commentInputRef.current) {
      setTimeout(() => commentInputRef.current && commentInputRef.current.focus(), 20)
    }
  }, [quotePop && quotePop.step])

  // 点击「添加到对话」-> 切换为原位可选评论输入框 + 右侧白圆勾
  const handleAddQuoteClick = () => {
    if (!quotePop) return
    setCommentDraft('')
    setQuotePop({ ...quotePop, step: 'edit' })
  }

  // 回车或点勾确定这条批注 -> 加入输入框上方的批注列表
  const confirmAnnotation = () => {
    if (!quotePop) return
    const item = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      quote: quotePop.text,
      comment: commentDraft.trim(),
    }
    setAnnotations((prev) => [...prev, item])
    setQuotePop(null)
    setCommentDraft('')
    try { window.getSelection()?.removeAllRanges() } catch (_) {}
    if (inputRef.current) inputRef.current.focus()
  }

  // 语音转文字：优先 Web Speech API，国内网络不可用时自动回退 Windows 原生听写（Win+H）
  const stopVoiceRecognition = () => {
    if (recogRef.current) {
      try { recogRef.current.stop() } catch (_) {}
      recogRef.current = null
    }
    setListening(false)
  }

  const startSystemDictation = async () => {
    if (window.saDesktop && window.saDesktop.startSystemDictation) {
      setListening(true)
      if (inputRef.current) inputRef.current.focus()
      await window.saDesktop.startSystemDictation()
      showToast('已开启 Windows 语音听写（Win+H）：请直接对着麦克风说话，文字会自动输入到对话框。说完点听写条结束或再点一次麦克风关闭提示。', 'info')
      setTimeout(() => setListening(false), 6000)
    } else {
      showToast('当前环境不支持系统听写，请检查麦克风权限', 'error')
    }
  }

  const toggleVoiceInput = () => {
    if (listening) {
      stopVoiceRecognition()
      return
    }
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!SR) {
      startSystemDictation()
      return
    }
    try {
      const rec = new SR()
      rec.lang = 'zh-CN'
      rec.interimResults = true
      rec.continuous = true
      const baseText = inputText
      let hadSpeech = false
      rec.onresult = (ev) => {
        let finalT = ''
        let interimT = ''
        for (let i = 0; i < ev.results.length; i++) {
          const r = ev.results[i]
          if (r.isFinal) finalT += r[0].transcript
          else interimT += r[0].transcript
        }
        const combined = (finalT + interimT).trim()
        if (combined) hadSpeech = true
        setInputText(baseText ? baseText + ' ' + combined : combined)
      }
      rec.onerror = (ev) => {
        stopVoiceRecognition()
        if (ev.error === 'network' || ev.error === 'service-not-allowed' || ev.error === 'language-not-supported') {
          // 在线识别服务不可用（国内常见）-> 自动回退系统原生 Win+H 听写
          showToast('在线语音识别不可用，已为你切换 Windows 系统语音听写…')
          startSystemDictation()
        } else if (ev.error !== 'aborted') {
          showToast('语音识别中断：' + ev.error + '，可重试或使用系统听写', 'error')
        }
      }
      rec.onend = () => {
        setListening(false)
        recogRef.current = null
      }
      recogRef.current = rec
      setListening(true)
      setSlashOpen(false)
      if (inputRef.current) inputRef.current.focus()
      rec.start()
    } catch (err) {
      stopVoiceRecognition()
      startSystemDictation()
    }
  }

  const [materials, setMaterials] = useState({})
  const attachments = materials[activeKey] || []
  const changeFiles = update => setMaterials(prev => ({ ...prev, [activeKey]: update(prev[activeKey] || []) }))
  const pickFiles = async () => {
    try {
      const files = await window.saDesktop.pickFiles()
      if (files.length) changeFiles(current => [...new Set([...current, ...files])])
      inputRef.current?.focus()
    } catch (err) { showToast('无法选择文件：' + err.message, 'error') }
  }

  // 独立对话（不在项目中工作）：直连 Codex，不启动 SuperAgent 后端
  // 启动页下拉外部点击关闭
  useEffect(() => {
    const h = (e) => {
      if (launchWsRef.current && !launchWsRef.current.contains(e.target)) {
        setLaunchWsOpen(false)
        setLaunchModeOpen(false)
      }
    }
    if (launchWsOpen || launchModeOpen) document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [launchWsOpen, launchModeOpen])

  const openLaunchScreen = async () => {
    if (standalone) {
      window.saDesktop.chatExit && window.saDesktop.chatExit()
      setStandalone(false)
      setChatMessages([])
      setChatBusy(false)
    }
    setLaunchWorkspace(wsData.activeProject || '__none__')
    setLaunchWsOpen(false)
    setLaunchModeOpen(false)
    setLaunchSearch('')
    setRightOpen(false)
    setLaunchScreen(true)
    setTimeout(() => inputRef.current && inputRef.current.focus(), 80)
  }

  const pickLaunchWorkspace = (ws) => {
    setLaunchWorkspace(ws)
    setLaunchWsOpen(false)
    setLaunchModeOpen(false)
    setTimeout(() => inputRef.current && inputRef.current.focus(), 30)
  }

  // 启动页发送第一条消息：按所选工作区进入项目编排或独立对话
  const sendFromLaunch = async () => {
    const text = inputText.trim()
    if (!text || chatBusy || sending) return
    if (launchWorkspace === '__none__') {
      // 独立对话：直连 Codex，不启动 SuperAgent
      const d = await window.saDesktop.chatStart()
      if (!d || !d.ok) {
        showToast('独立对话启动失败：' + ((d && d.error) || '找不到 Codex'), 'error')
        return
      }
      const model = chatModel || d.models?.[0] || ''
      setChatModels(d.models || [])
      setChatModel(model)
      setChatMessages([{ role: 'user', text }])
      setInputText('')
      setChatBusy(true)
      setLaunchScreen(false)
      setStandalone(true)
      const res = await window.saDesktop.chatSend({ text, model, effort: chatEffort })
      if (res && !res.ok) {
        setChatBusy(false)
        setChatMessages((prev) => [...prev, { role: 'error', text: res.error || '发送失败' }])
      }
    } else {
      // 项目工作区：切到所选项目并把第一条需求发给它的 SuperAgent 队列
      let port = null
      if (launchWorkspace !== wsData.activeProject) {
        const wd = await window.saDesktop.selectWorkspace(launchWorkspace)
        setWsData(wd)
        const target = wd.workspaces.find((w) => w.project === launchWorkspace)
        port = target && target.port
      } else {
        port = activePort
      }
      if (!port) {
        showToast('该项目后端尚未就绪，请稍候再发', 'error')
        return
      }
      setSending(true)
      try {
        const r = await fetch(`http://127.0.0.1:${port}/api/send`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, mode: 'queue' }),
        })
        const d = await r.json()
        if (d.ok) {
          const key = launchWorkspace
          const now = Date.now() / 1000
          setChatMap((prev) => {
            const cur = prev[key] || { server: [], local: [], lastId: 0 }
            return { ...prev, [key]: { ...cur, local: [...cur.local, { localId: `${Date.now()}-${Math.random()}`, text, mode: 'queue', ts: now }] } }
          })
          setInputText('')
          setLaunchScreen(false)
        } else {
          showToast(d.error || '发送失败', 'error')
        }
      } catch (e) {
        showToast('发送失败：' + e.message, 'error')
      } finally {
        setSending(false)
      }
    }
  }

  const startStandalone = async () => {
    setProjectPickerOpen(false)
    const d = await window.saDesktop.chatStart()
    if (d && d.ok) {
      setStandalone(true)
      setChatMessages([])
      setChatModels(d.models || [])
      setChatModel(d.models?.[0] || '')
      setRightOpen(false)
    } else {
      showToast('独立对话启动失败：' + ((d && d.error) || '找不到 Codex'), 'error')
    }
  }

  const exitStandalone = () => {
    window.saDesktop.chatExit && window.saDesktop.chatExit()
    setStandalone(false)
    setChatBusy(false)
    setChatMessages([])
  }

  const sendStandalone = async () => {
    const text = inputText.trim()
    if (!text || chatBusy || !standalone) return
    setChatMessages((prev) => [...prev, { role: 'user', text }])
    setInputText('')
    setChatBusy(true)
    const d = await window.saDesktop.chatSend({ text, model: chatModel, effort: chatEffort })
    if (d && !d.ok) {
      setChatBusy(false)
      setChatMessages((prev) => [...prev, { role: 'error', text: d.error || '发送失败' }])
    }
  }

  const stopStandalone = async () => {
    await window.saDesktop.chatStop && window.saDesktop.chatStop()
    setChatBusy(false)
  }

  const sendMessage = async (mode = 'queue') => {
    let rawInput = inputText.trim()
    const hasAnns = annotations.length > 0
    let text = rawInput
    if (!text && hasAnns) text = '请逐条回应以上批注意见'
    if (!text && attachments.length) text = '请查看并分析以上附带的文件。'
    if (!text || !baseUrl || sending) return
    if (hasAnns) {
      const blocks = annotations.map((a, i) =>
        `批注 ${i + 1}：\n引用原文：\n> ${a.quote.replace(/\n+/g, '\n> ')}\n批注评论：${a.comment || '（用户未填写评论，请重点解释这段原文）'}`
      ).join('\n\n')
      text = `【用户针对 SuperAgent 之前的回复内容做出了以下批注，请逐条重点回应批注：】\n\n${blocks}\n\n【用户本条补充消息】\n${rawInput || '请逐条回应以上批注'}`
    }
    const localQuotePreview = hasAnns ? `共 ${annotations.length} 条批注：${annotations[0].quote.slice(0, 80)}` : '' 

    // 支持直接手敲 /技能名 需求（不点菜单直接发送）也自动识别加载对应技能
    const mSlash = /^\/([^\s]+)\s*(.*)$/s.exec(text)
    if (mSlash) {
      const maybeSkill = allSkills.find((s) => s.name.toLowerCase() === mSlash[1].toLowerCase())
      if (maybeSkill) {
        await skillToggleApi('add', maybeSkill.name)
        text = mSlash[2].trim() || `请按照 ${maybeSkill.name} 技能的要求继续推进当前工作`
      }
    }

    const bubbleText = text
    if (attachments.length) {
      text = `【附带材料文件】\n${attachments.map(path => `- ${path}`).join('\n')}\n\n${text}`
    }
    setSending(true)
    setSlashOpen(false)
    try {
      const r = await fetch(`${baseUrl}/api/send`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, mode }),
      })
      const d = await r.json()
      if (d.ok) {
        const now = Date.now() / 1000
        setChatMap((prev) => {
          const cur = prev[activeKey] || { server: [], local: [], lastId: 0 }
          return { ...prev, [activeKey]: { ...cur, local: [...cur.local, { localId: `${Date.now()}-${Math.random()}`, text: bubbleText, files: attachments.map(fileName), mode, quote: localQuotePreview, ts: now }] } }
        })
        setWsTimestamps((prev) => ({ ...prev, [activeKey]: Date.now() }))
        changeFiles(current => current.filter(path => !attachments.includes(path)))
        setInputText('')
        setAnnotations([])
      } else {
        showToast(d.error || d.message || '发送失败', 'error')
      }
    } catch (e) {
      showToast('发送失败：' + e.message, 'error')
    } finally {
      setSending(false)
    }
  }

  const postAction = async (url, body, loadingMsg) => {
    if (!baseUrl) return null
    try {
      if (loadingMsg) showToast(loadingMsg)
      const r = await fetch(`${baseUrl}${url}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
      })
      return await r.json()
    } catch (e) {
      showToast('请求失败：' + e.message, 'error')
      return null
    }
  }

  const handleStopAll = async () => {
    const d = await postAction('/api/stop', {})
    if (d && d.message) showToast(d.message)
  }

  const handleStopOne = async (id) => {
    const d = await postAction('/api/stop', { target: String(id) })
    if (d && d.message) showToast(d.message)
  }

  const handleMerge = async (id) => {
    if (mergingId) return
    setMergingId(String(id))
    try {
      const d = await postAction('/api/merge', { worker_id: String(id) }, `正在合并工人 #${id}…`)
      if (d) showToast(d.message || '合并完成')
    } finally {
      setMergingId(null)
    }
  }

  // 右键上下文菜单（仿文件菜单增强插件）
  useEffect(() => {
    const close = () => setCtxMenu(null)
    const esc = (e) => { if (e.key === 'Escape') setCtxMenu(null) }
    if (ctxMenu) {
      window.addEventListener('click', close)
      window.addEventListener('scroll', close, true)
      window.addEventListener('keydown', esc)
    }
    return () => {
      window.removeEventListener('click', close)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('keydown', esc)
    }
  }, [ctxMenu])

  const openFilePreview = (item) => {
    if (item) handleChatLinkOpen(item.abs || item.rel, false)
  }

  const insertFileRefToChat = (rel) => {
    setInputText((prev) => (prev ? prev.replace(/\s*$/, '') + ' @' + rel + ' ' : '@' + rel + ' '))
    if (inputRef.current) inputRef.current.focus()
  }

  const buildNodeMenuItems = (item) => {
    const items = []
    if (item.is_dir) {
      items.push(
        { icon: '📂', label: '在资源管理器中打开', onClick: () => postAction('/api/fs/reveal', { path: item.rel }) },
        { icon: '📋', label: '复制完整路径', onClick: () => copyText(item.abs || item.rel).then(() => showToast('已复制路径')) },
        { icon: '🔗', label: '复制相对路径', onClick: () => copyText(item.rel).then(() => showToast('已复制相对路径')) },
        { icon: '💬', label: '添加到对话（@目录引用）', onClick: () => insertFileRefToChat(item.rel) },
      )
    } else {
      items.push(
        { icon: '📄', label: '在对话中预览', onClick: () => openFilePreview(item) },
        { icon: '↗', label: '打开（默认程序）', onClick: () => postAction('/api/fs/open', { path: item.rel }) },
        { icon: '📂', label: '在资源管理器中显示', onClick: () => postAction('/api/fs/reveal', { path: item.rel }) },
        { icon: '⌨', label: '在编辑器中打开', onClick: () => postAction('/api/fs/editor', { path: item.rel }) },
        { divider: true },
        { icon: '📋', label: '复制完整路径', onClick: () => copyText(item.abs || item.rel).then(() => showToast('已复制完整路径')) },
        { icon: '🔗', label: '复制相对路径', onClick: () => copyText(item.rel).then(() => showToast('已复制相对路径')) },
        { icon: '¶', label: '复制文件内容', onClick: async () => {
            const d = await (await fetch(`${baseUrl}/api/fs/read?path=${encodeURIComponent(item.rel || '')}`)).json()
            if (d.ok) { await copyText(d.content || ''); showToast('已复制文件内容') }
            else showToast(d.error || '读取失败', 'error')
          } },
        { icon: '💬', label: '添加到对话（@文件引用）', onClick: () => insertFileRefToChat(item.rel) },
      )
    }
    return items
  }

  const openNodeContextMenu = (e, item) => {
    e.preventDefault()
    e.stopPropagation()
    const items = buildNodeMenuItems(item)
    const estH = items.length * 35 + 16
    const x = Math.min(e.clientX, window.innerWidth - 235)
    const y = Math.min(e.clientY, window.innerHeight - estH - 12)
    setCtxMenu({ x: Math.max(8, x), y: Math.max(8, y), items })
  }

  const insertManyToChat = (items) => {
    if (!items || !items.length) return
    const refs = items.map((it) => '@' + it.rel).join(' ')
    setInputText((prev) => (prev ? prev.replace(/\s*$/, '') + ' ' + refs + ' ' : refs + ' '))
    showToast(`已将 ${items.length} 个路径添加到输入框`)
    if (inputRef.current) inputRef.current.focus()
  }

  const openMultiContextMenu = (e, items) => {
    e.preventDefault()
    e.stopPropagation()
    const menuItems = [
      { icon: '💬', label: `将选中的 ${items.length} 项添加到对话`, onClick: () => insertManyToChat(items) },
      { icon: '📋', label: `复制这 ${items.length} 个路径`, onClick: () => { copyText(items.map((x) => x.abs || x.rel).join('\n')).then(() => showToast('已复制所选路径')) } },
    ]
    const estH = menuItems.length * 35 + 16
    setCtxMenu({ x: Math.min(e.clientX, window.innerWidth - 260), y: Math.min(e.clientY, window.innerHeight - estH - 12), items: menuItems })
  }

  const handleModelChange = async (role, model) => {
    const d = await postAction('/api/model', { role, model })
    if (d && d.ok) {
      setStateData((prev) => ({ ...prev, models: d.models }))
      showToast(`已切换 ${role} 模型为 ${model}`)
    }
  }

  const handleEffortChange = async (role, val) => {
    const d = await postAction('/api/effort', { role, effort: val })
    if (d && d.ok) {
      const field = role === 'worker' ? 'worker_effort' : 'router_effort'
      setStateData((prev) => ({ ...prev, [field]: d[field] }))
      showToast(`${role} 推理等级已设为 ${val || 'Default'}（下一轮生效）`)
    }
  }

  const refreshStateNow = async () => {
    if (!baseUrl) return
    try {
      const r = await fetch(`${baseUrl}/api/state`)
      const d = await r.json()
      if (d.ok) setStateData(d)
    } catch (_) {}
  }

  const handleQueueRemove = async (id) => {
    await postAction('/api/queue/remove', { id })
    await refreshStateNow()
  }

  const handleQueueEdit = async (q) => {
    // 取回输入框编辑：先移除队列项，再把文字放回输入框聚焦
    await postAction('/api/queue/remove', { id: q.id })
    setInputText(q.text || '')
    setSlashOpen(false)
    await refreshStateNow()
    if (inputRef.current) {
      inputRef.current.focus()
      const len = (q.text || '').length
      inputRef.current.setSelectionRange(len, len)
    }
  }

  const handleQueueSteer = async (id) => {
    await postAction('/api/queue/steer', { id })
    await refreshStateNow()
  }

  // 判断是否有正在进行的任务（Astra 思考中或工人忙碌中）：发送键变停止键
  const isBusy = Boolean(stateData.router_busy || stateData.workers.some((w) => w.status === 'running'))

  const selectWorkspace = async (p) => {
    if (!window.saDesktop || !p) return
    setMenuFor(null)
    setSlashOpen(false)
    const d = await window.saDesktop.selectWorkspace(p)
    setWsData(d)
  }

  const orderedWorkspaces = [...wsData.workspaces].sort((a, b) => (pinned[a.project] ? 0 : 1) - (pinned[b.project] ? 0 : 1))
    .filter((w) => !searchText.trim() || projectName(w.project).toLowerCase().includes(searchText.toLowerCase()))

  const curServer = (chatMap[activeKey] && chatMap[activeKey].server) || []
  const curLocal = (chatMap[activeKey] && chatMap[activeKey].local) || []
  const timeline = [
    ...curLocal.map((m) => ({ key: `u-${m.localId}`, kind: 'user', text: m.text, files: m.files, mode: m.mode, quote: m.quote, ts: m.ts })),
    ...curServer.map((m) => ({ key: `s-${m.id}`, kind: 'outbox', text: m.body, purpose: m.purpose, ticketId: m.ticket_id, ts: m.created_at })),
  ].sort((a, b) => a.ts - b.ts)

  const modelOptions = Array.from(new Set([
    ...(availableModels || []),
    stateData.models.router,
    stateData.models.worker,
  ].filter(Boolean)))
  const queuedList = stateData.queue?.queued || []



  const titleText = stateData.first_prompt
    ? (stateData.first_prompt.length > 26 ? stateData.first_prompt.slice(0, 26) + '…' : stateData.first_prompt)
    : projectName(wsData.activeProject)

  const workspaceToggle = (
    <button className={`panel-toggle-btn ws-toggle ${leftOpen ? 'open' : ''}`}
      title={leftOpen ? '收起左侧工作区栏' : '展开左侧工作区栏'}
      aria-label={leftOpen ? '收起左侧工作区栏' : '展开左侧工作区栏'} aria-expanded={leftOpen}
      onClick={() => setLeftOpen(!leftOpen)}>
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
        <rect x="2.5" y="3.5" width="15" height="13" rx="2.5" />
        <line x1="7.5" y1="3.5" x2="7.5" y2="16.5" />
      </svg>
    </button>
  )

  return (
    <div className="app-root" data-theme={theme}>
      <div className="dsh-shell">
        {/* 左侧工作区栏 */}
        <div className="ws-toolbar">{workspaceToggle}</div>
        <aside className="ws-sidebar" inert={!leftOpen}>
          <div className="brand">
            <img className="brand-logo brand-logo-img" src="./icon.png" alt="" />
            <span className="brand-name">SuperCodex</span>
          </div>
          <div className="ws-header">
            <span className="ws-header-title">工作区</span>
            <div className="ws-header-icons">
              <button className={`icon-btn ${searchOpen ? 'on' : ''}`} title="搜索项目" onClick={() => { setSearchOpen(!searchOpen); setSearchText('') }}>🔍</button>
              <button className="icon-btn" title={theme === 'dark' ? '切换浅色主题' : '切换深色主题'} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>🌙</button>
              <button className="icon-btn" title="新建会话（选择项目或独立聊天）" onClick={openLaunchScreen}>＋</button>
            </div>
          </div>

          {searchOpen && (
            <div className="ws-search-wrap">
              <input className="ws-search-input" autoFocus placeholder="搜索工作区项目名…" value={searchText} onChange={(e) => setSearchText(e.target.value)} />
            </div>
          )}

          <div className="ws-list-scroll">
            {orderedWorkspaces.length === 0 && <div className="ws-empty">暂无匹配的工作区，点右上角 ＋ 添加项目目录</div>}
            {orderedWorkspaces.map((w) => {
              const isActive = w.project === wsData.activeProject
              const isPinned = !!pinned[w.project]
              const ts = wsTimestamps[w.project] || (isActive ? (stateData.last_user_at || 0) * 1000 : 0)
              return (
                <div key={w.project} className={`ws-row ${isActive ? 'active' : ''}`} title={w.project} onClick={() => selectWorkspace(w.project)}>
                  <div className="ws-row-main">
                    <span className={`ws-dot ${w.status}`} />
                    <span className="ws-name">{projectName(w.project)}</span>
                  </div>
                  <div className="ws-row-right">
                    {ts ? <span className="ws-time">{relativeTime(ts)}</span> : null}
                    <button className={`pin-btn ${isPinned ? 'pinned' : ''}`} title={isPinned ? '取消置顶' : '置顶'}
                      onClick={(e) => { e.stopPropagation(); setPinned((prev) => ({ ...prev, [w.project]: !prev[w.project] })) }}>📌</button>
                    <div className="ws-more-wrap">
                      <button className="more-btn" title="更多操作" onClick={(e) => { e.stopPropagation(); setMenuFor(menuFor === w.project ? null : w.project) }}>⋯</button>
                      {menuFor === w.project && (
                        <div className="ws-menu" onClick={(e) => e.stopPropagation()}>
                          <button onClick={() => selectWorkspace(w.project)}>切换到该项目</button>
                          <button onClick={() => { setMenuFor(null); window.saDesktop.openFolder(w.project) }}>在资源管理器中打开</button>
                          <button onClick={async () => { setMenuFor(null); const d = await window.saDesktop.restartWorkspace(w.project); setWsData(d); showToast('已重启该项目后端') }}>重启该项目后端</button>
                          <button className="danger-text" onClick={async () => { setMenuFor(null); const d = await window.saDesktop.removeWorkspace(w.project); setWsData(d) }}>移除出工作区</button>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </aside>

        {/* 中间主区 */}
        <div className="main-region">
          <header className="topbar">
            {/* 右上角只保留一个面板开关图标（图三形式） */}
            <div className="topbar-panel-toggle">
              <button className={`panel-toggle-btn ${rightOpen ? 'open' : ''}`} aria-expanded={rightOpen} aria-label={rightOpen ? '收起右侧工人面板' : '展开右侧工人面板'} title={rightOpen ? '收起右侧工人面板' : '展开右侧工人面板'} onClick={() => setRightOpen(!rightOpen)}>
                <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7">
                  <rect x="2.5" y="3.5" width="15" height="13" rx="2.5" />
                  <line x1="12.5" y1="3.5" x2="12.5" y2="16.5" />
                </svg>
              </button>
            </div>
          </header>

          <div className="center-and-right">
            <main className="chat-area">
              {launchScreen ? (
                <div className="launch-screen" ref={launchWsRef}>
                  <div className="launch-inner">
                    <div className="launch-hero">
                      <img src="./icon.png" alt="" className="launch-hero-logo" />
                      <span className="launch-hero-title">SuperCodex</span>
                      <span className="launch-hero-badge">{launchWorkspace === '__none__' ? '独立对话' : '长期主会话'}</span>
                    </div>
                    <div className="launch-selectors">
                      <div className="launch-select-wrap">
                        <button className={`launch-pill ${launchWsOpen ? 'active' : ''}`} onClick={() => { setLaunchWsOpen(!launchWsOpen); setLaunchModeOpen(false) }}>
                          <span className="launch-pill-ic">📁</span>
                          <span>{launchWorkspace === '__none__' ? '不在项目中工作' : projectName(launchWorkspace)}</span>
                          <span className="launch-caret">▾</span>
                        </button>
                        {launchWsOpen && (
                          <div className="launch-drop">
                            <div className="launch-drop-search">
                              <input autoFocus placeholder="搜索工作区" value={launchSearch} onChange={(e) => setLaunchSearch(e.target.value)} />
                            </div>
                            <div className="launch-drop-list">
                              <button className="launch-drop-item" onClick={() => pickLaunchWorkspace('__none__')}>
                                <span className="ld-ic">×</span><span>不在项目中工作</span>
                                {launchWorkspace === '__none__' && <span className="ld-check">✓</span>}
                              </button>
                              <div className="launch-drop-divider" />
                              {orderedWorkspaces.filter((w) => projectName(w.project).toLowerCase().includes(launchSearch.toLowerCase())).map((w) => (
                                <button key={w.project} className="launch-drop-item" onClick={() => pickLaunchWorkspace(w.project)}>
                                  <span className="ld-ic">📁</span><span>{projectName(w.project)}</span>
                                  {launchWorkspace === w.project && <span className="ld-check">✓</span>}
                                </button>
                              ))}
                            </div>
                            <div className="launch-drop-divider" />
                            <button className="launch-drop-item add" onClick={async () => {
                              const wd = await window.saDesktop.addWorkspace()
                              setWsData(wd)
                              setLaunchWsOpen(false)
                              if (wd && wd.activeProject) setLaunchWorkspace(wd.activeProject)
                            }}>
                              <span className="ld-ic">＋</span><span>添加工作区…</span>
                            </button>
                          </div>
                        )}
                      </div>

                      <div className="launch-select-wrap">
                        <button className={`launch-pill ${launchModeOpen ? 'active' : ''}`} onClick={() => { setLaunchModeOpen(!launchModeOpen); setLaunchWsOpen(false) }}>
                          <span>{launchWorkspace === '__none__' ? '聊天模式' : 'SuperAgent 编排'}</span>
                          <span className="launch-caret">▾</span>
                        </button>
                        {launchModeOpen && (
                          <div className="launch-drop mode-drop">
                            <div className="launch-drop-list">
                              <button className="launch-drop-item" onClick={() => pickLaunchWorkspace('__none__')}>
                                <span>聊天模式（不在项目中工作）</span>
                                {launchWorkspace === '__none__' && <span className="ld-check">✓</span>}
                              </button>
                              <button className="launch-drop-item" onClick={() => {
                                const first = (launchWorkspace !== '__none__' && launchWorkspace) || wsData.activeProject
                                if (first) pickLaunchWorkspace(first)
                                else setLaunchModeOpen(false)
                              }}>
                                <span>SuperAgent 编排（在项目工作）</span>
                                {launchWorkspace !== '__none__' && <span className="ld-check">✓</span>}
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    </div>

                    <div className="composer launch-composer">
                      <textarea
                        ref={inputRef}
                        className="composer-input"
                        rows={4}
                        placeholder="描述你想要构建的内容，/ 调用指令，@ 文件或对话"
                        value={inputText}
                        onChange={handleInputChange}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && !e.shiftKey) {
                            e.preventDefault()
                            sendFromLaunch()
                          } else if (e.key === 'Escape') {
                            setLaunchScreen(false)
                          }
                        }}
                      />
                      <div className="comp-bar">
                        <div className="comp-bar-left">
                          <Tool icon="plus" title="添加文件作为材料" onClick={pickFiles} />
                          <span className="launch-mode-hint">{launchWorkspace === '__none__' ? '不在项目中工作 · 单模型对话' : `项目 · ${projectName(launchWorkspace)}`}</span>
                        </div>
                        <div className="comp-bar-right">
                          {launchWorkspace === '__none__' ? (
                            <ModelEffortPicker
                              bare
                              roleLabel="对话"
                              modelValue={chatModel || modelOptions[0] || ''}
                              effortValue={chatEffort}
                              modelOptions={modelOptions}
                              effortOptions={effortOptions}
                              open={openModelMenu === 'launch'}
                              onToggle={() => setOpenModelMenu(openModelMenu === 'launch' ? null : 'launch')}
                              onClose={() => setOpenModelMenu(null)}
                              onModelChange={(m) => setChatModel(m)}
                              onEffortChange={(ef) => setChatEffort(ef)}
                            />
                          ) : (
                            <ModelEffortPicker
                              roleLabel="router"
                              modelValue={stateData.models.router}
                              effortValue={stateData.router_effort || ''}
                              modelOptions={modelOptions}
                              effortOptions={effortOptions}
                              open={openModelMenu === 'launch-router'}
                              onToggle={() => setOpenModelMenu(openModelMenu === 'launch-router' ? null : 'launch-router')}
                              onClose={() => setOpenModelMenu(null)}
                              onModelChange={(m) => handleModelChange('router', m)}
                              onEffortChange={(ef) => handleEffortChange('router', ef)}
                            />
                          )}
                          <button className="circle-send" disabled={!inputText.trim() || sending || chatBusy} title="发送（Enter）" onClick={sendFromLaunch}>↑</button>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              ) : standalone ? (
                <>
                  <div className="messages-scroll standalone-scroll">
                    {chatMessages.length === 0 ? (
                      <div className="welcome-hero minimal-hero">
                        <img src="./icon.png" alt="" className="minimal-hero-logo" />
                        <div className="minimal-hero-title">SuperCodex <span className="minimal-hero-tag">独立对话</span></div>
                      </div>
                    ) : (
                      <div className="msg-column">
                        {chatMessages.map((m, i) => (
                          <div className={`msg-row ${m.role === 'user' ? 'user' : 'assistant'}`} key={i}>
                            <div className={`msg-bubble ${m.role === 'user' ? 'user-bubble' : m.role === 'error' ? 'attention-card' : 'assistant-bubble'}`}>
                              <div className="md-body"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{m.text}</ReactMarkdown></div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                    <div ref={msgsEndRef} />
                  </div>
                  <div className="composer-wrap">
                    <div className="composer">
                      <textarea className="composer-input" rows={3} placeholder="和 Codex 聊聊…（不在项目中工作）" value={inputText}
                        onChange={(e) => setInputText(e.target.value)}
                        onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendStandalone() } }} />
                      <div className="comp-bar">
                        <div className="comp-bar-left"><span className="comp-status-inline"><i /> 不在项目中工作</span></div>
                        <div className="comp-bar-right">
                          <ModelEffortPicker
                            bare
                            roleLabel="对话"
                            modelValue={chatModel || chatModels[0] || ''}
                            effortValue={chatEffort}
                            modelOptions={chatModels.length ? chatModels : modelOptions}
                            effortOptions={effortOptions.length ? effortOptions : ['low', 'medium', 'high', 'xhigh']}
                            open={openModelMenu === 'chat'}
                            onToggle={() => setOpenModelMenu(openModelMenu === 'chat' ? null : 'chat')}
                            onClose={() => setOpenModelMenu(null)}
                            onModelChange={(m) => setChatModel(m)}
                            onEffortChange={(ef) => setChatEffort(ef)}
                          />
                          <button className="mp-trigger" title="退出独立对话，返回项目工作区" onClick={exitStandalone}>项目工作区</button>
                          {chatBusy ? (
                            <button className="circle-send stop-circle" title="停止" onClick={stopStandalone}><span className="stop-square" /></button>
                          ) : (
                            <button className="circle-send" disabled={!inputText.trim()} title="发送（Enter）" onClick={sendStandalone}>↑</button>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                </>
              ) : !baseUrl ? (
                <div className="center-state">
                  <div className={`big-spinner ${activeWs?.status === 'error' ? 'error' : ''}`} />
                  <h2>{activeWs?.status === 'error' ? '后端启动异常' : `正在进入项目「${projectName(activeWs?.project)}」…`}</h2>
                  <pre className="log-box">{activeWs?.logs || '正在拉起该项目的后端服务…'}</pre>
                  {activeWs?.status === 'error' && (
                    <button className="btn btn-primary" onClick={async () => { const d = await window.saDesktop.restartWorkspace(activeWs.project); setWsData(d) }}>重新启动后端</button>
                  )}
                </div>
              ) : (
                <>
                  <div className="messages-scroll" ref={messagesRef} onMouseUp={handleMsgMouseUp}>
                    {timeline.length === 0 ? (
                      <div className="welcome-hero minimal-hero">
                        <img src="./icon.png" alt="" className="minimal-hero-logo" />
                        <div className="minimal-hero-title">SuperCodex <span className="minimal-hero-tag">长期主会话</span></div>
                      </div>
                    ) : (
                      <div className="msg-column">
                        {timeline.map((m) => {
                          if (m.kind === 'user') {
                            return (
                              <div className="msg-row user" key={m.key}>
                                <div className="msg-bubble user-bubble">
                                  {m.mode === 'steer' && <div className="msg-meta user-meta"><span className="steer-tag">Steer 插话</span></div>}
                                  {!!m.files?.length && <div className="material-summary">附带文件：{m.files.join('、')}</div>}
                                  {m.quote && (
                                    <div className="bubble-quote">
                                      {m.quote.length > 180 ? m.quote.slice(0, 180) + '…' : m.quote}
                                    </div>
                                  )}
                                  <div className="plain-text">{m.text}</div>
                                </div>
                              </div>
                            )
                          }
                          if (m.purpose === 'acknowledgement') {
                            return <div className="ack-line" key={m.key}>✓ 已加入队列</div>
                          }
                          if (m.purpose === 'attention') {
                            return (
                              <div className="msg-row assistant" key={m.key}>
                                <div className="msg-bubble attention-card">
                                  <div className="card-header">⚠️ 需要你的注意</div>
                                  <div className="md-body"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{m.text}</ReactMarkdown></div>
                                </div>
                              </div>
                            )
                          }
                          if (m.purpose === 'result') {
                            return (
                              <div className="msg-row assistant" key={m.key}>
                                <div className="msg-bubble result-card">
                                  <div className="card-header">
                                    <span>📦 交付结果</span>
                                    <span className="hint-inline">需要合并可点右上角面板按钮或回复“合并”</span>
                                  </div>
                                  <div className="md-body"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{m.text}</ReactMarkdown></div>
                                </div>
                              </div>
                            )
                          }
                          return (
                            <div className="msg-row assistant" key={m.key}>
                              <div className="msg-bubble assistant-bubble">
                                <div className="md-body"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{m.text}</ReactMarkdown></div>
                              </div>
                            </div>
                          )
                        })}
                        {stateData.router_busy && (
                          <div className="thinking-row">
                            <span className="thinking-dots"><i /><i /><i /></span> SuperAgent 正在思考处理中…
                          </div>
                        )}
                        <div ref={msgsEndRef} />
                      </div>
                    )}
                  </div>

                  <div className="composer-wrap">
                    <div className="composer">
                      {annotations.length > 0 && (
                        <div
                          className="ann-pill-wrap"
                          onMouseEnter={() => { if (annHoverTimer.current) clearTimeout(annHoverTimer.current); setAnnHover(true) }}
                          onMouseLeave={() => { annHoverTimer.current = setTimeout(() => { if (!editAnnId) setAnnHover(false) }, 180) }}
                        >
                          {annHover && (
                            <div className="ann-popover" onClick={(e) => e.stopPropagation()}>
                              {annotations.map((a, i) => (
                                <div className="ann-pop-item" key={a.id}>
                                  <div className="ann-pop-head">
                                    <span className="ann-pop-title">{i + 1}。 所选文本：</span>
                                    <div className="ann-pop-icons">
                                      <button className="ann-ic-btn" title="编辑这条注释的评论"
                                        onClick={() => { setEditAnnId(a.id); setEditAnnDraft(a.comment || '') }}>
                                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                                          <path d="M12 20h9" /><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z" />
                                        </svg>
                                      </button>
                                      <button className="ann-ic-btn del" title="删除这条注释"
                                        onClick={() => { if (annotations.length <= 1) setAnnHover(false); setAnnotations((prev) => prev.filter((x) => x.id !== a.id)); if (editAnnId === a.id) setEditAnnId(null) }}>
                                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                                          <path d="M3 6h18" /><path d="M8 6V4h8v2" /><path d="M19 6l-1 14H6L5 6" /><path d="M10 11v6M14 11v6" />
                                        </svg>
                                      </button>
                                    </div>
                                  </div>
                                  <div className="ann-pop-quote">{a.quote}</div>
                                  {editAnnId === a.id ? (
                                    <div className="ann-inline-edit">
                                      <input className="ann-edit-input" autoFocus placeholder="修改注释（可留空）…" value={editAnnDraft}
                                        onChange={(e) => setEditAnnDraft(e.target.value)}
                                        onKeyDown={(e) => {
                                          if (e.key === 'Enter') {
                                            e.preventDefault()
                                            setAnnotations((prev) => prev.map((x) => x.id === a.id ? { ...x, comment: editAnnDraft.trim() } : x))
                                            setEditAnnId(null)
                                          } else if (e.key === 'Escape') {
                                            e.preventDefault()
                                            setEditAnnId(null)
                                          }
                                        }} />
                                      <button className="ann-save-btn" title="保存" onClick={() => {
                                        setAnnotations((prev) => prev.map((x) => x.id === a.id ? { ...x, comment: editAnnDraft.trim() } : x))
                                        setEditAnnId(null)
                                      }}>✓</button>
                                    </div>
                                  ) : (
                                    a.comment ? <div className="ann-pop-cmt">注释：{a.comment}</div> : null
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                          <div className="ann-compact-pill" title="鼠标悬停查看所选文本，点右侧 × 清空全部">
                            <span className="ann-pill-ic">
                              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                                <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
                                <line x1="9" y1="10" x2="15" y2="10" />
                              </svg>
                            </span>
                            <span className="ann-pill-count">{annotations.length} 条注释</span>
                            <button className="ann-pill-x" title="清空全部注释" onClick={(e) => { e.stopPropagation(); setAnnotations([]); setAnnHover(false) }}>×</button>
                          </div>
                        </div>
                      )}

                      {attachments.length > 0 && <div className="material-list">
                        {attachments.map(path => <span className="material-chip" title={path} key={path}>
                          <svg width="14" height="14" viewBox="0 0 24 24" stroke="currentColor" fill="none" strokeWidth="1.7"><path d="M5 3h9l5 5v13H5zM14 3v6h5" /></svg>
                          <span>{fileName(path)}</span>
                          <Tool icon="close" title="移除附件" disabled={sending} onClick={() => changeFiles(current => current.filter(p => p !== path))} />
                        </span>)}
                      </div>}
                      {/* 输入框上方已加载技能小标签（点 × 移除） */}
                      {(stateData.active_skills || []).length > 0 && (
                        <div className="active-skill-tags">
                          {stateData.active_skills.map((s) => (
                            <span className="ask-chip" key={s} title="点击 × 移除该技能（下次发送不再注入）">
                              ⚡ {s}
                              <button className="ask-remove" onClick={() => removeSkillChip(s)} title="移除技能">×</button>
                            </span>
                          ))}
                        </div>
                      )}

                      {/* / 技能悬浮菜单 */}
                      {slashOpen && filteredSkills.length > 0 && (
                        <div className="slash-menu">
                          <div className="slash-menu-header">选择 Skill 加载（↑↓ 选择 · Enter 确认 · Esc 关闭）</div>
                          {filteredSkills.map((s, idx) => (
                            <div
                              key={s.name}
                              className={`slash-item ${idx === slashIndex ? 'active' : ''}`}
                              onMouseEnter={() => setSlashIndex(idx)}
                              onMouseDown={(e) => { e.preventDefault(); pickSkillFromSlash(s) }}
                            >
                              <span className="slash-name">/ {s.name}</span>
                              <span className="slash-desc">{s.description || ''}</span>
                              <span className="slash-src">{s.source}</span>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* DSH 式排队消息条：显示在输入框正上方，每条支持编辑/删除/立即插话 */}
                      {queuedList.length > 0 && (
                        <div className="queued-list">
                          {queuedList.map((q, idx) => (
                            <div className="queued-pill-row" key={q.id}>
                              <span className="q-mode-badge">Queue</span>
                              <span className="q-msg-text" title={q.text}>{q.text}</span>
                              <div className="q-actions">
                                <button title="取回输入框编辑" onClick={() => handleQueueEdit(q)}>✎</button>
                                <button title="删除这条排队消息" onClick={() => handleQueueRemove(q.id)}>🗑</button>
                                <button title="立即用 Steer 插话发出" onClick={() => handleQueueSteer(q.id)}>↑</button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}

                      <textarea
                        ref={inputRef}
                        className="composer-input"
                        rows={3}
                        placeholder="发消息给 SuperCodex…（Enter 排队发送，Ctrl+Enter 插话，/ 选技能）"
                        value={inputText}
                        onChange={handleInputChange}
                        onBlur={() => setTimeout(() => setSlashOpen(false), 150)}
                        onKeyDown={(e) => {
                          if (slashOpen && filteredSkills.length > 0) {
                            if (e.key === 'ArrowDown') {
                              e.preventDefault()
                              setSlashIndex((i) => (i + 1) % filteredSkills.length)
                              return
                            }
                            if (e.key === 'ArrowUp') {
                              e.preventDefault()
                              setSlashIndex((i) => (i - 1 + filteredSkills.length) % filteredSkills.length)
                              return
                            }
                            if (e.key === 'Enter' && !e.ctrlKey && !e.shiftKey) {
                              e.preventDefault()
                              pickSkillFromSlash(filteredSkills[slashIndex] || filteredSkills[0])
                              return
                            }
                            if (e.key === 'Tab') {
                              e.preventDefault()
                              pickSkillFromSlash(filteredSkills[slashIndex] || filteredSkills[0])
                              return
                            }
                            if (e.key === 'Escape') {
                              e.preventDefault()
                              setSlashOpen(false)
                              return
                            }
                          }
                          if (e.key === 'Escape' && slashOpen) {
                            setSlashOpen(false)
                            return
                          }
                          if (e.key === 'Enter' && !e.shiftKey) {
                            e.preventDefault()
                            sendMessage(e.ctrlKey ? 'steer' : 'queue')
                          }
                        }}
                      />

                      <div className="comp-bar">
                        <div className="comp-bar-left">
                          <Tool icon="plus" title="添加文件作为任务材料" disabled={sending} onClick={pickFiles} />
                          <span className={`comp-status-inline ${stateData.router_busy ? 'busy' : ''}`}>
                            <i /> {stateData.router_busy ? 'SuperAgent 思考中…' : 'SuperAgent 空闲'}
                          </span>
                        </div>

                        <div className="comp-bar-right">
                          <ModelEffortPicker
                            roleLabel="router"
                            modelValue={stateData.models.router}
                            effortValue={stateData.router_effort || ''}
                            modelOptions={modelOptions}
                            effortOptions={effortOptions}
                            open={openModelMenu === 'router'}
                            onToggle={() => setOpenModelMenu(openModelMenu === 'router' ? null : 'router')}
                            onClose={() => setOpenModelMenu(null)}
                            onModelChange={(m) => handleModelChange('router', m)}
                            onEffortChange={(ef) => handleEffortChange('router', ef)}
                          />
                          <ModelEffortPicker
                            roleLabel="worker"
                            modelValue={stateData.models.worker}
                            effortValue={stateData.worker_effort || ''}
                            modelOptions={modelOptions}
                            effortOptions={effortOptions}
                            open={openModelMenu === 'worker'}
                            onToggle={() => setOpenModelMenu(openModelMenu === 'worker' ? null : 'worker')}
                            onClose={() => setOpenModelMenu(null)}
                            onModelChange={(m) => handleModelChange('worker', m)}
                            onEffortChange={(ef) => handleEffortChange('worker', ef)}
                          />

                          <button
                            className={`mic-btn ${listening ? 'listening' : ''}`}
                            title={listening ? '点击停止语音输入' : '语音转文字（点击开始说话；在线不可用时自动用 Windows 语音听写）'}
                            onClick={toggleVoiceInput}
                          >
                            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                              <rect x="9" y="2" width="6" height="12" rx="3" />
                              <path d="M5 10a7 7 0 0 0 14 0" />
                              <line x1="12" y1="17" x2="12" y2="22" />
                              <line x1="8" y1="22" x2="16" y2="22" />
                            </svg>
                          </button>

                          {/* 发送键：平时为蓝圆 ↑，忙碌时自动变为停止按钮 */}
                          {isBusy ? (
                            <button className="circle-send stop-circle" title="停止当前全部工作（打断思考与工人、清队列，不退出软件）" onClick={handleStopAll}>
                              <span className="stop-square" />
                            </button>
                          ) : (
                            <button className="circle-send" disabled={(!inputText.trim() && annotations.length === 0 && !attachments.length) || sending} title="排队发送（Enter）" onClick={() => sendMessage('queue')}>↑</button>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                </>
              )}
            </main>

            {/* 右侧工人与队列面板 */}
            {!standalone && baseUrl && (
              <Workbench key={activeKey + baseUrl} ref={bench} {...{baseUrl, rightOpen, leftOpen, setLeftOpen, showToast, mdComponents, passthroughUrl, postAction}}
                menuOpen={!!(ctxMenu || quotePop || slashOpen || menuFor || openModelMenu)} onOpenDefault={(path) => handleChatLinkOpen(path, true)}>
                <div className="rp-tabs">
                  <button className={`rp-tab ${rpTab === 'task' ? 'active' : ''}`} onClick={() => { bench.current?.restore(); setRpTab('task') }}>任务 ({stateData.workers.length})</button>
                  <button className={`rp-tab ${rpTab === 'file' ? 'active' : ''}`} onClick={() => { bench.current?.restore(); setRpTab('file') }}>文件</button>
                  <button className={`rp-tab ${rpTab === 'git' ? 'active' : ''}`} onClick={() => { bench.current?.restore(); setRpTab('git') }}>Git</button>
                </div>

                {rpTab === 'task' && (
                  <Workers workers={stateData.workers} {...{baseUrl, mdComponents, passthroughUrl, handleStopOne, handleMerge, mergingId}}
                    onMenu={(e, w) => { e.preventDefault(); e.stopPropagation(); openNodeContextMenu(e, { name: w.title, rel: '.', abs: w.cwd || activeWs.project, is_dir: true }) }} />
                )}

                {rpTab === 'file' && (
                  <FileTreePanel baseUrl={baseUrl} onNodeMenu={openNodeContextMenu} onMultiMenu={openMultiContextMenu} onPreview={openFilePreview} onInsertMany={insertManyToChat} />
                )}

                {rpTab === 'git' && (
                  <GitStatusPanel baseUrl={baseUrl} onNodeMenu={openNodeContextMenu} onPreview={openFilePreview} />
                )}
              </Workbench>
            )}
          </div>
        </div>
      </div>

      {quotePop && quotePop.step === 'pick' && (
        <button className="quote-float-btn" style={{ left: quotePop.x, top: quotePop.y }}
          onMouseDown={(e) => e.preventDefault()} onClick={handleAddQuoteClick}>
          添加到对话
        </button>
      )}

      {quotePop && quotePop.step === 'edit' && (
        <div
          className="ann-input-pop"
          style={{
            left: Math.min(Math.max(quotePop.x - 90, 12), window.innerWidth - 360),
            top: Math.max(quotePop.y - 4, 56),
          }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <input
            ref={commentInputRef}
            className="ann-comment-input"
            placeholder="添加可选评论..."
            value={commentDraft}
            onChange={(e) => setCommentDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                e.stopPropagation()
                confirmAnnotation()
              } else if (e.key === 'Escape') {
                e.preventDefault()
                setQuotePop(null)
              }
            }}
          />
          <button className="ann-ok-circle" title="确定批注（Enter）" onClick={confirmAnnotation}>✓</button>
        </div>
      )}

      {ctxMenu && (
        <div className="ctx-menu" style={{ left: ctxMenu.x, top: ctxMenu.y }} onClick={(e) => e.stopPropagation()}>
          {ctxMenu.items.map((it, i) => it.divider ? (
            <div className="ctx-divider" key={`d-${i}`} />
          ) : (
            <button key={i} className={`ctx-item ${it.danger ? 'danger' : ''}`} onClick={() => { setCtxMenu(null); it.onClick() }}>
              <span className="ctx-ic">{it.icon}</span><span>{it.label}</span>
            </button>
          ))}
        </div>
      )}

      {toast && <div className={`toast ${toast.kind}`}>{toast.text}</div>}
    </div>
  )
}
