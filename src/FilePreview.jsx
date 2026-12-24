import { copyText } from './copyText'
import React, { useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Tool } from './Tool'

// Literal search; the match index is shared across lines, never across files.
function splitLines(text, query) {
  const re = query && new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi')
  let count = 0
  const lines = text.split('\n').map(line => {
    if (!re) return line
    const pieces = []
    let from = 0
    for (const m of line.matchAll(re)) {
      pieces.push(line.slice(from, m.index), { id: count++, text: m[0] })
      from = m.index + m[0].length
    }
    return pieces.length ? [...pieces, line.slice(from)] : line
  })
  return { lines, count }
}

// App polls every second. Unchanged files must not reparse Markdown or rebuild all code lines.
const MarkdownView = React.memo(function MarkdownView({ mdComponents, passthroughUrl, content }) {
  return <div className="md-body cvp-md"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{content}</ReactMarkdown></div>
})

const CodeView = React.memo(function CodeView({ lines, pos, wrap }) {
  return (
    <div className={`cvp-code ${wrap ? 'wrap' : 'nowrap'}`}>
      {lines.map((ln, i) => (
        <div className="cvp-line" key={i}>
          <span className="cvp-ln">{i + 1}</span>
          <span className="cvp-lc">{Array.isArray(ln) ? ln.map(piece => typeof piece === 'string' ? piece :
            <mark key={piece.id} className={piece.id === pos ? 'active' : ''}>{piece.text}</mark>) : ln || ' '}</span>
        </div>
      ))}
    </div>
  )
})

export default React.forwardRef(function FilePreview({ item, baseUrl, active, onClose, showToast, mdComponents, passthroughUrl, onOpenDefault, postAction }, ref) {
  const [data, setData] = useState({ loading: true })
  const [version, setVersion] = useState(0)
  const [viewMode, setViewMode] = useState('rendered')
  const [wrap, setWrap] = useState(true)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [saving, setSaving] = useState(false)
  const [menu, setMenu] = useState(false)
  const [finding, setFinding] = useState(false)
  const [query, setQuery] = useState('')
  const [cursor, setCursor] = useState(0)
  const input = useRef(null)
  const panel = useRef(null)
  const isMd = ['md', 'markdown'].includes(item.ext)
  const text = !item.is_image && !item.is_dir
  const dirty = editing && draft !== data.content
  const source = editing ? (finding ? draft : '') : data.content
  const { lines, count } = useMemo(() => splitLines(source || '', query), [source, query])
  const pos = count ? cursor % count : 0
  function dismiss() { setFinding(false); setQuery(''); setCursor(0) }
  function jump(delta) { if (count) setCursor((pos + delta + count) % count) }
  useImperativeHandle(ref, () => ({
    canClose: () => !saving && (!dirty || window.confirm('文件有未保存的修改，确定放弃并关闭？')),
    find() {
      if (!text || data.error || data.loading) return
      setFinding(true); input.current?.select()
    },
    escape() {
      if (menu) setMenu(false)
      else if (finding) dismiss()
      else return editing
      return true
    },
  }))
  useEffect(() => { if (!active) { dismiss(); setMenu(false) } }, [active])
  useEffect(() => {
    if (active && finding) panel.current.querySelector('mark.active')?.scrollIntoView({ block: 'center', inline: 'nearest' })
  }, [active, finding, pos, query])
  useEffect(() => {
    if (!menu) return
    const outside = e => { if (!e.target.closest('.wb-more')) setMenu(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [menu])
  useEffect(() => {
    if (!text) return
    const controller = new AbortController()
    setData({ loading: true })
    fetch(`${baseUrl}/api/fs/read?path=${encodeURIComponent(item.abs)}`, { signal: controller.signal })
      .then(r => r.json()).then(d => setData(d.ok ? d : { error: d.error || '无法读取文件' }))
      .catch(e => { if (!controller.signal.aborted) setData({ error: '读取失败：' + e.message }) })
    return () => controller.abort()
  }, [baseUrl, item.abs, text, version])

  const saveFile = async () => {
    if (saving) return
    setSaving(true)
    try {
      const r = await fetch(`${baseUrl}/api/fs/write`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: item.abs, content: draft }),
      })
      const d = await r.json()
      if (d.ok) {
        setData({ content: draft, size: d.size })
        dismiss()
        setEditing(false)
        showToast('已保存文件')
      } else showToast(d.error || '保存失败', 'error')
    } catch (e) {
      showToast('保存失败：' + e.message, 'error')
    } finally {
      setSaving(false)
    }
  }

  const size = data.size ?? item.size
  const sizeLabel = data.truncated ? '仅显示前 200 KB' : size > 1024 ? (size / 1024).toFixed(1) + ' KB' : size + ' B'
  async function copy() {
    try { await copyText(item.abs); showToast('已复制路径') }
    catch { showToast('无法访问剪贴板', 'error') }
  }
  async function launch(action) {
    if (action === 'reveal' && /[\s,]/.test(item.abs) && window.saDesktop?.revealSpacedFile) {
      const ok = await window.saDesktop.revealSpacedFile(item.abs).catch(() => false)
      if (ok) return
    }
    const result = await postAction('/api/fs/' + action, { path: item.abs })
    if (result && !result.ok) showToast(result.error || '打开失败', 'error')
  }
  function refresh() {
    if (dirty) return showToast('请先保存或取消修改再刷新')
    dismiss(); setEditing(false); setVersion(v => v + 1)
  }
  const secondary = <>
    <Tool icon="editor" title="在编辑器中打开" onClick={() => launch('editor')}><span>在编辑器中打开</span></Tool>
    <Tool icon="refresh" title="刷新" disabled={saving || item.is_dir} onClick={refresh}><span>刷新</span></Tool>
  </>
  return (
    <div className="cvp-panel" hidden={!active} ref={panel}>
      <div className="cvp-topbar">
        {editing ? <>
          <button className="cvp-text-btn primary" disabled={saving} onClick={saveFile}>保存</button>
          <button className="cvp-text-btn" disabled={saving} onClick={() => { dismiss(); setEditing(false) }}>取消</button>
        </> : text && !data.error && !data.loading && !data.truncated &&
          <Tool icon="edit" title="编辑文件内容" onClick={() => { dismiss(); setDraft(data.content); setEditing(true) }} />}
        {text && <Tool icon="search" title="在文件中查找" disabled={data.loading || !!data.error} onClick={() => { if (finding) dismiss(); else setFinding(true) }} />}
        <div className="wb-spacer" />
        <Tool icon="copy" title="复制路径" onClick={copy} />
        <Tool icon="folder" title="在资源管理器中显示" onClick={() => launch('reveal')} />
        <div className="wb-wide">{secondary}</div>
        <Tool icon="open" title="用默认应用打开" onClick={() => onOpenDefault(item.abs)} />
        <div className="wb-more">
          <Tool icon="more" title="文件操作" onClick={() => setMenu(!menu)} />
          {menu && <div className="wb-menu" onClick={() => setMenu(false)}>{secondary}</div>}
        </div>
        <Tool icon="close" title="关闭预览" onClick={onClose} />
      </div>
      {finding && <div className="wb-find">
        <input autoFocus ref={input} placeholder="在文件中查找…" value={query} onChange={e => { setQuery(e.target.value); setCursor(0) }}
          onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) jump(e.shiftKey ? -1 : 1) }} />
        <span>{count ? pos + 1 : 0}/{count}</span>
        <Tool title="上一个" icon="up" disabled={!count} onClick={() => jump(-1)} />
        <Tool title="下一个" icon="down" disabled={!count} onClick={() => jump(1)} />
        <Tool title="关闭查找" icon="close" onClick={dismiss} />
      </div>}
      <div className="cvp-subbar">
        <span className="cvp-path" title={item.abs}>{item.abs}</span>
        <div className="cvp-sub-tools">
          {sizeLabel && <span className="cvp-size">{sizeLabel}</span>}
          {isMd && !editing && !finding && (
            <div className="cvp-seg">
              <button className={viewMode === 'rendered' ? 'on' : ''} onClick={() => setViewMode('rendered')}>预览</button>
              <button className={viewMode === 'source' ? 'on' : ''} onClick={() => setViewMode('source')}>源码</button>
            </div>
          )}
          {!isMd && !item.is_image && !data.error && !data.loading && (
            <button className={`cvp-chip-btn ${wrap ? 'on' : ''}`} onClick={() => setWrap(!wrap)}>换行</button>
          )}
        </div>
      </div>

      <div className="cvp-body">
        {item.is_dir ? (
          <div className="cvp-empty">这是一个文件夹。<br /><button className="cvp-text-btn primary" onClick={() => onOpenDefault(item.abs)}>在资源管理器中打开</button></div>
        ) : item.is_image ? (
          <div className="cvp-img-stage" onClick={() => onOpenDefault(item.abs)} title="点击用默认图片查看器打开">
            <img src={`${baseUrl}/api/fs/raw?path=${encodeURIComponent(item.abs)}&v=${version}`} alt={item.name} />
          </div>
        ) : data.loading ? (
          <div className="cvp-empty">正在加载文件…</div>
        ) : data.error ? (
          <div className="cvp-empty"><p>{data.error}</p><button className="cvp-text-btn" onClick={() => onOpenDefault(item.abs)}>尝试用默认程序打开</button></div>
        ) : editing && !finding ? (
          <textarea className="cvp-ta" disabled={saving} value={draft} spellCheck={false} onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); saveFile() } }} />
        ) : isMd && !finding && viewMode === 'rendered' ? (
          <MarkdownView {...{ mdComponents, passthroughUrl }} content={data.content} />
        ) : (
          <CodeView {...{ lines, pos, wrap }} />
        )}
      </div>
    </div>
  )
})
