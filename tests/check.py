"""Run from repo root with the application environment and httpx installed. In-process TestClient, disposable copy of Python files only."""
import os, secrets, shutil, sys, tempfile, json, io, time, csv
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from docx import Document as Word
root=Path(__file__).resolve().parent
tmp=tempfile.TemporaryDirectory()
work=Path(tmp.name)
for f in (root/'../backend').rglob('*.py'):
    out=work/f.relative_to(root/'../backend')
    out.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(f,out)
sys.path.insert(0,str(work))
pw=secrets.token_urlsafe(18)
os.environ.update(MUNITY_DATA_DIR=str(work),DATABASE_URL='sqlite:///'+(work/'test.db').as_posix(),SECRET_KEY=secrets.token_urlsafe(32),
                  DEFAULT_ADMIN_USERNAME='audit',DEFAULT_ADMIN_PASSWORD=pw,ENV='production')
import main, database, auto_save, models
import atexit
atexit.register(database.engine.dispose)
from models.motion import MainSpeaker
from services.websocket_manager import ws_manager
from sqlalchemy import text
from fastapi.routing import APIRoute
assert Path(database.engine.url.database).resolve()==work/'test.db'
cli=TestClient(main.app,raise_server_exceptions=True)
routes = [r for r in main.app.routes if getattr(r, "path", "").startswith("/api/")]
for router in (main.auth_router, main.admin_router, main.staff_router, main.delegate_router,
               main.vote_router, main.async_message_router):
    routes.extend(r for r in router.routes if not any(x.path == r.path and getattr(x,"methods",None)==getattr(r,"methods",None) for x in routes))
results=[]
touched={}
def check(case,actual,expected):
    results.append(dict(case=case,actual=actual,expected=expected,ok=actual==expected))
    print('PASS' if actual==expected else 'FAIL',case,actual,'expected',expected)
def startup():
    with patch.object(main.monitor,'start'),patch.object(main.auto_saver,'start'):
        main.on_startup()
startup()
def req(method,path,headers=None,body=None,raw=False,**kw):
    resp=cli.request(method,'/api/'+path,headers=headers,json=body,**kw)
    route=resp.request.url.path
    for r in routes:
        if isinstance(r,APIRoute) and method in r.methods and r.path_regex.fullmatch(route):
            touched.setdefault((method,r.path),set()).add(resp.status_code)
            break
    if raw:return resp
    if resp.status_code!=200:raise RuntimeError(method,path,resp.status_code,resp.text[:180])
    return resp.json()
def login(name):
    d=req('POST','auth/login',body={'username':name,'password':pw})
    return {'Authorization':'Bearer '+d['access_token']}
adm=login('audit')
def api(prefix,headers):
    return lambda method,path,body=None,**kw:req(method,prefix+'/'+path,headers,body,**kw)
a=api('admin',adm)
features=['agenda','updates','directives','main_speakers','timeline']
cid=a('POST','committees',dict(name='test',features=features,display_title='custom'))['id']
sid=a('POST','staff',dict(username='chair',password=pw,role='staff',committee_id=cid))['id']
chair=login('chair')
s=api('staff',chair)
for endpoint in ['me','staff','committees','staff-committees']:
    a('GET',endpoint)
check('local_force_reload_empty',a('POST','force-reload')['online_users'],0)
req('GET','system/status',adm)
check('health_when_worker_mocked',req('GET','health')['ok'],False)
req('GET','system/monitor/realtime',adm)
cp='committees/'+str(cid)
a('PUT',cp,dict(logo_icon='M'))
logo=(root/'../frontend/src/assets/hero.png').read_bytes()
a('POST',cp+'/logo',files={'file':('sample.png',logo)})
check('logo_roundtrip',req('GET',f'committee-logo/{cid}',raw=True).content==logo,True)
a('DELETE',cp+'/logo')
other=a('POST',cp+'/copy',dict(name='spare'))['id']
a('PUT',f'staff/{sid}/assign/{cid}')
check('assignment_unique',len(a('GET',f'staff/{sid}/committees')),1)
a('PUT',f'staff/{sid}/assign-committees',dict(committee_ids=[cid,other]))
check('two_committees',len(s('GET','my-committees')),2)
s('POST','switch-committee',dict(committee_id=other))
check('committee_switch',s('GET','committee')['name'],'spare')
s('POST','switch-committee',dict(committee_id=cid))
multi=s('POST','async-messages',dict(visibility='public',title='two rooms',content='sample'))['id']
sent_rooms=s('GET','async-messages')
check('public_rooms',[x['committee_id'] for x in sent_rooms],[cid])
s('DELETE',f'async-messages/{multi}')
check('remaining_after_one_recall',len(s('GET','async-messages')),0)
with patch.object(ws_manager, 'broadcast_committee') as broadcast:
    multi=s('POST','async-messages',dict(visibility='public',committee_ids=[cid,other],title='batch'))['id']
    rows=s('GET','async-messages')
    check('batch_rooms',sorted(x['committee_id'] for x in rows),sorted([cid,other]))
    check('room_specific_push',sorted((c.args[0],c.args[1]['message']['id']) for c in broadcast.await_args_list),
          sorted((x['committee_id'],x['id']) for x in rows))
s('DELETE',f'async-messages/{multi}',params={'batch':True})
check('batch_recall',s('GET','async-messages'),[])
for m in s('GET','async-messages'):
    s('DELETE',f"async-messages/{m['id']}")
a('PUT',f'staff/{sid}/assign-committees',dict(committee_ids=[cid]))
a('DELETE',f'committees/{other}')
tempstaff=a('POST','staff',dict(username='aux',password=pw,role='staff'))['id']
req('POST','auth/change-password',login('aux'),dict(old_password=pw,new_password=secrets.token_urlsafe(18)))
a('DELETE',f'staff/{tempstaff}')
s('POST','agenda/batch',dict(items=[{'title':'intro'},{'title':'end'}]))
ix,iy=[x['id'] for x in s('GET','agenda')]
child=s('POST','agenda',dict(title='child',parent_id=ix))['id']
check('parent_position',[(x['id'],x['level']) for x in s('GET','agenda')],[(ix,1),(child,2),(iy,1)])
s('DELETE',f'agenda/{child}')
s('PUT',f'agenda/{iy}/level',{'level':2})
s('PUT','agenda/reorder',dict(items=[dict(id=iy,order=1,level=1),dict(id=ix,order=2,level=2)]))
check('agenda_reorder',[x['id'] for x in s('GET','agenda')],[iy,ix])
s('DELETE',f'agenda/{iy}')
s('DELETE','agenda/batch/all')
check('agenda_cleared',s('GET','agenda'),[])
s('PUT','motion-types',dict(motion_types=[]))
s('PUT','document-types',dict(document_types=[]))
check('empty_doc_config',s('GET','committee')['document_types'],[])
from utils.document_types import BUILTIN_DOCUMENT_TYPES
s('PUT','document-types',dict(document_types=BUILTIN_DOCUMENT_TYPES))
extra=s('POST','delegations',dict(name='empty'))['id']
s('DELETE',f'delegations/{extra}')
g,h,k=[s('POST','delegations',dict(name=name))['id'] for name in 'ABC']
def delegate(name,group,leader):
    uid=s('POST','delegates',dict(username=name,password=pw,seat=name,delegation_id=group,is_leader=leader))['id']
    head=login(name)
    return uid,head,api('delegate',head)
u,hu,d=delegate('one',g,True)
v,hv,e=delegate('two',g,False)
w,hw,f=delegate('three',h,True)
temp=s('POST','delegates',dict(username='tmp',password=pw,seat='tmp',delegation_id=k))['id']
ap=f'delegates/{temp}'
s('PUT',ap+'/seat',dict(seat='edited'))
s('PUT',ap+'/leader',params={'is_leader':True})
s('PUT',ap+'/password',dict(password=secrets.token_urlsafe(16)))
s('PUT',ap+'/assign/'+str(g))
s('DELETE',ap)
check('delegations',len(s('GET','delegations')),len(d('GET','delegations')))
d('GET','me')
s('GET','available-delegates')
check('delegate_count',len(s('GET','delegates')),3)
check('monitor',bool(req('GET','system/monitor',adm)['current']),True)
with cli.websocket_connect(f'/api/ws/{u}',headers=hu) as ws:
    ws.send_text('ping')
    check('ws_ping',ws.receive_text(),'pong')
    check('delegate_subscribed',sorted(ws_manager.user_committees.get(u,[])),[cid])
    ws.portal.call(ws_manager.broadcast_committee,cid,dict(type='agenda_changed',item_id=9))
    ws.send_text('ping')
    check('delegate_event_once',[ws.receive_json()['item_id'],ws.receive_text()],[9,'pong'])
with cli.websocket_connect(f'/api/ws/{sid}',headers=chair) as ws:
    ws.send_text('ping')
    assert ws.receive_text()=='pong'
    check('staff_subscribed',sorted(ws_manager.user_committees.get(sid,[])),[cid])
item=s('POST','agenda',dict(title='agenda'))['id']
s('PUT',f'agenda/{item}/activate')
check('agenda_active',d('GET','agenda')[0]['is_active'],True)
s('PUT','timeline',dict(conference_date='1923-01-11',days_per_hour=1))
check('timeline',e('GET','timeline')['current_date'],'1923-01-11')
s('PUT','rollcall/all',dict(is_present=False))
s('PUT',f'rollcall/{u}',dict(is_present=True))
present=lambda:sorted(x['id'] for x in s('GET','rollcall') if x['is_present'])
check('before_archive',present(),[u])
d('POST','directives',dict(drafter='one',content='instruction',departments=['office']))
check('directives',len(s('GET','directives')),1)
s('GET','timeline')
di=s('GET','directives')[0]['id']
s('PUT',f'directives/{di}/status',params={'status':'simulated'})
check('directive_status',s('GET','directives')[0]['status'],'simulated')
check('directive_in_delegate_list',d('GET','directives')[0]['id'],di)
s('POST','updates',dict(title='news',content='short'))
news=s('GET','updates')[0]['id']
check('news_seen',len(d('GET','updates')),1)
s('DELETE',f'updates/{news}')
msg0=s('POST','async-messages',dict(title='disposable',visibility='public'))['id']
s('DELETE',f'async-messages/{msg0}')
check('msg_removed',s('GET','async-messages'),[])
for mode, recipients, expected in [('private', {'receiver_ids':[u,w]}, [1,0,1]),
                                   ('delegation', {'receiver_delegation_ids':[g]}, [1,1,0])]:
    notice=s('POST','async-messages',dict(title=mode,visibility=mode,**recipients))
    check('recipients_'+mode, [len(client('GET','async-messages')) for client in (d,e,f)],expected)
    s('DELETE',f"async-messages/{notice['id']}")

fn=s('POST','archive')['filename']
s('PUT','rollcall/all',dict(is_present=True))
archive_path=work/'archives'/fn
valid_archive=archive_path.read_bytes()
archive_path.write_text(json.dumps({'committee_id':cid,'rollcall':[{'delegation_id':g}]}))
check('reject_legacy',s('POST','archives/'+fn+'/restore',raw=True).status_code,409)
check('reject_preserves_presence',len(present()),3)
archive_path.write_bytes(valid_archive)
check('preview',s('POST','archives/'+fn+'/restore',params={'preview':True}),{'before':3,'after':1,'total':3})
check('preview_no_write',len(present()),3)
s('POST','archives/'+fn+'/restore')
check('restored_present',present(),[u])
check('archive_directives',len(json.loads((work/'archives'/fn).read_text(encoding='utf8'))['directives']),1)
msg=s('POST','async-messages',dict(title='notice',visibility='public'))['id']
d('PUT',f'async-messages/{msg}/read')
check('reader_unread',d('GET','async-messages/unread-count')['count'],0)
check('second_unread',e('GET','async-messages/unread-count')['count'],1)
check('second_is_read',e('GET','async-messages')[0]['is_read'],False)
e('PUT',f'async-messages/{msg}/read')
check('second_read',e('GET','async-messages/unread-count')['count'],0)
check('archive_list',s('GET','archives')[0]['filename'],fn)
buf=io.BytesIO()
word=Word()
word.add_paragraph('needleXYZ')
word.save(buf)
for kind in ['text','docx']:
    kwargs={'files':{'file':('report.docx',buf.getvalue())}} if kind=='docx' else {}
    d('POST','documents',data=dict(title=kind,content='body',doc_type='declaration'),**kwargs)
    doc=next(x for x in s('GET','documents') if x['title']==kind)
    if kind=='docx':
        check('docx_search',len(s('GET','documents',params={'keyword':'needleXYZ'})),1)
    path='documents/'+str(doc['id'])
    s('POST',path+'/publish',{})
    visible=lambda:any(kind in x['title'] for x in f('GET','meeting-files'))
    check(kind+'_publish',visible(),True)
    s('PUT',path+'/recall')
    check(kind+'_recall',visible(),False)
    check(kind+'_hidden_from_updates',any(kind in x['title'] for x in f('GET','updates')),False)
    if doc['file_path']:
        check('withdrawn_attachment',f('GET','download/'+doc['file_path'],raw=True).status_code,403)
    s('PUT',path+'/restore')
    check(kind+'_restore',visible(),True)
d('POST','documents',data=dict(title='approval',doc_type='agreement',endorsing_delegations=json.dumps([h])))
did=f('GET','endorsements')[0]['id']
f('PUT',f'endorsements/{did}',dict(status='approved',note='local'))
check('staff_approval',next(x for x in s('GET','documents') if x['id']==did)['endorsements_info'][0]['status'],'approved')
d('GET','endorsements/my-status')
check('submitter_privacy',any('endorsement_data' in x for x in d('GET','documents')),False)
s('PUT',f'documents/{did}',{'title':'edited'})
check('stale_review',f('PUT',f'endorsements/{did}',dict(status='approved',revision=1),raw=True).status_code,409)
check('approval_reset',f('GET','endorsements')[0]['status'],'pending')
filepair={'file':('demo.docx',buf.getvalue())}
uploaded=d('POST','upload-document',files=filepair)['filename']
for client,label in [(d,'delegate'),(s,'staff')]:
    check(label+'_download',client('GET','download/'+uploaded,raw=True).content==buf.getvalue(),True)
loose=s('POST','upload-file',files=filepair)['filename']
check('staging_download',s('GET','download/'+loose,raw=True).content==buf.getvalue(),True)
check('oversize_upload',s('POST','upload-file',files={'file':('large.docx',b'x'*(20*1024**2+1))},raw=True).status_code,413)
check('unpublished_attachment',f('GET','download/'+uploaded,raw=True).status_code,403)
s('POST','publish-direct',dict(title='direct',content='sample'))
s('POST','publish-with-file',data=dict(title='with-file'),files=filepair)
direct=next(r for r in s('GET','staff-files',params={'keyword':'needleXYZ'}) if 'with-file' in r['title'])
for withdrawn in (True,False):
    s('PUT',f"staff-files/{direct['id']}/status",params={'withdrawn':withdrawn})
    check('direct_withdrawn_'+str(withdrawn),any('with-file' in x['title'] for x in f('GET','meeting-files')),not withdrawn)
check('zero_threshold',s('POST','votes',dict(title='invalid',rule='custom',custom_rule={'threshold':0}),raw=True).status_code,422)
for listing in ['documents','staff-files']:
    print('OBS staff_list_after_publish',listing,[r['title'] for r in s('GET',listing) if 'with-file' in r['title']])
testvote=s('POST','votes',dict(title='disposable'))['vote_id']
s('DELETE',f'votes/{testvote}')
check('vote_removed',s('GET','votes'),[])
for rule,choices,veto,expect in [('simple_majority',['yes','no','abstain'],False,False),('qualified_majority',['yes','no','yes'],False,True),('custom',['yes','no','yes'],False,False),('simple_majority',['yes','no','yes'],True,False)]:
    vid=s('POST','votes',dict(title='poll',rule=rule,custom_rule={'threshold':0.75},veto_enabled=veto,veto_delegations=[h]))['vote_id']
    vp='votes/'+str(vid)
    s('PUT',vp+'/start')
    for group,choice in zip([g,h,k],choices):
        s('PUT',vp+'/vote',params=dict(delegation_id=group,choice=choice))
    check(rule+('_veto' if veto else ''),s('PUT',vp+'/end')['passed'],expect)
check('vote_detail',len(s('GET',vp)['records']),3)
ms=s('POST','main-speakers',dict(delegation_id=h,delegate_id=w))['id']
s('PUT',f'main-speakers/{ms}/content',dict(content='main notes'))
check('main_notes',s('GET','main-speakers')[0]['content'],'main notes')
s('PUT','main-speakers/reorder',dict(speaker_ids=[ms]))
s('DELETE',f'main-speakers/{ms}')
s('PUT','main-speakers/unit-duration',dict(unit_duration=80))
check('main_unit',s('GET','main-speakers/unit-duration')['unit_duration'],80)
check('main_removed',s('GET','main-speakers'),[])
old=s('POST','motions',dict(type='unmoderated_caucus',total_duration=120))['id']
s('PUT',f'motions/{old}/status',params={'status':'ended'})
check('motion_ended',s('GET','motions')[0]['status'],'ended')
s('POST','main-speakers',dict(delegation_id=g,delegate_id=u))
remove=s('POST','main-speakers',dict(delegation_id=h,delegate_id=w))['id']
preserve=s('POST','main-speakers',dict(delegation_id=g,delegate_id=v))['id']
s('DELETE',f'main-speakers/{remove}')
add=s('POST','main-speakers',dict(delegation_id=h,delegate_id=w))['id']
orders=[x['order'] for x in s('GET','main-speakers')]
check('main_order_unique',len(set(orders)),len(orders))
print('OBS orders',orders)
for to_remove in (preserve,add): s('DELETE',f'main-speakers/{to_remove}')
mid=s('POST','motions',dict(type='moderated_caucus',unit_duration=60,total_duration=120,proposer_delegation_id=g,proposer_delegate_id=u))['id']
mp='motions/'+str(mid)
sp=mp+'/speakers'
s('POST',sp,dict(delegation_id=g,delegate_id=v))
first,second=[x['id'] for x in s('GET',sp)]
s('GET',sp+'/'+str(first))
third=s('POST',sp,dict(delegation_id=h,delegate_id=w))['id']
s('PUT',sp+'/reorder',dict(speaker_ids=[first,second,third]))
s('DELETE',sp+'/'+str(third))
start_result=s('PUT',sp+'/'+str(second)+'/start')
check('selected_clock',start_result['timer']['version'],s('GET',mp+'/timer-state')['version'])
check('ui_selected_after_reload',next(x['id'] for x in s('GET',sp) if x['has_spoken']==0),second)
for speaker,content,seconds in [(second,'B',20),(first,'A',10)]:
    p=sp+'/'+str(speaker)
    s('PUT',p+'/content',dict(content=content))
    s('PUT',p+'/end',params=dict(duration=seconds))
page=s('GET','records',params={'limit':1})
check('record_page',len(s('GET','records',params={'limit':1,'before_id':page[0]['id']})),1)
check('speech_records',sorted([[r['duration'],r['content']] for r in s('GET','records')]),[[10,'A'],[20,'B']])
s('PUT',p+'/end',params=dict(duration=seconds))
check('notes_locked_after_end',s('PUT',p+'/content',{'content':'late'},raw=True).status_code,409)
check('end_retry_count',s('GET','records/stats')[0]['count'],2)
s('PUT',mp+'/timer-sync',dict(version=s('GET',mp+'/timer-state')['version'],running=True,unit_remaining=30,total_remaining=90,elapsed=30))
time.sleep(2.1)
state=s('GET',mp+'/timer-state')
check('timer_advances_without_client',state['unit_remaining']<30,True)
check('missing_timer_version',s('PUT',mp+'/timer-sync',dict(running=False),raw=True).status_code,422)
check('stale_timer',s('PUT',mp+'/timer-sync',dict(version=state['version']-1,running=False,unit_remaining=0,total_remaining=0,elapsed=0),raw=True).status_code,409)
check('delete_with_speakers',s('DELETE',mp,raw=True).status_code,200)
a('PUT',cp,dict(features=['updates','main_speakers']))
for endpoint in ('agenda','timeline'):
    check('disabled_'+endpoint,[client('GET',endpoint,raw=True).status_code for client in (d,s)],[403,403])
print('OBS records_page',[(url,s('GET',url,raw=True).status_code) for url in ['records/stats','records','directives','documents','delegations','delegates']])
a('PUT',cp,dict(features=features))
from sqlalchemy import event
queries=[]
def observe(conn,cursor,statement,parameters,context,executemany):
    if statement.lstrip().upper().startswith('SELECT'):queries.append(1)
event.listen(database.engine,'before_cursor_execute',observe)
for url in ['records','votes','documents','async-messages']:
    queries.clear()
    rows=s('GET',url)
    print('OBS SELECT',url,len(rows),'rows',len(queries),'selects')
event.remove(database.engine,'before_cursor_execute',observe)
check('utc_offset',s('GET','records')[0]['created_at'].endswith(('+00:00','Z')),True)
with database.engine.connect() as conn:print('OBS FK',conn.exec_driver_sql('PRAGMA foreign_keys').scalar())
with database.SessionLocal() as db:
    before=db.query(models.Document).filter_by(title='edited').first()
    check('review_history',before.previous_versions[0]['endorsement_data'][str(h)]['status'],'approved')
    print('OBS before_delete_fk_violations',len(db.execute(text('PRAGMA foreign_key_check')).all()))
check('snapshot',auto_save.auto_saver._save_state(),True)
saved=auto_save.CURRENT.read_bytes()
check('no_credentials',b'password_hash' in saved,False)
with patch('auto_save.os.replace', side_effect=OSError('test write failure')), patch.object(auto_save.logger,'exception'):
    check('write_interrupted',auto_save.auto_saver._save_state(),False)
    check('save_error_status',req('GET','system/status',adm)['last_error'],'OSError')
check('old_snapshot_intact',auto_save.CURRENT.read_bytes()==saved,True)
check('snapshot_retry',auto_save.auto_saver._save_state(),True)
auto_save.CURRENT.write_bytes(b'{')
check('previous_copy',auto_save.PREVIOUS.read_bytes()==saved,True)
assert (work/'auto_saves/meeting_state.json').is_file()
a('DELETE',f'committees/{cid}')
check('no_live_uploads',len(list((work/'uploads').glob('*.docx'))),0)
check('no_live_staging',(work/'staging'/str(cid)).exists(),False)
check('retained_archive',archive_path.is_file(),True)
print('OBS files_after_delete',len(list((work/'uploads').glob('*.docx'))),'archives',len(list((work/'archives').glob('*.json'))))
with database.SessionLocal() as db:
    check('main_speaker_orphans',db.query(MainSpeaker).count(),0)
    check('votes_after_delete',db.query(models.Vote).count(),0)
    check('staff_retained',db.query(models.User).filter_by(role='staff').count(),1)
# Point sessions at a second, brand-new db, leaving the autosave in the temporary copy.
fresh=database.create_engine('sqlite:///'+(work/'fresh.db').as_posix())
from migrate import upgrade
upgrade(fresh)
upgrade(fresh)
database.SessionLocal.configure(bind=fresh)
database.engine.dispose()
database.engine=fresh
with patch.object(auto_save,'DEFAULT_ADMIN_PASSWORD',''):
    try:
        auto_save.auto_saver.restore_state()
    except RuntimeError:
        check('restore_requires_password',not (work/'uploads'/uploaded).exists(),True)
    else:
        raise AssertionError('missing recovery password')
startup()
check('attachment_restore',(work/'uploads'/uploaded).read_bytes()==buf.getvalue(),True)
with fresh.connect() as restored:
    check('restored_integrity',restored.exec_driver_sql('PRAGMA integrity_check').scalar(),'ok')
    check('restored_fk',len(restored.exec_driver_sql('PRAGMA foreign_key_check').all()),0)
with database.SessionLocal() as db:
    check('restored_users',db.query(models.User).count(),5)
    check('restored_votes',db.query(models.Vote).count(),4)
    check('restored_staff_links',db.execute(text('select count(*) from staff_committees')).scalar(),1)
    check('restored_messages',db.query(models.AsyncMessage).count(),1)
    check('restored_main_speakers',db.query(MainSpeaker).count(),1)
    check('restored_brand',db.get(models.Committee,cid).display_title,'custom')
    check('restored_published',db.query(models.Document).filter_by(published=True).count(),2)
    check('restored_approvals',bool(db.get(models.Document,did).endorsement_data),True)
    check('restored_timer',db.get(models.Motion,mid).timer_unit_remaining if db.get(models.Motion,mid) else None,30)
check('admin_after_restore',req('POST','auth/login',body=dict(username='audit',password=pw),raw=True).status_code,200)
a('PUT',f'staff/{sid}/password',dict(password=pw))
s=api('staff',login('chair'))
s('PUT',f'delegates/{u}/password',dict(password=pw))
check('delegate_reset',bool(login('one')),True)
new_pw=secrets.token_urlsafe(20)
req('POST','auth/change-password',adm,dict(old_password=pw,new_password=new_pw))
startup()
check('normal_restart',req('POST','auth/login',body=dict(username='audit',password=new_pw),raw=True).status_code,200)
with (root/'routes.csv').open('w',encoding='utf-8-sig',newline='') as out:
    writer=csv.writer(out)
    writer.writerow(['method','path','handler','tested_status'])
    for r in routes:
        if not r.path.startswith('/api/'):continue
        for m in getattr(r,'methods',['WS']):
            writer.writerow([m,r.path,r.endpoint.__name__,','.join(map(str,sorted(touched.get((m,r.path),[])))) if m!='WS' else 'ping'])
(root/'checks.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf8')
print('checks',len(results),'failed',sum(not r['ok'] for r in results),'http operations',len(touched))
cli.close()
fresh.dispose()
tmp.cleanup()
sys.exit(int(any(not r['ok'] for r in results)))
