// Run the actual meeting store in Node with Vue/Pinia, an in-memory API and manual clock.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const base=path.join(__dirname,'../frontend')
const local=require('node:module').createRequire(path.join(base,'package.json'))
const pinia=local('pinia'),vue=local('vue')
const source=fs.readFileSync(path.join(base,'src/stores/meeting.js'),'utf8')
const checks=[],sent=[],ticks=new Map()
const api={
  async get(url){
    if(url.endsWith('/speakers'))return {data:[{id:1,has_spoken:0},{id:2,has_spoken:0}]}
    if(url.endsWith('/speakers/2'))return {data:{content:'B'}}
    if(url.endsWith('/timer-state'))return {data:{running:false,unit_remaining:0,total_remaining:0,elapsed:60}}
    throw new Error(url)
  },
  async put(url,data){sent.push({url,data})}
}
let now=0
const context={crypto:require('node:crypto'),Date:{now:()=>now},ref:vue.ref,computed:vue.computed,defineStore:pinia.defineStore,api,
  ElMessage:{warning(){},error(msg){throw Error(msg)}},
  setInterval(fn,ms){ticks.set(ms,fn);return ms},clearInterval(ms){ticks.delete(ms)}}
vm.runInNewContext(source.replace(/^import .+$/gm,'').replace('export const useMeetingStore','this.useMeetingStore'),context)
const check=(caseName,actual,expected)=>{
  const ok=JSON.stringify(actual)===JSON.stringify(expected)
  checks.push({case:caseName,actual,expected,ok})
  console.log(ok?'PASS':'FAIL',caseName,actual,'expected',expected)
}
;(async()=>{
  const s=context.useMeetingStore(pinia.createPinia())
  s.activeMotion={id:1,unit_duration:60,total_duration:120}
  s.agendaItems=[{id:1,title:'first'},{id:2,title:'second'}]
  s.currentAgenda=s.agendaItems[0]
  s.applyMeetingUpdate({type:'agenda_changed',action:'activated',item_id:2})
  check('agenda_from_event',s.currentAgenda?.id??null,2)
  await s.loadSpeakers()
  await s.selectSpeaker(s.speakersList[1])
  check('initial_choice',s.currentSpeaker.id,2)
  s.applyMeetingUpdate({type:'speakers_updated',action:'started',motion_id:1})
  await new Promise(resolve=>setImmediate(resolve))
  check('speaker_after_event',s.currentSpeaker.id,2)
  await s.saveSpeechContent()
  check('speech_write_destination',sent.at(-1).url,'/api/staff/motions/1/speakers/2/content')
  const originalGet=api.get
  let selected=1
  api.get=async url=>url.endsWith('/speakers') ? {data:[
    {id:1,order:1,content:'A',is_current:selected===1},
    {id:2,order:2,content:'B',is_current:selected===2}
  ]} : originalGet(url)
  s.speechContent='draft B'
  await s.loadSpeakers()
  check('remote_selects_first',[s.currentSpeaker.id,s.speechContent],[1,'A'])
  selected=2
  await s.loadSpeakers()
  check('remote_returns_second',[s.currentSpeaker.id,s.speechContent],[2,'draft B'])
  api.get=originalGet
  s.unitRemaining=1
  s.totalRemaining=51
  s.startLocalTick()
  ticks.get(200)?.()
  now+=1000
  ticks.get(1000)?.()
  await new Promise(resolve=>setImmediate(resolve))
  check('local_expiry',[s.timerRunning,s.unitRemaining],[false,0])
  check('last_timer_write',[sent.at(-1).data.running,sent.at(-1).data.unit_remaining],[false,0])
  await s.loadTimerState()
  check('expired_timer_reload',[s.unitRemaining,s.totalRemaining,s.elapsedSeconds],[0,0,60])
  s.applyMeetingUpdate({type:'timer_sync',motion_id:1,timer:{running:false,unit_remaining:0,total_remaining:0,elapsed:60,version:10}})
  s.applyMeetingUpdate({type:'timer_sync',motion_id:1,timer:{running:true,unit_remaining:60,total_remaining:60,elapsed:0,version:9}})
  check('delayed_timer_event',[s.timerRunning,s.unitRemaining],[false,0])
  s.cleanup()
  check('logout_clear',[s.activeMotion,s.currentSpeaker,s.speechContent,ticks.size],[null,null,'',0])
  s.activeMotion=null
  s.mainSpeakersEnabled=true
  s.mainUnitDuration=1
  await s.selectSpeaker({id:5})
  s.speechContent='main speaker notes'
  const before=sent.length
  await s.saveSpeechContent()
  await s.endSpeaker()
  check('main_speech_retained_or_saved',!!s.speechContent||sent.length>before,true)
  s.startLocalTick()
  ticks.get(1000)?.()
  await new Promise(resolve=>setImmediate(resolve))
  check('main_timer_without_selection',s.timerRunning,false)
  s.cleanup()
  const view=name=>fs.readFileSync(path.join(base,'src/views/staff',name+'.vue'),'utf8')
  const agenda=view('Agenda'),records=view('Records')
  const fn=(src,name)=>src.match(new RegExp('(?:async )?function '+name+'\\([^]*?\\n}'))[0]
  const list=[{id:1,title:'A',level:1,order:0},{id:2,title:'B',level:1,order:1}]
  const mock={addFormRef:{value:{validate:async()=>true}},addLoading:{},addDialogVisible:{},
    flatAgendaItems:{value:list},addForm:{value:{title:'child',parent_id:1}},computed:vue.computed,
    api:{post:async(url,data)=>list.splice(list.findIndex(r=>r.id===data.parent_id)+1,0,{...data,id:3})},ElMessage:{success(){}},loadAgenda(){}}
  const compute=agenda.slice(agenda.indexOf('const computedLevel ='),agenda.indexOf('function getIndentedLabel'))
  await vm.runInNewContext(compute+fn(agenda,'handleAdd')+';handleAdd()',mock)
  const roots=vm.runInNewContext(fn(agenda,'buildTree')+';buildTree(list)',{list})
  check('child_parent',roots.find(r=>r.children.length)?.id??null,1)
  const moved=vm.runInNewContext(fn(agenda,'moveSubtree')+';moveSubtree(list,0,2)',{list})
  check('drag_subtree',moved.map(i=>i.id),[2,1,3])
  const rec={loadError:{value:""},console:{error(){}},api:{get:async url=>{
    if(url.endsWith('/directives'))throw {response:{status:403}}
    return {data:[{id:1}]}
  }}}
  for(const n of ['speechStats','speechRecords','directives','documents','delegations','delegates'])rec[n]={value:[]}
  await vm.runInNewContext(fn(records,'loadData')+';loadData()',rec)
  check('records_without_directives',rec.speechRecords.value.length,1)
  rec.api.get=async url=>{if(url.endsWith('/documents'))throw Error('offline');return {data:[{id:2}]}}
  await vm.runInNewContext(fn(records,'loadData')+';loadData()',rec)
  check('isolated_network_error',[rec.speechRecords.value[0].id,rec.loadError.value.includes('文件')],[2,true])
  const sockets=[],timeouts=new Set()
  class Socket {
    constructor() { sockets.push(this); this.readyState = 0 }
    close() { this.readyState=3 }
  }
  const auth={user:{id:1},token:'fixture'}
  const net={...context,console,WebSocket:Socket,window:{location:{protocol:'http:',host:'localhost'}},
    setTimeout:fn=>{timeouts.add(fn); return fn},clearTimeout:fn=>timeouts.delete(fn),useAuthStore:()=>auth}
  const wsSrc=fs.readFileSync(path.join(base,'src/composables/useWebSocket.js'),'utf8')
  vm.runInNewContext(wsSrc.replace(/^import .+$/gm,'').replace(/export function/g,'function'),net)
  net.initGlobalWebSocket()
  const old=sockets[0]
  old.onopen()
  net.destroyGlobalWebSocket()
  auth.user={id:2}
  net.initGlobalWebSocket()
  sockets[1].onopen()
  old.onclose()
  check('stale_socket_closed',[old.readyState,net.useWebSocket().isConnected.value,timeouts.size],[3,true,0])
  net.destroyGlobalWebSocket()
  sockets[1].onclose()
  check('logout_no_reconnect',[net.useWebSocket().isConnected.value,timeouts.size,ticks.size],[false,0,0])
  fs.writeFileSync(path.join(__dirname,'store-checks.json'),JSON.stringify(checks,null,2))
  process.exitCode=checks.some(c=>!c.ok)?1:0
})().catch(e=>{console.error(e);process.exitCode=2})
