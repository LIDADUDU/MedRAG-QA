// 轻量 Markdown 渲染：只处理模型回答里实际出现的标题/列表/加粗/行内代码。
// 先做 HTML 转义再拼标签，避免回答内容注入页面。
const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (ch) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[ch]))

const inline = (value) => escapeHtml(value)
  .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  .replace(/`([^`]+)`/g, '<code>$1</code>')

export function renderMarkdown(source) {
  if (!source) return ''
  const lines = String(source).replace(/\r\n?/g, '\n').split('\n')
  const out = []
  let list = null       // 'ol' | 'ul' | null
  let listGap = false   // 空行后延迟关闭列表，避免 1.\n\n2. 被拆成多个 <ol>
  let paragraph = []

  const flushParagraph = () => {
    if (paragraph.length) {
      out.push('<p>' + paragraph.join('<br>') + '</p>')
      paragraph = []
    }
  }
  const closeList = () => {
    if (list) { out.push('</' + list + '>'); list = null }
    listGap = false
  }

  for (const raw of lines) {
    const line = raw.trim()
    if (!line) { flushParagraph(); if (list) listGap = true; continue }

    const heading = line.match(/^(#{1,6})\s+(.*)$/)
    if (heading) {
      flushParagraph(); closeList()
      const level = Math.min(heading[1].length + 2, 6)
      out.push('<h' + level + '>' + inline(heading[2]) + '</h' + level + '>')
      continue
    }

    const ordered = line.match(/^(\d+)[.)]\s+(.*)$/)
    const bullet = line.match(/^[-*+]\s+(.*)$/)
    if (ordered || bullet) {
      flushParagraph()
      const kind = ordered ? 'ol' : 'ul'
      if (list !== kind) {
        closeList()
        if (kind === 'ol' && ordered) {
          const n = parseInt(ordered[1], 10)
          out.push(n !== 1 ? '<ol start="' + n + '">' : '<ol>')
        } else {
          out.push('<' + kind + '>')
        }
        list = kind
      }
      listGap = false
      const text = ordered ? ordered[2] : bullet[1]
      out.push('<li>' + inline(text) + '</li>')
      continue
    }

    closeList()
    paragraph.push(inline(line))
  }
  flushParagraph()
  closeList()
  return out.join('')
}
