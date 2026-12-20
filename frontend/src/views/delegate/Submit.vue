<template>
  <div class="animate-fade-in">
    <el-tabs v-model="activeTab" :class="{ 'single-mode': isSingleMode }">
      <el-tab-pane v-if="mode !== 'document'" label="提交指令" name="directive">
        <el-card>
          <el-form :model="directiveForm" :rules="directiveRules" ref="directiveFormRef">
            <el-form-item label="起草人" prop="drafter">
              <el-input v-model="directiveForm.drafter" :placeholder="drafterDefault" />
            </el-form-item>
            <el-form-item label="密级" prop="secrecy">
              <el-radio-group v-model="directiveForm.secrecy">
                <el-radio value="public">公开</el-radio>
                <el-radio value="secret">秘密</el-radio>
              </el-radio-group>
            </el-form-item>
            <el-form-item label="涉及部门" prop="departments" required>
              <el-checkbox-group v-model="directiveForm.departments">
                <el-checkbox v-for="dept in departmentOptions" :key="dept" :value="dept">{{ dept }}</el-checkbox>
              </el-checkbox-group>
            </el-form-item>
            <el-form-item v-if="directiveForm.departments.includes('其他')" label="其他部门">
              <el-input v-model="directiveForm.otherDepartment" placeholder="请输入部门名称" />
            </el-form-item>
            <el-form-item label="内容" prop="content">
              <el-input v-model="directiveForm.content" type="textarea" :rows="6" />
            </el-form-item>
            <el-button type="primary" :loading="loading" @click="submitDirective">提交指令</el-button>
          </el-form>
        </el-card>
      </el-tab-pane>

      <el-tab-pane v-if="mode !== 'directive'" label="提交文件" name="document">
        <el-card>
          <el-form :model="documentForm" :rules="documentRules" ref="documentFormRef">
            <el-form-item label="起草人" prop="drafter">
              <el-input v-model="documentForm.drafter" :placeholder="drafterDefault" />
            </el-form-item>
            <el-form-item label="文件类型" prop="doc_type">
              <el-select v-model="documentForm.doc_type" style="width: 100%" @change="onDocTypeChange">
                <el-option v-for="t in documentTypes" :key="docTypeValue(t)" :label="t.name" :value="docTypeValue(t)" />
              </el-select>
            </el-form-item>

            <!-- 密级：按文件类型配置显示 -->
            <el-form-item v-if="currentDocTypeCfg?.need_secrecy" label="密级" prop="secrecy">
              <el-radio-group v-model="documentForm.secrecy">
                <el-radio value="public">公开</el-radio>
                <el-radio value="secret">秘密</el-radio>
              </el-radio-group>
            </el-form-item>

            <!-- 涉及部门：按文件类型配置显示 -->
            <el-form-item v-if="currentDocTypeCfg?.need_departments" label="涉及部门" prop="departments" required>
              <el-checkbox-group v-model="documentForm.departments">
                <el-checkbox v-for="dept in departmentOptions" :key="dept" :value="dept">{{ dept }}</el-checkbox>
              </el-checkbox-group>
              <el-input
                v-if="documentForm.departments.includes('其他')"
                v-model="documentForm.otherDepartment"
                placeholder="请输入部门名称"
                style="margin-top: 8px"
              />
            </el-form-item>

            <!-- 联署代表团：按文件类型配置显示（强制 / 可选 / 不显示） -->
            <el-form-item
              v-if="endorsementMode !== 'none'"
              :label="'联署代表团' + (endorsementMode === 'required' ? '（必选）' : '（可选）')"
              :prop="endorsementMode === 'required' ? 'endorsing_delegations' : ''"
            >
              <el-select v-model="documentForm.endorsing_delegations" multiple filterable placeholder="选择需要联署的代表团" style="width: 100%">
                <el-option
                  v-for="d in availableEndorsingDelegations"
                  :key="d.id"
                  :label="d.name"
                  :value="d.id"
                  :disabled="d.id === myDelegationId"
                />
              </el-select>
              <span style="color: #909399; font-size: 12px; margin-top: 4px; display: block">
                所选联署国阁首将收到审批通知，全部通过后方可由学团发布
              </span>
            </el-form-item>

            <el-form-item label="标题" prop="title">
              <el-input v-model="documentForm.title" />
            </el-form-item>
            <el-form-item label="内容" prop="content">
              <el-input v-model="documentForm.content" type="textarea" :rows="6" />
            </el-form-item>
            <el-form-item label="附件">
              <el-upload
                ref="uploadRef"
                :auto-upload="false"
                :limit="1"
                accept=".docx"
                :on-change="handleFileChange"
                :on-remove="() => selectedFile = null"
              >
                <el-button size="small">选择文件</el-button>
                <template #tip>
                  <div style="color: #909399; font-size: 12px">可选，只能上传 .docx 文件</div>
                </template>
              </el-upload>
            </el-form-item>
            <el-button type="primary" :loading="loading" @click="submitDocument">提交文件</el-button>
          </el-form>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- 我的提交历史 -->
    <el-card style="margin-top: 16px">
      <template #header>
        <div class="card-header">
          <span>{{ props.mode === 'directive' ? '我的指令记录' : props.mode === 'document' ? '我的文件记录' : '我的提交记录' }}</span>
          <el-radio-group v-if="!isSingleMode" v-model="recordFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="directive">指令</el-radio-button>
            <el-radio-button value="document">文件</el-radio-button>
          </el-radio-group>
        </div>
      </template>
      <el-table :data="filteredRecords" style="width: 100%">
        <el-table-column prop="id" label="ID" width="60" />
        <el-table-column label="类型" width="80">
          <template #default="{ row }">
            <el-tag :type="row._type === 'directive' ? 'warning' : 'success'" size="small">
              {{ row._type === 'directive' ? '指令' : (docTypeLabel(row.doc_type) || '文件') }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="drafter" label="起草人" width="120" show-overflow-tooltip />
        <el-table-column label="标题" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row._type === 'directive' ? (row.content || '').slice(0, 40) : row.title }}
          </template>
        </el-table-column>
        <el-table-column label="密级" width="80">
          <template #default="{ row }">
            <el-tag :type="row.secrecy === 'secret' ? 'danger' : 'success'" size="small">
              {{ row.secrecy === 'secret' ? '秘密' : '公开' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="80">
          <template #default>
            <el-tag type="info" size="small">已提交</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="时间" width="180">
          <template #default="{ row }">
            {{ new Date(row.created_at).toLocaleString('zh-CN') }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button type="primary" link size="small" @click="showDocumentDetail(row)">
              查看
            </el-button>
            <el-button v-if="row.file_path" type="success" link size="small" @click="downloadFile(row.file_path)">
              下载
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!filteredRecords.length" description="暂无提交记录" />
    </el-card>

    <!-- 文件详情对话框 -->
    <el-dialog v-model="detailVisible" :title="detailTitle" width="600px">
      <div v-if="detailDoc" class="doc-detail">
        <div class="detail-item">
          <span class="detail-label">类型：</span>
          <el-tag>{{ detailDoc._type === 'directive' ? '指令' : docTypeLabel(detailDoc.doc_type) }}</el-tag>
        </div>
        <div class="detail-item">
          <span class="detail-label">起草人：</span>
          <span>{{ detailDoc.drafter }}</span>
        </div>
        <div class="detail-item">
          <span class="detail-label">密级：</span>
          <el-tag :type="detailDoc.secrecy === 'secret' ? 'danger' : 'success'">
            {{ detailDoc.secrecy === 'secret' ? '秘密' : '公开' }}
          </el-tag>
        </div>
        <div v-if="detailDoc.departments?.length" class="detail-item">
          <span class="detail-label">涉及部门：</span>
          <el-tag v-for="dept in detailDoc.departments" :key="dept" size="small" style="margin-right: 4px">{{ dept }}</el-tag>
        </div>
        <div class="detail-item">
          <span class="detail-label">提交时间：</span>
          <span>{{ new Date(detailDoc.created_at).toLocaleString('zh-CN') }}</span>
        </div>
        <el-divider />
        <div class="doc-content">{{ detailDoc.content }}</div>
        <el-button v-if="detailDoc.file_path" type="primary" style="margin-top: 16px" @click="downloadFile(detailDoc.file_path)">
          下载附件
        </el-button>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import {
  ElButton, ElCard, ElCheckbox, ElCheckboxGroup, ElDialog,
  ElDivider, ElEmpty, ElForm, ElFormItem, ElInput,
  ElMessage, ElOption, ElRadio, ElRadioButton, ElRadioGroup,
  ElSelect, ElTabPane, ElTable, ElTableColumn, ElTabs,
  ElTag, ElUpload
} from 'element-plus'
import { ref, computed, onMounted, onUnmounted } from 'vue'
import api from '../../api'
import { useWebSocket } from '../../composables/useWebSocket'
import { displayFileName } from '../../utils/file'
import { resolveDocumentTypes, docTypeValue, findDocType, ENDORSEMENT_NONE } from '../../constants/documentTypes'

const activeTab = ref('directive')
const loading = ref(false)
const directiveFormRef = ref(null)
const documentFormRef = ref(null)
const uploadRef = ref(null)
const userInfo = ref(null)
const myDirectives = ref([])
const myDocuments = ref([])
const allDelegations = ref([])
// 单一模式：'directive' / 'document' 时只显示对应表单；'all' 保持原来的双标签页
const props = defineProps({
  mode: { type: String, default: 'all' },
})
const isSingleMode = computed(() => props.mode === 'directive' || props.mode === 'document')
if (props.mode === 'document') activeTab.value = 'document'
const recordFilter = ref(isSingleMode.value ? props.mode : 'all')
const detailVisible = ref(false)
const detailDoc = ref(null)
// 指令没有 title 字段：用「指令详情」兜底，否则弹窗标题会显示成「文件详情」
const detailTitle = computed(() =>
  detailDoc.value?.title || (detailDoc.value?._type === 'directive' ? '指令详情' : '文件详情')
)
const selectedFile = ref(null)

const docTypeLabels = {
  declaration: '声明',
  memorandum: '备忘录',
  agreement: '协定'
}

// 本委员会的文件类型配置（由学团在「文件类型」页设置）
const documentTypes = ref([])

const departmentOptions = ['政治', '经济', '宣传', '军事', '其他']

const directiveForm = ref({
  drafter: '',
  secrecy: 'public',
  content: '',
  departments: [],
  otherDepartment: ''
})

const documentForm = ref({
  drafter: '',
  doc_type: '',
  title: '',
  content: '',
  secrecy: 'public',
  departments: [],
  otherDepartment: '',
  endorsing_delegations: []
})

const myDelegationId = ref(null)
const availableEndorsingDelegations = computed(() => {
  return allDelegations.value.filter(d => d.id !== myDelegationId.value)
})

// 起草人默认值：用「代表团 · 席位」而非登录账号，更贴合会议场景
// 席位缺失时退化为代表团名，再退化为账号
const drafterDefault = computed(() => {
  const u = userInfo.value
  if (!u) return ''
  const parts = [u.delegation_name, u.seat].filter(Boolean)
  if (parts.length) return parts.join(' · ')
  return u.username || ''
})

// 当前选中文件类型的配置，决定显示哪些字段
const currentDocTypeCfg = computed(() => findDocType(documentTypes.value, documentForm.value.doc_type))
const endorsementMode = computed(() => currentDocTypeCfg.value?.endorsement || ENDORSEMENT_NONE)

function docTypeLabel(value) {
  const t = findDocType(documentTypes.value, value)
  return t ? t.name : (docTypeLabels[value] || value)
}

const directiveRules = {}

const documentRules = {
  doc_type: [{ required: true, message: '请选择文件类型', trigger: 'change' }],
  title: [{ required: true, message: '请输入标题', trigger: 'blur' }]
}

// 合并指令和文件记录，按时间排序
const filteredRecords = computed(() => {
  const directives = myDirectives.value.map(d => ({ ...d, _type: 'directive' }))
  const documents = myDocuments.value.map(d => ({ ...d, _type: 'document' }))
  let all = [...directives, ...documents].sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
  
  if (recordFilter.value === 'directive') {
    all = all.filter(r => r._type === 'directive')
  } else if (recordFilter.value === 'document') {
    all = all.filter(r => r._type === 'document')
  }
  
  return all
})

function onDocTypeChange() {
  // 切换类型时清掉该类型不启用的字段，避免把上一次的选择带过去
  const cfg = currentDocTypeCfg.value
  documentForm.value.secrecy = 'public'
  documentForm.value.endorsing_delegations = []
  documentForm.value.departments = []
  documentForm.value.otherDepartment = ''
  if (!cfg) {
    documentForm.value.doc_type = ''
  }
}

function showDocumentDetail(doc) {
  detailDoc.value = doc
  detailVisible.value = true
}

async function loadData() {
  // 只取当前模式需要的记录：单一模式下未启用的功能接口不再请求（后端会 403）
  const needDirectives = props.mode !== 'document'
  const needDocuments = props.mode !== 'directive'
  try {
    const [meRes, dRes, docRes, delRes] = await Promise.all([
      api.get('/api/delegate/me'),
      needDirectives ? api.get('/api/delegate/directives') : Promise.resolve({ data: [] }),
      needDocuments ? api.get('/api/delegate/documents') : Promise.resolve({ data: [] }),
      api.get('/api/delegate/delegations').catch(() => ({ data: [] }))
    ])
    userInfo.value = meRes.data
    myDirectives.value = dRes.data
    myDocuments.value = docRes.data
    allDelegations.value = delRes.data
    myDelegationId.value = meRes.data.delegation_id

    documentTypes.value = resolveDocumentTypes(meRes.data.document_types, true)
    // 默认选中第一个可用类型（类型列表由学团配置，可能为空）
    if (!findDocType(documentTypes.value, documentForm.value.doc_type)) {
      const first = documentTypes.value[0]
      documentForm.value.doc_type = first ? docTypeValue(first) : ''
    }
  } catch (e) {}
}

async function submitDirective() {
  loading.value = true
  try {
    const payload = {
      drafter: directiveForm.value.drafter || drafterDefault.value || '',
      secrecy: directiveForm.value.secrecy,
      content: directiveForm.value.content,
      departments: directiveForm.value.departments.map(d => {
        if (d === '其他' && directiveForm.value.otherDepartment) {
          return directiveForm.value.otherDepartment
        }
        return d
      })
    }
    await api.post('/api/delegate/directives', payload)
    ElMessage.success('指令提交成功')
    directiveForm.value = { drafter: '', secrecy: 'public', content: '', departments: [], otherDepartment: '' }
    loadData()
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || '提交失败')
  } finally {
    loading.value = false
  }
}

function handleFileChange(file) {
  selectedFile.value = file.raw
}

async function submitDocument() {
  const cfg = currentDocTypeCfg.value
  if (!cfg) {
    ElMessage.warning('当前委员会未配置任何文件类型，请联系学团')
    return
  }
  if (endorsementMode.value === 'required' && !documentForm.value.endorsing_delegations?.length) {
    ElMessage.warning(`「${cfg.name}」必须选择联署代表团`)
    return
  }
  if (cfg.need_departments && !documentForm.value.departments?.length) {
    ElMessage.warning(`「${cfg.name}」必须选择涉及部门`)
    return
  }
  await documentFormRef.value.validate()
  loading.value = true
  try {
    const formData = new FormData()
    formData.append('drafter', documentForm.value.drafter || drafterDefault.value || '')
    formData.append('doc_type', documentForm.value.doc_type)
    formData.append('title', documentForm.value.title)
    formData.append('content', documentForm.value.content || '')
    formData.append('secrecy', documentForm.value.secrecy)
    if (endorsementMode.value !== 'none' && documentForm.value.endorsing_delegations?.length) {
      formData.append('endorsing_delegations', JSON.stringify(documentForm.value.endorsing_delegations))
    }
    if (cfg.need_departments && documentForm.value.departments?.length) {
      formData.append('departments', JSON.stringify(documentForm.value.departments.map(d => {
        if (d === '其他' && documentForm.value.otherDepartment) {
          return documentForm.value.otherDepartment
        }
        return d
      })))
    }
    if (selectedFile.value) {
      formData.append('file', selectedFile.value)
    }

    await api.post('/api/delegate/documents', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
    ElMessage.success('文件提交成功')
    const keepType = documentForm.value.doc_type
    documentForm.value = {
      drafter: '', title: '', content: '', secrecy: 'public',
      doc_type: keepType, departments: [], otherDepartment: '', endorsing_delegations: []
    }
    selectedFile.value = null
    if (uploadRef.value) uploadRef.value.clearFiles()
    loadData()
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || '提交失败')
  } finally {
    loading.value = false
  }
}

async function downloadFile(filename) {
  const token = localStorage.getItem('token')
  const headers = token ? { Authorization: `Bearer ${token}` } : {}
  const res = await fetch(`/api/delegate/download/${encodeURIComponent(filename)}`, { headers })
  if (!res.ok) {
    ElMessage.error('下载失败')
    return
  }
  const blob = await res.blob()
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = displayFileName(filename)
  link.click()
}

const ws = useWebSocket()

onMounted(() => {
  loadData()
  ws.on('documents_changed', loadData)
})

// 移除监听，避免路由往返后同一条消息触发多次 loadData
onUnmounted(() => {
  ws.off('documents_changed', loadData)
})
</script>

<style scoped>
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.doc-detail {
  line-height: 1.8;
}
.detail-item {
  margin-bottom: 12px;
}
.detail-label {
  color: #909399;
  margin-right: 8px;
}
.doc-content {
  white-space: pre-wrap;
  background: #f5f7fa;
  padding: 16px;
  border-radius: 4px;
  max-height: 400px;
  overflow-y: auto;
}

/* 单一模式（提交指令 / 提交文件 各自独立入口）下不显示标签页头 */
.single-mode :deep(.el-tabs__header) {
  display: none;
}
</style>
