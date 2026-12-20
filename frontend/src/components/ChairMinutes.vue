<template>
  <section class="minutes">
    <el-card>
      <template #header><strong>{{ editId?'校订主席纪要':'记录会议' }}</strong></template>
      <div class="fields">
        <el-input v-model="draft.topic" placeholder="议程或议题" maxlength="200" aria-label="议程或议题" />
        <el-input v-model="draft.speaker" placeholder="发言人或席位" maxlength="150" aria-label="发言人或席位" />
      </div>
      <div class="tools">
        <el-button text @click="useCurrent" :disabled="!!recognizer">带入当前议程和发言人</el-button>
        <el-select v-model="language" style="width:135px" :disabled="!!recognizer" aria-label="转写语言">
          <el-option v-for="(label,id) in languages" :key="id" :value="id" :label="label" />
        </el-select>
        <el-checkbox v-if="canLocal" v-model="offline" :disabled="!!recognizer || !Speech">浏览器离线识别</el-checkbox>
        <el-button v-if="!recognizer" type="primary" plain :disabled="(!Speech && !useLocal) || !room || saving" @click="start">开始语音转文字</el-button>
        <el-button v-else type="danger" :disabled="stopping" @click="stop">{{ stopping?'正在结束…':'停止转写' }}</el-button>
      </div>
      <p v-if="useLocal">首次使用需联网加载本站语音模型（每种语言约 40–45 MB）。音频只在此浏览器处理，不会上传。请校对后再保存。</p>
      <p v-else-if="!Speech">此浏览器不支持语音识别，可手动输入或粘贴文字。</p>
      <p v-else>手动开启。浏览器可能联网处理语音，MUNITY 不保存音频。请校对后再保存。</p>
      <el-alert v-if="warning" :title="warning" type="warning" :closable="false" />
      <div v-if="recognizer" role="status" class="live">{{ interim || (stopping?'正在接收最后一段…':phase || '正在听写…') }}</div>
      <el-input type="textarea" :rows="10" v-model="draft.content" placeholder="记录发言、决定或后续行动。识别结果会追加到这里，可直接校对。" :disabled="saving" />
      <div class="tools">
        <small>{{ draft.content.length }} / 30000 字 · 仅本会场学团可见</small>
        <el-button v-if="editId" :disabled="!!recognizer" @click="reset">取消校订</el-button>
        <el-button type="primary" :loading="saving" :disabled="!room || !!recognizer || !draft.content.trim() || draft.content.length>30000" @click="save">确认保存</el-button>
      </div>
    </el-card>
    <el-card>
      <template #header><strong>已确认纪要 · {{ entries.length }}</strong></template>
      <el-input v-model="query" placeholder="搜索议题、发言人或正文" clearable />
      <el-empty v-if="!filtered.length" description="暂无匹配记录"/>
      <article v-for="entry in filtered" :key="entry.id">
        <small>{{ new Date(entry.created_at).toLocaleString() }} · {{ entry.author }} · 第 {{ entry.version }} 版</small>
        <h4>{{ entry.topic || '会议纪要' }} {{ entry.speaker }}</h4>
        <div>{{ entry.content }}</div>
        <el-button link type="primary" :disabled="!!recognizer || saving" @click="edit(entry)">校订</el-button>
      </article>
    </el-card>
  </section>
</template>
<script setup>
import { computed, ref, shallowRef, onMounted, onUnmounted, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { localSpeech, supportsLocal } from '../utils/localSpeech'
import { ElCheckbox,ElAlert,ElButton,ElCard,ElEmpty,ElInput,ElSelect,ElOption,ElMessage,ElMessageBox } from 'element-plus'
import api from '../api'
import { useWebSocket } from '../composables/useWebSocket'
import { useMeetingStore } from '../stores/meeting'
const props=defineProps({active:Boolean})
const Speech=window.SpeechRecognition || window.webkitSpeechRecognition
const languages={'zh-CN':'普通话','en-US':'英语','zh-HK':'粤语','fr-FR':'法语','ja-JP':'日语'}
const language=ref('zh-CN'), recognizer=shallowRef(null), interim=ref(''), warning=ref(''), stopping=ref(false)
const entries=ref([]),room=ref(null),query=ref(''),saving=ref(false),editId=ref(null)
const store=useMeetingStore(), ws=useWebSocket()
const empty=()=>({topic:'',speaker:'',content:'',version:0})
const draft=ref(empty())
const filtered=computed(()=>entries.value.filter(e=>[e.topic,e.speaker,e.content].join(' ').toLowerCase().includes(query.value.toLowerCase())))
const offline=ref(!Speech), phase=ref('')
const canLocal=computed(()=>supportsLocal(language.value))
const useLocal=computed(()=>canLocal.value && offline.value)
let disposed=false, stopTimer, startTimer, seq=0
function reset(){editId.value=null; draft.value=empty(); warning.value=''}
function edit(entry){
  if(draft.value.content && !window.confirm('放弃未保存的文字，改为校订这条记录？')) return
  editId.value=entry.id
  const {topic,speaker,content,version}=entry
  draft.value={topic,speaker,content,version}
}
async function useCurrent(){
  await store.loadFullState()
  draft.value.topic=store.currentAgenda?.title || store.activeMotion?.topic || ''
  const current=store.currentSpeaker
  draft.value.speaker=[current?.delegation_name,current?.delegate_seat].filter(Boolean).join(' · ')
}
async function load(){
  const id=++seq
  try{
    const {data}=await api.get('/api/staff/minutes')
    if(id!==seq || disposed) return
    if(room.value && room.value!==data.committee_id){
      stop()
      warning.value='会场已切换，请先复制未保存的草稿，再刷新页面'
      return
    }
    room.value=data.committee_id
    entries.value=data.entries
  }catch{ ElMessage.error('无法读取会议纪要，请稍后重试') }
}
async function save(){
  if(recognizer.value || saving.value) return
  saving.value=true
  try{
    const url='/api/staff/minutes'
    const body={...draft.value,committee_id:room.value}
    if(editId.value) await api.put(url+'/'+editId.value,body)
    else await api.post(url,body)
    reset()
    await load()
    ElMessage.success('纪要已保存')
  }catch(e){
    warning.value=e.response?.data?.detail || '保存未确认，草稿已保留。请核对列表后重试。'
    await load()
  }finally{saving.value=false}
}
function release(r){
  if(recognizer.value!==r)return
  clearTimeout(stopTimer)
  clearTimeout(startTimer)
  phase.value=''
  interim.value=''
  recognizer.value=null
  stopping.value=false
}
function abort(){
  const r=recognizer.value
  if(!r)return
  release(r)
  r.onend=r.onerror=r.onresult=null
  try{r.abort()}catch{}
}
async function start(){
  try{
    const notice=useLocal.value
      ? '浏览器需联网加载本站的语音模型。请先取得参会者同意，模型就绪后才会使用麦克风。音频仅在本机处理，只有确认保存才提交文字。'
      : '浏览器可能将麦克风音频发送给其在线识别服务。请先取得参会者同意，涉密议题建议手动记录。仅确认保存后才会将文字提交给 MUNITY。'
    await ElMessageBox.confirm(notice,'开启麦克风与语音转写',{confirmButtonText:'同意并开始',cancelButtonText:'取消'})
  }catch{return}
  if(disposed || document.hidden || !props.active || recognizer.value || saving.value)return
  warning.value=''
  try{
    let receivedText=false
    const append=words=>{
      interim.value=''
      if(!words)return
      receivedText=true
      draft.value.content+=(draft.value.content?'\n':'')+words
    }
    const hint=canLocal.value && !useLocal.value?'，可勾选“浏览器离线识别”重试':'，请检查麦克风后重试'
    function ended(r){
      if(recognizer.value!==r)return
      if(interim.value.trim()){
        append(interim.value.trim())
        warning.value='末段只有临时识别结果，已保留到草稿，请仔细校对'
      }else if(!receivedText)warning.value='本次未收到识别文字'+hint
      release(r)
    }
    if(useLocal.value){
      const r=localSpeech(language.value,{
        status:text=>{phase.value=text},
        partial:text=>{interim.value=text},
        result:append,
        error:message=>{warning.value=message;release(r)},
        end:()=>ended(r)
      })
      recognizer.value=r
      return r.start()
    }
    const r=new Speech()
    recognizer.value=r
    r.lang=language.value
    r.continuous=true
    r.interimResults=true
    const received=new Set()
    r.onresult=e=>{
      if(recognizer.value!==r)return
      let partial=''
      for(let i=0;i<e.results.length;i++){
        const part=e.results[i]
        const words=part[0].transcript.trim()
        if(!part.isFinal) partial+=words
        else if(words && !received.has(i)){
          received.add(i)
          append(words)
        }
      }
      if(receivedText || partial)clearTimeout(startTimer)
      interim.value=partial
    }
    r.onerror=e=>{
      if(recognizer.value!==r)return
      warning.value=({'not-allowed':'未获麦克风授权，请在浏览器设置中允许访问','audio-capture':'没有可用麦克风','network':'语音服务连接失败'+hint,'no-speech':'没有听到语音'+hint})[e.error] || '语音识别中断，请核对草稿后重试'
      abort()
    }
    r.onend=()=>ended(r)
    startTimer=setTimeout(()=>{
      if(recognizer.value!==r)return
      warning.value='浏览器长时间未返回识别结果，已停止转写'+hint
      abort()
    },18000)
    r.start()
  }catch{abort();warning.value='无法启动语音识别，请检查权限或手动录入'}
}
function stop(){
  const r=recognizer.value
  if(!r || stopping.value)return
  clearTimeout(startTimer)
  stopping.value=true
  stopTimer=setTimeout(()=>{if(recognizer.value===r){abort();warning.value='转写结束超时，请核对末段文字'}},5000)
  try{r.stop()}catch{abort()}
}
function unload(e){if(recognizer.value || draft.value.content){e.preventDefault();e.returnValue=''}}
function hidden(){if(document.hidden)stop()}
watch(()=>props.active,v=>{if(!v)stop()})
onBeforeRouteLeave(()=>!(recognizer.value || draft.value.content) || window.confirm('尚有转写或未保存的文字，离开会丢失草稿。确定离开？'))
onMounted(()=>{
  load()
  ws.on('minutes_changed',load)
  window.addEventListener('beforeunload',unload)
  document.addEventListener('visibilitychange',hidden)
})
onUnmounted(()=>{
  disposed=true
  abort()
  ws.off('minutes_changed',load)
  window.removeEventListener('beforeunload',unload)
  document.removeEventListener('visibilitychange',hidden)
})
</script>
<style scoped>
.minutes { display:grid; grid-template-columns:minmax(0,1.25fr) minmax(0,1fr); gap:16px; align-items:start; }
.tools,.fields { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:12px 0; }
.fields>* { flex:1; min-width:150px; }
.tools .el-button { margin:0; }
p,small { color:#546981; line-height:1.65; font-size:13px; }
.live { background:#fff0eb; color:#923315; padding:10px; border-radius:6px; }
article { padding:14px 0; border-bottom:1px solid #e7edf4; overflow-wrap:anywhere; }
article div { white-space:pre-wrap; margin:8px 0; line-height:1.7; max-height:320px; overflow:auto; }
@media(max-width:900px){.minutes {grid-template-columns:minmax(0,1fr)}}
</style>
