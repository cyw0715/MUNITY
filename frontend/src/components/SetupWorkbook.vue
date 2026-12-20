<template>
  <el-button plain type="primary" @click="open = true">整场导入</el-button>
  <el-dialog v-model="open" title="用 Excel 初始化会议" width="570px" destroy-on-close append-to-body
    :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy" @closed="reset">
    <p>仅创建新会场。已有委员会不会被覆盖。填写表格后先预览，确认后才写入。</p>
    <el-button text type="primary" @click="download">下载 Excel 模板及填写说明</el-button>
    <p>工作簿包含代表初始密码，请妥善保管。上传限制为 3 MiB。</p>
    <input type="file" accept=".xlsx" :disabled="busy" @change="select" aria-label="选择会议工作簿">
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <div v-if="preview" class="summary">
      <strong>将创建 {{ preview.rooms.join('、') }}</strong>
      <p v-for="(count,key) of preview.counts" :key="key">{{ key }} · {{ count }} 行</p>
    </div>
    <template #footer>
      <el-button :disabled="busy" @click="open=false">取消</el-button>
      <el-button type="primary" :disabled="!file" :loading="busy" @click="submit">{{ preview ? '确认整场导入' : '校验并预览' }}</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import { ref } from 'vue'
import { ElButton, ElAlert, ElDialog, ElMessage } from 'element-plus'
import api from '../api'
import { exportFile } from '../utils/exportFile'
const emit = defineEmits(['imported'])
const open = ref(false), busy = ref(false), file = ref(null), preview = ref(null), error = ref('')
function reset() { file.value = preview.value = null; error.value = '' }
function select(e) { reset(); file.value = e.target.files[0] }
async function download() {
  try { await exportFile('/api/admin/setup/template','MUNITY-会议初始化.xlsx') }
  catch { ElMessage.error('模板下载失败') }
}
async function submit() {
  if (!file.value || busy.value) return
  busy.value = true
  error.value = ''
  const body = new FormData()
  body.append('file',file.value)
  if (preview.value) body.append('confirm', preview.value.digest)
  try {
    const {data} = await api.post('/api/admin/setup/import',body,{headers:{'Content-Type':'multipart/form-data'},timeout:0})
    if (!preview.value) preview.value = data
    else {
      ElMessage.success('已创建 ' + data.rooms.length + ' 个会场')
      emit('imported')
      open.value = false
    }
  } catch (e) {
    error.value = e.response?.data?.detail || '导入连接中断，请先检查委员会列表'
    preview.value = null
  } finally { busy.value = false }
}
</script>
<style scoped>
p { margin:10px 0; line-height:1.6; }
.summary { padding:16px; color:#23435d; background:#f2f7fc; margin-top:16px; border-radius:10px; }
input { margin:12px 0; max-width:100%; }
</style>
