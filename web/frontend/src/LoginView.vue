<script setup>
import { ref } from 'vue'
import { login } from './auth'
import BrandLogo from './BrandLogo.vue'

const username = ref('')
const password = ref('')
const busy = ref(false)
const errMsg = ref('')

const emit = defineEmits(['ok'])

async function submit() {
  if (!username.value.trim() || !password.value) {
    errMsg.value = '请输入用户名和密码'
    return
  }
  busy.value = true
  errMsg.value = ''
  try {
    await login(username.value.trim(), password.value)
    emit('ok')
  } catch (e) {
    errMsg.value = e.message === 'invalid credentials' ? '用户名或密码错误' : e.message
    password.value = ''
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <div class="login-card">
      <div class="login-logo"><BrandLogo :size="52" glow /></div>
      <h1>医学知识问答系统</h1>
      <p class="login-sub">请登录后使用问答、知识图谱与指南知识库</p>
      <form @submit.prevent="submit">
        <label>
          <span>用户名</span>
          <input v-model="username" autocomplete="username" placeholder="用户名" />
        </label>
        <label>
          <span>密码</span>
          <input v-model="password" type="password" autocomplete="current-password" placeholder="密码" @keyup.enter="submit" />
        </label>
        <button type="submit" :disabled="busy">{{ busy ? '登录中…' : '登 录' }}</button>
      </form>
      <div v-if="errMsg" class="login-err">{{ errMsg }}</div>
    </div>
  </div>
</template>

<style scoped>
.login-wrap { min-height: 100vh; display: flex; align-items: center; justify-content: center; background: #f1f5f9; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; }
.login-card { width: 360px; background: #fff; border-radius: 14px; padding: 36px 32px 28px; box-shadow: 0 8px 28px rgba(15, 23, 42, .08); text-align: center; }
.login-logo { width: 52px; height: 52px; margin: 0 auto 14px; display: flex; align-items: center; justify-content: center; }
h1 { margin: 0 0 6px; font-size: 20px; font-weight: 700; color: #1e40af; animation: login-glow-title 4s ease-in-out infinite; }
@keyframes login-glow-title {
  0%, 100% { text-shadow: 0 0 6px rgba(30,64,175,.16), 0 0 18px rgba(30,64,175,.08); }
  50%      { text-shadow: 0 0 14px rgba(30,64,175,.42), 0 0 32px rgba(46,110,223,.20), 0 0 54px rgba(46,110,223,.10); }
}
@media (prefers-reduced-motion: reduce) {
  h1 { animation: none; }
}
.login-sub { margin: 0 0 22px; font-size: 12px; color: #64748b; }
form { display: flex; flex-direction: column; gap: 14px; text-align: left; }
label span { display: block; font-size: 12px; color: #475569; margin-bottom: 6px; }
input { width: 100%; box-sizing: border-box; padding: 10px 12px; border: 1px solid #d7dee8; border-radius: 8px; font-size: 16px; outline: none; }
input:focus { border-color: #1e40af; }
button { margin-top: 6px; padding: 11px; border: none; border-radius: 8px; background: #1e40af; color: #fff; font-size: 14px; cursor: pointer; }
button:disabled { opacity: .6; cursor: default; }
.login-err { margin-top: 14px; font-size: 12px; color: #b91c1c; }
@media (max-width: 768px) {
  .login-wrap { padding: 16px; }
  .login-card { width: 100%; max-width: 360px; padding: 28px 22px 24px; }
}
</style>
