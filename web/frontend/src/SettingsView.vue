<template>
  <div class="settings-view">
    <div class="card">
      <div class="card-header mg-page-head">
        <div class="card-title mg-page-title">系统管理</div>
        <div class="tabs mg-tabs">
          <button v-for="t in tabs" :key="t.id" class="tab-btn mg-tab"
                  :class="{ active: tab === t.id }" @click="tab = t.id">{{ t.label }}</button>
        </div>
      </div>

      <!-- ============ 系统设置 ============ -->
      <div v-if="tab === 'settings'" class="panel">
        <p class="hint">设置修改后约 3 秒生效，请谨慎调整。</p>
        <div class="mg-table-scroll">
          <table class="kv-table">
            <thead><tr><th>项</th><th>当前值</th><th>来源</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="it in settingsItems" :key="it.key">
                <td class="k" data-label="设置项">{{ labels[it.key] || it.key }}</td>
                <td data-label="当前值">
                  <input v-if="it.readonly" type="text" :value="fmtVal(it.value)" disabled />
                  <input v-else-if="typeof it.value === 'boolean'" type="checkbox"
                         v-model="editVals[it.key]" />
                  <input v-else type="number" v-model.number="editVals[it.key]" />
                </td>
                <td data-label="来源"><span class="badge" :class="'src-' + it.source">{{ srcLabel(it.source) }}</span></td>
                <td class="desc" data-label="说明">{{ descs[it.key] || '' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="row-actions">
          <button class="btn mg-btn mg-btn--primary" :disabled="saving" @click="saveSettings">{{ saving ? '保存中…' : '保存设置' }}</button>
          <button class="btn mg-btn" @click="loadSettings">还原</button>
          <span v-if="settingsMsg" class="msg" :class="{ err: settingsErr }">{{ settingsMsg }}</span>
        </div>
      </div>

      <!-- ============ 用户管理 ============ -->
      <div v-if="tab === 'users'" class="panel">
        <div class="row-actions">
          <button class="btn mg-btn mg-btn--primary" @click="showCreate = !showCreate">{{ showCreate ? '收起' : '新建用户' }}</button>
          <button class="btn mg-btn" @click="loadUsers">刷新</button>
          <span v-if="usersMsg" class="msg" :class="{ err: usersErr }">{{ usersMsg }}</span>
        </div>
        <div v-if="showCreate" class="form-box">
          <label>用户名 <input v-model="nu.username" placeholder="登录名" /></label>
          <label>初始口令 <input v-model="nu.password" type="password" placeholder="≥6 位" /></label>
          <label>角色
            <select v-model="nu.role"><option value="user">用户</option><option value="admin">管理员</option></select>
          </label>
          <label class="chk"><input type="checkbox" v-model="nu.must_change_password" /> 首登强制改密</label>
          <button class="btn mg-btn mg-btn--primary" @click="createUser">创建</button>
        </div>
        <div class="mg-table-scroll">
          <table class="kv-table">
            <thead><tr><th>ID</th><th>用户名</th><th>角色</th><th>状态</th><th>创建时间</th><th>最近登录</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="u in users" :key="u.user_id">
                <td data-label="ID">{{ u.user_id }}</td>
                <td data-label="用户名">{{ u.username }} <span v-if="u.must_change_password" class="badge src-settings">待改密</span>
                    <span v-if="u.has_avatar" class="badge src-yaml">头像</span></td>
                <td data-label="角色">
                  <select :value="u.role" @change="patchUser(u, { role: $event.target.value })">
                    <option value="user">用户</option><option value="admin">管理员</option>
                  </select>
                </td>
                <td data-label="状态">
                  <select :value="u.status" @change="patchUser(u, { status: $event.target.value })">
                    <option value="active">启用</option><option value="disabled">停用</option>
                  </select>
                </td>
                <td class="desc" data-label="创建时间">{{ u.created_at }}</td>
                <td class="desc" data-label="最近登录">{{ u.last_login_at || '—' }}</td>
                <td class="ops" data-label="操作">
                  <button class="btn mg-btn mg-btn--tiny" @click="resetPw(u)">重置口令</button>
                  <button class="btn mg-btn mg-btn--tiny" @click="kickUser(u)">强制下线</button>
                  <button class="btn mg-btn mg-btn--tiny mg-btn--danger" @click="deleteUser(u)">删除</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="resetTarget" class="form-box">
          <label>为 <b>{{ resetTarget.username }}</b> 设置新口令
            <input v-model="resetPwVal" type="password" placeholder="≥6 位" /></label>
          <button class="btn mg-btn mg-btn--primary" @click="doResetPw">确认重置</button>
          <button class="btn mg-btn" @click="resetTarget = null">取消</button>
        </div>
      </div>

      <!-- ============ 审计日志 ============ -->
      <div v-if="tab === 'audit'" class="panel">
        <div class="row-actions">
          <select v-model="auditAction">
            <option value="">全部动作</option>
            <option v-for="a in auditActions" :key="a" :value="a">{{ a }}</option>
          </select>
          <button class="btn mg-btn" @click="loadAudit">查询</button>
          <span class="msg">共 {{ auditTotal }} 条</span>
        </div>
        <div class="mg-table-scroll">
          <table class="kv-table">
            <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>详情</th><th>IP</th></tr></thead>
            <tbody>
              <tr v-for="a in auditItems" :key="a.id">
                <td class="desc" data-label="时间">{{ a.ts }}</td>
                <td data-label="操作人">{{ a.actor || '—' }}</td>
                <td data-label="动作"><span class="badge src-default">{{ a.action }}</span></td>
                <td class="desc" data-label="对象">{{ a.target || '—' }}</td>
                <td class="desc" data-label="详情">{{ a.detail || '' }}</td>
                <td class="desc" data-label="IP">{{ a.ip || '' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="row-actions">
          <button class="btn mg-btn" :disabled="auditOffset === 0" @click="auditOffset -= 50; loadAudit()">上一页</button>
          <button class="btn mg-btn" :disabled="auditOffset + 50 >= auditTotal" @click="auditOffset += 50; loadAudit()">下一页</button>
        </div>
      </div>

      <!-- ============ 数据备份 ============ -->
      <div v-if="tab === 'backup'" class="panel">
        <p class="hint">SQLite 全量备份 + PDF 归档（tar.gz），保留最近 {{ backupsKeep }} 份；系统每日自动备份一次（当日已有则跳过）。</p>
        <div class="row-actions">
          <button class="btn mg-btn mg-btn--primary" :disabled="backupRunning" @click="runBackup">
            {{ backupRunning ? '备份中…' : '立即备份' }}</button>
          <button class="btn mg-btn" @click="loadBackups">刷新</button>
          <span v-if="backupMsg" class="msg" :class="{ err: backupErr }">{{ backupMsg }}</span>
        </div>
        <div class="mg-table-scroll">
          <table class="kv-table">
            <thead><tr><th>文件</th><th>大小</th><th>时间</th></tr></thead>
            <tbody>
              <tr v-for="b in backups" :key="b.name">
                <td class="desc" data-label="文件">{{ b.name }}</td>
                <td data-label="大小">{{ fmtSize(b.size) }}</td>
                <td class="desc" data-label="时间">{{ b.mtime }}</td>
              </tr>
              <tr v-if="!backups.length"><td colspan="3" class="desc">暂无备份</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- ============ 品牌 Logo ============ -->
      <div v-if="tab === 'brand'" class="panel">
        <p class="hint">更换后在侧栏、登录页、问答欢迎区三处同步生效；未上传时使用默认蛇杖图标。支持 PNG / JPG / WebP，不超过 1MB。</p>
        <div class="brand-panel">
          <div class="brand-preview">
            <img v-if="brandCustom" :src="brandLogoUrl + '&t=' + brandPreviewKey" alt="当前 Logo" />
            <span v-else class="brand-preview-default">⚕</span>
          </div>
          <div class="brand-ops">
            <p class="brand-state">当前：<b>{{ brandCustom ? '自定义 Logo' : '默认蛇杖图标' }}</b></p>
            <div class="row-actions">
              <label class="btn mg-btn mg-btn--primary brand-upload">
                选择图片上传
                <input type="file" accept="image/png,image/jpeg,image/webp" @change="uploadBrandLogo" />
              </label>
              <button class="btn mg-btn" :disabled="!brandCustom" @click="resetBrandLogo">恢复默认蛇杖</button>
            </div>
            <span v-if="brandMsg" class="msg" :class="{ err: brandErr }">{{ brandMsg }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, watch } from 'vue'
import { brandCustom, brandLogoUrl, refreshBrand } from './brand'

const tabs = [
  { id: 'settings', label: '系统设置' },
  { id: 'users', label: '用户管理' },
  { id: 'brand', label: '品牌 Logo' },
  { id: 'audit', label: '审计日志' },
  { id: 'backup', label: '数据备份' },
]
const tab = ref('settings')

const labels = {
  ext_enabled: '外源语料参与问答', doc_quota_gl: 'GL 段配额', doc_quota_lb: '上传文档段配额',
  index_auto_refresh: '上传后自动更新索引', upload_max_mb: '单文件上限 (MB)',
  session_ttl_hours: '会话有效期 (小时)', allow_anonymous: '匿名只读访问',
  rewrite_enabled: '查询改写', rewrite_llm_enabled: 'LLM 查询改写',
}
const descs = {
  ext_enabled: '关闭时问答只用内置指南（评测基准口径）',
  doc_quota_gl: '最终证据中指南段数上限',
  doc_quota_lb: '最终证据中上传文档段数上限（0=上传文档不进证据）',
  index_auto_refresh: '上传成功后自动增量写入 ext 索引',
  upload_max_mb: '单个 PDF 上传大小上限',
  session_ttl_hours: '登录会话有效期',
  allow_anonymous: '开启后未登录可浏览/搜索/问答（PDF 永不开放）',
  rewrite_enabled: '锁评测 profile，此处只读',
  rewrite_llm_enabled: '锁评测 profile，此处只读',
}
const srcLabel = (s) => ({ settings: '设置表', yaml: 'YAML', default: '默认', profile: 'profile' }[s] || s)
const fmtVal = (v) => (typeof v === 'boolean' ? (v ? '开' : '关') : String(v))

// ---- 品牌 Logo ----
const brandPreviewKey = ref(0)
const brandMsg = ref(''), brandErr = ref(false)
async function uploadBrandLogo(ev) {
  const file = ev.target.files?.[0]
  ev.target.value = ''
  if (!file) return
  brandMsg.value = ''; brandErr.value = false
  try {
    const r = await fetch('/qa/admin/brand/logo', {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file,
    })
    const d = await r.json().catch(() => ({}))
    if (!r.ok || !d.ok) { brandMsg.value = d.error || '上传失败'; brandErr.value = true; return }
    brandMsg.value = '上传成功，三处已同步生效'
  } catch (e) { brandMsg.value = '上传失败：' + e.message; brandErr.value = true; return }
  await refreshBrand()
  brandPreviewKey.value++
}
async function resetBrandLogo() {
  brandMsg.value = ''; brandErr.value = false
  try {
    const r = await fetch('/qa/admin/brand/logo', { method: 'DELETE' })
    const d = await r.json().catch(() => ({}))
    if (!r.ok || !d.ok) { brandMsg.value = d.error || '恢复失败'; brandErr.value = true; return }
    brandMsg.value = '已恢复默认蛇杖图标'
  } catch (e) { brandMsg.value = '恢复失败：' + e.message; brandErr.value = true; return }
  await refreshBrand()
  brandPreviewKey.value++
}

// ---- 系统设置 ----
const settingsItems = ref([])
const editVals = reactive({})
const saving = ref(false)
const settingsMsg = ref(''), settingsErr = ref(false)

async function loadSettings() {
  const r = await fetch('/qa/admin/settings')
  const d = await r.json().catch(() => ({}))
  if (!d.ok) { settingsMsg.value = d.error || '加载失败'; settingsErr.value = true; return }
  settingsItems.value = d.items || []
  for (const k of Object.keys(editVals)) delete editVals[k]
  for (const it of settingsItems.value) {
    if (!it.readonly) editVals[it.key] = it.value
  }
}
async function saveSettings() {
  saving.value = true; settingsMsg.value = ''; settingsErr.value = false
  try {
    const payload = {}
    for (const it of settingsItems.value) if (!it.readonly) payload[it.key] = editVals[it.key]
    const r = await fetch('/qa/admin/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ settings: payload })
    })
    const d = await r.json().catch(() => ({}))
    if (!d.ok) { settingsMsg.value = d.error || '保存失败'; settingsErr.value = true }
    else { settingsMsg.value = '已保存（≤3 秒热生效）'; await loadSettings() }
  } finally { saving.value = false }
}

// ---- 用户管理 ----
const users = ref([])
const showCreate = ref(false)
const nu = reactive({ username: '', password: '', role: 'user', must_change_password: true })
const usersMsg = ref(''), usersErr = ref(false)
const resetTarget = ref(null), resetPwVal = ref('')

async function loadUsers() {
  const r = await fetch('/qa/admin/users')
  const d = await r.json().catch(() => ({}))
  users.value = d.ok ? (d.items || []) : []
}
function flashUsers(msg, isErr) {
  usersMsg.value = msg; usersErr.value = !!isErr
  setTimeout(() => { usersMsg.value = '' }, 4000)
}
async function createUser() {
  const r = await fetch('/qa/admin/users', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(nu)
  })
  const d = await r.json().catch(() => ({}))
  if (!d.ok) return flashUsers(d.error || '创建失败', true)
  flashUsers('已创建 ' + nu.username)
  nu.username = ''; nu.password = ''
  showCreate.value = false
  await loadUsers()
}
async function patchUser(u, patch) {
  const r = await fetch('/qa/admin/users/' + u.user_id, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch)
  })
  const d = await r.json().catch(() => ({}))
  if (!d.ok) { flashUsers(d.error || '更新失败', true); await loadUsers(); return }
  flashUsers('已更新 ' + u.username)
  await loadUsers()
}
function resetPw(u) { resetTarget.value = u; resetPwVal.value = '' }
async function doResetPw() {
  const r = await fetch('/qa/admin/users/' + resetTarget.value.user_id + '/reset-password', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password: resetPwVal.value })
  })
  const d = await r.json().catch(() => ({}))
  if (!d.ok) return flashUsers(d.error || '重置失败', true)
  flashUsers('已重置并下线该用户全部会话')
  resetTarget.value = null
  await loadUsers()
}
async function kickUser(u) {
  const r = await fetch('/qa/admin/users/' + u.user_id + '/sessions', { method: 'DELETE' })
  const d = await r.json().catch(() => ({}))
  flashUsers(d.ok ? ('已下线 ' + u.username + ' 的 ' + (d.kicked_sessions || 0) + ' 个会话') : (d.error || '操作失败'), !d.ok)
}
async function deleteUser(u) {
  if (!confirm('确认删除用户 ' + u.username + '？该操作不可恢复。')) return
  const r = await fetch('/qa/admin/users/' + u.user_id, { method: 'DELETE' })
  const d = await r.json().catch(() => ({}))
  if (!d.ok) return flashUsers(d.error || '删除失败', true)
  flashUsers('已删除 ' + u.username)
  await loadUsers()
}

// ---- 审计日志 ----
const auditItems = ref([]), auditTotal = ref(0), auditOffset = ref(0)
const auditAction = ref(''), auditActions = ref([])
async function loadAudit() {
  const q = new URLSearchParams({ limit: 50, offset: auditOffset.value })
  if (auditAction.value) q.set('action', auditAction.value)
  const r = await fetch('/qa/admin/audit?' + q)
  const d = await r.json().catch(() => ({}))
  if (!d.ok) return
  auditItems.value = d.items || []
  auditTotal.value = d.total || 0
  const acts = new Set(auditActions.value)
  for (const a of auditItems.value) acts.add(a.action)
  auditActions.value = [...acts].sort()
}

// ---- 数据备份 ----
const backups = ref([]), backupsKeep = ref(7)
const backupRunning = ref(false), backupMsg = ref(''), backupErr = ref(false)
async function loadBackups() {
  const r = await fetch('/qa/admin/backups')
  const d = await r.json().catch(() => ({}))
  if (d.ok) { backups.value = d.items || []; backupsKeep.value = d.keep || 7 }
}
async function runBackup() {
  backupRunning.value = true; backupMsg.value = ''; backupErr.value = false
  try {
    const r = await fetch('/qa/admin/backup', { method: 'POST' })
    const d = await r.json().catch(() => ({}))
    if (!d.ok) { backupMsg.value = d.error || '备份失败'; backupErr.value = true }
    else backupMsg.value = '备份完成：' + (d.db || '') + (d.pdfs ? ' + ' + d.pdfs : '')
    await loadBackups()
  } finally { backupRunning.value = false }
}
function fmtSize(n) {
  if (n > 1048576) return (n / 1048576).toFixed(1) + ' MB'
  if (n > 1024) return (n / 1024).toFixed(1) + ' KB'
  return n + ' B'
}

watch(tab, (t) => {
  if (t === 'settings') loadSettings()
  else if (t === 'users') loadUsers()
  else if (t === 'brand') { refreshBrand(); brandPreviewKey.value++ }
  else if (t === 'audit') loadAudit()
  else if (t === 'backup') loadBackups()
})
onMounted(loadSettings)
</script>

<style scoped>
.settings-view { width: 100%; height: 100%; overflow-y: auto; padding: 0; margin: 0; }
/* 页头直接落在浅灰底上，与其他页面标题同一位置；内容面板才是白卡 */
.card { background: transparent; border: none; border-radius: 0; padding: 0; }
.card-header { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 16px; flex-wrap: wrap; gap: 10px; padding: 0; border: none; background: transparent; }
.card-title { font-size: 18px; font-weight: 600; color: var(--mg-text); }
.panel { background: var(--mg-surface); border: 1px solid var(--mg-border); border-radius: var(--mg-radius); box-shadow: var(--mg-shadow); padding: 20px 22px; }
.tabs { display: flex; gap: 6px; }
.tab-btn { border: 1px solid #d7dee8; background: #f8fafc; color: #475569; padding: 6px 14px; border-radius: 8px; cursor: pointer; font-size: 13px; }
.tab-btn.active { background: #2e6edf; border-color: #2e6edf; color: #fff; }
.hint { color: #64748b; font-size: 13px; line-height: 1.7; margin: 4px 0 14px; }
.kv-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.kv-table th { text-align: left; padding: 8px 10px; background: #f6f8fb; color: #64748b; border-bottom: 1px solid #e2e8f0; white-space: nowrap; }
.kv-table td { padding: 8px 10px; border-bottom: 1px solid #f1f5f9; color: #334155; }
.kv-table .k { font-weight: 600; white-space: nowrap; }
.kv-table .desc { color: #8c9bab; font-size: 12px; }
.kv-table input[type="text"], .kv-table input[type="number"], .kv-table select { padding: 5px 8px; border: 1px solid #d7dee8; border-radius: 6px; width: 110px; }
.kv-table input:disabled { background: #f1f5f9; color: #94a3b8; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 11px; background: #eef2f7; color: #64748b; }
.src-settings { background: #dcfce7; color: #15803d; }
.src-yaml { background: #e0e7ff; color: #4338ca; }
.src-default { background: #f1f5f9; color: #64748b; }
.src-profile { background: #fef3c7; color: #92400e; }
.row-actions { display: flex; gap: 10px; align-items: center; margin: 12px 0; flex-wrap: wrap; }
.btn { border: 1px solid #d7dee8; background: #fff; color: #334155; padding: 7px 14px; border-radius: 8px; cursor: pointer; font-size: 13px; }
.btn:hover { background: #f6f8fb; }
.btn.primary { background: #2e6edf; border-color: #2e6edf; color: #fff; }
.btn.primary:hover { background: #245bc2; }
.btn.primary:disabled { opacity: .6; cursor: default; }
.btn.tiny { padding: 3px 8px; font-size: 12px; }
.btn.danger { color: #dc2626; border-color: #fecaca; }
.form-box { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; background: #f8fafc; border: 1px dashed #d7dee8; border-radius: 8px; padding: 12px; margin-bottom: 12px; font-size: 13px; }
.form-box label { display: flex; align-items: center; gap: 6px; color: #475569; }
.form-box input, .form-box select { padding: 6px 8px; border: 1px solid #d7dee8; border-radius: 6px; }
.form-box .chk { cursor: pointer; }
.msg { font-size: 13px; color: #15803d; }
.msg.err { color: #dc2626; }
.ops { white-space: nowrap; display: flex; gap: 4px; }

/* 品牌 Logo 面板 */
.brand-panel { display: flex; gap: 22px; align-items: center; flex-wrap: wrap; background: #f8fafc; border: 1px solid #e6ebf1; border-radius: 10px; padding: 20px; }
.brand-preview { width: 88px; height: 88px; border: 1px dashed #cbd5e1; border-radius: 12px; display: flex; align-items: center; justify-content: center; background: #fff; flex-shrink: 0; }
.brand-preview img { max-width: 72px; max-height: 72px; object-fit: contain; }
.brand-preview-default { font-size: 52px; color: #1e40af; line-height: 1; }
.brand-ops { flex: 1; min-width: 220px; }
.brand-state { margin: 0 0 6px; font-size: 13px; color: #475569; }
.brand-state b { color: #1e40af; }
.brand-upload { position: relative; overflow: hidden; cursor: pointer; }
.brand-upload input[type="file"] { position: absolute; inset: 0; opacity: 0; cursor: pointer; width: 100%; }

/* ===== 窄屏：表格转卡片，避免横向挤成一条 */ 
@media (max-width: 768px) {
  .settings-view { padding: 0; }
  .card { padding: 0; }
  .panel { padding: 14px; }
  .card-header { align-items: flex-start; gap: 10px; }
  .card-title { font-size: 16px; }
  .tabs { width: 100%; }
  .kv-table thead { display: none; }
  .kv-table, .kv-table tbody, .kv-table tr, .kv-table td { display: block; width: 100%; }
  .kv-table tr {
    border: 1px solid var(--mg-border);
    border-radius: 12px;
    padding: 8px 12px;
    margin-bottom: 10px;
    background: var(--mg-surface);
  }
  .kv-table td {
    display: grid;
    grid-template-columns: 84px minmax(0, 1fr);
    gap: 8px;
    align-items: center;
    padding: 6px 0;
    border-bottom: 1px dashed #eef2f7;
    white-space: normal;
  }
  .kv-table td:last-child { border-bottom: none; }
  .kv-table td::before { content: attr(data-label); font-size: 11px; color: var(--mg-faint); }
  .kv-table .k { white-space: normal; }
  .kv-table input[type="text"], .kv-table input[type="number"], .kv-table select { width: 100%; }
  .kv-table .ops { display: flex; flex-wrap: wrap; }
  .form-box { flex-direction: column; align-items: stretch; }
  .form-box label { justify-content: space-between; }
  .row-actions { gap: 8px; }
}
</style>
