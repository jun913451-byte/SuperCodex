// The desktop permission policy can deny the async Clipboard API even on a button click.
export async function copyText(value) {
  try {
    await navigator.clipboard.writeText(value)
  } catch (error) {
    function supply(event) {
      event.preventDefault()
      event.clipboardData.setData('text/plain', value)
    }
    document.addEventListener('copy', supply)
    try {
      if (!document.execCommand('copy')) throw error
    } finally {
      document.removeEventListener('copy', supply)
    }
  }
}
