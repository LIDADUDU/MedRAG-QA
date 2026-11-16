<template>
  <div class="qa-page">
    <header class="qa-topbar">
      <div class="qa-topbar-title">医学问答</div>
      <select v-model="userLevel" class="qa-mode" name="user-level" title="切换回答风格">
        <option value="doctor">医生模式</option>
        <option value="patient">患者模式</option>
      </select>
    </header>

    <div class="qa-chat" ref="msgBox">
      <div class="qa-welcome" v-if="messages.length <= 1">
        <div class="qa-logo"><BrandLogo :size="56" hero glow /></div>
        <h2>有什么医学问题可以帮您？</h2>
        <p>基于知识图谱与临床指南 . 提供可信的医学知识问答</p>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="qa-row" :class="m.role">
        <div class="qa-avatar">{{ m.role === 'user' ? '问' : '答' }}</div>
        <div class="qa-col">
          <!-- 思考过程：只渲染已到达的阶段（逐张出现），完成后自动收起成一行 -->
          <details v-if="m.stages && visibleStages(m).length" class="qa-process"
                   :open="m.processOpen !== false" @toggle="onProcessToggle(m, $event)">
            <summary>
              <span class="qa-process-h">思考过程</span>
              <span class="qa-process-sub">
                {{ doneCount(m) }} / 5 步<span v-if="totalElapsed(m) != null"> · {{ totalElapsed(m).toFixed(2) }}s</span>
              </span>
            </summary>
            <div class="qa-stages">
              <div v-for="s in visibleStages(m)" :key="s.stage" class="qa-stage" :class="'is-' + s.state">
                <details class="qa-stage-details">
                  <summary>
                    <span class="qa-stage-no">{{ s.stage }}</span>
                    <span class="qa-stage-label">{{ s.label }}</span>
                    <span class="qa-stage-sum">{{ slotText(s) }}</span>
                    <span v-if="s.attempt" class="qa-stage-retry">回环 {{ s.attempt }} 次</span>
                    <span v-if="s.elapsed != null" class="qa-stage-time">{{ s.elapsed.toFixed(2) }}s</span>
                    <span class="qa-stage-dot"></span>
                  </summary>
                  <div class="qa-stage-body">
                    <div v-if="s.stage === 1" class="qa-line">
                      <b>意图类别</b> {{ s.detail.intent_label || '—' }}
                      <span v-if="s.detail.intent">（{{ s.detail.intent }}）</span>
                      · 分类置信度 {{ pct(s.detail.confidence) }}
                      · 判定方式 {{ s.detail.method || '—' }}
                    </div>
                    <div v-if="s.stage === 1" class="qa-line"><b>分类依据</b> {{ s.detail.note || '—' }}</div>
                    <div v-if="s.stage === 1" class="qa-line"><b>检索计划</b> {{ planText(s.detail.plan) }}</div>
                    <div v-if="s.stage === 1 && s.detail.short_circuit" class="qa-line">意图短路：不调用知识检索与大模型，直接返回固定答复。</div>

                    <!-- ② 只留检索策略与元数据；证据全文在下方「依据知识」独立区，避免重复 -->
                    <div v-if="s.stage === 2" class="qa-line"><b>检索策略</b> {{ planText(s.detail.retrieval_meta) }}</div>
                    <div v-if="s.stage === 2" class="qa-line"><b>命中依据</b> {{ s.detail.n_knowledges || 0 }} 条 · 全文见下方「依据知识」</div>
                    <div v-if="s.stage === 2" class="qa-line qa-meta">{{ retrievalMetaText(s.detail.retrieval_meta) }}</div>
                    <div v-if="s.stage === 2 && !s.detail.n_knowledges" class="qa-line">（短路路径，未触发检索，无依据）</div>

                    <div v-if="s.stage === 3" class="qa-line"><b>回答受众</b> {{ levelText(s.detail.prompt_profile) }}</div>
                    <div v-if="s.stage === 3" class="qa-line"><b>回复偏向</b> {{ (s.detail.prompt_profile || {}).reply_style || '—' }}</div>
                    <div v-if="s.stage === 3" class="qa-line">回答正文见下方气泡，此处不重复展示。</div>

                    <!-- ④ 才是 CoT 本体；证据全文同样不重复 -->
                    <div v-if="s.stage === 4" class="qa-line"><b>CoT</b> 证据 → 推论 → 结论</div>
                    <div v-if="s.stage === 4" class="qa-line"><b>证据</b> {{ chainOf(s.detail.reasoning_chain).evidence.length }} 条 · 全文见下方「依据知识」</div>
                    <div v-if="s.stage === 4" class="qa-line"><b>推论</b> {{ chainOf(s.detail.reasoning_chain).inference || '—' }}</div>
                    <div v-if="s.stage === 4" class="qa-line">结论逐字复制最终回答，见下方气泡，此处不重复展示。</div>
                    <div v-if="s.stage === 4" class="qa-line qa-meta">
                      意图 {{ s.detail.reasoning_chain ? (s.detail.reasoning_chain.intent_label || '—') : '—' }}
                      · 骨架 {{ chainOf(s.detail.reasoning_chain).profile.reply_style || '—' }}
                      · 风险 {{ chainOf(s.detail.reasoning_chain).profile.risk_level || '—' }}
                    </div>

                    <div v-if="s.stage === 5" class="qa-line"><b>审核结论</b> {{ auditText(s.detail.review) }}</div>
                    <div v-for="ck in checksOf(s.detail.review)" :key="ck.key" class="qa-check">
                      <span class="qa-check-st" :class="'st-' + ck.status">{{ ck.status === 'pass' ? '✓' : (ck.status === 'fail' ? '✕' : '!') }}</span>
                      <b>{{ ck.label }}</b>：{{ ck.detail }}
                    </div>
                    <div v-if="s.detail.review && s.detail.review.caveat" class="qa-caveat">{{ s.detail.review.caveat }}</div>
                    <div v-if="s.detail.review && s.detail.review.score_breakdown" class="qa-line qa-meta">
                      扣分明细 {{ breakdownText(s.detail.review.score_breakdown) }}
                    </div>
                    <div v-if="s.detail.review && s.detail.review.llm_judge === false" class="qa-line qa-meta">
                      规则层审核，LLM 判官未启用；审核只标注，不改写回答文本。
                    </div>
                    <div v-if="s.stage === 5 && !s.detail.review" class="qa-line">审核结果尚未返回。</div>
                  </div>
                </details>
              </div>
            </div>
          </details>

          <div v-if="m.role === 'assistant' && m.text" class="qa-text md-body" v-html="renderMarkdown(m.text)"></div>
          <div v-else-if="m.text" class="qa-text">{{ m.text }}</div>
          <div v-else-if="m.role === 'assistant' && m.stages && !m.error" class="qa-text qa-thinking">正在处理…</div>
          <div v-if="m.error" class="qa-error">{{ m.error }}</div>

          <!-- 依据知识：沿用 S4 旧版 details 折叠样式；每条留 data-evidence-index，S5 按条挂载溯源 -->
          <details v-if="m.knowledges && m.knowledges.length" class="qa-src">
            <summary>📎 依据知识（{{ m.knowledges.length }} 条）</summary>
            <div v-for="(k, j) in m.knowledges" :key="j" class="qa-src-item" :data-evidence-index="j">{{ k }}<div v-if="m.traceability && m.traceability[j]" class="qa-src-from" :class="{ 'is-citation': isCitation(m.traceability[j]) }">来源：<a v-if="pdfUrl(m.traceability[j])" class="qa-cite-link" href="javascript:void(0)" @click="onCiteClick(m.traceability[j])" title="打开指南 PDF 对应页">{{ sourceText(m.traceability[j]) }}</a><template v-else>{{ sourceText(m.traceability[j]) }}</template></div></div>
          </details>
          <div v-else-if="m.stages && m.text && m.shortCircuit" class="qa-src-empty">本问为意图短路，未检索知识图谱</div>
        </div>
      </div>
    </div>

    <footer class="qa-composer">
      <div class="qa-input-pill">
        <input
          v-model="question"
          :disabled="loading"
          placeholder="输入医学问题，回车发送…"
          name="qa-question"
          @keyup.enter="ask"
        />
        <button class="qa-send" :disabled="loading || !question.trim()" @click="ask" title="发送">
          <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
        </button>
      </div>
      <div class="qa-note-row">
        <div class="qa-note">⚕ 本系统基于知识图谱与临床指南检索生成，仅供参考，不构成医疗建议，请遵医嘱</div>
        <button class="qa-clear-btn" :disabled="loading" title="清空本账号的对话记录" @click="clearChat">清空对话</button>
      </div>
    </footer>
    <Transition name="toast-fade">
      <div v-if="toastMsg" class="qa-toast">{{ toastMsg }}</div>
    </Transition>
  </div>
</template>

<script setup>
import { ref, nextTick, onMounted } from 'vue'
import { renderMarkdown } from './utils/markdown'
import { isAnonymous } from './auth'
import BrandLogo from './BrandLogo.vue'
const API_BASE_URL = ''
const question = ref('')
const loading = ref(false)
const msgBox = ref(null)
const userLevel = ref('doctor')

// S5-UI：固定 5 阶段流水线，与 utils/orchestrator.py 的 STAGE_LABELS 对齐
const STAGES = ['意图识别', '知识检索', '答案生成', '推理组织', '审核闭环']
const newStages = () => STAGES.map((label, i) => ({
  stage: i + 1, label, state: 'pending', elapsed: null,
  summary: '', detail: {}, attempt: 0
}))

const WELCOME_TEXT = '你好，我是医学问答助手。提问后我会检索医学知识图谱与临床指南，并严格依据检索到的证据作答、给出依据。'
const messages = ref([
  { role: 'assistant', text: WELCOME_TEXT }
])

// S8-P4：对话持久化——刷新后从服务器恢复本人对话（欢迎语不入库，始终本地置顶）
const restoreChat = async () => {
  try {
    const r = await fetch('/qa/chat/history?limit=200')
    if (!r.ok) return
    const d = await r.json().catch(() => ({}))
    if (!d.ok || !Array.isArray(d.items) || !d.items.length) return
    const restored = d.items.map((it) => {
      if (it.role === 'user') return { role: 'user', text: it.text }
      const meta = it.meta || {}
      return {
        role: 'assistant', text: it.text || '',
        knowledges: meta.knowledges || [],
        traceability: meta.traceability || null,
        review: meta.review || null,
        shortCircuit: !!meta.short_circuit,
        stages: [],            // 思考过程卡不回放；空数组保证短路提示等分支正常
        mode: 'restored', error: null
      }
    })
    messages.value = [{ role: 'assistant', text: WELCOME_TEXT }, ...restored]
    await scrollBottom()
  } catch (e) { /* 未登录/网络抖动：保持欢迎语即可 */ }
}

const clearChat = async () => {
  if (loading.value) return
  try {
    const r = await fetch('/qa/chat/history', { method: 'DELETE' })
    const d = await r.json().catch(() => ({}))
    if (!d.ok) return
    messages.value = [{ role: 'assistant', text: WELCOME_TEXT }]
    await scrollBottom()
  } catch (e) { /* 静默 */ }
}

onMounted(restoreChat)

const pct = (v) => v == null ? '—' : (Number(v) * 100).toFixed(0) + '%'
const levelText = (p) => (p && p.level === 'patient') ? '患者模式（通俗科普 + 免责）' : '医生模式（专业表述）'
const planText = (p) => {
  if (!p) return '—'
  const parts = []
  if (p.focus) parts.push('方向 ' + p.focus)
  if (p.top_k != null) parts.push('top_k ' + p.top_k)
  if (p.candidate_k != null) parts.push('候选 ' + p.candidate_k)
  if (p.n_candidates != null) parts.push('候选 ' + p.n_candidates)
  if (p.expand_graph != null) parts.push('扩图 ' + (p.expand_graph ? '开' : '关'))
  if (p.rerank_threshold != null) parts.push('rerank 阈值 ' + p.rerank_threshold)
  return parts.length ? parts.join(' · ') : '—'
}
// ② 卡片只讲检索状态，不再重复证据全文
const retrievalMetaText = (p) => {
  if (!p) return '—'
  const parts = []
  const mix = Object.entries(p.label_mix || {}).map(([k, v]) => k + ' ' + v).join(' / ')
  if (mix) parts.push('候选构成 ' + mix)
  if (p.n_kept != null) parts.push('保留 ' + p.n_kept + ' 条')
  if (p.score_min != null && p.score_max != null) {
    parts.push('得分 ' + Number(p.score_min).toFixed(2) + '–' + Number(p.score_max).toFixed(2))
  }
  if (p.threshold_relaxed) parts.push('rerank 阈值已安全放宽')
  return parts.length ? parts.join(' · ') : '—'
}
const chainOf = (c) => ({
  evidence: Array.isArray(c && c.evidence) ? c.evidence : [],
  inference: (c && c.inference) || '',
  profile: (c && c.profile) || {}
})
const slotText = (s) => s.summary || (s.state === 'running' ? '处理中…'
  : (s.state === 'skipped' ? '短路跳过' : '等待中'))
const checksOf = (r) => {
  if (!r || !r.checks) return []
  return Object.entries(r.checks).map(([key, ck]) => ({
    key, label: (r.check_labels || {})[key] || key,
    status: ck.status, detail: ck.detail
  }))
}
const breakdownText = (bd) => Object.entries(bd || {}).map(([k, v]) => {
  let name = k
  if (k === 'base') name = '基准'
  else if (k.startsWith('fail:')) name = k.slice(5) + '（未通过）'
  else if (k.startsWith('warn:')) name = k.slice(5) + '（提示）'
  else if (k.startsWith('pass:')) name = k.slice(5) + '（通过）'
  return name + ' ' + (v > 0 ? '+' : '') + Number(v).toFixed(2)
}).join('　')
const auditText = (r) => {
  if (!r) return '—'
  const conf = r.confidence != null ? ' · confidence ' + pct(r.confidence) : ''
  const ck = Object.values(r.checks || {})
  const fails = ck.filter(c => c.status === 'fail').length
  const warns = ck.filter(c => c.status === 'warn').length
  if (r.verdict === 'skipped' || r.verdict === 'disabled') return '短路免审' + conf
  if (fails) return fails + ' 项规范提示' + conf
  if (warns) return warns + ' 项待核提示' + conf
  if (r.verdict === 'pass') return '检查通过' + conf
  return '已标注存疑' + conf
}
const stageSummary = (p) => {
  const d = p.detail || {}
  if (p.stage === 1) return d.intent_label ? d.intent_label + ' · ' + pct(d.confidence) : '识别问题类型'
  if (p.stage === 2) return d.n_knowledges != null
    ? ((d.retrieval_meta || {}).focus || 'relation') + ' · ' + d.n_knowledges + ' 条依据'
    : '检索知识图谱'
  if (p.stage === 3) return levelText(d.prompt_profile) + ' · 已生成回答'
  if (p.stage === 4) return d.reasoning_chain ? '证据 → 推论 → 结论' : '组织推理链'
  if (p.stage === 5) return auditText(d.review)
  return '处理中'
}
const doneCount = (m) => m.stages ? m.stages.filter(s => s.state === 'done' || s.state === 'skipped').length : 0
// 执行到哪一步才出现哪一步；短路/回环仍占固定槽位，不新增卡片
const visibleStages = (m) => m.stages ? m.stages.filter(s => s.state !== 'pending') : []
const totalElapsed = (m) => {
  if (!m.stages) return null
  const vals = m.stages.filter(s => s.elapsed != null).map(s => s.elapsed)
  return vals.length ? vals.reduce((a, b) => a + b, 0) : null
}
const onProcessToggle = (m, e) => { m.processOpen = e.target.open }
// S5 溯源：traceability 为空时整块不渲染，一旦后端填充即按条显示来源。
// 口径（2026-11-15 拍板 A）：没有原文坐标就不冒充文献引用——
// S5a 阶段只标链路来源（图谱/段落库），内部得分仅存 qa_log 不进界面；
// S5b 指南库接入后 traceability 带 guideline/page，自动显示「指南名 · 第 X 页 · §章节」。
const isCitation = (t) => !!(t && typeof t === 'object' && (t.guideline || t.page != null))
const sourceText = (t) => {
  if (typeof t === 'string') return t
  if (!t) return ''
  if (isCitation(t)) {
    return [t.guideline,
            t.page != null ? '第 ' + t.page + ' 页' : '',
            t.section ? '§' + t.section : ''].filter(Boolean).join(' · ')
  }
  const doc = t.doc != null ? String(t.doc) : ''
  if (doc.indexOf('KNW') === 0 || t.source === 'knowledge.json') return '同源段落库（S5a 测试语料）'
  return '图谱证据 · 暂无原文坐标'
}
// S5d：引用点击跳转——后端静态挂载 PDF，#page=N 落到物理页
// P2：pdf_base 透传优先（LB 外源文档 → /qa/library/pdfs/），缺省回退 GL 挂载点
const pdfUrl = (t) => {
  if (!isCitation(t) || t.page == null) return ''
  const pdf = t.pdf || (t.guideline ? t.guideline + '.pdf' : '')
  if (!pdf) return ''
  const base = t.pdf_base || '/qa/guidelines/'
  return base + encodeURIComponent(pdf) + '#page=' + t.page
}

// S8-P7：访客模式引用点击拦截——不跳 PDF，弹提示
const toastMsg = ref('')
let toastTimer = null
const showToast = (msg) => {
  toastMsg.value = msg
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toastMsg.value = '' }, 3000)
}
const onCiteClick = (t) => {
  if (isAnonymous.value) {
    showToast('访客模式无法查看原文 PDF，请登录后查看')
    return
  }
  const url = pdfUrl(t)
  if (url) window.open(url, '_blank', 'noopener')
}

const applyFinal = (msg, data) => {
  msg.text = data.answer || '（无返回内容）'
  msg.knowledges = data.knowledges || []
  msg.shortCircuit = !!data.short_circuit
  msg.traceability = data.traceability || null
  msg.stages.forEach(s => {
    if (s.state === 'pending' || s.state === 'running') s.state = 'done'
    if (!s.summary) s.summary = '已完成'
  })
  const last = msg.stages[4]
  if (last) last.detail = Object.assign({}, last.detail, { review: data.review || null, confidence: data.confidence ?? null })
  msg.processOpen = false   // 完成后收起，用户仍可手动展开
}

const scrollBottom = async () => {
  await nextTick()
  if (msgBox.value) msgBox.value.scrollTop = msgBox.value.scrollHeight
}

const askFallback = async (q, idx) => {
  const resp = await fetch(`${API_BASE_URL}/qa`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question: q, user_level: userLevel.value })
  })
  if (!resp.ok) throw new Error('HTTP ' + resp.status)
  const data = await resp.json()
  const msg = messages.value[idx]
  applyFinal(msg, data)
  const s1 = msg.stages[0]
  s1.detail = Object.assign({}, s1.detail, {
    intent_label: data.intent_label, intent: data.intent, confidence: data.intent_confidence,
    short_circuit: !!data.short_circuit
  })
  s1.summary = stageSummary({ stage: 1, detail: s1.detail })
  const s2 = msg.stages[1]
  s2.detail = Object.assign({}, s2.detail, {
    retrieval_meta: data.retrieval_meta, n_knowledges: (data.knowledges || []).length
  })
  s2.summary = stageSummary({ stage: 2, detail: s2.detail })
  const s3 = msg.stages[2]
  s3.detail = Object.assign({}, s3.detail, { prompt_profile: data.prompt_profile })
  s3.summary = stageSummary({ stage: 3, detail: s3.detail })
  const s4 = msg.stages[3]
  s4.detail = Object.assign({}, s4.detail, { reasoning_chain: data.reasoning_chain })
  s4.summary = stageSummary({ stage: 4, detail: s4.detail })
  msg.stages[4].summary = stageSummary({ stage: 5, detail: msg.stages[4].detail })
  if (data.short_circuit) {
    msg.stages[1].state = 'skipped'
    msg.stages[2].state = 'skipped'
    msg.stages[1].summary = '短路跳过'
    msg.stages[2].summary = '短路跳过'
  }
  msg.mode = 'fallback'
  msg.error = null
}

const ask = async () => {
  const q = question.value.trim()
  if (!q || loading.value) return
  messages.value.push({ role: 'user', text: q })
  messages.value.push({
    role: 'assistant', text: '', stages: newStages(), processOpen: true,
    knowledges: [], shortCircuit: false, traceability: null,
    review: null, error: null, mode: 'stream'
  })
  const idx = messages.value.length - 1
  question.value = ''
  loading.value = true
  await scrollBottom()

  let gotStage = false
  let gotDone = false
  const handleEvent = (evt) => {
    const msg = messages.value[idx]
    if (!msg || !evt) return
    if (evt.event === 'start') {
      if (msg.stages[0].state === 'pending') msg.stages[0].state = 'running'
      return
    }
    if (evt.event === 'stage') {
      const p = evt.data || {}
      const slot = msg.stages[p.stage - 1]
      if (!slot) return
      gotStage = true
      slot.state = p.kind === 'skipped' ? 'skipped' : 'done'
      slot.elapsed = p.elapsed ?? null
      slot.detail = p.detail || {}
      slot.summary = p.kind === 'skipped' ? '短路跳过'
        : (p.kind === 'retry' ? '第 ' + p.attempt + ' 次否决回环（已重检索 / 重生成 / 重审核）' : stageSummary(p))
      if (p.kind === 'retry') {
        slot.attempt = p.attempt
        msg.stages.forEach(s => { if (s.stage >= 2 && s.stage <= 4) s.attempt = p.attempt })
      }
      const next = msg.stages[p.stage]
      if (next && next.state === 'pending' && p.kind !== 'retry') next.state = 'running'
      return
    }
    if (evt.event === 'done') {
      applyFinal(msg, evt.data || {})
      gotDone = true
      return
    }
    if (evt.event === 'error') {
      msg.error = '流式处理出错：' + ((evt.data || {}).message || '未知错误')
    }
  }

  try {
    const resp = await fetch(`${API_BASE_URL}/qa/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q, user_level: userLevel.value })
    })
    const ct = resp.headers.get('content-type') || ''
    if (!resp.ok || !resp.body || ct.indexOf('text/event-stream') < 0) {
      throw new Error('SSE 端点不可用（' + (ct || '无响应体') + '）')
    }
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    while (true) {
      const chunk = await reader.read()
      if (chunk.done) break
      buf += decoder.decode(chunk.value, { stream: true })
      let cut
      while ((cut = buf.indexOf('\n\n')) >= 0) {
        const frame = buf.slice(0, cut)
        buf = buf.slice(cut + 2)
        const line = frame.split('\n').find(l => l.indexOf('data: ') === 0)
        if (!line) continue
        try { handleEvent(JSON.parse(line.slice(6))) } catch (e) { /* 忽略坏帧 */ }
      }
    }
    if (!gotDone) {
      if (!gotStage) throw new Error('SSE 未返回完成事件')
      messages.value[idx].error = '流式连接提前结束，仅展示已收到的阶段结果'
    }
  } catch (e) {
    if (!gotStage) {
      try {
        await askFallback(q, idx)
      } catch (e2) {
        messages.value[idx].error = '请求出错：' + e2.message
      }
    } else if (!messages.value[idx].error) {
      messages.value[idx].error = '流式连接中断：' + e.message
    }
  }
  loading.value = false
  await scrollBottom()
}
</script>

<style scoped>
.qa-page {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mg-bg);
}
.qa-topbar {
  flex-shrink: 0;
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 0 0 12px;
  background: transparent;
  border-bottom: 1px solid var(--mg-border);
}
.qa-topbar-title { font-size: 18px; font-weight: 600; color: var(--mg-text); line-height: 1.4; }
.qa-mode {
  padding: 8px 12px;
  border: 1px solid var(--mg-border-strong);
  border-radius: var(--mg-radius-sm);
  background: var(--mg-surface);
  color: var(--mg-body);
  font-size: 13px;
  outline: none;
  cursor: pointer;
}
.qa-mode:focus { border-color: var(--mg-primary-2); box-shadow: 0 0 0 3px rgba(46, 110, 223, 0.12); }

.qa-chat { flex: 1; overflow-y: auto; padding: 32px 32px 16px; }
.qa-welcome { text-align: center; padding: 70px 20px 50px; }
/* 欢迎区发光特效：柔和蓝色光晕缓慢呼吸（图标发光由 BrandLogo 组件负责） */
@keyframes mg-glow-title {
  0%, 100% { text-shadow: 0 0 6px rgba(30,64,175,.16), 0 0 18px rgba(30,64,175,.08); }
  50%      { text-shadow: 0 0 14px rgba(30,64,175,.42), 0 0 32px rgba(46,110,223,.20), 0 0 54px rgba(46,110,223,.10); }
}
@keyframes mg-glow-sub {
  0%, 100% { text-shadow: 0 0 5px rgba(46,110,223,.10); }
  50%      { text-shadow: 0 0 10px rgba(46,110,223,.28), 0 0 20px rgba(46,110,223,.12); }
}
.qa-logo { margin-bottom: 18px; }
.qa-welcome h2 { font-size: 25px; color: #1e40af; margin: 0 0 12px; font-weight: 700; animation: mg-glow-title 4s ease-in-out infinite .3s; }
.qa-welcome p { color: #2e6edf; font-size: 14.5px; margin: 0; animation: mg-glow-sub 4s ease-in-out infinite .6s; }
@media (prefers-reduced-motion: reduce) {
  .qa-welcome h2, .qa-welcome p { animation: none; }
}

.qa-row { display: flex; gap: 14px; margin-bottom: 26px; }
.qa-row.user { flex-direction: row-reverse; }
.qa-avatar {
  width: 38px; height: 38px; border-radius: 50%; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center;
  font-size: 14px; font-weight: 600; color: #fff;
}
.qa-row.assistant .qa-avatar { background: #1e40af; }
.qa-row.user .qa-avatar { background: #64748b; }
.qa-col { max-width: 74%; min-width: 0; }
.qa-row.user .qa-col { text-align: right; }

.qa-text {
  padding: 15px 20px; border-radius: 16px; font-size: 14.5px; line-height: 1.85;
  white-space: pre-wrap; word-break: break-word; text-align: left; display: inline-block;
}
.qa-row.assistant .qa-text {
  display: block;
  white-space: normal;
  background: var(--mg-surface); color: var(--mg-text); border-top-left-radius: 4px;
  box-shadow: var(--mg-shadow);
}
.qa-row.user .qa-text { background: #1e40af; color: #fff; border-top-right-radius: 4px; }
.qa-thinking { color: #64748b; animation: qaPulse 1.4s ease-in-out infinite; }
@keyframes qaPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.45; } }
.qa-error {
  margin-top: 8px; padding: 9px 13px; border-radius: 8px; font-size: 12.5px;
  background: #fff7ed; color: #9a3412;
}

/* 思考过程：弱化为文字层，无白底卡片，完成后收起 */
.qa-process { margin-bottom: 10px; font-size: 12px; }
.qa-process > summary { cursor: pointer; user-select: none; list-style: none; color: #8a94a6; margin-bottom: 6px; }
.qa-process > summary::-webkit-details-marker { display: none; }
.qa-process > summary::before { content: '▸'; display: inline-block; margin-right: 6px; }
.qa-process[open] > summary::before { content: '▾'; }
.qa-process-h { font-weight: 500; }
.qa-process-sub { margin-left: 8px; font-weight: 400; opacity: .85; }
.qa-stages { display: flex; flex-direction: column; }
.qa-stage { border-bottom: 1px solid #f0f2f6; font-size: 12px; }
.qa-stage:last-child { border-bottom: none; }
.qa-stage.is-skipped { opacity: .5; }
.qa-stage-details > summary {
  display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;
  list-style: none; padding: 4px 2px; min-height: 26px; color: #a8b2c0;
}
.qa-stage-details > summary::-webkit-details-marker { display: none; }
.qa-stage-details[open] > summary { color: #8a94a6; }
.qa-stage-no {
  flex-shrink: 0; width: 16px; height: 16px; line-height: 16px; text-align: center;
  border-radius: 4px; background: #f1f5f9; color: #a8b2c0; font-size: 11px;
}
.qa-stage-label { flex-shrink: 0; font-weight: 400; color: #8a94a6; font-size: 12px; }
.qa-stage-sum {
  flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  color: #a8b2c0; font-size: 11.5px;
}
.qa-stage-retry { flex-shrink: 0; font-size: 11px; color: #b45309; }
.qa-stage-time { flex-shrink: 0; font-size: 11px; color: #b4bdc9; font-variant-numeric: tabular-nums; }
.qa-stage-dot { flex-shrink: 0; width: 6px; height: 6px; border-radius: 50%; background: #e2e8f0; }
.qa-stage.is-running .qa-stage-dot { background: #1e40af; animation: qaPulse 1.2s ease-in-out infinite; }
.qa-stage.is-done .qa-stage-dot { background: #c7d7f5; }
.qa-stage-body {
  padding: 8px 12px; margin: 2px 0 5px; border-radius: 6px;
  background: #fafbfc; line-height: 1.7; font-size: 12px;
}
.qa-line { color: #64748b; margin-bottom: 4px; word-break: break-word; }
.qa-line b { color: #475569; font-weight: 600; margin-right: 4px; }
.qa-meta { font-size: 11.5px; color: #a8b2c0; }
.qa-check { color: #64748b; margin-bottom: 4px; }
.qa-check b { color: #475569; font-weight: 600; }
.qa-check-st {
  display: inline-block; width: 16px; height: 16px; line-height: 16px; text-align: center;
  border-radius: 50%; margin-right: 6px; font-size: 10px; background: #e2e8f0; color: #475569;
}
.qa-check-st.st-pass { background: #eef2ff; color: #1e40af; }
.qa-check-st.st-warn { background: #fef3c7; color: #b45309; }
.qa-check-st.st-fail { background: #fee2e2; color: #b91c1c; }
.qa-caveat { margin: 6px 0; padding: 7px 10px; border-radius: 6px; background: #fff7ed; color: #9a3412; }

/* 依据知识：还原 S4 旧版折叠卡片；traceability 到位后按条追加来源行 */
.qa-src { margin-top: 10px; font-size: 12.5px; }
.qa-src summary { cursor: pointer; user-select: none; font-weight: 500; color: #1e40af; }
.qa-src-item {
  margin-top: 8px; padding: 11px 14px;
  background: #f1f5f9; border-left: 3px solid #1e40af;
  border-radius: 0 10px 10px 0; color: #475569;
  line-height: 1.75; white-space: pre-wrap; word-break: break-word;
}
.qa-src-from { margin-top: 5px; font-size: 11.5px; line-height: 1.5; color: #64748b; white-space: normal; }
.qa-src-from.is-citation { color: #1e40af; }
/* S5d：可点击引用——跳指南 PDF 对应页 */
.qa-cite-link { color: #1e40af; text-decoration: underline; cursor: pointer; }
.qa-cite-link:hover { color: #1d4ed8; }
.qa-src-empty { margin-top: 10px; font-size: 12px; color: #94a3b8; }

.qa-composer { flex-shrink: 0; padding: 14px 32px 18px; background: var(--mg-bg); }
.qa-input-pill {
  display: flex; align-items: center; gap: 10px; background: #fff;
  border: 1.5px solid #dde3ec; border-radius: 26px; padding: 8px 8px 8px 22px;
  transition: border-color 0.2s, box-shadow 0.2s;
}
.qa-input-pill:focus-within { border-color: #1e40af; box-shadow: 0 4px 20px rgba(30, 64, 175, 0.10); }
.qa-input-pill input {
  flex: 1; border: none; outline: none; font-size: 14.5px;
  background: transparent; color: #1e293b;
}
.qa-send {
  width: 40px; height: 40px; border-radius: 50%; border: none; background: #1e40af;
  color: #fff; cursor: pointer; display: flex; align-items: center; justify-content: center;
  transition: background 0.2s, transform 0.1s;
}
.qa-send:hover:not(:disabled) { background: #1e3a8a; }
.qa-send:active:not(:disabled) { transform: scale(0.94); }
.qa-send:disabled { background: #b0bec5; cursor: not-allowed; }
.qa-note-row { display: flex; align-items: center; gap: 10px; margin-top: 10px; }
.qa-note { flex: 1; margin: 0; text-align: center; font-size: 11.5px; color: #b0bec5; }
.qa-clear-btn { flex: none; border: none; background: none; color: #b0bec5; font-size: 11.5px; cursor: pointer; padding: 2px 8px; border-radius: 6px; }
.qa-clear-btn:hover { color: #1e40af; background: #eef2ff; }
.qa-clear-btn:disabled { opacity: .5; cursor: default; }

/* S8-P7：访客引用拦截 toast */
.qa-toast {
  position: fixed; bottom: 80px; left: 50%; transform: translateX(-50%);
  background: rgba(30, 41, 59, .88); color: #fff; font-size: 13px;
  padding: 10px 22px; border-radius: 8px; z-index: 9999;
  pointer-events: none; white-space: nowrap;
  box-shadow: 0 4px 16px rgba(0,0,0,.18);
}
.toast-fade-enter-active, .toast-fade-leave-active { transition: opacity .25s, transform .25s; }
.toast-fade-enter-from, .toast-fade-leave-to { opacity: 0; transform: translateX(-50%) translateY(8px); }

@media (max-width: 768px) {
  .qa-topbar { padding: 10px 14px; }
  .qa-topbar-title { font-size: 15px; }
  .qa-mode { padding: 7px 9px; font-size: 12px; }
  .qa-chat { padding: 14px 12px 8px; }
  .qa-welcome { padding: 26px 12px 22px; }
  .qa-logo { margin-bottom: 10px; }
  .qa-welcome h2 { font-size: 20px; }
  .qa-welcome p { font-size: 12.5px; }
  .qa-row { gap: 9px; margin-bottom: 18px; }
  .qa-avatar { width: 30px; height: 30px; font-size: 12px; }
  .qa-col { max-width: calc(100% - 40px); }
  .qa-text { padding: 12px 14px; font-size: 14px; line-height: 1.75; }
  .qa-composer { padding: 8px 12px calc(8px + env(safe-area-inset-bottom)); }
  .qa-note { font-size: 10.5px; line-height: 1.5; }
  .qa-note-row { flex-wrap: wrap; }
  .qa-clear-btn { margin-left: auto; }
}
</style>
