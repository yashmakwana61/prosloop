import base64
import hashlib
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(SALES_ORIGIN='https://loop.precisefect.com', LOOP_SESSION_KEY='test-only-session-key-has-enough-characters',
                  HUNTER_API_KEY='mock', OPENAI_API_KEY='mock')
os.environ.pop('BRAVE_API_KEY', None)
import hosted
import connector
import integrations
import pipeline

with tempfile.TemporaryDirectory() as scratch:
    hosted.ROOT = Path(scratch)
    server = hosted.app.ThreadingHTTPServer(('127.0.0.1', 0), hosted.Hosted)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    def call(path, data=None, *, cookie='', token='', form=False, user=False):
        headers = {'Host':'loop.precisefect.com','Cookie':cookie}
        if data is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        if token:
            headers['Authorization']='Bearer '+token
        if user:
            headers.update({'Origin':hosted.app.ORIGIN,'X-Sales-Token':hosted.app.CSRF})
        conn=http.client.HTTPConnection('127.0.0.1',server.server_port)
        try:
            conn.request('GET' if data is None else 'POST', path,
                         None if data is None else urlencode(data) if form else json.dumps(data), headers)
            r=conn.getresponse()
            body=r.read()
            return r.status, json.loads(body) if body and r.getheader('Content-Type','').startswith('application/json') else body, dict(r.getheaders())
        finally:
            conn.close()

    def rpc(name, args, token=''):
        return call('/mcp', {'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}}, token=token)

    def login(name, workspace):
        cookie='__Host-loop-session='+hosted.sign(workspace,int(time.time())+60)
        redirect=connector.CALLBACKS[name]
        verifier='a'*43
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        query=dict(client_id=name,redirect_uri=redirect,code_challenge=challenge,code_challenge_method='S256',
                   response_type='code',state='client-state',resource=connector.RESOURCE,scope=connector.SCOPE)
        approval_url = '/connectors/authorize?' + urlencode(query)
        status, page, approval_headers = call(approval_url, cookie=cookie)
        assert status == 200 and b'action="/connectors/authorize"' in page
        assert approval_headers['Referrer-Policy'] == 'same-origin'
        assert call(approval_url,{**query,'csrf':hosted.app.CSRF},form=True,cookie=cookie)[0] == 403
        status,_,headers=call(approval_url,{**query,'csrf':hosted.app.CSRF},form=True,cookie=cookie,user=True)
        assert status == 303
        data=parse_qs(urlsplit(headers['Location']).query)
        assert data['iss']==[hosted.app.ORIGIN] and data['state']==['client-state']
        exchange=dict(client_id=name,redirect_uri=redirect,code=data['code'][0],code_verifier=verifier,
                      grant_type='authorization_code',resource=connector.RESOURCE)
        assert call('/connectors/token',{**exchange,'code_verifier':'b'*43},form=True)[0]==400
        status,result,_=call('/connectors/token',exchange,form=True)
        assert status==200 and call('/connectors/token',exchange,form=True)[0]==400
        return cookie,result

    def body(response):
        assert response[0] == 200 and not response[1]['result'].get('isError'),response
        return json.loads(response[1]['result']['content'][0]['text'])

    assert call(connector.RESOURCE_META)[1]['resource']==connector.RESOURCE
    status,_,headers=rpc('list_prospects',{})
    assert status==401 and 'resource_metadata' in headers['WWW-Authenticate']
    assert call('/connectors/register',{'redirect_uris':['https://untrusted.example/']})[0]==400
    for name, redirect in connector.CALLBACKS.items():
        assert call('/connectors/register',{'redirect_uris':[redirect]})[1]['client_id']==name
    workspace='a'*64
    cookie, auth=login('loop-claude',workspace)
    token=auth['access_token']
    other_cookie, other=login('loop-chatgpt','b'*64)
    profile = dict(company='EdicAI',website='https://example.com',profile='Education ERP',market='Universities',booking='https://example.com/book')
    assert call('/api/profile',profile,cookie=cookie,user=True)[0]==200
    assert call('/api/state',cookie=cookie)[1]['profile'] == profile
    assert call('/api/state',cookie=other_cookie)[1]['profile'] == {}
    with closing(sqlite3.connect(hosted.ROOT / (workspace + '.sqlite3'))) as stored:
        assert json.loads(stored.execute('SELECT data FROM workspace WHERE id=1').fetchone()[0])['profile'] == profile
    assert call('/api/campaign',dict(geo='Kenya', count=20, daily=5, cap=2),cookie=cookie,user=True)[0]==200
    assert body(rpc('get_campaign_criteria',{},token)) == {'target_market':'Universities','geography':'Kenya'}
    assert body(rpc('get_campaign_criteria',{},other['access_token'])) == {'target_market':'','geography':''}
    lead = dict(name='Alex', company='Example', role='Director', email='ALEX@example.com',
                source='https://example.com/team', email_source='https://example.com/team', signal='Education team')
    with patch.dict(os.environ, {'HUNTER_API_KEY': ''}), patch.object(hosted.providers,'request') as request:
        assert rpc('import_prospects',{'prospects':[lead, {**lead, 'email':'invalid'}]},token)[1]['result']['isError']
        assert body(rpc('list_prospects',{},token)) == []
        imported = body(rpc('import_prospects',{'prospects':[lead, lead]},token))
        assert imported['imported'][0]['email'] == 'alex@example.com'
        assert imported['imported'][0]['verification'] == 'source'
        assert imported['duplicates'] == ['alex@example.com']
        assert body(rpc('list_prospects',{},other['access_token'])) == []
        request.assert_not_called()
    with patch.dict(os.environ, {'HUNTER_API_KEY': '', 'BOUNCER_API_KEY': 'test-key'}):
        with patch.object(hosted.providers, 'request', return_value=(200, {'status':'deliverable'})) as request:
            imported_id = imported['imported'][0]['id']
            for _ in range(2):
                status, state, _ = call('/api/verify', {'id':imported_id}, cookie=cookie, user=True)
                assert status == 200
                row = next(row for row in state['prospects'] if row['id'] == imported_id)
                assert row['verification'] == 'valid' and row['bouncer_check'] == 'deliverable' and row['sent'] == 0
            request.assert_called_once()
            assert request.call_args.args[0].startswith('https://api.usebouncer.com/v1/email/verify?')
            assert request.call_args.kwargs['headers'] == {'x-api-key':'test-key'}
    mock_hunter=[
        (200,{'data':[{'domain':'buyer.example.com'}]}),
        (200,{'data':{'organization':'University','emails':[{'value':'buyer@buyer.example.com','first_name':'Jo','position':'Director','sources':[{'uri':'https://buyer.example.com/team'}]}]}}),
        (200,{'data':{'status':'valid'}})]
    with patch.object(hosted.providers,'request',side_effect=mock_hunter) as req:
        prospects=body(rpc('find_prospects',{'count':1},token))
        assert 'hunter.io/v2/discover' in req.call_args_list[0].args[0]
    prospect=prospects[0]['id']
    assert body(rpc('list_prospects',{},other['access_token']))==[]
    assert rpc('get_sequence_context',{'prospect_id':prospect},other['access_token'])[1]['result']['isError']
    assert call('/api/ai-draft',{'id':prospect},cookie=cookie,user=True)[0]==400
    draft=dict(subject='Review',initial='First',followups=['Second','Third'])
    assert body(rpc('save_sequence_draft',{'prospect_id':prospect,**draft},token))['status']=='Draft'
    assert next(row for row in call('/api/state',cookie=cookie)[1]['prospects'] if row['id']==prospect)['followups']==['Second','Third']
    os.environ['LOOP_PAID_WORKSPACES']=workspace
    reply={'status':'completed','output':[{'content':[{'type':'output_text','text':json.dumps(draft)}]}]}
    with patch.object(hosted.providers,'request',return_value=(200,reply)) as req:
        status,data,_=call('/api/ai-draft',{'id':prospect},cookie=cookie,user=True)
        assert status==200 and 'openai.com/v1/responses' in req.call_args.args[0]
        assert data['integrations']['usage']['ai']==1
        assert all(row['sent']==0 for row in data['prospects'])
    assert call('/connectors/disconnect',{},cookie=cookie,user=True)[0]==200
    assert rpc('list_prospects',{},token)[0]==401
    assert call('/connectors/token',dict(client_id='loop-claude',grant_type='refresh_token',refresh_token=auth['refresh_token']),form=True)[0]==400
    assert body(rpc('list_prospects',{},other['access_token']))==[]
    server.shutdown()
print('Passed both connector clients, PKCE, OAuth consent and token replay checks, tenant isolation, Hunter prospecting, draft save, free/Pro AI gates and connector revocation.')
