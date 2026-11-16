<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { isAdmin } from './auth'

const docs = ref([])
const totalChunks = ref(0)
const builtAt = ref('')
const loading = ref(true)
const errorMsg = ref('')

const selectedDocId = ref('')
const detail = ref(null)
const detailLoading = ref(false)
const activePage = ref(null)
const sectionFilter = ref('')

const searchQuery = ref('')
const searchResults = ref(null)
const searching = ref(false)

const inSearch = computed(() => searchResults.value !== null)

const selectedDoc = computed(() => docs.value.find(d => d.doc_id === selectedDocId.value) || null)

const visibleChunks = computed(() => {
  let list = inSearch.value ? (searchResults.value.items || []) : (detail.value?.chunks || [])
  if (!inSearch.value) {
    if (activePage.value !== null) list = list.filter(c => c.pdf_page === activePage.value)
    const kw = sectionFilter.value.trim()
    if (kw) list = list.filter(c => (c.section || '').includes(kw))
  }
  return list
})

const pdfUrl = (c) => {
  if (!c.pdf || !c.pdf_page) return ''
  const base = c.pdf_base || '/qa/guidelines/'
  return base + encodeURIComponent(c.pdf) + '#page=' + c.pdf_page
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

async function selectDoc(id) {
  selectedDocId.value = id
  activePage.value = null
  sectionFilter.value = ''
  detail.value = null
  detailLoading.value = true
  try {
    const data = await getJson('/qa/library/docs/' + encodeURIComponent(id))
    if (!data.ok) throw new Error(data.error || '读取失败')
    detail.value = data
  } catch (e) {
    errorMsg.value = '指南段落加载失败：' + e.message
  } finally {
    detailLoading.value = false
  }
}

async function runSearch() {
  const q = searchQuery.value.trim()
  if (!q) { clearSearch(); return }
  searching.value = true
  errorMsg.value = ''
  try {
    const data = await getJson('/qa/library/search?q=' + encodeURIComponent(q) + '&limit=100')
    if (!data.ok) throw new Error(data.error || '检索失败')
    searchResults.value = data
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

function openDocPdf() {
  const d = selectedDoc.value
  if (!d || !d.file) return
  const base = d.pdf_base || '/qa/guidelines/'
  window.open(base + encodeURIComponent(d.file), '_blank', 'noopener')
}

// ---- S7b：添加新指南（原始二进制上传 + 后台任务轮询） ----
// P1：X-Library-Token 退役，改 admin 会话鉴权（仅 admin 可见上传/删除）。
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

onMounted(loadDocs)
onUnmounted(() => clearTimeout(pollTimer))

// ---- P1：admin 软删（立即从浏览/检索过滤，可由管理员 purge 彻底移除） ----
const deleteBusy = ref(false)
async function deleteDoc() {
  const d = selectedDoc.value
  if (!d) return
  if (!window.confirm('确定删除《' + (d.guideline || d.doc_id) + '》？\n删除后立即从知识库与检索中隐藏（软删，可恢复）。')) return
  deleteBusy.value = true
  try {
    const r = await fetch('/qa/library/docs/' + encodeURIComponent(d.doc_id), { method: 'DELETE' })
    const data = await r.json().catch(() => ({}))
    if (!r.ok || !data.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status))
    selectedDocId.value = ''
    detail.value = null
    await loadDocs()
  } catch (e) {
    errorMsg.value = '删除失败：' + e.message
  } finally {
    deleteBusy.value = false
  }
}
</script>

<template>
  <div class="gl-root">
    <div class="gl-head">
      <div>
        <h2>指南知识库</h2>
        <p class="gl-sub">按指南 → 页码 → 段落排布 · 共 {{ docs.length }} 篇 / {{ totalChunks }} 段<span v-if="builtAt"> · 构建于 {{ builtAt }}</span></p>
      </div>
      <div class="gl-search">
        <input v-model="searchQuery" class="mg-input" placeholder="跨库检索段落原文，如：二甲双胍、血压目标…" @keyup.enter="runSearch" />
        <button class="mg-btn mg-btn--primary" :disabled="searching" @click="runSearch">{{ searching ? '检索中…' : '检索' }}</button>
        <button v-if="inSearch" class="mg-btn" @click="clearSearch">清除</button>
        <button v-if="isAdmin" class="mg-btn mg-btn--quiet" @click="uploadOpen = !uploadOpen">{{ uploadOpen ? '收起' : '添加指南' }}</button>
      </div>
    </div>

    <div v-if="uploadOpen && isAdmin" class="gl-upload">
      <div class="gl-upload-row">
        <input type="file" accept="application/pdf,.pdf" @change="onFileChange" />
        <input v-model="uploadName" class="gl-upload-name" placeholder="指南展示名（留空取文件名）" />
        <button class="mg-btn mg-btn--primary" :disabled="uploadBusy" @click="submitUpload">{{ uploadBusy ? '处理中…' : '上传并入库' }}</button>
      </div>
      <div v-if="uploadMsg" class="gl-upload-msg" :class="{ bad: uploadMsg.indexOf('失败') >= 0 }">{{ uploadMsg }}</div>
      <div v-if="uploadJob" class="gl-upload-job">任务 {{ uploadJob.job_id }} · {{ uploadJob.status }} / {{ uploadJob.stage }}<span v-if="uploadJob.n_chunks"> · {{ uploadJob.n_chunks }} 段</span></div>
      <div class="gl-upload-note">仅接收带文本层的 PDF（≤ 80 MB）；后台自动切块、页码断言后增量刷新，完成后自动刷新列表。入库只更新浏览索引，<b>不进入问答检索</b>；相同文件按 SHA256 去重。仅管理员可上传。</div>
    </div>

    <div v-if="errorMsg" class="gl-error">{{ errorMsg }}</div>
    <div v-if="loading" class="gl-loading">正在加载文档库…</div>

    <div v-else class="gl-grid">
      <aside class="gl-col gl-docs">
        <div class="gl-col-title">指南列表</div>
        <div v-for="d in docs" :key="d.doc_id" class="gl-doc" :class="{ on: d.doc_id === selectedDocId && !inSearch }" @click="clearSearch(); selectDoc(d.doc_id)">
          <div class="gl-doc-name">{{ d.guideline }}</div>
          <div class="gl-doc-meta">{{ d.n_pages }} 页 · {{ d.n_chunks }} 段</div>
        </div>
      </aside>

      <aside class="gl-col gl-pages">
        <template v-if="inSearch">
          <div class="gl-col-title">检索结果</div>
          <div class="gl-hint">「{{ searchResults.q }}」命中 {{ searchResults.n }} 段（上限 100）</div>
          <div class="gl-hint">检索范围为全部指南的段落原文与章节标签。</div>
        </template>
        <template v-else>
          <div class="gl-col-title">页码目录</div>
          <div v-if="selectedDoc" class="gl-doc-file">
            <button class="gl-linkbtn" @click="openDocPdf">打开完整 PDF</button>
            <button v-if="isAdmin" class="gl-delbtn" :disabled="deleteBusy" @click="deleteDoc">{{ deleteBusy ? '删除中…' : '删除此指南' }}</button>
          </div>
          <div class="gl-page" :class="{ on: activePage === null }" @click="activePage = null">全部段落 · {{ detail?.chunks?.length || 0 }}</div>
          <div v-for="p in detail?.doc?.pages || []" :key="p.page" class="gl-page" :class="{ on: activePage === p.page }" @click="activePage = p.page">
            第 {{ p.page }} 页 <span>{{ p.n_chunks }} 段</span>
          </div>
          <input v-model="sectionFilter" class="gl-secfilter" placeholder="按章节关键词筛选…" />
        </template>
      </aside>

      <section class="gl-col gl-chunks">
        <div class="gl-col-title">
          {{ inSearch ? '跨库命中段落' : (selectedDoc?.guideline || '段落原文') }}
          <span class="gl-count">{{ visibleChunks.length }} 段</span>
        </div>
        <div v-if="detailLoading && !inSearch" class="gl-loading">正在加载段落…</div>
        <div v-else-if="!visibleChunks.length" class="gl-empty">没有匹配的段落。</div>
        <div v-else class="gl-scroll">
          <article v-for="c in visibleChunks" :key="c.chunk_id" class="gl-chunk">
            <div class="gl-chunk-head">
              <span class="gl-cid">{{ c.chunk_id }}</span>
              <span class="gl-page-tag">p.{{ c.pdf_page }}</span>
              <span v-if="c.section" class="gl-sec-tag" :title="c.section">{{ shortSection(c.section) }}</span>
              <a v-if="pdfUrl(c)" class="gl-pdf" :href="pdfUrl(c)" target="_blank" rel="noopener" :title="'打开 PDF 第 ' + c.pdf_page + ' 页'">打开 PDF 第 {{ c.pdf_page }} 页</a>
            </div>
            <div class="gl-chunk-text">{{ c.text }}</div>
            <div v-if="inSearch" class="gl-chunk-src">{{ c.guideline }}</div>
          </article>
        </div>
      </section>
    </div>

    <div class="gl-foot">文档库为独立浏览层，与问答检索索引物理隔离；段落由指南 PDF 文本层抽取（非 OCR），点击页码可定位到原 PDF。仅供研究与教学使用，不构成临床诊疗建议。</div>
  </div>
</template>

<style scoped>
.gl-root { height: 100%; min-height: 0; display: flex; flex-direction: column; gap: 14px; font-family: var(--mg-font); color: var(--mg-body); }
.gl-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 20px; flex-wrap: wrap; }
.gl-head h2 { margin: 0 0 4px; font-size: 18px; font-weight: 600; color: var(--mg-text); }
.gl-sub { margin: 0; font-size: 12px; color: var(--mg-muted); }
.gl-search { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.gl-search input { width: 320px; }
.gl-search .gl-clear { background: #eef2f7; color: #475569; }
.gl-error { padding: 10px 14px; border-radius: 8px; background: #fef2f2; color: #b91c1c; font-size: 13px; }
.gl-loading { padding: 20px; color: #64748b; font-size: 13px; }
.gl-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 260px 200px minmax(0, 1fr); gap: 14px; }
.gl-col { background: var(--mg-surface); border: 1px solid var(--mg-border); border-radius: var(--mg-radius); box-shadow: var(--mg-shadow); display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.gl-col-title { padding: 12px 14px; font-size: 13px; font-weight: 600; color: var(--mg-primary); border-bottom: 1px solid var(--mg-border); display: flex; justify-content: space-between; align-items: center; flex-shrink: 0; }
.gl-count { font-size: 12px; font-weight: 400; color: #94a3b8; }
.gl-docs, .gl-pages { overflow-y: auto; }
.gl-doc { padding: 11px 14px; border-bottom: 1px solid #f1f5f9; cursor: pointer; }
.gl-doc:hover { background: #f8fafc; }
.gl-doc.on { background: #eef4ff; border-left: 3px solid #1e40af; padding-left: 11px; }
.gl-doc-name { font-size: 13px; line-height: 1.5; }
.gl-doc-meta { font-size: 11px; color: #94a3b8; margin-top: 3px; }
.gl-page { padding: 8px 14px; font-size: 12px; cursor: pointer; display: flex; justify-content: space-between; color: #475569; }
.gl-page:hover { background: #f8fafc; }
.gl-page.on { background: #eef4ff; color: #1e40af; }
.gl-page span { color: #94a3b8; }
.gl-doc-file { padding: 10px 14px 2px; }
.gl-linkbtn { border: none; background: none; color: #1e40af; font-size: 12px; text-decoration: underline; cursor: pointer; padding: 0; }
.gl-delbtn { border: none; background: none; color: #b91c1c; font-size: 12px; text-decoration: underline; cursor: pointer; padding: 0; margin-left: 12px; }
.gl-delbtn:disabled { opacity: .5; cursor: default; }
.gl-hint { padding: 10px 14px; font-size: 12px; color: #64748b; line-height: 1.6; }
.gl-secfilter { margin: 10px 12px; padding: 7px 9px; border: 1px solid #d7dee8; border-radius: 6px; font-size: 12px; outline: none; }
.gl-chunks { min-width: 0; }
.gl-scroll { overflow-y: auto; padding: 4px 0 12px; }
.gl-chunk { margin: 10px 14px 0; padding: 12px 14px; border: 1px solid #eef2f7; border-radius: 9px; background: #fcfdff; }
.gl-chunk-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.gl-cid { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11px; color: #64748b; }
.gl-page-tag { font-size: 11px; color: #1e40af; background: #eef4ff; border-radius: 4px; padding: 2px 6px; }
.gl-sec-tag { font-size: 11px; color: #64748b; background: #f1f5f9; border-radius: 4px; padding: 2px 6px; max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.gl-pdf { margin-left: auto; font-size: 12px; color: #1e40af; text-decoration: underline; white-space: nowrap; }
.gl-chunk-text { font-size: 13px; line-height: 1.75; white-space: pre-wrap; word-break: break-word; color: #334155; }
.gl-chunk-src { margin-top: 8px; font-size: 11px; color: #94a3b8; }
.gl-empty { padding: 24px; color: #94a3b8; font-size: 13px; }
.gl-foot { flex-shrink: 0; font-size: 11px; color: #94a3b8; line-height: 1.6; }
.gl-search .gl-add { background: #eef4ff; color: #1e40af; border: 1px solid #cbdcf7; }
.gl-upload { border: 1px solid #dbe6f7; background: #f8fbff; border-radius: 10px; padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.gl-upload-row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.gl-upload-row input[type=file] { font-size: 12px; max-width: 250px; }
.gl-upload-row input:not([type=file]) { padding: 7px 10px; border: 1px solid #d7dee8; border-radius: 7px; font-size: 12px; outline: none; background: #fff; }
.gl-upload-name { width: 220px; }
.gl-upload-token { width: 140px; }
.gl-upload-row button { padding: 8px 16px; border: none; border-radius: 7px; background: #1e40af; color: #fff; font-size: 12px; cursor: pointer; }
.gl-upload-row button:disabled { opacity: .6; cursor: default; }
.gl-upload-msg { font-size: 12px; color: #1e40af; }
.gl-upload-msg.bad { color: #b91c1c; }
.gl-upload-job { font-size: 11px; color: #64748b; font-family: ui-monospace, Consolas, monospace; }
.gl-upload-note { font-size: 11px; color: #64748b; line-height: 1.6; }
@media (max-width: 1200px) { .gl-grid { grid-template-columns: 220px minmax(0, 1fr); } .gl-pages { display: none; } .gl-search input { width: 220px; } }
@media (max-width: 768px) {
  .gl-root { height: auto; min-height: 100%; gap: 12px; }
  .gl-head { align-items: stretch; }
  .gl-search { width: 100%; }
  .gl-search input { flex: 1 1 100%; width: 100%; }
  .gl-search button { flex: 1; }
  .gl-upload-row { flex-direction: column; align-items: stretch; }
  .gl-upload-row input[type=file], .gl-upload-name { max-width: 100%; width: 100%; }
  /* 三栏改为：指南横滑条 → 页码横滑条 → 段落全文 */
  .gl-grid { display: flex; flex-direction: column; gap: 10px; flex: none; }
  .gl-docs, .gl-pages {
    display: flex;
    flex-direction: row;
    align-items: stretch;
    overflow-x: auto;
    overflow-y: hidden;
    -webkit-overflow-scrolling: touch;
  }
  .gl-docs .gl-col-title, .gl-pages .gl-col-title {
    border-bottom: none; border-right: 1px solid var(--mg-border);
    white-space: nowrap; flex: 0 0 auto;
  }
  .gl-doc { flex: 0 0 auto; min-width: 160px; border-bottom: none; border-right: 1px solid #f1f5f9; }
  .gl-doc.on { border-left: none; border-bottom: 3px solid var(--mg-primary); padding-left: 14px; }
  .gl-pages .gl-doc-file { flex: 0 0 auto; display: flex; align-items: center; gap: 10px; padding: 10px 12px; white-space: nowrap; }
  .gl-delbtn { margin-left: 0; }
  .gl-page { flex: 0 0 auto; white-space: nowrap; gap: 8px; align-items: center; border-right: 1px solid #f1f5f9; }
  .gl-hint { flex: 0 0 auto; max-width: 220px; }
  .gl-secfilter { flex: 0 0 auto; width: 180px; margin: 8px 10px; }
  .gl-chunks { min-height: 420px; }
  .gl-scroll { overflow: visible; padding-bottom: 6px; }
  .gl-chunk { margin: 10px 10px 0; }
  .gl-foot { line-height: 1.7; }
}
</style>
