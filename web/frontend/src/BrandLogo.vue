<script setup>
// 品牌 Logo：默认 ⚕ 蛇杖；自定义时显示图片。三处（侧栏/登录页/欢迎区）共用。
import { computed } from 'vue'
import { brandCustom, brandLogoUrl } from './brand'

const props = defineProps({
  size: { type: Number, default: 48 },
  hero: { type: Boolean, default: false },  // 欢迎区大图标（带呼吸发光 + 手机缩小）
  glow: { type: Boolean, default: false },  // 是否发光（仅 hero 用）
})
const rootStyle = computed(() => ({ '--bsize': props.size + 'px' }))

function onImgError() {
  // 图片损坏时回退默认蛇杖
  brandCustom.value = false
}
</script>

<template>
  <span class="brand-logo" :class="{ 'brand-logo--hero': hero, 'brand-logo--glow': glow }"
        :style="rootStyle">
    <img v-if="brandCustom" :src="brandLogoUrl" class="brand-logo-img" alt="品牌标识"
         @error="onImgError" />
    <span v-else class="brand-logo-rod">⚕</span>
  </span>
</template>

<style scoped>
.brand-logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--bsize);
  height: var(--bsize);
  flex-shrink: 0;
  vertical-align: middle;
}
.brand-logo-rod {
  font-size: var(--bsize);
  line-height: 1;
  color: #1e293b;
}
.brand-logo-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

/* 欢迎区大图标：柔和蓝色光晕呼吸（文字用 text-shadow，图片用 drop-shadow） */
@keyframes brand-glow-text {
  0%, 100% { text-shadow: 0 0 6px rgba(30,64,175,.18), 0 0 16px rgba(30,64,175,.10); }
  50%      { text-shadow: 0 0 14px rgba(30,64,175,.45), 0 0 30px rgba(46,110,223,.22); }
}
@keyframes brand-glow-img {
  0%, 100% { filter: drop-shadow(0 0 4px rgba(30,64,175,.20)); }
  50%      { filter: drop-shadow(0 0 12px rgba(30,64,175,.42)) drop-shadow(0 0 22px rgba(46,110,223,.20)); }
}
.brand-logo--glow .brand-logo-rod { color: #1e40af; animation: brand-glow-text 4s ease-in-out infinite; }
.brand-logo--glow .brand-logo-img { animation: brand-glow-img 4s ease-in-out infinite; }

@media (max-width: 768px) {
  .brand-logo--hero { width: calc(var(--bsize) * .72); height: calc(var(--bsize) * .72); }
  .brand-logo--hero .brand-logo-rod { font-size: calc(var(--bsize) * .72); }
}
@media (prefers-reduced-motion: reduce) {
  .brand-logo--glow .brand-logo-rod, .brand-logo--glow .brand-logo-img { animation: none; }
}
</style>
