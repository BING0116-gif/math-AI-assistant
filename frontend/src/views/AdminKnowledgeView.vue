<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import AdminShell from '@/components/shell/AdminShell.vue'
import { adminKnowledgeApi, unwrapKnowledge } from '@/api/adminKnowledge'

const loadingCourses = ref(false)
const loadingCatalog = ref(false)
const saving = ref(false)
const courses = ref([])
const selectedCourseId = ref('')
const selectedVersionId = ref('')
const catalog = ref(null)
const selectedChapterId = ref('all')
const keyword = ref('')
const editVisible = ref(false)
const editingPointId = ref('')
const form = reactive({
  code: '',
  name: '',
  description: '',
  sort_order: 0,
  difficulty: 3,
  importance: 0.5,
  status: 'active',
  prerequisites: [],
})

const selectedCourse = computed(() => courses.value.find((c) => c.id === selectedCourseId.value) || null)
const chapters = computed(() => catalog.value?.chapters || [])
const chapterOptions = computed(() => [{ id: 'all', name: '全部章节' }, ...chapters.value.map((c) => ({ id: c.id, name: `${c.name}（${(c.knowledge_points || []).length}）` }))])
const pointOptions = computed(() => (catalog.value?.point_options || []).map((p) => ({ label: `${p.name} (${p.code})`, value: p.code, pointId: p.id })))
const chapterNameMap = computed(() => {
  const map = new Map()
  for (const chapter of chapters.value) map.set(chapter.id, chapter.name)
  return map
})

const flatPoints = computed(() => {
  const rows = []
  for (const chapter of chapters.value) {
    for (const point of chapter.knowledge_points || []) {
      rows.push({ ...point, chapter_name: chapter.name })
    }
  }
  return rows
})

const filteredPoints = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return flatPoints.value.filter((point) => {
    if (selectedChapterId.value !== 'all' && point.chapter_id !== selectedChapterId.value) return false
    if (!q) return true
    return [point.name, point.code, point.description, point.chapter_name]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(q))
  })
})

const prerequisiteOptionsForEdit = computed(() =>
  pointOptions.value.filter((option) => option.value !== form.code),
)

function extractErrorMessage(err, fallback = '操作失败，请稍后重试') {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0]
    if (typeof first === 'string') return first
    if (first?.msg) return `字段校验失败：${first.msg}`
  }
  if (detail && typeof detail === 'object' && detail.message) return detail.message
  if (err?.response?.data?.message) return err.response.data.message
  if (err?.message) return err.message
  return fallback
}

async function loadCourses() {
  loadingCourses.value = true
  try {
    const data = unwrapKnowledge(await adminKnowledgeApi.listCourses())
    courses.value = data?.courses || []
    if (!selectedCourseId.value && courses.value.length) {
      selectedCourseId.value = courses.value[0].id
    }
    if (selectedCourse.value) {
      selectedVersionId.value = selectedCourse.value.default_version_id || selectedCourse.value.versions?.[0]?.id || ''
    }
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '加载课程列表失败'))
  } finally {
    loadingCourses.value = false
  }
}

async function loadCatalog() {
  if (!selectedCourseId.value) {
    catalog.value = null
    return
  }
  loadingCatalog.value = true
  try {
    const data = unwrapKnowledge(
      await adminKnowledgeApi.getCourseCatalog(selectedCourseId.value, selectedVersionId.value || undefined),
    )
    catalog.value = data
    if (selectedChapterId.value !== 'all' && !chapters.value.some((c) => c.id === selectedChapterId.value)) {
      selectedChapterId.value = 'all'
    }
  } catch (err) {
    catalog.value = null
    ElMessage.error(extractErrorMessage(err, '加载知识点目录失败'))
  } finally {
    loadingCatalog.value = false
  }
}

watch(selectedCourseId, async (id) => {
  const course = courses.value.find((c) => c.id === id)
  selectedVersionId.value = course?.default_version_id || course?.versions?.[0]?.id || ''
  await loadCatalog()
})

function openEdit(point) {
  editingPointId.value = point.id
  form.code = point.code || ''
  form.name = point.name || ''
  form.description = point.description || ''
  form.sort_order = Number.isFinite(Number(point.sort_order)) ? Number(point.sort_order) : 0
  form.difficulty = Number.isFinite(Number(point.difficulty)) ? Number(point.difficulty) : 3
  form.importance = Number.isFinite(Number(point.importance)) ? Number(point.importance) : 0.5
  form.status = point.status === 'inactive' ? 'inactive' : 'active'
  form.prerequisites = Array.isArray(point.prerequisites) ? [...point.prerequisites] : []
  editVisible.value = true
}

function validateForm() {
  if (!form.name.trim()) return '知识点名称不能为空'
  if (form.name.trim().length > 200) return '知识点名称不能超过 200 个字符'
  if (!Number.isInteger(Number(form.sort_order))) return '排序值必须是整数'
  if (Number(form.difficulty) < 1 || Number(form.difficulty) > 5) return '难度必须在 1 到 5 之间'
  if (Number(form.importance) < 0 || Number(form.importance) > 1) return '重要度必须在 0 到 1 之间'
  if (!['active', 'inactive'].includes(form.status)) return '状态仅支持启用或停用'
  const prereqs = Array.isArray(form.prerequisites) ? form.prerequisites : []
  const unique = new Set()
  for (const code of prereqs) {
    if (typeof code !== 'string' || !code.trim()) return '先修关系中存在无效的知识点编码'
    if (code === form.code) return '先修关系不能包含当前知识点自身'
    if (unique.has(code)) return '先修关系中存在重复的知识点'
    unique.add(code)
  }
  return ''
}

async function savePoint() {
  const error = validateForm()
  if (error) {
    ElMessage.warning(error)
    return
  }
  if (!editingPointId.value) return
  saving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      description: (form.description || '').trim(),
      sort_order: Number(form.sort_order),
      difficulty: Number(form.difficulty),
      importance: Number(form.importance),
      status: form.status,
      prerequisites: [...form.prerequisites],
    }
    const res = await adminKnowledgeApi.updatePoint(editingPointId.value, payload)
    const data = unwrapKnowledge(res)
    ElMessage.success(res?.data?.message || '知识点保存成功')
    editVisible.value = false
    await loadCatalog()
    // keep selection in sync if still visible
    if (data?.id) {
      editingPointId.value = data.id
    }
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '保存失败，请检查输入后重试'))
  } finally {
    saving.value = false
  }
}

async function quickToggleStatus(point) {
  const nextStatus = point.status === 'active' ? 'inactive' : 'active'
  const actionLabel = nextStatus === 'inactive' ? '停用' : '启用'
  try {
    await adminKnowledgeApi.updatePoint(point.id, { status: nextStatus })
    ElMessage.success(`知识点已${actionLabel}`)
    await loadCatalog()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, `${actionLabel}失败，请稍后重试`))
  }
}

function statusLabel(status) {
  if (status === 'active') return '启用'
  if (status === 'inactive') return '停用'
  return status || '未知'
}

function chapterStatusLabel(status) {
  if (status === 'published') return '已发布章节'
  if (status === 'draft') return '草稿章节'
  return status || '章节状态未知'
}

onMounted(async () => {
  await loadCourses()
  if (selectedCourseId.value) await loadCatalog()
})
</script>

<template>
  <AdminShell>
    <main class="knowledge-admin">
      <div class="intro card">
        <div>
          <p class="eyebrow">目录治理 MVP</p>
          <h2>知识库管理</h2>
          <p>按课程与章节查看知识点，编辑名称、描述、排序、难度、重要度、启停状态和先修关系。保存后将直接写入数据库；若编辑的是当前发布目录，学生端知识目录/知识星球刷新后可见对应变化。</p>
        </div>
        <button class="refresh" type="button" :disabled="loadingCourses || loadingCatalog" @click="loadCatalog">
          {{ loadingCatalog ? '刷新中…' : '刷新目录' }}
        </button>
      </div>

      <section class="toolbar card" aria-label="筛选条件">
        <label class="field">
          <span>课程</span>
          <select v-model="selectedCourseId" :disabled="loadingCourses || !courses.length">
            <option v-if="!courses.length" value="">暂无可管理课程</option>
            <option v-for="course in courses" :key="course.id" :value="course.id">
              {{ course.name }}（{{ course.code }}）
            </option>
          </select>
        </label>
        <label class="field">
          <span>章节</span>
          <select v-model="selectedChapterId" :disabled="!chapters.length">
            <option v-for="chapter in chapterOptions" :key="chapter.id" :value="chapter.id">{{ chapter.name }}</option>
          </select>
        </label>
        <label class="field field--grow">
          <span>搜索知识点</span>
          <input v-model="keyword" type="text" placeholder="按名称、编码或描述搜索" />
        </label>
        <div class="meta" v-if="catalog?.version">
          <span class="pill">版本：{{ catalog.version.name || catalog.version.version }}</span>
          <span class="pill" :class="catalog.version.status === 'published' ? 'ok' : 'warn'">
            {{ catalog.version.status === 'published' ? '已发布版本' : `版本状态：${catalog.version.status}` }}
          </span>
          <span class="pill">知识点 {{ flatPoints.length }} 个</span>
        </div>
      </section>

      <section class="card" aria-label="知识点列表">
        <div v-if="loadingCourses || loadingCatalog" class="state">正在加载课程与知识点目录…</div>
        <div v-else-if="!courses.length" class="state">当前没有可管理的课程。请先确认本地测试环境已初始化课程与知识图谱数据。</div>
        <div v-else-if="!flatPoints.length" class="state">该课程版本下暂无知识点。</div>
        <template v-else>
          <div class="table-wrap">
            <table class="point-table">
              <thead>
                <tr>
                  <th>章节</th>
                  <th>知识点</th>
                  <th>编码</th>
                  <th>排序</th>
                  <th>难度</th>
                  <th>状态</th>
                  <th>先修关系</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="point in filteredPoints" :key="point.id">
                  <td>
                    <div class="chapter-cell">
                      <strong>{{ point.chapter_name || chapterNameMap.get(point.chapter_id) || '未分组章节' }}</strong>
                    </div>
                  </td>
                  <td>
                    <div class="name-cell">
                      <strong>{{ point.name }}</strong>
                      <p>{{ point.description || '暂无描述' }}</p>
                    </div>
                  </td>
                  <td><code>{{ point.code }}</code></td>
                  <td>{{ point.sort_order }}</td>
                  <td>{{ point.difficulty }}</td>
                  <td>
                    <span class="status" :class="point.status === 'active' ? 'status--active' : 'status--inactive'">
                      {{ statusLabel(point.status) }}
                    </span>
                  </td>
                  <td>
                    <span v-if="(point.prerequisites || []).length">{{ (point.prerequisites || []).length }} 个</span>
                    <span v-else class="muted">无</span>
                  </td>
                  <td class="actions">
                    <button type="button" class="link-btn" @click="openEdit(point)">编辑</button>
                    <button type="button" class="link-btn" @click="quickToggleStatus(point)">
                      {{ point.status === 'active' ? '停用' : '启用' }}
                    </button>
                  </td>
                </tr>
                <tr v-if="!filteredPoints.length">
                  <td colspan="8" class="empty-row">没有匹配的知识点，请调整章节或搜索条件。</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>

      <el-dialog v-model="editVisible" title="编辑知识点" width="760px" destroy-on-close>
        <form class="edit-form" @submit.prevent="savePoint">
          <div class="form-grid">
            <label class="field">
              <span>知识点编码（只读）</span>
              <input :value="form.code" type="text" disabled />
            </label>
            <label class="field">
              <span>状态</span>
              <select v-model="form.status">
                <option value="active">启用（学生端发布目录可见）</option>
                <option value="inactive">停用（学生端发布目录隐藏）</option>
              </select>
            </label>
            <label class="field field--full">
              <span>名称 <em>*</em></span>
              <input v-model="form.name" type="text" maxlength="200" placeholder="请输入知识点名称" />
            </label>
            <label class="field field--full">
              <span>描述</span>
              <textarea v-model="form.description" rows="4" placeholder="请输入知识点描述"></textarea>
            </label>
            <label class="field">
              <span>排序</span>
              <input v-model.number="form.sort_order" type="number" step="1" />
            </label>
            <label class="field">
              <span>难度（1-5）</span>
              <input v-model.number="form.difficulty" type="number" min="1" max="5" step="1" />
            </label>
            <label class="field">
              <span>重要度（0-1）</span>
              <input v-model.number="form.importance" type="number" min="0" max="1" step="0.05" />
            </label>
            <label class="field field--full">
              <span>先修关系（可多选，按知识点编码保存）</span>
              <el-select
                v-model="form.prerequisites"
                multiple
                filterable
                collapse-tags
                collapse-tags-tooltip
                clearable
                placeholder="选择当前知识点依赖的先修知识点"
                style="width: 100%"
              >
                <el-option
                  v-for="option in prerequisiteOptionsForEdit"
                  :key="option.value"
                  :label="option.label"
                  :value="option.value"
                />
              </el-select>
              <small class="hint">系统会校验先修知识点是否存在、是否包含自身、是否形成循环依赖。保存后立即写入数据库。</small>
            </label>
          </div>
          <div class="dialog-actions">
            <button type="button" class="ghost" @click="editVisible = false">取消</button>
            <button type="submit" class="primary" :disabled="saving">{{ saving ? '保存中…' : '保存修改' }}</button>
          </div>
        </form>
      </el-dialog>
    </main>
  </AdminShell>
</template>

<style scoped>
.knowledge-admin { max-width: 1280px; margin: 0 auto; padding: clamp(20px, 3vw, 36px); display: grid; gap: 16px; }
.card { padding: 18px; border: 1px solid var(--border); border-radius: 12px; background: var(--surface); }
.intro { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; }
.eyebrow { margin: 0 0 6px; color: var(--accent-text); font-size: 12px; }
.intro h2 { margin: 0; font-size: 28px; }
.intro p { margin: 8px 0 0; color: var(--ink-2); line-height: 1.6; max-width: 860px; }
.refresh { padding: 9px 14px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--ink-1); cursor: pointer; }
.refresh:disabled { opacity: .6; cursor: wait; }
.toolbar { display: grid; grid-template-columns: 280px 280px minmax(220px, 1fr); gap: 12px; align-items: end; }
.field { display: grid; gap: 6px; color: var(--ink-2); font-size: 13px; }
.field span { font-weight: 500; color: var(--ink-1); }
.field input, .field select, .field textarea { width: 100%; padding: 9px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--ink-1); font: inherit; }
.field textarea { resize: vertical; min-height: 90px; }
.field--grow { min-width: 0; }
.meta { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 8px; }
.pill { display: inline-flex; align-items: center; padding: 4px 10px; border-radius: 999px; background: var(--surface-2, #f5f5f5); color: var(--ink-2); font-size: 12px; }
.pill.ok { color: #166534; background: #dcfce7; }
.pill.warn { color: #92400e; background: #fef3c7; }
.state { color: var(--ink-2); padding: 20px 4px; }
.table-wrap { overflow: auto; }
.point-table { width: 100%; border-collapse: collapse; min-width: 980px; }
.point-table th, .point-table td { padding: 12px 10px; border-bottom: 1px solid var(--border); vertical-align: top; text-align: left; font-size: 14px; }
.point-table th { color: var(--ink-2); font-weight: 600; background: var(--surface); position: sticky; top: 0; }
.name-cell strong { display: block; color: var(--ink-1); }
.name-cell p { margin: 4px 0 0; color: var(--ink-3); font-size: 13px; line-height: 1.5; max-width: 420px; }
.chapter-cell strong { font-size: 13px; color: var(--ink-2); font-weight: 500; }
.status { display: inline-flex; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.status--active { color: #166534; background: #dcfce7; }
.status--inactive { color: #991b1b; background: #fee2e2; }
.actions { white-space: nowrap; }
.link-btn { padding: 4px 8px; margin-right: 4px; border: 0; border-radius: 6px; color: var(--accent-text, #2563eb); background: transparent; cursor: pointer; font: inherit; }
.link-btn:hover { background: var(--surface-2, #f3f4f6); }
.muted { color: var(--ink-3); }
.empty-row { text-align: center; color: var(--ink-3); padding: 24px; }
.edit-form { display: grid; gap: 16px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 14px; }
.field--full { grid-column: 1 / -1; }
.field em { color: #dc2626; font-style: normal; }
.hint { color: var(--ink-3); line-height: 1.5; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 10px; padding-top: 4px; }
.dialog-actions button { padding: 9px 16px; border-radius: 8px; font: inherit; cursor: pointer; }
.dialog-actions .ghost { border: 1px solid var(--border); background: var(--surface); color: var(--ink-1); }
.dialog-actions .primary { border: 1px solid var(--accent, #2563eb); background: var(--accent, #2563eb); color: #fff; }
.dialog-actions .primary:disabled { opacity: .6; cursor: wait; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: var(--ink-2); }
@media (max-width: 960px) {
  .toolbar { grid-template-columns: 1fr; }
  .intro { flex-direction: column; }
  .form-grid { grid-template-columns: 1fr; }
  .field--full { grid-column: auto; }
}
</style>
