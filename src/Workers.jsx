import React, { useContext, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { WorkbenchContext } from './Workbench'
import { Tool } from './Tool'

// Parse only the patch body as changes: +++ and --- may also be real source lines.
function parsePatch(raw) {
  const files = []
  let file, inHunk
  for (const line of raw.split('\n')) {
    if (line.startsWith('diff --git ')) {
      const header = line.slice(11)
      const name = header.match(/^a\/(.+) b\/\1$/)?.[1] || header
      file = { name, added: 0, removed: 0, rows: [] }
      files.push(file)
      inHunk = false
    } else if (file) {
      if (line.startsWith('@@')) inHunk = true
      if (!inHunk && /^(index |--- |\+\+\+ )/.test(line)) continue
      const kind = !inHunk ? 'meta' : line.startsWith('@@') ? 'chunk' : line[0] === '+' ? 'added' : line[0] === '-' ? 'removed' : ''
      if (kind === 'added' || kind === 'removed') file[kind]++
      if (line) file.rows.push({ line, kind })
    }
  }
  return files
}

const DiffDialog = React.memo(function DiffDialog({ id, baseUrl, onClose }) {
  const dialog = useRef(null)
  const [data, setData] = useState({ message: '正在读取变更…' })
  const files = useMemo(() => parsePatch(data.raw || ''), [data.raw])
  useEffect(() => {
    const node = dialog.current
    node.showModal()
    const controller = new AbortController()
    fetch(`${baseUrl}/api/git/diff?worker_id=${encodeURIComponent(id)}`, { signal: controller.signal })
      .then(r => r.json()).then(d => setData(d.ok ? d : { message: d.error || '无法读取变更' }))
      .catch(e => { if (!controller.signal.aborted) setData({ message: e.message }) })
    return () => { controller.abort(); node.close() }
  }, [id, baseUrl])
  return <dialog ref={dialog} className="patch-dialog" aria-label="工人变更" onCancel={onClose}
    onKeyDown={e => e.stopPropagation()} onClick={e => { if (e.target === e.currentTarget) onClose() }}>
    <header><strong>工人 #{id} · 代码变更</strong><span>{files.length} 个文件</span><Tool icon="close" title="关闭变更" onClick={onClose} /></header>
    <div className="patch-body">
      {data.message && <p>{data.message}</p>}
      {files.map((file, i) => <details key={i} open>
        <summary>{file.name} <span className="added">+{file.added}</span> <span className="removed">−{file.removed}</span></summary>
        <pre>{file.rows.map(({ line, kind }, j) => <div className={kind} key={j}>{line}</div>)}</pre>
      </details>)}
    </div>
    <footer><button className="mini-btn" onClick={onClose}>关闭</button></footer>
  </dialog>
})

function WorkerDetail({ worker: w, mdComponents, passthroughUrl, back, children }) {
  const { maximize } = useContext(WorkbenchContext)
  const stream = useRef(null)
  const activity = w.recent_activity || []
  const latest = activity.join('\n')
  useEffect(() => {
    if (w.status === 'running') stream.current.scrollTop = stream.current.scrollHeight
  }, [latest, w.status])
  return <section className="worker-detail">
    <header>
      <button onClick={back} title="返回工人列表">‹ 返回工人列表</button>
      <span className={`w-badge ${w.status}`}>#{w.id} · {w.status_label}</span>{maximize}
    </header>
    <div className="worker-scroll">
      <h3>{w.title}</h3>
      {w.cwd && <div className="worker-path" title={w.cwd}>{w.cwd}</div>}
      <h4>实时活动</h4>
      <div className="worker-stream" ref={stream}>
        {activity.length ? activity.map((a, i) => <div key={i}>{a}</div>) : '暂无活动记录'}
      </div>
      <h4>结果汇报</h4>
      <div className="md-body"><ReactMarkdown components={mdComponents} urlTransform={passthroughUrl}>{w.report || '尚未收到汇报'}</ReactMarkdown></div>
    </div>
    {children}
  </section>
}

export default function Workers({ workers, baseUrl, mdComponents, passthroughUrl, onMenu, handleStopOne, mergingId, handleMerge }) {
  const [selected, setSelected] = useState(null)
  const [diffId, setDiffId] = useState(null)
  const { restore } = useContext(WorkbenchContext)
  const closeDiff = React.useCallback(() => setDiffId(null), [])
  const worker = workers.find(w => w.id === selected)
  const back = () => { setSelected(null); restore() }
  useEffect(() => { if (selected !== null && !worker) back() }, [worker, selected])
  const actions = w => <div className="worker-actions" onClick={e => e.stopPropagation()}>
    <button className="mini-btn" onClick={() => setDiffId(w.id)}>变更 (Diff)</button>
    <button className="mini-btn primary" disabled={['queued', 'running'].includes(w.status) || !!mergingId} onClick={() => handleMerge(w.id)}>
      {mergingId === String(w.id) ? '合并中…' : '合并代码'}
    </button>
    <button className="mini-btn" disabled={w.status !== 'running'} onClick={() => handleStopOne(w.id)}>{worker ? '停止该工人' : '停止'}</button>
  </div>
  return <>
    {worker ? <WorkerDetail {...{ worker, mdComponents, passthroughUrl, back }}>{actions(worker)}</WorkerDetail> :
      <div className="rp-section">
        <div className="rp-title">工人状态 <span className="badge-count">{workers.length}</span></div>
        {!workers.length && <div className="empty-hint">当前还没有工人。<br />给 SuperAgent 派任务后，它会在这里安排工人干活。</div>}
        <div className="worker-list">
          {workers.map(w => <div className={`worker-card st-${w.status}`} key={w.id} onClick={() => setSelected(w.id)} onContextMenu={e => onMenu(e, w)}>
            <div className="worker-head"><span className={`w-badge ${w.status}`}>#{w.id} {w.status_label}</span></div>
            <button className="worker-title" title="查看工人详情">{w.title}</button>
            {!!w.recent_activity?.length && w.status === 'running' && <div className="worker-activity">{w.recent_activity.slice(-2).map((a, i) => <div key={i} className="act-line">{a}</div>)}</div>}
            {w.report && w.status !== 'running' && <div className="worker-report">{w.report}</div>}
            {actions(w)}
          </div>)}
        </div>
      </div>}
    {diffId !== null && <DiffDialog id={diffId} baseUrl={baseUrl} onClose={closeDiff} />}
  </>
}
