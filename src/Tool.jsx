import React from 'react'

const icons = {
  plus: 'M5 12h14M12 5v14',
  back: 'M15 6l-6 6 6 6', next: 'M9 6l6 6-6 6', close: 'M6 6l12 12M18 6L6 18',
  expand: 'M4 10V4h6M14 20h6v-6M4 4l6 6m4 4 6 6', restore: 'M10 4v6H4M20 14h-6v6M4 4l6 6m4 4 6 6',
  list: 'M4 5h16v14H4zM10 5v14', edit: 'M4 20l1-5L16 4a2.83 2.83 0 0 1 4 4L9 19zM14 6l4 4',
  open: 'M11 5H4v15h15v-7M13 4h7v7M20 4L10 14', copy: 'M9 9h11v12H9zM15 6V3H4v12h2',
  folder: 'M3 18V5h7l2 3h9v11H3z', editor: 'M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16',
  refresh: 'M20 10a8 8 0 1 0-.8 6M20 4v6h-6', more: 'M5 12h.8m5.8 0h.8m5.8 0h.8',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zm-2 5 6 6', up: 'M6 14l6-6 6 6', down: 'M6 10l6 6 6-6',
}
export function Tool({ icon, title, onClick, disabled, children, className = '' }) {
  return <button className={'cvp-icon-btn ' + className} title={title} aria-label={title} onClick={onClick} disabled={disabled}>
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={icon === 'more' ? 3 : 1.7} strokeLinecap="round" strokeLinejoin="round"><path d={icons[icon]} /></svg>{children}
  </button>
}

