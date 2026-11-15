<template>
  <div class="qa-page">
    <header class="qa-topbar">
      <div class="qa-topbar-title">医学知识问答</div>
      <select v-model="userLevel" class="qa-mode" name="user-level" title="切换回答风格">
        <option value="doctor">医生模式</option>
        <option value="patient">患者模式</option>
      </select>
    </header>

    <div class="qa-chat" ref="msgBox">
      <div class="qa-welcome" v-if="messages.length <= 1">
        <div class="qa-logo">⚕</div>
        <h2>有什么医学问题可以帮您？</h2>
        <p>基于医学知识图谱的可信问答 · 严格依据检索知识作答</p>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="qa-row" :class="m.role">
        <div class="qa-avatar">{{ m.role === 'user' ? '问' : '答' }}</div>
        <div class="qa-col">
          <div v-if="m.intentLabel || m.shortCircuit" class="qa-tags">
            <span v-if="m.intentLabel" class="qa-tag qa-tag-intent">
              🎯 {{ m.intentLabel }}<em v-if="m.intentConfidence"> {{ (m.intentConfidence * 100).toFixed(0) }}%</em>
            </span>
            <span v-if="m.shortCircuit" class="qa-tag qa-tag-skip">未检索 · 意图短路</span>
            <span v-else-if="m.retrievalMeta" class="qa-tag qa-tag-retrieval">
              检索 {{ m.retrievalMeta.focus }} · {{ m.retrievalMeta.n_candidates }} 候选 → {{ m.knowledges.length }} 条依据
            </span>
            <span v-if="m.promptProfile" class="qa-tag qa-tag-level">{{ m.promptProfile.level === 'patient' ? '患者模式' : '医生模式' }}</span>
            <span v-if="m.review" class="qa-tag"
                  :class="['pass', 'skipped'].includes(m.review.verdict) ? 'qa-tag-review-ok' : 'qa-tag-review-warn'">
              {{ verdictLabels[m.review.verdict] || m.review.verdict }}
              <em v-if="m.review.confidence != null"> {{ (m.review.confidence * 100).toFixed(0) }}%</em>
              <em v-if="m.review.retries"> · 回环 {{ m.review.retries }} 次</em>
            </span>
          </div>
          <div class="qa-text">{{ m.text }}</div>
          <details v-if="m.knowledges && m.knowledges.length" class="qa-src">
            <summary>📎 依据知识（{{ m.knowledges.length }} 条）</summary>
            <div class="qa-src-item" v-for="(k, j) in m.knowledges" :key="j">{{ k }}</div>
          </details>
          <details v-if="m.reasoningChain || m.reasoning" class="qa-cot">
            <summary>🧠 推理过程<span v-if="m.reasoningChain" class="qa-cot-badge">结构化 CoT</span></summary>
            <div v-if="m.reasoningChain" class="qa-cot-chain">
              <div class="qa-cot-step">
                <div class="qa-cot-step-h">① 证据 <em>{{ m.reasoningChain.evidence.length }} 条</em></div>
                <div v-for="(e, j) in m.reasoningChain.evidence" :key="j" class="qa-cot-line">{{ j + 1 }}. {{ e }}</div>
                <div v-if="!m.reasoningChain.evidence.length" class="qa-cot-line">（短路路径，未触发检索，无依据）</div>
              </div>
              <div class="qa-cot-step">
                <div class="qa-cot-step-h">② 推论</div>
                <div class="qa-cot-line">{{ m.reasoningChain.inference }}</div>
              </div>
              <div class="qa-cot-step">
                <div class="qa-cot-step-h">③ 结论</div>
                <div class="qa-cot-line qa-cot-conclusion">{{ m.reasoningChain.conclusion }}</div>
              </div>
              <div class="qa-cot-meta">
                意图 {{ m.reasoningChain.intent_label }} · 骨架 {{ m.reasoningChain.profile.reply_style }} ·
                风险 {{ m.reasoningChain.profile.risk_level }} ·
                {{ m.reasoningChain.profile.disclaimer ? '需免责' : '无免责要求' }}
              </div>
            </div>
            <!-- S4：审核闭环（三类检查 + 可解释置信度 + 回环记录） -->
            <div v-if="m.review" class="qa-review">
              <div class="qa-review-h">
                ⑤ 审核闭环 <em>{{ verdictLabels[m.review.verdict] || m.review.verdict }}</em>
                <span v-if="m.review.retries">· 否决回环 {{ m.review.retries }} 次</span>
              </div>
              <div v-for="(ck, key) in m.review.checks" :key="key" class="qa-review-item">
                <span class="qa-review-st" :class="'st-' + ck.status">{{ statusIcons[ck.status] || '·' }}</span>
                <b>{{ (m.review.check_labels || {})[key] || key }}</b>：{{ ck.detail }}
              </div>
              <div v-if="m.review.caveat" class="qa-review-caveat">⚠ {{ m.review.caveat }}</div>
              <div v-if="m.review.confidence != null" class="qa-review-score">
                confidence {{ m.review.confidence }} ·
                <span v-for="(v, k) in m.review.score_breakdown" :key="k">{{ k }} {{ v > 0 ? '+' : '' }}{{ v }}　</span>
                <span v-if="m.review.llm_judge === false">· 规则层审核（LLM 判官未启用）</span>
              </div>
            </div>
            <div v-if="m.reasoning" class="qa-cot-body">
              <div class="qa-cot-raw-h">完整状态轨迹（可回放）</div>
              {{ m.reasoning }}
            </div>
          </details>
        </div>
      </div>

      <div v-if="loading" class="qa-row assistant">
        <div class="qa-avatar">答</div>
        <div class="qa-col"><div class="qa-text qa-thinking">正在检索知识并思考…</div></div>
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
      <div class="qa-note">⚕ 本系统基于知识图谱检索生成，仅供参考，不构成医疗建议，请遵医嘱</div>
    </footer>
  </div>
</template>

<script setup>
import { ref, nextTick } from 'vue'
const API_BASE_URL = ''
const question = ref('')
const loading = ref(false)
const msgBox = ref(null)
const userLevel = ref('doctor')
// S4：审核结论与三类检查的展示文案（与 utils/review.py 的 verdict/status 对齐）
const verdictLabels = {
  pass: '✓ 审核通过', flagged: '⚠ 审核存疑', revise: '↻ 审核回环',
  reject: '⚠ 审核未通过', skipped: '○ 短路免审', disabled: '○ 审核关闭',
  error: '⚠ 审核不可用'
}
const statusIcons = { pass: '✓', warn: '!', fail: '✕', skipped: '○' }
const messages = ref([
  { role: 'assistant', text: '你好，我是医学问答助手。提问后我会先检索医学知识图谱，再严格依据检索到的知识作答，并给出依据。', knowledges: [], reasoning: null }
])
const scrollBottom = async () => {
  await nextTick()
  if (msgBox.value) msgBox.value.scrollTop = msgBox.value.scrollHeight
}
const ask = async () => {
  const q = question.value.trim()
  if (!q || loading.value) return
  messages.value.push({ role: 'user', text: q, knowledges: [], reasoning: null })
  question.value = ''
  loading.value = true
  await scrollBottom()
  try {
    const resp = await fetch(`${API_BASE_URL}/qa`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q, user_level: userLevel.value })
    })
    const data = await resp.json()
    messages.value.push({
      role: 'assistant',
      text: data.answer || '（无返回内容）',
      knowledges: data.knowledges || [],
      reasoning: data.reasoning || null,
      // S2：意图标签、检索策略与受众在前端可见
      intentLabel: data.intent_label || null,
      intentConfidence: data.intent_confidence ?? null,
      shortCircuit: !!data.short_circuit,
      retrievalMeta: data.retrieval_meta || null,
      promptProfile: data.prompt_profile || null,
      // S3：结构化 CoT（证据 → 推论 → 结论）
      reasoningChain: data.reasoning_chain || null,
      // S4：审核闭环（verdict / confidence / 三类检查 / 回环记录）
      confidence: data.confidence ?? null,
      review: data.review || null,
    })
  } catch (e) {
    messages.value.push({ role: 'assistant', text: '请求出错：' + e.message, knowledges: [], reasoning: null })
  }
  loading.value = false
  await scrollBottom()
}
</script>

<style scoped>
.qa-page {
  height: calc(100vh - 70px);
  display: flex;
  flex-direction: column;
  background: #f7f8fa;
}
.qa-topbar {
  flex-shrink: 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 32px;
  background: #fff;
  border-bottom: 1px solid #e5e9f0;
}
.qa-topbar-title {
  font-size: 19px;
  font-weight: 700;
  color: #1e40af;
}
.qa-mode {
  padding: 8px 14px;
  border: 1px solid #dde3ec;
  border-radius: 10px;
  background: #f7f9fc;
  color: #475569;
  font-size: 13px;
  outline: none;
  cursor: pointer;
}
.qa-mode:focus { border-color: #1e40af; }

.qa-chat {
  flex: 1;
  overflow-y: auto;
  padding: 32px 32px 16px;
}
.qa-welcome {
  text-align: center;
  padding: 70px 20px 50px;
}
.qa-logo {
  font-size: 56px;
  margin-bottom: 18px;
}
.qa-welcome h2 {
  font-size: 25px;
  color: #1e293b;
  margin: 0 0 12px;
  font-weight: 700;
}
.qa-welcome p {
  color: #7c8798;
  font-size: 14.5px;
  margin: 0;
}

.qa-row {
  display: flex;
  gap: 14px;
  margin-bottom: 26px;
}
.qa-row.user { flex-direction: row-reverse; }
.qa-avatar {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
  font-weight: 600;
  color: #fff;
}
.qa-row.assistant .qa-avatar { background: #1e40af; }
.qa-row.user .qa-avatar { background: #64748b; }
.qa-col { max-width: 74%; }
.qa-row.user .qa-col { text-align: right; }

.qa-text {
  padding: 15px 20px;
  border-radius: 16px;
  font-size: 14.5px;
  line-height: 1.85;
  white-space: pre-wrap;
  word-break: break-word;
  text-align: left;
  display: inline-block;
}
.qa-row.assistant .qa-text {
  background: #fff;
  color: #1e293b;
  border-top-left-radius: 4px;
  box-shadow: 0 2px 12px rgba(30, 64, 175, 0.06);
}
.qa-row.user .qa-text {
  background: #1e40af;
  color: #fff;
  border-top-right-radius: 4px;
}
.qa-thinking {
  color: #1e40af;
  animation: qaPulse 1.4s ease-in-out infinite;
}
@keyframes qaPulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.4; }
}

/* S2：意图 / 检索策略 / 受众标签 */
.qa-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.qa-tag {
  display: inline-block;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  line-height: 1.5;
  font-weight: 500;
  border: 1px solid transparent;
}
.qa-tag em { font-style: normal; opacity: .72; margin-left: 2px; }
.qa-tag-intent { background: #eef2ff; color: #3730a3; border-color: #dfe3ff; }
.qa-tag-retrieval { background: #ecfdf5; color: #047857; border-color: #d1fae5; }
.qa-tag-level { background: #fff7ed; color: #b45309; border-color: #fed7aa; }
.qa-tag-skip { background: #f1f5f9; color: #64748b; border-color: #e2e8f0; }
/* S4：审核结论标签 */
.qa-tag-review-ok { background: #ecfdf5; color: #047857; border-color: #a7f3d0; }
.qa-tag-review-warn { background: #fff7ed; color: #b45309; border-color: #fed7aa; }

.qa-src, .qa-cot {
  margin-top: 10px;
  font-size: 12.5px;
}
.qa-src summary, .qa-cot summary {
  cursor: pointer;
  user-select: none;
  font-weight: 500;
}
.qa-src summary { color: #1e40af; }
.qa-cot summary { color: #7c3aed; }
.qa-src-item {
  margin-top: 8px;
  padding: 11px 14px;
  background: #f1f5f9;
  border-left: 3px solid #1e40af;
  border-radius: 0 10px 10px 0;
  color: #475569;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}
.qa-cot-body {
  margin-top: 6px;
  padding: 11px 14px;
  background: #f5f3ff;
  border-radius: 10px;
  color: #5b21b6;
  line-height: 1.75;
  white-space: pre-wrap;
}
/* S3：结构化推理链（证据 → 推论 → 结论） */
.qa-cot-badge {
  margin-left: 8px;
  padding: 1px 7px;
  border-radius: 999px;
  background: #ede9fe;
  color: #6d28d9;
  font-size: 11px;
  font-weight: 500;
}
.qa-cot-chain { margin-top: 8px; }
.qa-cot-step {
  margin-bottom: 8px;
  padding: 10px 13px;
  background: #faf8ff;
  border-left: 3px solid #8b5cf6;
  border-radius: 0 10px 10px 0;
}
.qa-cot-step-h {
  font-weight: 600;
  color: #6d28d9;
  margin-bottom: 6px;
  font-size: 12.5px;
}
.qa-cot-step-h em { font-style: normal; font-weight: 400; opacity: .75; margin-left: 4px; }
.qa-cot-line {
  color: #5b21b6;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12.5px;
}
.qa-cot-conclusion { color: #1e293b; }
.qa-cot-meta {
  margin-top: 6px;
  font-size: 11.5px;
  color: #8b8fa3;
  line-height: 1.6;
}
.qa-cot-raw-h {
  font-weight: 600;
  font-size: 11.5px;
  opacity: .8;
  margin-bottom: 4px;
}
/* S4：审核闭环卡片 */
.qa-review {
  margin-top: 8px;
  padding: 10px 13px;
  background: #f8fafc;
  border-left: 3px solid #0f766e;
  border-radius: 0 10px 10px 0;
  font-size: 12px;
}
.qa-review-h {
  font-weight: 600;
  color: #0f766e;
  margin-bottom: 7px;
}
.qa-review-h em { font-style: normal; margin-left: 6px; color: #047857; }
.qa-review-h span { font-weight: 400; opacity: .75; margin-left: 6px; }
.qa-review-item { color: #475569; line-height: 1.7; margin-bottom: 3px; }
.qa-review-item b { font-weight: 600; color: #334155; }
.qa-review-st {
  display: inline-block;
  width: 17px;
  height: 17px;
  line-height: 17px;
  text-align: center;
  border-radius: 50%;
  margin-right: 6px;
  font-size: 10px;
  font-weight: 700;
  background: #e2e8f0;
  color: #475569;
}
.qa-review-st.st-pass { background: #d1fae5; color: #047857; }
.qa-review-st.st-warn { background: #fef3c7; color: #b45309; }
.qa-review-st.st-fail { background: #fee2e2; color: #b91c1c; }
.qa-review-caveat {
  margin-top: 7px;
  padding: 7px 10px;
  background: #fff7ed;
  color: #9a3412;
  border-radius: 8px;
  line-height: 1.6;
}
.qa-review-score {
  margin-top: 7px;
  font-size: 11px;
  color: #8b8fa3;
  line-height: 1.7;
  word-break: break-word;
}

.qa-composer {
  flex-shrink: 0;
  padding: 14px 32px 18px;
  background: #f7f8fa;
}
.qa-input-pill {
  display: flex;
  align-items: center;
  gap: 10px;
  background: #fff;
  border: 1.5px solid #dde3ec;
  border-radius: 26px;
  padding: 8px 8px 8px 22px;
  transition: border-color 0.2s, box-shadow 0.2s;
}
.qa-input-pill:focus-within {
  border-color: #1e40af;
  box-shadow: 0 4px 20px rgba(30, 64, 175, 0.10);
}
.qa-input-pill input {
  flex: 1;
  border: none;
  outline: none;
  font-size: 14.5px;
  background: transparent;
  color: #1e293b;
}
.qa-send {
  width: 40px;
  height: 40px;
  border-radius: 50%;
  border: none;
  background: #1e40af;
  color: #fff;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.2s, transform 0.1s;
}
.qa-send:hover:not(:disabled) { background: #1e3a8a; }
.qa-send:active:not(:disabled) { transform: scale(0.94); }
.qa-send:disabled { background: #b0bec5; cursor: not-allowed; }
.qa-note {
  margin-top: 10px;
  text-align: center;
  font-size: 11.5px;
  color: #b0bec5;
}

@media (max-width: 992px) {
  .qa-page { height: calc(100vh - 56px); }
}
@media (max-width: 768px) {
  .qa-topbar { padding: 14px 16px; }
  .qa-topbar-title { font-size: 17px; }
  .qa-chat { padding: 18px 14px 10px; }
  .qa-col { max-width: 82%; }
  .qa-composer { padding: 10px 14px 14px; }
}
</style>