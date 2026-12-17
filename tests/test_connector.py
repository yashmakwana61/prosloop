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
                  OPENAI_API_KEY='mock')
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

    def login(name, workspace, redirect=None, scopes=connector.SCOPE):
        cookie='__Host-loop-session='+hosted.sign(workspace,int(time.time())+60)
        redirect=redirect or connector.CALLBACKS[name]
        verifier='a'*43
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        query=dict(client_id=name,redirect_uri=redirect,code_challenge=challenge,code_challenge_method='S256',
                   response_type='code',state='client-state',resource=connector.RESOURCE,scope=scopes)
        approval_url = '/connectors/authorize?' + urlencode(query)
        status, page, approval_headers = call(approval_url, cookie=cookie)
        assert status == 200 and b'action="/connectors/authorize"' in page
        assert approval_headers['Referrer-Policy'] == 'same-origin'
        policy = approval_headers['Content-Security-Policy']
        assert ('https://platform.openai.com' in policy) == (redirect != connector.CALLBACKS[name])
        assert call(approval_url,{**query,'csrf':hosted.app.CSRF},form=True,cookie=cookie)[0] == 403
        status,_,headers=call(approval_url,{**query,'csrf':hosted.app.CSRF},form=True,cookie=cookie,user=True)
        assert status == 303
        data=parse_qs(urlsplit(headers['Location']).query)
        assert data['iss']==[hosted.app.ORIGIN] and data['state']==['client-state']
        exchange=dict(client_id=name,redirect_uri=redirect,code=data['code'][0],code_verifier=verifier,
                      grant_type='authorization_code',resource=connector.RESOURCE)
        assert call('/connectors/token',{**exchange,'code_verifier':'b'*43},form=True)[0]==400
        if redirect != connector.CALLBACKS[name]:
            assert call('/connectors/token',{**exchange,'redirect_uri':connector.CALLBACKS[name]},form=True)[0]==400
        status,result,_=call('/connectors/token',exchange,form=True)
        assert status==200 and set(result['scope'].split())==set(scopes.split())
        assert call('/connectors/token',exchange,form=True)[0]==400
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
    portal_callback='https://chatgpt.com/connector/oauth/review-test'
    with patch.dict(os.environ, {'LOOP_CHATGPT_REVIEW_CALLBACK':portal_callback}):
        assert not connector.valid_callback('loop-chatgpt', portal_callback + '-other')
        login('loop-chatgpt','c'*64,portal_callback)
        login('loop-chatgpt','b'*64)
    profile = dict(company='EdicAI',website='https://example.com',profile='Education ERP',market='Universities',booking='https://example.com/book')
    assert call('/api/profile',profile,cookie=cookie,user=True)[0]==200
    assert call('/api/state',cookie=cookie)[1]['profile'] == profile
    assert call('/api/state',cookie=other_cookie)[1]['profile'] == {}
    with closing(sqlite3.connect(hosted.ROOT / (workspace + '.sqlite3'))) as stored:
        assert json.loads(stored.execute('SELECT data FROM workspace WHERE id=1').fetchone()[0])['profile'] == profile
    assert call('/api/campaign',dict(geo='Kenya', count=20, daily=5, cap=2),cookie=cookie,user=True)[0]==200
    assert body(rpc('get_campaign_criteria',{},token)) == {'target_market':'Universities','geography':'Kenya'}
    assert body(rpc('get_campaign_criteria',{},other['access_token'])) == {'target_market':'','geography':''}
    import leadengine_adapter

    company_url = 'https://northstar.test.org'
    public_page = '''<html><head><title>Northstar Education</title>
    <script type="application/ld+json">
    {"@type":"Person","name":"Alex Rivera","jobTitle":"Director"}
    </script></head><body>
    <a href="mailto:alex.rivera@northstar.test.org">Alex Rivera</a>
    <a href="mailto:sales@northstar.test.org">Sales</a>
    <a href="mailto:alex.rivera@gmail.com">Personal</a>
    </body></html>'''

    class FixtureFetcher:
        page = public_page

        def get(self, url):
            if url.rstrip('/') == company_url:
                return url, self.page
            return None

    def fixture_search(query, count):
        assert 'Kenya' in query
        return [{'url': company_url, 'title': 'Northstar Education',
                 'snippet': 'guessed.address@northstar.test.org'}]

    # Use the real ChatGPT OAuth client grant and MCP transport against isolated fixture data.
    # Explicit scoped grants for both clients, with draft-only compatibility.
    settings_workspace = 'e'*64
    settings_cookie, legacy = login('loop-chatgpt',settings_workspace)
    context = pipeline.DATABASE.set(hosted.ROOT / (settings_workspace + '.sqlite3'))
    try:
        settings = pipeline.load()
        box = pipeline.connect_mailbox(settings,'sender@example.org',{'refresh_token':'mock','scope':' '.join(hosted.providers.SCOPES)})
        box.update(signature='Old signature',signature_html='<p>Old signature</p>',daily=4)
        pipeline.save(settings)
    finally:
        pipeline.DATABASE.reset(context)
    legacy_token = legacy['access_token']
    send_scope = 'update_email_signature'
    profile_scope = 'update_company_profile'
    campaign_scope = 'update_campaign_settings'
    revision = body(rpc('get_campaign_setup',{},legacy_token))['revision']
    signature_args = dict(revision=revision,mailbox_id='sender@example.org',signature='New signature')
    code,_,headers = rpc(send_scope,signature_args,legacy_token)
    assert code==403 and send_scope in headers['WWW-Authenticate']
    assert call('/connectors/token',dict(client_id='loop-chatgpt',grant_type='refresh_token',
                 refresh_token=legacy['refresh_token'],scope=send_scope),form=True)[0]==400
    _, chat = login('loop-chatgpt',settings_workspace,scopes=' '.join([connector.SCOPE,send_scope,profile_scope]))
    chat_token = chat['access_token']
    assert rpc(campaign_scope,dict(revision=revision,changes={'daily':4}),chat_token)[0]==403
    assert rpc(send_scope,dict(signature_args,mailbox_id='missing@example.org'),chat_token)[1]['result']['isError']
    updated = body(rpc(send_scope,signature_args,chat_token))
    assert updated['signature']=='New signature'
    assert rpc(send_scope,signature_args,chat_token)[1]['result']['isError']
    box=call('/api/state',cookie=settings_cookie)[1]['mailboxes'][0]
    assert box['signature_html']=='' and box['daily']==4
    html_scope = 'update_email_signature_html'
    html_args = dict(revision=updated['revision'],mailbox_id='sender@example.org',changes={
        'signature_html':'<p onclick="x"><b>New signature</b><img src="https://example.org/unapproved.png"></p>',
        'signature_image':{'url':'https://example.org/approved.png','alt':'Company logo'}
    })
    assert rpc(html_scope,html_args,chat_token)[0]==403
    _, formatted = login('loop-chatgpt',settings_workspace,scopes=' '.join([connector.SCOPE,html_scope]))
    formatted_token = formatted['access_token']
    assert rpc(html_scope,{**html_args,'changes':{'signature_image':{'url':'data:image/png;base64,eA=='}}},formatted_token)[1]['result']['isError']
    saved_html=body(rpc(html_scope,html_args,formatted_token))
    assert saved_html['signature_html']=='<p><b>New signature</b></p>'
    assert saved_html['signature']=='New signature'
    assert saved_html['signature_image']['alt']=='Company logo'
    assert rpc(html_scope,html_args,formatted_token)[1]['result']['isError']
    updated=saved_html
    updated=body(rpc(profile_scope,dict(revision=updated['revision'],changes={'company':'Scoped company'}),chat_token))
    assert updated['profile']['company']=='Scoped company'
    _, claude_settings=login('loop-claude',settings_workspace,scopes=' '.join([connector.SCOPE,campaign_scope]))
    status,refreshed,_=call('/connectors/token',dict(client_id='loop-claude',grant_type='refresh_token',
                 refresh_token=claude_settings['refresh_token']),form=True)
    assert status==200 and campaign_scope in refreshed['scope'].split()
    props = dict(revision=updated['revision'],changes={'daily':4,'roles':'Founders'})
    result=body(rpc(campaign_scope,props,refreshed['access_token']))
    assert result['campaign']['daily']==4 and result['campaign']['cap']==2
    assert call('/api/state',cookie=settings_cookie)[1]['daily_send_attempts']==0
    assert call('/api/state',cookie=other_cookie)[1]['profile']=={}
    assert set(connector.SCOPES)==set(call(connector.RESOURCE_META)[1]['scopes_supported'])

    from connector_workspace import SCOPES as workspace_scopes
    assert rpc('get_workspace_status',{},legacy_token)[0] == 403
    _, grant = login('loop-chatgpt',settings_workspace,scopes=' '.join([connector.SCOPE,*workspace_scopes]))
    workspace_token = grant['access_token']
    status = body(rpc('get_workspace_status',{},workspace_token))
    assert status['company']['company'] == 'Scoped company'
    assert status['mailboxes'][0]['email'] == 'sender@example.org'
    assert 'mock' not in str(status)
    mailbox_args = dict(revision=status['revision'],mailbox_id='sender@example.org',name='Example',
                        paused=True,daily=3)
    assert rpc('update_mailbox_settings',mailbox_args,legacy_token)[0] == 403
    body(rpc('update_mailbox_settings',mailbox_args,workspace_token))
    assert rpc('update_mailbox_settings',mailbox_args,workspace_token)[1]['result']['isError']
    assert body(rpc('get_workspace_status',{},workspace_token))['mailboxes'][0]['paused']
    assert not body(rpc('get_campaign_send_approval',{},workspace_token))['ready']
    assert body(rpc('get_pipeline_page',{'page':1},workspace_token))['total'] == 0
    assert call('/api/state',cookie=settings_cookie)[1]['daily_send_attempts'] == 0

    engine_workspace = 'd'*64
    engine_cookie, engine_auth = login('loop-chatgpt', engine_workspace)
    engine_token = engine_auth['access_token']
    with patch.dict(os.environ,{'MICROSOFT_CLIENT_ID':'','MICROSOFT_CLIENT_SECRET':''}):
        status,response,_=call('/api/mail/microsoft',dict(email='test@example.org'),cookie=engine_cookie,user=True)
        assert status==400 and 'not configured' in response['error']
    with patch.dict(os.environ,{'MICROSOFT_CLIENT_ID':'fixture','MICROSOFT_CLIENT_SECRET':'fixture'}):
        status,response,_=call('/api/mail/microsoft',dict(email='test@example.org'),cookie=engine_cookie,user=True)
        assert status==200 and response['redirect'].startswith('https://login.microsoftonline.com/')

    engine_profile = dict(profile, website='https://seller.example.org')
    assert call('/api/profile',engine_profile,cookie=engine_cookie,user=True)[0] == 200
    assert call('/api/campaign',dict(geo='Kenya', count=20, daily=5, cap=2),cookie=engine_cookie,user=True)[0] == 200
    with patch.dict(os.environ, {'LOOP_LEADENGINE_ENABLED': '1'}), patch.object(
        leadengine_adapter, 'PublicFetcher', return_value=FixtureFetcher()
    ) as fetch_factory, patch.object(leadengine_adapter, 'search_public', side_effect=fixture_search):
        submitted = dict(name='Alex Rivera', company='Northstar Education', role='Director',
                         email='alex.rivera@northstar.test.org', source=company_url)
        preview = body(rpc('preview_researched_leads', {'contacts': [
            submitted, submitted, dict(submitted, role='Principal'),
            dict(submitted, email='sales@northstar.test.org'),
            dict(submitted, email='alex.rivera@gmail.com'),
            dict(submitted, email='alex.rivera@unrelated.org'),
        ]}, engine_token))
        assert preview['found'] == 1 and len(preview['excluded']) == 4, preview
        assert body(rpc('list_prospects', {}, engine_token)) == []
        chosen = dict(preview_id=preview['preview_id'], candidate_ids=[preview['candidates'][0]['candidate_id']])
        fetch_factory.return_value.page = public_page.replace('Director', 'Former Director')
        assert rpc('import_public_lead_drafts', chosen, engine_token)[1]['result']['isError']
        fetch_factory.return_value.page = public_page
        result = body(rpc('preview_public_leads', {'count': 3}, engine_token))
        assert result['found'] == 1, result
        candidate = result['candidates'][0]
        assert candidate['email'] == 'alex.rivera@northstar.test.org'
        assert body(rpc('list_prospects', {}, engine_token)) == []
        selection = {'preview_id': result['preview_id'], 'candidate_ids': [candidate['candidate_id']]}
        assert rpc('import_public_lead_drafts', selection, token)[1]['result']['isError']
        fetch_factory.return_value.page = public_page.replace('alex.rivera@northstar.test.org', 'removed@northstar.test.org')
        assert rpc('import_public_lead_drafts', selection, engine_token)[1]['result']['isError']
        assert body(rpc('list_prospects', {}, engine_token)) == []
        fetch_factory.return_value.page = public_page
        imported = body(rpc('import_public_lead_drafts', selection, engine_token))['imported']
        assert len(imported) == 1 and imported[0]['verification'] == 'source', imported
        assert body(rpc('import_public_lead_drafts', selection, engine_token))['imported'] == []
        prospect_id = imported[0]['id']
        context = body(rpc('get_sequence_context', {'prospect_id': prospect_id}, engine_token))
        assert 'Alex Rivera' in str(context)
        sequence = {'prospect_id': prospect_id, 'subject': 'Northstar academic operations',
                    'initial': 'Hi Alex, as Director at Northstar, would a short ERP walkthrough help?',
                    'followups': ['Hi Alex, happy to show the academic operations workflow.']}
        saved = body(rpc('save_sequence_draft', sequence, engine_token))
        assert saved['status'] == 'Draft'
        state = call('/api/state',cookie=engine_cookie)[1]
        row = next(row for row in state['prospects'] if row['id'] == prospect_id)
        assert row['verification'] == 'source' and row['sent'] == 0 and row['status'] == 'Draft'
        try:
            pipeline.queue(state, row, {}, True, int(time.time()))
        except ValueError as error:
            assert 'Verify mailbox deliverability' in str(error)
        else:
            raise AssertionError('Unverified lead was eligible for authorization')


    _, claude_login=login('loop-claude',engine_workspace)
    claude_token=claude_login['access_token']
    def available(token):
        return body(rpc('get_credit_balance',{},token))['remaining']['research']
    sequence_number=iter(range(100))
    def discover(snapshot):
        return [dict(submitted,email=f'new{next(sequence_number)}@northstar.test.org',
                     email_source=company_url,signal='Directory') for _ in range(snapshot[2])]
    def web_search():
        return call('/api/research',{},cookie=engine_cookie,user=True)
    def assistant_search(token):
        return rpc('preview_public_leads',{'count':10},token)
    with patch.dict(os.environ,{'LOOP_LEADENGINE_ENABLED':'1'}), patch.object(
            leadengine_adapter,'discover',side_effect=discover) as search:
        assert available(engine_token)==available(claude_token)==74
        assert web_search()[1]['charged']==10
        assert body(assistant_search(engine_token))['charged']==10
        assert body(assistant_search(claude_token))['charged']==10
        assert call('/api/state',cookie=engine_cookie)[1]['billing']['remaining']['research']==44
        for n in (10,10,10,10,4):
            assert web_search()[1]['charged']==n
        assert available(engine_token)==available(claude_token)==0
        assert web_search()[0]>=400
        for t in (engine_token,claude_token):
            assert assistant_search(t)[1]['result']['isError']
        assert search.call_count==8
        assert available(token)==75

    lead = dict(name='Alex', company='Example', role='Director', email='ALEX@example.com',
                source='https://example.com/team', email_source='https://example.com/team', signal='Education team')
    with patch.object(hosted.providers,'request') as request:
        assert rpc('import_prospects',{'prospects':[lead, {**lead, 'email':'invalid'}]},token)[1]['result']['isError']
        assert body(rpc('list_prospects',{},token)) == []
        imported = body(rpc('import_prospects',{'prospects':[lead, lead]},token))
        assert imported['imported'][0]['email'] == 'alex@example.com'
        assert imported['imported'][0]['verification'] == 'source'
        assert imported['duplicates'] == ['alex@example.com']
        assert body(rpc('list_prospects',{},other['access_token'])) == []
        request.assert_not_called()
    with patch.dict(os.environ, {'BOUNCER_API_KEY': 'test-key'}):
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
    discovery_fixture = dict(name='Jo Example',company='University',role='Director',
                             email='jo.example@buyer.example.com',signal='Public directory',
                             source='https://buyer.example.com/team',email_source='https://buyer.example.com/team')
    with patch.object(leadengine_adapter,'discover',return_value=[discovery_fixture]) as discover:
        verification_before=body(rpc('get_credit_balance',{},token))['remaining']['verification']
        preview=body(rpc('find_prospects',{'count':1},token))
        assert preview['found']==preview['charged']==1
        assert body(rpc('get_credit_balance',{},token))['remaining']['verification']==verification_before
        assert len(body(rpc('list_prospects',{},token)))==1
        discover.assert_called_once()
    with patch.object(leadengine_adapter,'confirm_evidence'):
        saved=body(rpc('import_public_lead_drafts',{'preview_id':preview['preview_id'],
                       'candidate_ids':[preview['candidates'][0]['candidate_id']]},token))
    assert saved['imported'][0]['verification']=='source'
    prospect=saved['imported'][0]['id']
    assert body(rpc('list_prospects',{},other['access_token']))==[]
    assert rpc('get_sequence_context',{'prospect_id':prospect},other['access_token'])[1]['result']['isError']
    with patch.object(hosted.providers,'request',return_value=(200,{'status':'failed'})):
        assert call('/api/ai-draft',{'id':prospect},cookie=cookie,user=True)[0]==400
    assert body(rpc('get_credit_balance',{},token))['remaining']['ai']==5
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
print('Passed both connector clients, PKCE, OAuth consent and token replay checks, tenant isolation, LeadEngine prospecting, draft save, shared app/ChatGPT/Claude credit gates and connector revocation.')
