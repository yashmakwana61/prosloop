"""Exercise hosted export, guarded deletion, and the aggregate admin API."""
import http.client
from contextlib import closing
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ.update(SALES_ORIGIN='https://loop.precisefect.com',LOOP_SESSION_KEY='fixture-only-key-' * 4)
import hosted
import pipeline
import providers
import workspace_data
import billing


with tempfile.TemporaryDirectory() as directory, patch.object(providers,'send') as send:
    root = hosted.ROOT = Path(directory)
    owner,other = 'a'*64,'b'*64
    server = hosted.app.ThreadingHTTPServer(('127.0.0.1',0),hosted.Hosted)
    threading.Thread(target=server.serve_forever,daemon=True).start()

    def call(route,identity=None,payload=None):
        headers = {'Host':'loop.precisefect.com'}
        body = None
        if identity:
            headers['Cookie'] = '__Host-loop-session=' + hosted.sign(identity,int(time.time())+3600)
        if payload is not None:
            body=json.dumps(payload)
            headers.update(Origin=hosted.app.ORIGIN, **{'Content-Type':'application/json','X-Sales-Token':hosted.app.CSRF})
        with closing(http.client.HTTPConnection('127.0.0.1',server.server_port)) as conn:
            conn.request('POST' if body else 'GET',route,body=body,headers=headers)
            r=conn.getresponse()
            return r.status,r.read(),dict(r.getheaders())

    for identity in (owner,other):
        c=pipeline.DATABASE.set(root/(identity+'.sqlite3'))
        try:
            state=pipeline.load()
            state['profile']=dict(company='Fixture '+identity[0],website='https://example.invalid',
                                  profile='Education',market='Owners')
            pipeline.connect_mailbox(state,'sender@example.invalid',{'access_token':'fixture-secret'})
            pipeline.add(state,[dict(email=identity[0]+'@example.invalid',name='Fixture lead',company='Fixture',
                                     role='Owner',signal='',demo=False,verification='valid')])
            state['prospects'][0]['status']='Opted out'
            if identity == owner:
                workspace_data.record_identity(state,'Google','admin@example.invalid')
                billing.spend(state,'verification')
            pipeline.save(state)
        finally:
            pipeline.DATABASE.reset(c)
    assert call('/api/data/export')[0]==401
    status,body,headers=call('/api/data/export',owner)
    assert status==200 and 'attachment' in headers['Content-Disposition']
    exported=json.loads(body)['workspace']
    assert exported['prospects'][0]['email']=='a@example.invalid'
    assert b'fixture-secret' not in body and b'b@example.invalid' not in body
    with patch.dict(os.environ,{'LOOP_ADMIN_WORKSPACES':owner}):
        assert call('/api/admin/overview',other)[0]==403
        status,body,_=call('/api/admin/overview',owner)
        summary=json.loads(body)
        assert status==200 and summary['users']==2 and summary['contacts']==2
        assert b'example.invalid' not in body
        assert call('/api/admin/users',other)[0]==403
        status,body,_=call('/api/admin/users?query=admin',owner)
        assert status==200
        result=json.loads(body)
        assert result['total']==1
        user=result['users'][0]
        assert user['email']=='admin@example.invalid' and user['first_sign_in_at']
        assert user['plan']=='Free' and user['usage']['verification']==1
        assert user['campaigns'][0]['counts']['prospects']==1
        assert b'fixture-secret' not in body and b'sender@example.invalid' not in body
        status,body,_=call('/api/admin/users',owner)
        assert status==200 and json.loads(body)['total']==2
        assert json.loads(body)['users'][1]['identity_status']=='Legacy identity'
        assert call('/api/admin/users?page=0',owner)[0]==400
    identifier=exported['prospects'][0]['id']
    assert call('/api/data/delete-contacts',owner,{'prospect_ids':[identifier]})[0]==400
    assert call('/api/data/delete-contacts',owner,{'prospect_ids':[identifier],'confirm':'DELETE CONTACTS'})[0]==200
    c=pipeline.DATABASE.set(root/(owner+'.sqlite3'))
    try:
        state=pipeline.load()
        assert not state['prospects'] and pipeline.suppressed(state,'A@example.invalid')
        pipeline.add(state,[dict(email='a@example.invalid',demo=False)])
        assert not state['prospects']
    finally:
        pipeline.DATABASE.reset(c)
    assert call('/api/data/delete-workspace',owner,{'confirm':'DELETE WORKSPACE'})[0]==303
    assert pipeline.deleted(root/(owner+'.sqlite3'))
    assert call('/api/state',owner)[0]==410 and call('/api/state',other)[0]==200
    assert not send.called
    server.shutdown()

print('Passed hosted export isolation, admin authorization, suppression retention, and workspace deletion.')
