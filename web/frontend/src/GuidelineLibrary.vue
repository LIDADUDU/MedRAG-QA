<script setup>
import { ref, computed, nextTick, onMounted, onUnmounted } from 'vue'
import { isAdmin } from './auth'

const docs = ref([])
const deletedDocs = ref([])
const totalChunks = ref(0)
const builtAt = ref('')
const loading = ref(true)
const errorMsg = ref('')

const selectedDocId = ref('')
const detail = ref(null)
const detailLoading = ref(false)

// ---- 翻页器：右栏按页浏览段落 ----
const currentPage = ref(1)
const pageInput = ref('1')
const scrollEl = ref(null)
const nPages = computed(() => selectedDoc.value?.n_pages || detail.value?.doc?.n_pages || 1)

// ---- 搜索：范围切换（段落原文 | 指南名） ----
const searchQuery = ref('')
const searchScope = ref('chunks') // 'chunks' | 'docs'
const searchResults = ref(null)   // { mode:'chunks', q, n, items } | { mode:'docs', q, items }
const searching = ref(false)
const inSearch = computed(() => searchResults.value !== null)

const selectedDoc = computed(() => docs.value.find(d => d.doc_id === selectedDocId.value) || null)

// 当前页涉及的段落：起始页 ≤ N ≤ 结束页（跨页段两页都可见）
const visibleChunks = computed(() => {
  if (inSearch.value) return searchResults.value.items || []
  const p = currentPage.value
  return (detail.value?.chunks || []).filter(c => {
    const s = c.pdf_page || 0
    const e = c.pdf_page_end || s
    return p >= s && p <= e
  })
})

function goPage(n) {
  const total = nPages.value
  const v = Math.max(1, Math.min(total, Math.floor(Number(n) || 1)))
  currentPage.value = v
  pageInput.value = String(v)
  nextTick(() => { if (scrollEl.value) scrollEl.value.scrollTop = 0 })
}
function commitPage() {
  const v = parseInt(pageInput.value, 10)
  if (!isNaN(v)) goPage(v)
  else pageInput.value = String(currentPage.value)
}

// 键盘 ←/→ 翻页（输入框聚焦时不拦截）
function onKey(e) {
  if (inSearch.value || !detail.value) return
  const t = e.target
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
  if (e.key === 'ArrowLeft') { goPage(currentPage.value - 1); e.preventDefault() }
  else if (e.key === 'ArrowRight') { goPage(currentPage.value + 1); e.preventDefault() }
}

const pdfUrl = (c) => {
  if (!c.pdf || !c.pdf_page) return ''
  const base = c.pdf_base || '/qa/guidelines/'
  return base + encodeURIComponent(c.pdf) + '#page=' + c.pdf_page
}
const pageLabel = (c) => {
  const s = c.pdf_page, e = c.pdf_page_end
  return (e && e > s) ? `p.${s}–${e}` : `p.${s}`
}
const shortSection = (s) => {
  const t = (s || '').trim()
  return t.length > 44 ? t.slice(0, 44) + '…' : t
}

async function getJson(url) {
  const r = await fetch(url)
  if (!r.ok) throw new Error('HTTP ' + r.status)
  return await r.json()
}

// ---- 加载 ----
async function loadDocs() {
  loading.value = true
  errorMsg.value = ''
  try {
    const data = await getJson('/qa/library/docs')
    if (!data.ok) throw new Error(data.error || '文档库未构建')
    docs.value = data.docs || []
    totalChunks.value = data.n_chunks || 0
    builtAt.value = data.built_at || ''
    if (docs.value.length && !selectedDocId.value) await selectDoc(docs.value[0].doc_id)
  } catch (e) {
    errorMsg.value = '文档库加载失败：' + e.message
  } finally {
    loading.value = false
  }
}

async function loadDeleted() {
  if (!isAdmin.value) return
  try {
    const data = await getJson('/qa/library/docs?include_deleted=1')
    if (data.ok) {
      deletedDocs.value = (data.docs || []).filter(d => d.status === 'deleted')
    }
  } catch (e) { /* 回收站加载失败不阻塞主界面 */ }
}

async function selectDoc(id, page) {
  selectedDocId.value = id
  detail.value = null
  detailLoading.value = true
  try {
    const data = await getJson('/qa/library/docs/' + encodeURIComponent(id))
    if (!data.ok) throw new Error(data.error || '读取失败')
    detail.value = data
    goPage(page || 1)
  } catch (e) {
    errorMsg.value = '指南段落加载失败：' + e.message
  } finally {
    detailLoading.value = false
  }
}

// ---- 搜索 ----
async function runSearch() {
  const q = searchQuery.value.trim()
  if (!q) { clearSearch(); return }
  searching.value = true
  errorMsg.value = ''
  try {
    if (searchScope.value === 'docs') {
      // 指南名搜索：客户端过滤
      const kw = q.toLowerCase()
      const items = docs.value.filter(d => (d.guideline || '').toLowerCase().includes(kw))
      searchResults.value = { mode: 'docs', q, items, n: items.length }
    } else {
      // 段落原文搜索：API
      const data = await getJson('/qa/library/search?q=' + encodeURIComponent(q) + '&limit=100')
      if (!data.ok) throw new Error(data.error || '检索失败')
      searchResults.value = { mode: 'chunks', q, items: data.items || [], n: data.n || 0 }
    }
  } catch (e) {
    errorMsg.value = '检索失败：' + e.message
  } finally {
    searching.value = false
  }
}

function clearSearch() {
  searchQuery.value = ''
  searchResults.value = null
}

function jumpToDoc(id) {
  clearSearch()
  selectDoc(id, 1)
}

// 检索命中 → 打开对应指南并翻到该段起始页
function jumpToChunk(c) {
  clearSearch()
  selectDoc(c.doc_id, c.pdf_page || 1)
}

// ---- PDF / 管理 ----
function openDocPdf() {
  const d = selectedDoc.value
  if (!d || !d.file) return
  const base = d.pdf_base || '/qa/guidelines/'
  window.open(base + encodeURIComponent(d.file), '_blank', 'noopener')
}

// ---- 回收站 ----
const recycleOpen = ref(false)
async function toggleRecycle() {
  recycleOpen.value = !recycleOpen.value
  if (recycleOpen.value) await loadDeleted()
}

const manageBusy = ref(false)
async function softDeleteDoc(d) {
  if (!window.confirm('确定删除《' + (d.guideline || d.doc_id) + '》？\n删除后立即从知识库与检索中隐藏（可到回收站恢复）。')) return
  manageBusy.value = true
  try {
    const r = await fetch('/qa/library/docs/' + encodeURIComponent(d.doc_id), { method: 'DELETE' })
    const data = await r.json().catch(() => ({}))
    if (!r.ok || !data.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status))
    if (selectedDocId.value === d.doc_id) { selectedDocId.value = ''; detail.value = null }
    await loadDocs()
    if (recycleOpen.value) await loadDeleted()
  } catch (e) {
    errorMsg.value = '删除失败：' + e.message
  } finally {
    manageBusy.value = false
  }
}

async function hardDeleteDoc(d) {
  if (!window.confirm('⚠️ 彻底删除《' + (d.guideline || d.doc_id) + '》？\n此操作不可恢复！PDF 文件、索引、向量将全部清除。')) return
  manageBusy.value = true
  try {
    const r = await fetch('/qa/library/docs/' + encodeURIComponent(d.doc_id) + '?purge=true', { method: 'DELETE' })
    const data = await r.json().catch(() => ({}))
    if (!r.ok || !data.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status))
    if (selectedDocId.value === d.doc_id) { selectedDocId.value = ''; detail.value = null }
    await loadDocs()
    if (recycleOpen.value) await loadDeleted()
  } catch (e) {
    errorMsg.value = '彻底删除失败：' + e.message
  } finally {
    manageBusy.value = false
  }
}

async function restoreDoc(d) {
  manageBusy.value = true
  try {
    const r = await fetch('/qa/library/docs/' + encodeURIComponent(d.doc_id) + '/restore', { method: 'POST' })
    const data = await r.json().catch(() => ({}))
    if (!r.ok || !data.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status))
    await loadDocs()
    await loadDeleted()
  } catch (e) {
    errorMsg.value = '恢复失败：' + e.message
  } finally {
    manageBusy.value = false
  }
}

// ---- 上传 ----
const uploadOpen = ref(false)
const uploadFile = ref(null)
const uploadName = ref('')
const uploadBusy = ref(false)
const uploadMsg = ref('')
const uploadJob = ref(null)
let pollTimer = null

function onFileChange(e) {
  uploadFile.value = e.target.files?.[0] || null
  if (uploadFile.value && !uploadName.value) {
    uploadName.value = uploadFile.value.name.replace(/\.pdf$/i, '')
  }
}

async function submitUpload() {
  if (!uploadFile.value) { uploadMsg.value = '请先选择 PDF 文件'; return }
  uploadBusy.value = true
  uploadJob.value = null
  uploadMsg.value = '正在上传…'
  try {
    const r = await fetch('/qa/library/upload', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/octet-stream',
        'X-Library-Name': encodeURIComponent(uploadName.value || uploadFile.value.name),
        'X-Library-Filename': encodeURIComponent(uploadFile.value.name)
      },
      body: uploadFile.value
    })
    const data = await r.json()
    if (!r.ok || !data.ok) throw new Error(data.error || ('HTTP ' + r.status))
    if (data.duplicate) {
      uploadMsg.value = '同一 PDF 已在文档库中（SHA256 幂等），未重复入库。'
      uploadBusy.value = false
      return
    }
    uploadMsg.value = '任务已提交：' + data.job_id
    pollJob(data.job_id)
  } catch (e) {
    uploadMsg.value = '上传失败：' + e.message
    uploadBusy.value = false
  }
}

async function pollJob(id) {
  clearTimeout(pollTimer)
  try {
    const data = await getJson('/qa/library/jobs/' + encodeURIComponent(id))
    uploadJob.value = data
    if (data.status === 'succeeded') {
      uploadMsg.value = `入库成功：${data.guideline || data.doc_id} · ${data.n_chunks} 段 / ${data.n_pages} 页`
      uploadBusy.value = false
      await loadDocs()
      return
    }
    if (data.status === 'duplicate') {
      uploadMsg.value = '重复文件，未重复入库。'
      uploadBusy.value = false
      return
    }
    if (data.status === 'failed') {
      uploadMsg.value = '入库失败：' + (data.error || '未知错误')
      uploadBusy.value = false
      return
    }
    uploadMsg.value = `任务 ${data.status} / ${data.stage}…`
  } catch (e) {
    uploadMsg.value = '任务状态查询失败：' + e.message
  }
  pollTimer = setTimeout(() => pollJob(id), 1200)
}

onMounted(() => {
  loadDocs()
  window.addEventListener('keydown', onKey)
})
onUnmounted(() => {
  clearTimeout(pollTimer)
  window.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div class="gl-root">
    <!-- 搜索栏：范围切换（段落原文 | 指南名） -->
    <div class="gl-head">
      <div>
        <h2>指南知识库</h2>
        <p class="gl-sub">共 {{ docs.length }} 篇 / {{ totalChunks.toLocaleString() }} 段</p>
      </div>
      <div class="gl-search">
        <div class="gl-search-box">
          <input v-model="searchQuery" class="mg-input" :placeholder="searchScope === 'docs' ? '搜索指南名称…' : '跨库检索段落原文，如：二甲双胍…'" @keyup.enter="runSearch" />
          <select v-model="searchScope" class="gl-scope-select" title="检索范围" @change="clearSearch()">
            <option value="chunks">段落</option>
            <option value="docs">指南名</option>
          </select>
        </div>
        <button class="mg-btn mg-btn--primary" :disabled="searching" @click="runSearch">{{ searching ? '检索中…' : '检索' }}</button>
        <button v-if="inSearch" class="mg-btn" @click="clearSearch">清除</button>
      </div>
    </div>

    <!-- 上传面板 -->
    <div v-if="uploadOpen && isAdmin" class="gl-upload">
      <div class="gl-upload-row">
        <input type="file" accept="application/pdf,.pdf" @change="onFileChange" />
        <input v-model="uploadName" class="gl-upload-name" placeholder="指南展示名（留空取文件名）" />
        <button class="mg-btn mg-btn--primary" :disabled="uploadBusy" @click="submitUpload">{{ uploadBusy ? '处理中…' : '上传并入库' }}</button>
      </div>
      <div v-if="uploadMsg" class="gl-upload-msg" :class="{ bad: uploadMsg.indexOf('失败') >= 0 }">{{ uploadMsg }}</div>
      <div v-if="uploadJob" class="gl-upload-job">任务 {{ uploadJob.job_id }} · {{ uploadJob.status }} / {{ uploadJob.stage }}<span v-if="uploadJob.n_chunks"> · {{ uploadJob.n_chunks }} 段</span></div>
      <div class="gl-upload-note">仅接收带文本层的 PDF（≤ 80 MB）；后台自动切块、页码断言后增量刷新。入库只更新浏览索引，<b>不进入问答检索</b>；相同文件按 SHA256 去重（仅检查在库文件，已删除的可重新上传）。仅管理员可上传。</div>
    </div>

    <div v-if="errorMsg" class="gl-error">{{ errorMsg }}</div>
    <div v-if="loading" class="gl-loading">正在加载文档库…</div>

    <div v-else class="gl-grid">
      <!-- 左栏：指南列表 + 回收站 -->
      <aside class="gl-col gl-docs">
        <div class="gl-col-title">
          指南列表 <span class="gl-count">{{ docs.length }} 篇</span>
          <button v-if="isAdmin" class="gl-add-btn" :class="{ on: uploadOpen }" @click="uploadOpen = !uploadOpen">{{ uploadOpen ? '收起' : '添加指南' }}</button>
        </div>
        <div class="gl-doc-scroll">
          <div v-for="d in docs" :key="d.doc_id" class="gl-doc" :class="{ on: d.doc_id === selectedDocId && !inSearch }" @click="jumpToDoc(d.doc_id)">
            <div class="gl-doc-name">{{ d.guideline }}<span v-if="d.text_damaged" class="gl-dmg-tag" title="文本层损坏：提取文本不可清洗，已排除出问答检索">文本层损坏</span></div>
            <div class="gl-doc-meta">{{ d.n_pages }} 页 · {{ d.n_chunks }} 段</div>
            <div v-if="isAdmin" class="gl-doc-actions">
              <button class="gl-act gl-act--del" :disabled="manageBusy" @click.stop="softDeleteDoc(d)" title="软删除（可恢复）">删除</button>
              <button class="gl-act gl-act--purge" :disabled="manageBusy" @click.stop="hardDeleteDoc(d)" title="彻底删除（不可恢复）">彻底删除</button>
            </div>
          </div>
          <div v-if="!docs.length" class="gl-empty" style="padding:16px 14px">暂无指南。</div>
        </div>
        <!-- 回收站（admin） -->
        <div v-if="isAdmin" class="gl-recycle-bar">
          <button class="gl-recycle-toggle" @click="toggleRecycle">
            {{ recycleOpen ? '▾' : '▸' }} 回收站<span v-if="deletedDocs.length"> ({{ deletedDocs.length }})</span>
          </button>
        </div>
        <div v-if="isAdmin && recycleOpen" class="gl-recycle-list">
          <div v-for="d in deletedDocs" :key="d.doc_id" class="gl-recycle-item">
            <div class="gl-recycle-name">{{ d.guideline || d.doc_id }}</div>
            <div class="gl-recycle-actions">
              <button class="gl-act gl-act--restore" :disabled="manageBusy" @click="restoreDoc(d)">恢复</button>
              <button class="gl-act gl-act--purge" :disabled="manageBusy" @click="hardDeleteDoc(d)">彻底删除</button>
            </div>
          </div>
          <div v-if="!deletedDocs.length" class="gl-empty" style="padding:10px 14px;font-size:12px">回收站为空。</div>
        </div>
      </aside>

      <!-- 右栏：段落内容（按页浏览）/ 搜索结果 -->
      <section class="gl-col gl-chunks">
        <div class="gl-col-title">
          <span class="gl-chunk-title-text">{{ inSearch ? (searchResults.mode === 'docs' ? '指南名检索结果' : '跨库命中段落') : (selectedDoc?.guideline || '段落原文') }}</span>
          <span v-if="!inSearch && selectedDoc?.text_damaged" class="gl-dmg-chip" title="文本层损坏：提取文本不可清洗乱码，已排除出问答检索，仅供浏览">⚠ 文本层损坏 · 不参与问答</span>
          <span v-if="!inSearch && selectedDoc" class="gl-count">本页 {{ visibleChunks.length }} 段 / 共 {{ selectedDoc.n_chunks }} 段</span>

          <!-- 翻页器：左右翻页 / 输入页码跳转 -->
          <div v-if="!inSearch && selectedDoc" class="gl-pager">
            <button class="gl-pg-btn" :disabled="currentPage <= 1 || detailLoading" title="上一页（←）" @click="goPage(currentPage - 1)">‹</button>
            <input class="gl-pg-input" v-model="pageInput" inputmode="numeric" aria-label="页码" @keyup.enter="commitPage" @blur="commitPage" />
            <span class="gl-pg-total">/ {{ nPages }} 页</span>
            <button class="gl-pg-btn" :disabled="currentPage >= nPages || detailLoading" title="下一页（→）" @click="goPage(currentPage + 1)">›</button>
          </div>

          <span v-if="inSearch" class="gl-count">「{{ searchResults.q }}」命中 {{ searchResults.n }} {{ searchResults.mode === 'docs' ? '篇' : '段' }}</span>
          <a v-if="selectedDoc && !inSearch && selectedDoc.file" class="gl-open-pdf" href="javascript:void(0)" @click="openDocPdf">📖 打开完整 PDF</a>
        </div>

        <!-- 搜索结果：指南名 -->
        <div v-if="inSearch && searchResults.mode === 'docs'" class="gl-scroll">
          <div v-for="d in searchResults.items" :key="d.doc_id" class="gl-search-doc" @click="jumpToDoc(d.doc_id)">
            <div class="gl-search-doc-name">📄 {{ d.guideline }}</div>
            <div class="gl-search-doc-meta">{{ d.n_pages }} 页 · {{ d.n_chunks }} 段</div>
            <button class="mg-btn mg-btn--primary" style="margin-top:6px;font-size:12px;padding:4px 12px">查看指南</button>
          </div>
          <div v-if="!searchResults.items.length" class="gl-empty">无匹配指南。</div>
        </div>

        <!-- 搜索结果：段落 -->
        <div v-else-if="inSearch && searchResults.mode === 'chunks'" class="gl-scroll">
          <div class="gl-hint">检索范围为全部指南的段落原文与章节标签，点击命中可跳到对应指南该页。</div>
          <div v-for="c in searchResults.items" :key="c.chunk_id" class="gl-search-hit" :class="{ on: c.doc_id === selectedDocId }" @click="jumpToChunk(c)">
            <div class="gl-search-hit-src">{{ c.guideline }}</div>
            <div class="gl-search-hit-text">{{ (c.text || '').slice(0, 160) }}…</div>
            <div class="gl-search-hit-meta">{{ pageLabel(c) }} <span v-if="c.section" class="gl-sec-tag">{{ shortSection(c.section) }}</span></div>
          </div>
          <div v-if="!searchResults.items.length" class="gl-empty">无命中段落。</div>
        </div>

        <!-- 正常模式：当前页段落 -->
        <template v-else>
          <div v-if="detailLoading" class="gl-loading">正在加载段落…</div>
          <div v-else-if="!visibleChunks.length" class="gl-empty">
            本页无可展示段落。可点击「打开完整 PDF」查看原页，或用 ‹ › / 输入页码切换。
          </div>
          <div v-else ref="scrollEl" class="gl-scroll">
            <article v-for="c in visibleChunks" :key="c.chunk_id" class="gl-chunk">
              <div class="gl-chunk-head">
                <span class="gl-cid">{{ c.chunk_id }}</span>
                <span class="gl-page-tag">{{ pageLabel(c) }}</span>
                <span v-if="c.section" class="gl-sec-tag" :title="c.section">{{ shortSection(c.section) }}</span>
                <a v-if="pdfUrl(c)" class="gl-pdf" :href="pdfUrl(c)" target="_blank" rel="noopener" :title="'打开 PDF 第 ' + c.pdf_page + ' 页'">PDF {{ pageLabel(c) }}</a>
              </div>
              <div class="gl-chunk-text">{{ c.text }}</div>
            </article>
          </div>
        </template>
      </section>
    </div>

    <div class="gl-foot">段落来自指南 PDF 原文，点击页码可查看原页。仅供研究教学，不构成诊疗建议。</div>
  </div>
</template>

<style scoped>
.gl-root { height: 100%; min-height: 0; display: flex; flex-direction: column; gap: 14px; font-family: var(--mg-font); color: var(--mg-body); }
.gl-head { display: flex; align-items: center; justify-content: space-between; gap: 20px; flex-wrap: wrap; }
.gl-head h2 { margin: 0 0 4px; font-size: 18px; font-weight: 600; color: var(--mg-text); }
.gl-sub { margin: 0; font-size: 12px; color: var(--mg-muted); }
.gl-search { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.gl-search-box { display: flex; align-items: center; gap: 0; border: 1px solid var(--mg-border); border-radius: 8px; overflow: hidden; background: var(--mg-surface); }
.gl-search-box input { width: 260px; border: none; border-radius: 0; padding: 8px 12px; font-size: 13px; outline: none; background: transparent; }
.gl-scope-select {
  flex-shrink: 0;
  border: none;
  border-left: 1px solid var(--mg-border);
  border-radius: 0;
  padding: 8px 22px 8px 12px;
  font-size: 12px;
  color: var(--mg-muted);
  background: transparent url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='8' height='5' viewBox='0 0 8 5'%3E%3Cpath d='M0 0l4 5 4-5z' fill='%2394a3b8'/%3E%3C/svg%3E") no-repeat right 8px center;
  appearance: none;
  -webkit-appearance: none;
  outline: none;
  cursor: pointer;
  transition: color .15s;
}
.gl-scope-select:hover { color: var(--mg-text); }
.gl-error { padding: 10px 14px; border-radius: 8px; background: #fef2f2; color: #b91c1c; font-size: 13px; }
.gl-loading { padding: 20px; color: #64748b; font-size: 13px; }

/* 两栏 */
.gl-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 250px minmax(0, 1fr); gap: 14px; }
.gl-col { background: var(--mg-surface); border: 1px solid var(--mg-border); border-radius: var(--mg-radius); box-shadow: var(--mg-shadow); display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.gl-col-title { padding: 12px 14px; font-size: 13px; font-weight: 600; color: var(--mg-primary); border-bottom: 1px solid var(--mg-border); display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.gl-count { font-size: 12px; font-weight: 400; color: #94a3b8; flex-shrink: 0; margin-left: auto; }
.gl-chunk-title-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* 翻页器 */
.gl-pager { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.gl-pg-btn { width: 26px; height: 26px; border: 1px solid var(--mg-border); background: var(--mg-surface); border-radius: 6px; font-size: 15px; line-height: 1; color: var(--mg-primary); cursor: pointer; transition: all .15s; display: flex; align-items: center; justify-content: center; }
.gl-pg-btn:hover:not(:disabled) { background: #eef4ff; border-color: var(--mg-primary); }
.gl-pg-btn:disabled { opacity: .35; cursor: default; }
.gl-pg-input { width: 46px; height: 26px; border: 1px solid var(--mg-border); border-radius: 6px; text-align: center; font-size: 12px; outline: none; background: var(--mg-surface); color: var(--mg-text); }
.gl-pg-input:focus { border-color: var(--mg-primary); }
.gl-pg-total { font-size: 12px; font-weight: 400; color: #94a3b8; white-space: nowrap; }

/* 左栏：指南列表 */
.gl-add-btn {
  margin-left: 2px;
  padding: 3px 10px;
  border: 1px solid var(--mg-border);
  background: var(--mg-surface);
  border-radius: 6px;
  font-size: 11px;
  font-weight: 400;
  color: var(--mg-muted);
  cursor: pointer;
  white-space: nowrap;
  transition: all .15s;
  flex-shrink: 0;
}
.gl-add-btn:hover { color: var(--mg-primary); border-color: var(--mg-primary); }
.gl-add-btn.on { background: var(--mg-primary, #1e40af); border-color: var(--mg-primary, #1e40af); color: #fff; }
.gl-doc-scroll { flex: 1; overflow-y: auto; min-height: 0; }
.gl-doc { padding: 11px 14px; border-bottom: 1px solid #f1f5f9; cursor: pointer; position: relative; }
.gl-doc:hover { background: #f8fafc; }
.gl-doc.on { background: #eef4ff; border-left: 3px solid #1e40af; padding-left: 11px; }
.gl-doc-name { font-size: 13px; line-height: 1.5; }
.gl-doc-meta { font-size: 11px; color: #94a3b8; margin-top: 3px; }
.gl-dmg-tag { display: inline-block; margin-left: 6px; padding: 1px 6px; border-radius: 6px; background: #fef2f2; color: #b91c1c; font-size: 10px; font-weight: 600; vertical-align: 1px; }
.gl-dmg-chip { flex-shrink: 0; padding: 2px 8px; border-radius: 8px; background: #fef2f2; color: #b91c1c; font-size: 11px; font-weight: 600; }
.gl-doc-actions { display: none; gap: 6px; margin-top: 6px; }
.gl-doc:hover .gl-doc-actions { display: flex; }
.gl-act { border: 1px solid var(--mg-border); background: var(--mg-surface); border-radius: 5px; padding: 2px 8px; font-size: 11px; cursor: pointer; transition: all .15s; }
.gl-act--del { color: #b45309; border-color: #fde68a; }
.gl-act--del:hover { background: #fef3c7; }
.gl-act--purge { color: #b91c1c; border-color: #fecaca; }
.gl-act--purge:hover { background: #fef2f2; }
.gl-act--restore { color: #15803d; border-color: #bbf7d0; }
.gl-act--restore:hover { background: #f0fdf4; }
.gl-act:disabled { opacity: .5; cursor: default; }

/* 回收站 */
.gl-recycle-bar { border-top: 1px solid var(--mg-border); flex-shrink: 0; }
.gl-recycle-toggle { width: 100%; padding: 10px 14px; border: none; background: none; font-size: 12px; color: var(--mg-muted); cursor: pointer; text-align: left; }
.gl-recycle-toggle:hover { background: #f8fafc; }
.gl-recycle-list { max-height: 200px; overflow-y: auto; border-top: 1px solid var(--mg-border); flex-shrink: 0; }
.gl-recycle-item { padding: 8px 14px; border-bottom: 1px solid #f1f5f9; }
.gl-recycle-name { font-size: 12px; color: #64748b; text-decoration: line-through; }
.gl-recycle-actions { display: flex; gap: 6px; margin-top: 4px; }

.gl-hint { padding: 10px 14px 0; font-size: 12px; color: #64748b; line-height: 1.6; }

/* 搜索结果卡片（右栏） */
.gl-search-doc { margin: 10px 14px 0; padding: 12px 14px; border: 1px solid var(--mg-border); border-radius: 9px; cursor: pointer; transition: all .15s; }
.gl-search-doc:hover { background: #f8fafc; border-color: var(--mg-primary); }
.gl-search-doc-name { font-size: 13px; font-weight: 500; line-height: 1.5; }
.gl-search-doc-meta { font-size: 11px; color: #94a3b8; margin-top: 3px; }
.gl-search-hit { margin: 10px 14px 0; padding: 12px 14px; border: 1px solid #eef2f7; border-radius: 9px; cursor: pointer; transition: all .15s; background: #fcfdff; }
.gl-search-hit:hover { background: #f8fafc; border-color: var(--mg-primary); }
.gl-search-hit.on { background: #eef4ff; border-color: var(--mg-primary); }
.gl-search-hit-src { font-size: 11px; color: var(--mg-primary); margin-bottom: 4px; }
.gl-search-hit-text { font-size: 13px; color: #334155; line-height: 1.7; }
.gl-search-hit-meta { font-size: 10px; color: #94a3b8; margin-top: 6px; display: flex; align-items: center; gap: 6px; }

/* 右栏：段落 */
.gl-chunks { min-width: 0; }
.gl-open-pdf { margin-left: 8px; font-size: 12px; color: var(--mg-primary); text-decoration: none; white-space: nowrap; cursor: pointer; flex-shrink: 0; }
.gl-open-pdf:hover { text-decoration: underline; }
.gl-scroll { overflow-y: auto; padding: 4px 0 12px; flex: 1; min-height: 0; }
.gl-chunk { margin: 10px 14px 0; padding: 12px 14px; border: 1px solid #eef2f7; border-radius: 9px; background: #fcfdff; }
.gl-chunk-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.gl-cid { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11px; color: #64748b; }
.gl-page-tag { font-size: 11px; color: #1e40af; background: #eef4ff; border-radius: 4px; padding: 2px 6px; }
.gl-sec-tag { font-size: 11px; color: #64748b; background: #f1f5f9; border-radius: 4px; padding: 2px 6px; max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.gl-pdf { margin-left: auto; font-size: 12px; color: #1e40af; text-decoration: underline; white-space: nowrap; }
.gl-chunk-text { font-size: 13px; line-height: 1.75; white-space: pre-wrap; word-break: break-word; color: #334155; }
.gl-empty { padding: 24px; color: #94a3b8; font-size: 13px; line-height: 1.8; }
.gl-foot { flex-shrink: 0; font-size: 11px; color: #94a3b8; line-height: 1.6; }

/* 上传 */
.gl-upload { border: 1px solid #dbe6f7; background: #f8fbff; border-radius: 10px; padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.gl-upload-row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.gl-upload-row input[type=file] { font-size: 12px; max-width: 250px; }
.gl-upload-row input:not([type=file]) { padding: 7px 10px; border: 1px solid #d7dee8; border-radius: 7px; font-size: 12px; outline: none; background: #fff; }
.gl-upload-name { width: 220px; }
.gl-upload-row button { padding: 8px 16px; border: none; border-radius: 7px; background: #1e40af; color: #fff; font-size: 12px; cursor: pointer; }
.gl-upload-row button:disabled { opacity: .6; cursor: default; }
.gl-upload-msg { font-size: 12px; color: #1e40af; }
.gl-upload-msg.bad { color: #b91c1c; }
.gl-upload-job { font-size: 11px; color: #64748b; font-family: ui-monospace, Consolas, monospace; }
.gl-upload-note { font-size: 11px; color: #64748b; line-height: 1.6; }

/* 响应式 */
@media (max-width: 1200px) {
  .gl-grid { grid-template-columns: 220px minmax(0, 1fr); }
  .gl-search-box input { width: 200px; }
}
@media (max-width: 768px) {
  .gl-root { height: auto; min-height: 100%; gap: 12px; }
  .gl-head { align-items: stretch; }
  .gl-search { width: 100%; }
  .gl-search-box { flex: 1; }
  .gl-search-box input { flex: 1; width: auto; }
  .gl-search > button { flex-shrink: 0; }
  .gl-upload-row { flex-direction: column; align-items: stretch; }
  .gl-upload-row input[type=file], .gl-upload-name { max-width: 100%; width: 100%; }
  .gl-grid { display: flex; flex-direction: column; gap: 10px; flex: none; }
  .gl-docs {
    display: flex; flex-direction: column;
    max-height: 300px;
  }
  .gl-chunks { min-height: 420px; }
  .gl-scroll { overflow: visible; padding-bottom: 6px; }
  .gl-chunk { margin: 10px 10px 0; }
  .gl-foot { line-height: 1.7; }
}
</style>
