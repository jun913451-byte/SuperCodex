// One observer per active backend. Bootstrap snapshots are never announcements.
export function observeUpdates(project) {
  let lastId = null
  let previous = []
  const busy = w => w.status === 'running' || w.status === 'queued'
  function notify(title, body) {
    // Check focus in the main process, including when DevTools emulates focus.
    window.saDesktop?.showSystemNotify?.({ title: `${project} · ${title}`, body: body.slice(0, 180) }).catch(() => {})
  }
  return {
    messages(list) {
      const fresh = lastId === null ? [] : list.filter(m => m.id > lastId && m.purpose === 'attention')
      lastId = Math.max(lastId || 0, ...list.map(m => m.id))
      if (fresh.length) notify(fresh.length > 1 ? `${fresh.length} 条消息需要注意` : '需要你的注意', fresh.at(-1).body)
    },
    workers(list) {
      if (previous.some(busy) && !list.some(busy)) {
        const done = list.find(w => w.report && previous.some(old => old.id === w.id && busy(old) && old.report !== w.report))
        if (done) notify('工人已完成汇报', `#${done.id} ${done.title}：${done.report}`)
      }
      previous = list
    },
  }
}
