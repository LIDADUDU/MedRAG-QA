// 品牌 Logo 共享状态：三处（侧栏/登录页/欢迎区）统一，默认蛇杖。
import { ref } from 'vue'

export const brandCustom = ref(false)   // 是否有自定义 logo
export const brandKey = ref(0)          // 缓存破坏：上传/删除后自增
export const brandLogoUrl = ref('')     // 带版本号的图片 URL

// 事件：各组件监听后立即刷新（避免首次加载竞态）
const listeners = new Set()
export function onBrandChange(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

function emit() {
  brandLogoUrl.value = '/qa/brand/logo?v=' + brandKey.value
  for (const fn of listeners) {
    try { fn() } catch (e) { /* noop */ }
  }
}

export async function refreshBrand() {
  try {
    const r = await fetch('/qa/brand/logo/info')
    const d = await r.json().catch(() => ({}))
    brandCustom.value = !!d.custom
  } catch (e) {
    brandCustom.value = false
  }
  brandKey.value++
  emit()
}

// 首屏探测一次（登录页未登录也调，接口公开）
refreshBrand()
