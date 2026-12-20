<template>
  <section class="inbox">
    <header><h2>待办中心</h2><el-button :loading="loading" @click="load">刷新</el-button></header>
    <div class="metrics">
      <button v-for="(label,k) in categories" :key="k" :class="{chosen:kind===k && !history}" @click="kind=k;history=false">
        {{ label }} <b>{{ stats[k].count }}</b><small>最长等待 {{ stats[k].wait }}</small>
      </button>
    </div>
    <div class="filters">
      <el-input v-model="term" placeholder="搜索标题、提交方、正文" clearable style="max-width:260px"/>
      <el-checkbox v-model="mine">我的认领</el-checkbox>
      <el-checkbox v-model="history">查看已处理</el-checkbox>
      <el-select v-model="sort" style="width:135px" aria-label="排序">
        <el-option label="紧急优先" value="urgent"/><el-option label="最早提交" value="old"/><el-option label="最新提交" value="new"/>
      </el-select>
    </div>
    <el-alert v-if="error" type="warning" :title="error" :closable="false" />
    <div class="split">
      <div class="tasks">
        <div v-if="!history" class="bulk">
          <el-checkbox :model-value="all" @change="toggleAll">全选可处理项</el-checkbox>
          <span>已选 {{ selected.length }} 项</span>
          <el-button v-if="selected.length" link type="primary" @click="selected=[]">清空</el-button>
        </div>
        <div v-for="row in rows" :key="row.key" class="task" :class="{active:current?.key===row.key}">
          <el-checkbox v-if="!history" v-model="selected" :value="row.key" :disabled="locked(row)" :aria-label="'选择'+row.title"/>
          <button @click="pick(row)">
            <span><em v-if="row.urgent">紧急</em> {{ row.title }} · {{ row.sender }}</span>
            <small>{{ status(row) }} · {{ row.owner || '未认领' }} · {{ age(row) }}</small>
          </button>
        </div>
        <el-empty v-if="!rows.length" :description="loading?'加载中':'当前筛选下没有事项'" />
      </div>
      <article v-if="current">
        <header>
          <strong>{{ current.title }} <em v-if="current.secrecy==='secret'">秘密</em></strong>
          <div><el-button :disabled="index===0" @click="pick(rows[index-1])">上一份</el-button>
            <el-button :disabled="index===rows.length-1" @click="pick(rows[index+1])">下一份</el-button></div>
        </header>
        <p>{{ current.sender }} · {{ new Date(current.created_at).toLocaleString() }} · {{ status(current) }}</p>
        <p v-if="current.owner">处理人 · {{ current.owner }}</p>
        <div class="body">{{ current.content || '请查看附件' }}</div>
        <el-button v-if="current.attachment" link type="primary" @click="download">下载附件</el-button>
        <p v-if="current.note">处理意见 · {{ current.note }}</p>
        <div v-if="targets.length && !targets.some(locked)" class="actions">
          <template v-if="!history">
            <strong>{{ selected.length ? '批量操作 · 已勾选 '+targets.length+' 项' : '处理当前事项' }}</strong>
            <div class="buttons">
              <el-button size="small" @click="act('claim')">认领</el-button>
              <el-button size="small" @click="act('release')">释放</el-button>
              <el-button size="small" @click="act('urgent')">标紧急</el-button>
              <el-button size="small" @click="act('normal')">取消紧急</el-button>
            </div>
            <el-input v-model="note" type="textarea" maxlength="4000" :rows="3" :placeholder="messages?'回复将发给所选来信的发送人':'内部审核意见，退回时必填'"/>
            <div class="buttons"><el-button v-for="t in templates" :key="t" link type="primary" @click="note=t">{{ t }}</el-button></div>
            <div class="buttons">
              <el-button v-if="messages" type="primary" :loading="busy" @click="act('reply')">发送回复</el-button>
              <template v-else-if="targets.every(t=>t.kind!=='message')">
                <el-button type="primary" :loading="busy" @click="act('approve')">{{ directives?'转待推演':'通过审核' }}</el-button>
                <el-button v-if="directives" @click="act('simulate')">已推演</el-button>
                <el-button @click="act('reject')">{{ directives?'不推演':'退回' }}</el-button>
              </template>
              <span v-else>请分开选择来信与审批事项</span>
            </div>
            <small v-if="!messages">审核不自动发布。通过的指令进入待推演，文件请在文件管理中发布。</small>
          </template>
          <el-button v-else-if="current.kind!=='message'" @click="act('reopen')">重新打开</el-button>
        </div>
        <p v-else>该事项已由其他学团成员认领。</p>
        <el-button v-if="current.kind==='document'" text type="primary" @click="$router.push('/staff/documents')">前往文件管理</el-button>
      </article>
    </div>
  </section>
</template>
<script setup>
import { ref,computed,watch,onMounted,onUnmounted } from 'vue'
import { ElAlert,ElButton,ElCheckbox,ElInput,ElSelect,ElOption,ElMessage,ElMessageBox,ElEmpty } from 'element-plus'
import { useWebSocket } from '../../composables/useWebSocket'
import { exportFile } from '../../utils/exportFile'
import api from '../../api'
const categories={all:'全部待办',directive:'指令',document:'文件',message:'待回复',endorsed:'联署完成'}
const data=ref({items:[]}),error=ref(''),loading=ref(false),busy=ref(false),now=ref(Date.now())
const sort=ref('urgent'),mine=ref(false),history=ref(false),term=ref(''),kind=ref('all')
const selected=ref([]),focus=ref(''),note=ref('')
const ws=useWebSocket()
const events=['documents_changed','directives_changed','inbox_changed','updates_changed','endorsement_new','endorsement_result']
let timer,seq=0
function status(r){
  const state=({unread:'未读',pending_simulate:'待推演',no_simulate:'不推演',simulated:'已推演'})[r.state] || r.state
  return r.kind==='document' && r.decision ? state+' · '+r.decision : state
}
function age(r){
  const min=Math.max(0,Math.floor((now.value-Date.parse(r.created_at))/60000))
  return min<1?'不到 1 分钟':min<60?min+' 分钟':Math.floor(min/60)+' 小时 '+min%60+' 分钟'
}
function matches(r,k){ return k==='all'||r.kind===k||(k==='endorsed'&&r.state==='联署完成') }
const stats=computed(()=>Object.fromEntries(Object.keys(categories).map(k=>{
  const items=data.value.items.filter(r=>!r.done && matches(r,k)).sort((a,b)=>Date.parse(a.created_at)-Date.parse(b.created_at))
  return [k,{count:items.length,wait:items.length?age(items[0]):'—'}]
})))
const rows=computed(()=>data.value.items.filter(r=>r.done===history.value && matches(r,kind.value)
  && (!mine.value || r.owner===data.value.username) && [r.title,r.sender,r.content].join(' ').toLowerCase().includes(term.value.toLowerCase()))
  .sort((a,b)=>(sort.value==='urgent' && Number(b.urgent)-Number(a.urgent)) ||
    (sort.value==='new'?-1:1)*(Date.parse(a.created_at)-Date.parse(b.created_at))))
const current=computed(()=>rows.value.find(r=>r.key===focus.value) || rows.value[0])
const index=computed(()=>rows.value.indexOf(current.value))
const locked=r=>!!r.owner && r.owner!==data.value.username
const available=computed(()=>rows.value.filter(r=>!locked(r)))
const all=computed(()=>!!selected.value.length && selected.value.length===available.value.length)
function toggleAll(v){selected.value=v?available.value.map(r=>r.key):[]}
const targets=computed(()=>selected.value.length?rows.value.filter(r=>selected.value.includes(r.key)):[current.value].filter(Boolean))
const messages=computed(()=>targets.value.every(r=>r.kind==='message'))
const directives=computed(()=>targets.value.every(r=>r.kind==='directive'))
const templates=computed(()=>messages.value?['已收到，正在处理。','请补充相关材料。']:['内容无误','请补充依据','请核对格式'])
function pick(r){ selected.value=[]; focus.value=r.key }
watch([term,mine,history,kind],()=>{ selected.value=[]; focus.value='' })
watch(()=>current.value?.key,()=>{ note.value='' })
watch(selected,()=>{note.value=''})
async function load(){
  const id=++seq
  loading.value=true
  try {
    const result=await api.get('/api/staff/inbox')
    if(id!==seq) return
    if(data.value.committee_id && result.data.committee_id!==data.value.committee_id) {
      selected.value=[]
      note.value=''
      focus.value=''
    }
    data.value=result.data
    now.value=Date.now()
    if(selected.value.some(k=>!available.value.some(r=>r.key===k))) selected.value=[]
    error.value=''
  } catch { error.value='刷新失败，当前内容可能已过期' }
  finally { if(id===seq) loading.value=false }
}
async function act(action){
  if(busy.value) return
  const chosen=targets.value.map(({key,state,version})=>({key,state,version}))
  const body={committee_id:data.value.committee_id,targets:chosen,action,note:note.value}
  if(['reject','reply'].includes(action) && !body.note.trim()) return ElMessage.warning('请填写意见或回复')
  const next=rows.value[index.value+1]?.key
  busy.value=true
  try {
    if(chosen.length>1 || action==='reply') await ElMessageBox.confirm('确定对选定的 '+chosen.length+' 项执行操作？'+(action==='reply'?' 每位发件人都会收到同一条回复。':''),'确认处理',{confirmButtonText:'确定',cancelButtonText:'取消'})
    await api.post('/api/staff/inbox',body)
    selected.value=[]
    if(['approve','simulate','reject','reply'].includes(action)){focus.value=next || ''; note.value=''}
    ElMessage.success('已处理 '+chosen.length+' 项')
  } catch(e) {
    if(e!=='cancel' && e!=='close') ElMessage.error(e.response?.data?.detail || '操作失败')
  } finally { busy.value=false; await load() }
}
async function download(){
  try{await exportFile('/api/staff/download/'+encodeURIComponent(current.value.attachment),current.value.attachment)}
  catch{ElMessage.error('下载失败')}
}
onMounted(()=>{load(); events.forEach(k=>ws.on(k,load));timer=setInterval(load,30000)})
onUnmounted(()=>{clearInterval(timer);events.forEach(k=>ws.off(k,load))})
</script>
<style scoped>
.inbox { max-width:1320px; margin:auto; color:#253d58; font-size:14px; }
header,.filters,.buttons,.bulk { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
header { justify-content:space-between; }
.metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin:16px 0; }
.metrics button,.tasks,article { background:#fff; border:1px solid #dfe8f0; border-radius:12px; }
button { cursor:pointer; color:inherit; text-align:left; font:inherit; }
.metrics button { padding:14px; }
.metrics b { display:block; font-size:26px; margin:6px 0; }
.metrics .chosen { background:#1d4675; color:white; }
small { opacity:.8; }
.split { display:grid; grid-template-columns:minmax(260px, 35%) minmax(0,1fr); gap:16px; margin-top:14px; align-items:start; }
.tasks { max-height:65vh; overflow:auto; }
.bulk { padding:10px 14px; }
.task { display:flex; gap:8px; padding:12px; border-top:1px solid #edf1f6; }
.task button { background:transparent; flex:1; border:0; overflow-wrap:anywhere; }
.task small { display:block; margin-top:8px; }
.active { background:#edf5ff; box-shadow:inset 3px 0 #2867b5; }
em { color:#b94122; font-style:normal; font-weight:bold; }
article { padding:20px; overflow-wrap:anywhere; }
article p { margin:12px 0; color:#53677c; }
.body { white-space:pre-wrap; line-height:1.8; padding:14px; border-radius:10px; background:#f5f8fa; max-height:36vh; overflow:auto; }
.actions { margin:16px 0; display:grid; gap:12px; }
.buttons :deep(.el-button) { margin:0; }
@media(max-width:850px){.split {grid-template-columns:1fr}.tasks {max-height:32vh}}
</style>
