<template>
  <div class="dlg-overlay" @click="!forced && $emit('close')">
    <div class="dlg" @click.stop>
      <div class="dlg-header">
        <div class="dlg-title">{{ forced ? '首次登录请修改密码' : '账户设置' }}</div>
        <button v-if="!forced" class="dlg-close" @click="$emit('close')">×</button>
      </div>

      <!-- 头像 -->
      <div v-if="!forced" class="sec">
        <div class="sec-title">头像</div>
        <div class="avatar-row">
          <span class="avatar-big" :style="{ background: avatarColor }">
            <img v-if="previewUrl" :src="previewUrl" alt="" />
            <template v-else>{{ avatarChar }}</template>
          </span>
          <div class="avatar-ops">
            <input ref="fileEl" type="file" accept="image/png,image/jpeg,image/webp" @change="onPick" />
            <div class="hint">支持 png / jpeg / webp，≤1MB</div>
            <button class="btn mg-btn mg-btn--primary" :disabled="!picked || uploading" @click="uploadAvatar">
              {{ uploading ? '上传中…' : '上传头像' }}</button>
          </div>
        </div>
      </div>

      <!-- 修改密码 -->
      <div class="sec">
        <div class="sec-title">{{ forced ? '设置新口令' : '修改密码' }}</div>
        <div class="form">
          <label v-if="!forced">当前密码
            <input v-model="oldPw" type="password" autocomplete="current-password" /></label>
          <label>新密码
            <input v-model="newPw" type="password" autocomplete="new-password" placeholder="≥6 位" /></label>
          <label>确认新密码
            <input v-model="newPw2" type="password" autocomplete="new-password" /></label>
        </div>
      </div>

      <div v-if="msg" class="msg" :class="{ err }">{{ msg }}</div>
      <div class="dlg-footer">
        <button v-if="!forced" class="btn mg-btn" @click="$emit('close')">取消</button>
        <button class="btn mg-btn mg-btn--primary" :disabled="saving" @click="changePw">
          {{ saving ? '提交中…' : (forced ? '修改并进入系统' : '修改密码') }}</button>
      </div>
      <div class="hint foot-hint">修改密码后，其他设备上的登录会话将自动失效（会话互踢）。</div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { user, fetchMe } from './auth'

const props = defineProps({ forced: { type: Boolean, default: false } })
const emit = defineEmits(['close', 'updated'])

const oldPw = ref(''), newPw = ref(''), newPw2 = ref('')
const saving = ref(false), msg = ref(''), err = ref(false)
const fileEl = ref(null), picked = ref(null), previewUrl = ref(''), uploading = ref(false)

const avatarChar = computed(() => {
  const n = (user.value?.username || '?').trim()
  return n ? n[0].toUpperCase() : '?'
})
const avatarColor = computed(() => {
  const palette = ['#2e6edf', '#7c3aed', '#0891b2', '#059669', '#d97706', '#dc2626', '#db2777', '#4f46e5']
  const n = user.value?.username || ''
  let h = 0
  for (let i = 0; i < n.length; i++) h = (h * 31 + n.charCodeAt(i)) >>> 0
  return palette[h % palette.length]
})

function onPick(e) {
  const f = e.target.files && e.target.files[0]
  if (!f) return
  if (f.size > 1024 * 1024) { msg.value = '图片超过 1MB'; err.value = true; return }
  picked.value = f
  err.value = false; msg.value = ''
  const rd = new FileReader()
  rd.onload = () => { previewUrl.value = rd.result }
  rd.readAsDataURL(f)
}

async function uploadAvatar() {
  if (!picked.value) return
  uploading.value = true; msg.value = ''; err.value = false
  try {
    const r = await fetch('/auth/avatar', {
      method: 'POST',
      headers: { 'Content-Type': picked.value.type || 'image/png' },
      body: picked.value
    })
    const d = await r.json().catch(() => ({}))
    if (!d.ok) { msg.value = d.error || '上传失败'; err.value = true; return }
    msg.value = '头像已更新'
    await fetchMe()
    emit('updated')
  } finally { uploading.value = false }
}

async function changePw() {
  msg.value = ''; err.value = false
  if (!newPw.value || newPw.value.length < 6) { msg.value = '新密码至少 6 位'; err.value = true; return }
  if (newPw.value !== newPw2.value) { msg.value = '两次输入的新密码不一致'; err.value = true; return }
  if (!props.forced && !oldPw.value) { msg.value = '请输入当前密码'; err.value = true; return }
  saving.value = true
  try {
    const r = await fetch('/auth/change-password', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password: oldPw.value || '', new_password: newPw.value })
    })
    const d = await r.json().catch(() => ({}))
    if (!d.ok) { msg.value = d.error || '修改失败'; err.value = true; return }
    await fetchMe()   // 清 must_change_password 标记
    emit('updated')
    if (!props.forced) emit('close')
    else { msg.value = '密码已修改，正在进入系统…'; emit('close') }
  } finally { saving.value = false }
}

onMounted(() => {
  if (user.value?.avatar_url) previewUrl.value = user.value.avatar_url
})
</script>

<style scoped>
.dlg-overlay { position: fixed; inset: 0; background: rgba(15, 23, 42, .45); z-index: 300; display: flex; align-items: center; justify-content: center; }
.dlg { background: #fff; border-radius: 12px; width: 420px; max-width: calc(100vw - 32px); padding: 20px 22px; box-shadow: 0 18px 50px rgba(15, 23, 42, .22); }
.dlg-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.dlg-title { font-size: 16px; font-weight: 700; color: #1e293b; }
.dlg-close { border: none; background: none; font-size: 22px; color: #94a3b8; cursor: pointer; line-height: 1; }
.sec { margin: 14px 0; }
.sec-title { font-size: 13px; font-weight: 600; color: #475569; margin-bottom: 8px; }
.avatar-row { display: flex; gap: 14px; align-items: center; }
.avatar-big { width: 64px; height: 64px; border-radius: 50%; display: flex; align-items: center; justify-content: center; color: #fff; font-size: 24px; font-weight: 700; overflow: hidden; flex: none; }
.avatar-big img { width: 100%; height: 100%; object-fit: cover; }
.avatar-ops { display: flex; flex-direction: column; gap: 6px; }
.form { display: flex; flex-direction: column; gap: 10px; }
.form label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: #475569; }
.form input { padding: 8px 10px; border: 1px solid #d7dee8; border-radius: 8px; font-size: 16px; }
.hint { font-size: 12px; color: #94a3b8; }
.foot-hint { margin-top: 10px; }
.msg { font-size: 13px; color: #15803d; margin: 8px 0; }
.msg.err { color: #dc2626; }
.dlg-footer { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; }
.btn { border: 1px solid #d7dee8; background: #fff; color: #334155; padding: 8px 16px; border-radius: 8px; cursor: pointer; font-size: 13px; }
.btn.primary { background: #2e6edf; border-color: #2e6edf; color: #fff; }
.btn.primary:disabled { opacity: .6; cursor: default; }
@media (max-width: 768px) {
  .dlg { width: 100%; max-width: calc(100vw - 24px); max-height: calc(100dvh - 32px); overflow-y: auto; padding: 18px; }
  .avatar-row { flex-wrap: wrap; }
  .avatar-ops input[type=file] { max-width: 100%; }
}
</style>
