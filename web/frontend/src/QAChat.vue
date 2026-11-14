<template>
  <!-- 改造 QA：悬浮问答机器人（独立组件，双模式，不侵入原有代码） -->
  <div class="qa-widget">
    <div v-if="fullscreen" class="qa-backdrop" @click="fullscreen = false"></div>
    <div v-if="open" :class="['qa-panel', { 'qa-fullscreen': fullscreen }]">
      <div class="qa-header">
        <div class="qa-title"><span class="qa-dot"></span>医学问答 · 基于知识图谱</div>
        <div class="qa-actions">
          <button class="qa-icon-btn" :title="fullscreen ? '退出全屏' : '全屏展开'" @click="fullscreen = !fullscreen">
            <svg v-if="!fullscreen" xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
            <svg v-else xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
          </button>
          <button class="qa-icon-btn" title="关闭" @click="open = false">
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>
          </button>
        </div>
      </div>
      <div class="qa-main">
        <div class="qa-msgs" ref="msgBox">
          <div v-for="(m, i) in messages" :key="i" :class="['qa-msg', m.role]">
            <div class="qa-avatar">{{ m.role === 'user' ? '我' : '医' }}</div>
            <div class="qa-body">
              <div class="qa-bubble">{{ m.text }}</div>
              <details v-if="m.knowledges && m.knowledges.length" class="qa-know" :open="fullscreen">
                <summary>依据知识（{{ m.knowledges.length }} 条）</summary>
                <div v-for="(k, j) in m.knowledges" :key="j" class="qa-kitem">{{ k }}</div>
              </details>
            </div>
          </div>
          <div v-if="loading" class="qa-msg assistant">
            <div class="qa-avatar">医</div>
            <div class="qa-body"><div class="qa-bubble qa-loading">正在检索知识并思考…</div></div>
          </div>
        </div>
        <div v-if="fullscreen" class="qa-side">
          <div class="qa-side-title">最近一次回答的依据</div>
          <template v-if="lastKnowledges.length">
            <div v-for="(k, j) in lastKnowledges" :key="j" class="qa-sitem">{{ k }}</div>
          </template>
          <div v-else class="qa-empty">提问后这里显示检索到的知识</div>
        </div>
      </div>
      <div class="qa-input">
        <input v-model="question" :disabled="loading" placeholder="输入医学问题，回车提问…" name="qa-question" @keyup.enter="ask" />
        <button :disabled="loading || !question.trim()" @click="ask">提问</button>
      </div>
    </div>
    <button class="qa-fab" @click="toggle" :title="open ? '关闭问答' : '打开医学问答'">
      <svg v-if="!open" xmlns="http://www.w3.org/2000/svg" width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="4" y="8" width="16" height="12" rx="3"/><circle cx="9" cy="14" r="1.4" fill="currentColor"/><circle cx="15" cy="14" r="1.4" fill="currentColor"/><line x1="12" y1="2" x2="12" y2="5"/><circle cx="12" cy="1.6" r="1.2" fill="currentColor"/></svg>
      <svg v-else xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>
    </button>
  </div>
</template>

<script setup>
import { ref, computed, nextTick } from 'vue'

const API_BASE_URL = ''; // 走 vite 代理（QA 无独立端口，frp 单端口方案）
const open = ref(false)
const fullscreen = ref(false)
const question = ref('')
const loading = ref(false)
const msgBox = ref(null)
const messages = ref([
  { role: 'assistant', text: '你好，我是医学问答助手。提问后我会先检索医学知识图谱，再严格依据检索到的知识作答，并给出依据。', knowledges: [] }
])

const lastKnowledges = computed(() => {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    if (messages.value[i].role === 'assistant' && messages.value[i].knowledges?.length) {
      return messages.value[i].knowledges
    }
  }
  return []
})

const toggle = () => {
  open.value = !open.value
  if (!open.value) fullscreen.value = false
}

const scrollBottom = async () => {
  await nextTick()
  if (msgBox.value) msgBox.value.scrollTop = msgBox.value.scrollHeight
}

const ask = async () => {
  const q = question.value.trim()
  if (!q || loading.value) return
  messages.value.push({ role: 'user', text: q, knowledges: [] })
  question.value = ''
  loading.value = true
  await scrollBottom()
  try {
    const resp = await fetch(`${API_BASE_URL}/qa`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q })
    })
    const data = await resp.json()
    messages.value.push({ role: 'assistant', text: data.answer || '（无返回内容）', knowledges: data.knowledges || [] })
  } catch (e) {
    messages.value.push({ role: 'assistant', text: '请求出错：' + e.message + '（请确认后端服务已启动）', knowledges: [] })
  }
  loading.value = false
  await scrollBottom()
}
</script>

<style scoped>
.qa-widget { position: fixed; right: 24px; bottom: 24px; z-index: 9999; }
.qa-backdrop { position: fixed; inset: 0; z-index: 9998; background: rgba(15, 25, 40, 0.35); backdrop-filter: blur(3px); }
.qa-fab {
  width: 58px; height: 58px; border-radius: 50%; border: none; cursor: pointer;
  background: linear-gradient(135deg, #1e40af, #1e3a8a); color: #fff;
  box-shadow: 0 6px 20px rgba(30, 64, 175, 0.45);
  display: flex; align-items: center; justify-content: center;
  transition: transform 0.25s ease, box-shadow 0.25s ease;
}
.qa-fab:hover { transform: scale(1.1) rotate(8deg); box-shadow: 0 10px 28px rgba(30, 64, 175, 0.55); }
.qa-panel {
  position: absolute; right: 0; bottom: 72px;
  width: 400px; height: 560px; background: #fff; border-radius: 16px;
  box-shadow: 0 16px 48px rgba(0, 0, 0, 0.22); display: flex; flex-direction: column; overflow: hidden;
  border: 1px solid #e2e8f0; transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
}
.qa-panel.qa-fullscreen {
  position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%);
  right: auto; bottom: auto; width: 86vw; height: 82vh; max-width: 1100px; border-radius: 18px; z-index: 10000;
}
.qa-header {
  background: linear-gradient(135deg, #1e40af, #1e3a8a); color: #fff;
  padding: 13px 16px; display: flex; justify-content: space-between; align-items: center; flex-shrink: 0;
}
.qa-title { font-size: 15px; font-weight: 600; display: flex; align-items: center; gap: 8px; }
.qa-dot { width: 9px; height: 9px; border-radius: 50%; background: #34d396; display: inline-block; }
.qa-actions { display: flex; gap: 6px; }
.qa-icon-btn {
  background: rgba(255,255,255,0.15); border: none; color: #fff; cursor: pointer;
  width: 32px; height: 32px; border-radius: 8px; display: flex; align-items: center; justify-content: center;
  transition: background 0.2s;
}
.qa-icon-btn:hover { background: rgba(255,255,255,0.28); }
.qa-main { flex: 1; display: flex; overflow: hidden; min-height: 0; }
.qa-msgs { flex: 1; overflow-y: auto; padding: 16px; background: #f8faff; min-width: 0; }
.qa-msg { display: flex; gap: 10px; margin-bottom: 16px; }
.qa-msg.user { flex-direction: row-reverse; }
.qa-avatar {
  width: 34px; height: 34px; border-radius: 50%; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center; font-size: 13px; color: #fff;
}
.qa-msg.assistant .qa-avatar { background: #1e40af; }
.qa-msg.user .qa-avatar { background: #64748b; }
.qa-body { max-width: 78%; }
.qa-fullscreen .qa-body { max-width: 85%; }
.qa-bubble {
  padding: 10px 14px; border-radius: 12px; font-size: 13.5px; line-height: 1.65;
  white-space: pre-wrap; word-break: break-word;
}
.qa-msg.assistant .qa-bubble { background: #fff; color: #1e293b; border: 1px solid #e2e8f0; border-top-left-radius: 3px; }
.qa-msg.user .qa-bubble { background: #1e40af; color: #fff; border-top-right-radius: 3px; }
.qa-loading { color: #1e40af; animation: qaPulse 1.4s ease-in-out infinite; }
@keyframes qaPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.45; } }
.qa-know { margin-top: 8px; font-size: 12px; }
.qa-know summary { cursor: pointer; color: #1e40af; user-select: none; }
.qa-kitem {
  margin-top: 6px; padding: 8px 10px; background: #eff6ff; border-radius: 8px;
  color: #334155; line-height: 1.55; white-space: pre-wrap; word-break: break-word;
}
.qa-side {
  width: 320px; flex-shrink: 0; border-left: 1px solid #e2e8f0;
  padding: 16px; overflow-y: auto; background: #fff;
}
.qa-side-title { font-size: 13px; font-weight: 600; color: #1e40af; margin-bottom: 12px; }
.qa-sitem {
  padding: 10px 12px; background: #eff6ff; border-radius: 10px;
  font-size: 12.5px; color: #334155; line-height: 1.6; margin-bottom: 10px;
  white-space: pre-wrap; word-break: break-word;
}
.qa-empty { color: #94a3b8; font-size: 13px; text-align: center; margin-top: 40px; }
.qa-input { display: flex; gap: 8px; padding: 12px 16px; border-top: 1px solid #e2e8f0; background: #fff; flex-shrink: 0; }
.qa-input input {
  flex: 1; border: 1px solid #cbd5e1; border-radius: 10px; padding: 10px 14px;
  font-size: 13.5px; outline: none; transition: border-color 0.2s;
}
.qa-input input:focus { border-color: #1e40af; }
.qa-input button {
  border: none; border-radius: 10px; padding: 0 22px; cursor: pointer;
  background: #1e40af; color: #fff; font-size: 13.5px; transition: background 0.2s;
}
.qa-input button:hover:not(:disabled) { background: #1e3a8a; }
.qa-input button:disabled { background: #94a3b8; cursor: not-allowed; }
/* ===== 移动端适配（改造QA） ===== */
@media screen and (max-width: 768px) {
  .qa-panel {
    position: fixed; left: 12px; right: 12px; top: auto; bottom: 12px;
    width: calc(100vw - 24px); height: 72vh;
  }
  .qa-panel.qa-fullscreen {
    width: calc(100vw - 16px); height: calc(100vh - 32px); max-width: none;
  }
  .qa-side { display: none; }
  .qa-body, .qa-fullscreen .qa-body { max-width: 88%; }
  .qa-fab { width: 52px; height: 52px; }
}
@media screen and (max-width: 480px) {
  .qa-title { font-size: 13.5px; }
  .qa-input { padding: 10px 12px; }
}

</style>