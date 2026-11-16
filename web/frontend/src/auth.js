// P1 登录态（S8 底座）：/auth/me 探测 + 登录/登出。Cookie mg_sid 由浏览器自动携带。
// S8-P6：匿名态感知——allow_anonymous 开时 /auth/me 返回 anonymous 标记，前端放行 QA 页。
import { ref, computed } from 'vue'

export const user = ref(null)          // {username, role, user_id} | null
export const isAnonymous = ref(false)  // S8-P6：true = 匿名访客（仅 QA 可用）
export const allowAnonymous = ref(false) // S8-P7：服务端允许匿名访问（登录页据此显示访客入口）
export const authChecked = ref(false)  // 首次 /auth/me 是否已返回
export const isAdmin = computed(() => !!user.value && user.value.role === 'admin')

export function enterGuestMode() {
  isAnonymous.value = true
}

export async function fetchMe() {
  try {
    const r = await fetch('/auth/me')
    if (r.ok) {
      const d = await r.json()
      if (d.anonymous) {
        user.value = null
        allowAnonymous.value = true
        // S8-P7：不再自动进访客模式——显示登录页 + 访客角标，由用户选择
      } else {
        user.value = d
        isAnonymous.value = false
        allowAnonymous.value = false
      }
    } else {
      user.value = null
      isAnonymous.value = false
      allowAnonymous.value = false
    }
  } catch (e) {
    user.value = null
    isAnonymous.value = false
    allowAnonymous.value = false
  } finally {
    authChecked.value = true
  }
  return user.value
}

export async function login(username, password) {
  const r = await fetch('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password })
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok || !data.ok) {
    throw new Error(data.detail || data.error || ('登录失败 HTTP ' + r.status))
  }
  user.value = {
    username: data.username,
    role: data.role,
    user_id: data.user_id,
    must_change_password: !!data.must_change_password
  }
  // 同步完整档案（avatar_url / must_change_password 以 /auth/me 为准）
  await fetchMe()
  return user.value
}

export async function logout() {
  try { await fetch('/auth/logout', { method: 'POST' }) } catch (e) { /* noop */ }
  user.value = null
  isAnonymous.value = false
  // 保留 allowAnonymous——登出后登录页仍需显示访客角标
}
