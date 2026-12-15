#!/usr/bin/env python3
"""Mocked Chromium test for WDS prepared-S3 UI; no network or AWS needed."""
import json
from pathlib import Path
import re
from playwright.sync_api import sync_playwright

here=Path(__file__).resolve().parent
local_id='a1b2c3d4e5f6a7b8'
remote_id='1122334455667788'
state={'configured':True,'job':{'state':'idle','message':'Idle','completed':0,'total':0},
       'allow':False,'remote':[{'id':remote_id}],'export':{'state':'idle'}}
posted=[]

def response(req):
    path,method=req['path'],req['method']
    if path=='/api/scenario/catalog':
        return {'radars':[{'id':'KLNX','name':'North Platte','lat':41.9,'lon':-100.5}],
                'wfos':['LBF'],'catalogStatus':'extended'}
    if path=='/api/scenario/library':return {'items':[{'id':local_id,'rawId':'1234567890abcdef','state':'PLAYABLE','name':'KTWX → KLNX','source':'KTWX','destination':'KLNX','wfo':'LBF','start':'2026-04-14T00:04Z','volumeCount':9,'launchPath':'/geo_viewer.html?case='+local_id}]}
    if path=='/api/scenario/export/status':return state['export']
    if path=='/api/scenario/export/start':
        posted.append((path,req['body']));state['export']={'state':'ready','token':'a'*32,'result':{'source':'KTWX','count':9,'bytes':100,'mode':'public archive','legacy':True}};return {'state':'running'}
    if path=='/api/scenario/status':return {'state':'idle','message':'Idle','completed':0,'total':0}
    if path=='/api/scenario/storage/status':return {'configured':True,'job':state['job']}
    if path=='/api/scenario/storage/list':
        return {'configured':True,'local':[],'remote':[],
                'preparedLocal':[{'id':local_id,'rawId':'1234567890abcdef','uploadAllowed':state['allow']}],
                'preparedRemote':state['remote']}
    if method=='POST':
        posted.append((path,req['body']))
        state['job']={'state':'running','message':'Uploading','completed':0,'total':10}
        return {'state':'running'}
    return {'error':'unknown endpoint '+path}

with sync_playwright() as p:
    b=p.chromium.launch(headless=True,executable_path='/usr/bin/chromium',args=['--no-sandbox'])
    pg=b.new_page();errors=[]
    pg.on('pageerror',lambda err:errors.append(str(err)))
    pg.on('dialog',lambda d:d.accept())
    pg.expose_function('mockWdsAPI',lambda data:json.dumps(response(json.loads(data))))
    pg.evaluate('''() => {window.fetch=async(path,opt={})=>{
      const result=await window.mockWdsAPI(JSON.stringify({path,method:opt.method||'GET',body:opt.body?JSON.parse(opt.body):null}));
      return {ok:true,status:200,json:async()=>JSON.parse(result)};};}''')
    html=(here/'scenario_builder.html').read_text()
    html=re.sub(r'const LOCAL=\(location\.protocol===.*?;\nconst ID_RE',
                'const LOCAL=true;\nconst ID_RE',html,count=1,flags=re.S)
    assert 'const LOCAL=true;' in html
    pg.set_content(html,wait_until='load')
    pg.get_by_role('button',name='Download Level II',exact=True).wait_for()
    pg.get_by_text('S3 only',exact=True).wait_for(timeout=10000)
    pg.get_by_role('button',name='Download Level II',exact=True).click()
    pg.get_by_role('link',name='Download Level II ZIP').wait_for()
    assert posted==[('/api/scenario/export/start',{'scenarioId':local_id})],posted
    assert 'Legacy case' in pg.locator('#exportStatus').inner_text()
    posted.clear()
    pg.get_by_role('button',name='AWS storage',exact=True).click()
    pg.get_by_role('button',name='Upload not approved').wait_for(timeout=10000)
    assert pg.get_by_role('button',name='Upload not approved').is_disabled()
    pg.get_by_role('button',name='Restore playable scenario').click()
    assert posted==[('/api/scenario/storage/prepared/restore',{'scenarioId':remote_id})],posted
    state['job']={'state':'complete','message':'Restore complete','completed':1,'total':1}
    state['allow']=True
    pg.evaluate('refreshStorage()')
    pg.get_by_role('button',name='Save prepared case to S3').wait_for(timeout=6000)
    pg.get_by_role('button',name='Save prepared case to S3').click()
    assert posted[-1]==('/api/scenario/storage/prepared/backup',{'scenarioId':local_id}),posted
    pg.get_by_role('button',name='Scenario library',exact=True).click()
    assert pg.get_by_role('link',name='Open prepared case').is_visible()
    assert not errors,errors
    print('PASS: Chromium tabs, unified library, native export request, blocked unapproved uploads, restore and approved backup')
    b.close()
