<template>
  <div class="animate-fade-in">
    <el-card>
      <template #header>
        <div class="card-header">
          <span>存档/恢复</span>
          <el-button type="primary" @click="handleArchive">创建存档（仅可恢复点名）</el-button>
        </div>
      </template>

      <el-table :data="archives" style="width: 100%">
        <el-table-column prop="filename" label="存档文件" />
        <el-table-column label="大小" width="120">
          <template #default="{ row }">
            {{ (row.size / 1024).toFixed(1) }} KB
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="200">
          <template #default="{ row }">
            {{ new Date(row.created_at).toLocaleString('zh-CN') }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button size="small" type="warning" @click="handleRestore(row.filename)">恢复点名</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!archives.length" description="暂无存档" />
    </el-card>
  </div>
</template>

<script setup>
import {
  ElButton, ElCard, ElEmpty, ElMessage, ElMessageBox,
  ElTable, ElTableColumn
} from 'element-plus'
import { ref, onMounted } from 'vue'
import api from '../../api'

const archives = ref([])

async function loadArchives() {
  try {
    const { data } = await api.get('/api/staff/archives')
    archives.value = data
  } catch (e) {}
}

async function handleArchive() {
  try {
    const { data } = await api.post('/api/staff/archive')
    ElMessage.success(`存档成功：${data.filename}`)
    loadArchives()
  } catch (e) {
    ElMessage.error('存档失败')
  }
}

async function handleRestore(filename) {
  const url = '/api/staff/archives/' + filename + '/restore'
  try {
    const { data } = await api.post(url, null, { params: { preview: true } })
    await ElMessageBox.confirm('仅覆盖点名。出席人数将从 ' + data.before + ' 变为 ' + data.after + '（共 ' + data.total + ' 人），是否继续？', '恢复点名', { type: 'warning' })
    await api.post(url)
    ElMessage.success('恢复成功')
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(e.response?.data?.detail || '恢复失败')
  }
}

onMounted(loadArchives)
</script>

<style scoped>
.card-header { display: flex; justify-content: space-between; align-items: center; }
</style>
