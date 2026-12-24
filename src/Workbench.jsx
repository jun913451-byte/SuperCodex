import React, { useEffect, useImperativeHandle, useLayoutEffect, useReducer, useRef, useState } from 'react'
import FilePreview from './FilePreview'
import { Tool } from './Tool'

const initial = { tabs: [], active: null, history: [], index: -1 }
const same = (a, b) => a.abs.toLowerCase() === b.abs.toLowerCase()
function navigate(state, action) {
  let { tabs, active, history, index } = state
  if (action.list) return { ...state, active: null }
  let target = action.item
  if (action.close) {
    const i = tabs.indexOf(action.close)
    tabs = tabs.filter(t => t !== action.close)
    if (active !== action.close) return { ...state, tabs }
    target = tabs[i - 1] || tabs[0]
    if (!target) return { ...state, tabs, active: null }
  }
  if (action.step) {
    index += action.step
    target = history[index]
    if (!target) return state
  } else if (!history[index] || !same(history[index], target)) {
    history = [...history.slice(0, index + 1), target]
    index++
  }
  active = tabs.find(t => same(t, target))
  if (!active) { active = target; tabs = [...tabs, active] }
  return { tabs, active, history, index }
}

const storageKey = 'sa_right_panel_width'
const clamp = n => Math.max(280, Math.min(n, window.innerWidth * .65))
function usePanelSize() {
  const [width, setWidth] = useState(() => Number(localStorage.getItem(storageKey)) || null)
  const [dragging, setDragging] = useState(false)
  useEffect(() => {
    const resize = () => setWidth(n => n && clamp(n))
    resize()
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [])
  useEffect(() => {
    if (!dragging) return
    const old = document.body.style.userSelect
    document.body.style.userSelect = 'none'
    let last
    const move = e => { last = clamp(window.innerWidth - e.clientX); setWidth(last) }
    const end = () => {
      if (last) localStorage.setItem(storageKey, last)
      setDragging(false)
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', end)
    window.addEventListener('blur', end)
    return () => {
      document.body.style.userSelect = old
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', end)
      window.removeEventListener('blur', end)
    }
  }, [dragging])
  const grip = <div className={'wb-grip' + (dragging ? ' dragging' : '')} role="separator" aria-orientation="vertical"
    onMouseDown={e => { if (e.button === 0) { e.preventDefault(); setDragging(true) } }} />
  return { width, grip }
}

export const WorkbenchContext = React.createContext(null)
export default React.forwardRef(function Workbench({ children, rightOpen, leftOpen, setLeftOpen, menuOpen, ...props }, ref) {
  const [{ tabs, active, index, history }, dispatch] = useReducer(navigate, initial)
  const [previous, setPrevious] = useState(null)
  const expanded = previous !== null
  const { width, grip } = usePanelSize()
  const strip = useRef(null)
  const editors = useRef(new Map())
  useImperativeHandle(ref, () => ({ open: item => dispatch({ item }), restore }), [previous])
  function restore() {
    if (expanded) { setLeftOpen(previous); setPrevious(null) }
  }
  function close(item) {
    if (!editors.current.get(item)?.canClose()) return
    if (tabs.length === 1 && active) restore()
    dispatch({ close: item })
  }
  useLayoutEffect(() => { if (!rightOpen) restore() }, [rightOpen])
  useLayoutEffect(() => {
    if (rightOpen) strip.current?.querySelector('.active')?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
  }, [active, rightOpen, expanded, width])
  useEffect(() => {
    if (!rightOpen) return
    const key = e => {
      if (e.defaultPrevented || menuOpen) return
      const editor = editors.current.get(active)
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && editor) {
        e.preventDefault(); editor.find()
      }
      if (e.key === 'Escape' && !editor?.escape()) restore()
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })
  const maximize = <Tool icon={expanded ? 'restore' : 'expand'} title={expanded ? '还原' : '最大化'} onClick={expanded ? restore : () => setPrevious(leftOpen)} />
  return <WorkbenchContext.Provider value={{ maximize, restore, expanded }}>
    {rightOpen && !expanded && grip}
    <aside className={`right-panel wb ${active ? 'rp-previewing' : ''} ${expanded ? 'wb-expanded' : ''}`}
      inert={!rightOpen} style={{ '--rail-size': expanded ? '100%' : `${width || (active ? 470 : 276)}px` }}>
      {tabs.length > 0 && <div className="wb-head">
        <Tool title="后退" icon="back" disabled={index <= 0} onClick={() => dispatch({ step: -1 })} />
        <Tool title="前进" icon="next" disabled={index >= history.length - 1} onClick={() => dispatch({ step: 1 })} />
        <div className="wb-tabs" ref={strip} onWheel={e => { if (e.deltaY) e.currentTarget.scrollLeft += e.deltaY }}>
          {tabs.map(t => <div key={t.abs} className={'wb-tab' + (t === active ? ' active' : '')}>
            <button title={t.abs} onClick={() => dispatch({ item: t })}>{t.name}</button>
            <Tool icon="close" title={'关闭 ' + t.name} onClick={() => close(t)} />
          </div>)}
        </div>
        {active && <><Tool title="返回工作台" icon="list" onClick={() => { restore(); dispatch({ list: true }) }} />{maximize}</>}
      </div>}
      {tabs.map(item => <FilePreview key={item.abs} ref={api => { if (api) editors.current.set(item, api); else editors.current.delete(item) }}
        {...props} item={item} active={item === active} onClose={() => close(item)} />)}
      <div className="wb-home" hidden={!!active}>{children}</div>
    </aside>
  </WorkbenchContext.Provider>
})
