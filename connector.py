"""Draft-only remote MCP and OAuth for Loop's hosted workspaces."""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlencode, urlsplit

import app
import integrations
import pipeline

SCOPE = 'loop:drafts'
RESOURCE = app.ORIGIN + '/mcp'
AUTH_META = '/.well-known/oauth-authorization-server'
RESOURCE_META = '/.well-known/oauth-protected-resource/mcp'
VERSIONS = {'2025-03-26', '2025-06-18', '2025-11-25'}
CALLBACKS = {
    'loop-claude': 'https://claude.ai/api/mcp/auth_callback',
    'loop-chatgpt': 'https://chatgpt.com/connector_platform_oauth_redirect',
}
TOKEN_STRUCTURE = re.compile(r'[A-Za-z0-9_-]{43}')
PKCE = re.compile(r'[A-Za-z0-9._~-]{43,128}')


def client_callbacks():
    result = dict(CALLBACKS)
    override = os.getenv('LOOP_CHATGPT_CALLBACK', '')
    parsed = urlsplit(override)
    if parsed.scheme == 'https' and parsed.netloc == 'chatgpt.com' and not parsed.query and not parsed.fragment:
        result['loop-chatgpt'] = override
    return result


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def db(root):
    connection = sqlite3.connect(root / 'connectors.db')
    try:
        with connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS grants (
                token TEXT PRIMARY KEY, kind TEXT NOT NULL, workspace TEXT NOT NULL, client TEXT NOT NULL,
                proof TEXT NOT NULL, expires INTEGER NOT NULL)""")
            yield connection
    finally:
        connection.close()


def schema(**properties):
    return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}


STRING = {'type':'string'}
IMPORT_FIELDS = schema(name=STRING, company=STRING, role=STRING, email=STRING,
                       source=STRING, email_source=STRING, signal=STRING)
TOOLS = [
    ('find_prospects', 'Find and save verified B2B prospects using this workspace’s campaign criteria. Each attempted company uses a monthly research credit.', schema(count={'type':'integer','minimum':1,'maximum':20})),
    ('import_prospects', 'Save prospects you researched independently. Use only work emails explicitly published at email_source. No Hunter credits are used. Imports are drafts pending deliverability verification and cannot send email.',
     schema(prospects={'type':'array','minItems':1,'maxItems':20,'items':IMPORT_FIELDS})),
    ('get_campaign_criteria', 'Read the saved target market and geography for independent prospect research.', schema()),
    ('list_prospects', 'List up to 50 prospects and their public research context in the current workspace.', schema()),
    ('get_sequence_context', 'Get the company profile, booking link, prospect evidence, and allowed follow-up count for drafting.', schema(prospect_id=STRING)),
    ('save_sequence_draft', 'Save a reviewed sequence draft in Loop. This cannot queue or send email.', schema(prospect_id=STRING, subject=STRING, initial=STRING, followups={'type':'array','items':STRING})),
]


def import_prospects(state, prospects):
    if not state['profile']:
        raise ValueError('Save company onboarding in ProsLoop before importing leads.')
    if not isinstance(prospects, list) or not 1 <= len(prospects) <= 20:
        raise ValueError('Import between 1 and 20 prospects per request.')
    existing = {row['email'].casefold() for row in state['prospects']}
    added, duplicates = [], []
    for item in prospects:
        if not isinstance(item, dict) or item.keys() != IMPORT_FIELDS['properties'].keys():
            raise ValueError('Each prospect needs a name, company, role, email, source, email_source and signal.')
        if any(not isinstance(value, str) or not value.strip() or len(value) > 2000 for value in item.values()):
            raise ValueError('Fill all prospect fields with up to 2,000 characters each.')
        row = {key: value.strip() for key, value in item.items()}
        email = row['email'].lower()
        if len(email) > 254 or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', email):
            raise ValueError('Use a valid work email address for each prospect.')
        for key in ('source', 'email_source'):
            url = urlsplit(row[key])
            if url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None:
                raise ValueError('Use public HTTP or HTTPS source pages without embedded credentials.')
        if email in existing:
            duplicates.append(email)
            continue
        existing.add(email)
        added.append(dict(row, email=email, demo=False, verification='source'))
    if added:
        pipeline.add(state, added)
        pipeline.save(state)
    return {'imported': [dict(integrations.prospect_summary(row), email=row['email']) for row in added],
            'duplicates': duplicates}


def dispatch(name, args):
    state = pipeline.load()
    if name == 'get_campaign_criteria':
        return {'target_market': state['profile'].get('market', ''), 'geography': state['campaign'].get('geo', '')}
    if name == 'list_prospects':
        return [integrations.prospect_summary(row) for row in state['prospects'][-50:] if not row['demo']]
    if name == 'find_prospects':
        return integrations.find(state, args.get('count'))
    if name == 'import_prospects':
        return import_prospects(state, args['prospects'])
    row = integrations.get_draft(state, args['prospect_id'])
    if row['demo']:
        raise ValueError('Choose a real prospect in Loop.')
    if name == 'get_sequence_context':
        return {'company':state['profile'], 'prospect':integrations.prospect_summary(row),
                'max_followups':state['campaign']['cap']}
    if name == 'save_sequence_draft':
        return integrations.save_draft(state, row, args['subject'], args['initial'], args['followups'])
    raise ValueError('Unknown tool.')


class Connector:
    def __init__(self, handler, root):
        self.handler, self.root = handler, root

    def respond(self, code, data=b'', extra=None, content_type='application/json; charset=utf-8'):
        self.handler.respond(code, data, kind=content_type, extra=extra)

    def read(self, form=False):
        size = int(self.handler.headers.get('Content-Length', '0'))
        want = 'application/x-www-form-urlencoded' if form else 'application/json'
        if not 0 < size <= 65536 or self.handler.headers.get_content_type() != want:
            raise ValueError('Invalid request content.')
        raw = self.handler.rfile.read(size)
        if form:
            return {k:v[0] for k,v in parse_qs(raw.decode()).items()}
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('Expected a JSON object.')
        return result

    def workspace(self):
        key = self.handler.cookie_value('__Host-loop-session')
        return key if re.fullmatch('[0-9a-f]{64}', key) else ''

    def get(self, path, query):
        if path in {RESOURCE_META, '/.well-known/oauth-protected-resource'}:
            self.respond(200, {'resource':RESOURCE,'authorization_servers':[app.ORIGIN],
                               'scopes_supported':[SCOPE],'bearer_methods_supported':['header']})
        elif path == AUTH_META:
            self.respond(200, {'issuer':app.ORIGIN,'authorization_endpoint':app.ORIGIN+'/connectors/authorize',
                               'token_endpoint':app.ORIGIN+'/connectors/token','registration_endpoint':app.ORIGIN+'/connectors/register',
                               'response_types_supported':['code'],'grant_types_supported':['authorization_code','refresh_token'],
                               'token_endpoint_auth_methods_supported':['none'],'code_challenge_methods_supported':['S256'],
                               'scopes_supported':[SCOPE],'authorization_response_iss_parameter_supported':True})
        elif path == '/mcp':
            self.respond(405, extra={'Allow':'POST'})
        elif path == '/connectors/authorize':
            self.approval(query)
        else:
            return False
        return True

    def post(self, path):
        actions = {'/mcp':self.rpc, '/connectors/token':self.token, '/connectors/register':self.register,
                   '/connectors/authorize':lambda:self.approval(self.read(form=True), submit=True),
                   '/connectors/disconnect':self.disconnect}
        if path not in actions:
            return False
        try:
            actions[path]()
        except (ValueError, TypeError, KeyError):
            self.respond(400, {'error':'invalid_request'})
        return True

    def register(self):
        data = self.read()
        matches = [key for key,url in client_callbacks().items() if data.get('redirect_uris') == [url]]
        if not matches or data.get('token_endpoint_auth_method','none') != 'none':
            return self.respond(400, {'error':'invalid_redirect_uri'})
        self.respond(201, {'client_id':matches[0],'redirect_uris':data['redirect_uris'],
                           'token_endpoint_auth_method':'none','grant_types':['authorization_code','refresh_token'],
                           'response_types':['code']})

    def approval(self, query, submit=False):
        workspace = self.workspace()
        client, redirect, challenge = (query.get(key,'') for key in ('client_id','redirect_uri','code_challenge'))
        callbacks = client_callbacks()
        if (not redirect or callbacks.get(client) != redirect or query.get('response_type') != 'code'
                or query.get('resource',RESOURCE) != RESOURCE or query.get('scope',SCOPE) != SCOPE
                or query.get('code_challenge_method') != 'S256' or not isinstance(challenge,str)
                or not TOKEN_STRUCTURE.fullmatch(challenge) or len(query.get('state','')) > 1024):
            return self.respond(400, {'error':'invalid_oauth_request'})
        if not workspace:
            page = ('<!doctype html><meta charset=utf-8><title>Connect Loop</title><p>'
                    '<a href="/workspace" target="_blank" rel="noopener">Sign in to ProsLoop</a> in the new tab, then reload this page.</p>')
            return self.respond(401, page.encode(), content_type='text/html; charset=utf-8')
        if submit:
            if self.handler.headers.get('Origin') != app.ORIGIN or not hmac.compare_digest(query.get('csrf',''),app.CSRF):
                return self.respond(403, {'error':'invalid_origin'})
            code = secrets.token_urlsafe(32)
            with db(self.root) as conn:
                conn.execute('DELETE FROM grants WHERE expires < ?', (int(time.time()),))
                conn.execute('INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?)',
                             (digest(code),'code',workspace,client,challenge,int(time.time())+180))
            target = redirect + '?' + urlencode({'code':code,'iss':app.ORIGIN,'state':query.get('state','')})
            return self.respond(303, extra={'Location':target})
        fields = {k:query.get(k,'') for k in ('client_id','redirect_uri','code_challenge','code_challenge_method','response_type','state')}
        fields.update(resource=RESOURCE, scope=SCOPE, csrf=app.CSRF)
        hidden = ''.join(f'<input type="hidden" name="{k}" value="{html.escape(v,quote=True)}">' for k,v in fields.items())
        service = 'Claude' if client == 'loop-claude' else 'ChatGPT'
        page = ('<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">'
                '<title>Connect Loop</title><link rel=stylesheet href=/style.css><body class=auth><main>'
                f'<h1>Connect {service} to ProsLoop</h1><p>This allows prospect research and saving sequence drafts in your workspace.</p>'
                f'<form method="post" action="/connectors/authorize">{hidden}<button>Allow access</button></form></main></body>')
        # Preserve the browser's Origin on the same-origin form POST only.
        self.respond(200, page.encode(), extra={'Referrer-Policy': 'same-origin'}, content_type='text/html; charset=utf-8')

    def token(self):
        data = self.read(form=True)
        client = data.get('client_id','')
        if client not in CALLBACKS or data.get('resource',RESOURCE) != RESOURCE:
            return self.respond(400, {'error':'invalid_client'})
        kind = {'authorization_code':'code','refresh_token':'refresh'}.get(data.get('grant_type'))
        if not kind:
            return self.respond(400, {'error':'unsupported_grant_type'})
        value = data.get('code' if kind=='code' else 'refresh_token','')
        if not TOKEN_STRUCTURE.fullmatch(value):
            return self.respond(400, {'error':'invalid_grant'})
        now = int(time.time())
        with db(self.root) as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT workspace, proof FROM grants WHERE token=? AND kind=? AND client=? AND expires>?',
                               (digest(value),kind,client,now)).fetchone()
            if not row:
                return self.respond(400, {'error':'invalid_grant'})
            if kind == 'code':
                verifier = data.get('code_verifier','')
                redirect = client_callbacks()[client]
                if not PKCE.fullmatch(verifier) or data.get('redirect_uri') != redirect:
                    return self.respond(400, {'error':'invalid_grant'})
                proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                if not hmac.compare_digest(proof,row[1]):
                    return self.respond(400, {'error':'invalid_grant'})
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            conn.execute('DELETE FROM grants WHERE token=?',(digest(value),))
            conn.executemany('INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?)', [
                (digest(access),'access',row[0],client,'',now+3600),
                (digest(refresh),'refresh',row[0],client,'',now+2592000)])
        self.respond(200, {'access_token':access,'token_type':'Bearer','expires_in':3600,'refresh_token':refresh,'scope':SCOPE})

    def disconnect(self):
        workspace = self.workspace()
        if not workspace or self.handler.headers.get('Origin') != app.ORIGIN or not hmac.compare_digest(
                self.handler.headers.get('X-Sales-Token',''),app.CSRF):
            return self.respond(403, {'error':'invalid_origin'})
        with db(self.root) as conn:
            conn.execute('DELETE FROM grants WHERE workspace=?',(workspace,))
        self.respond(200, {'message':'Claude and ChatGPT connector access revoked.'})

    def rpc(self):
        origin = self.handler.headers.get('Origin')
        if origin and origin not in {app.ORIGIN,'https://chatgpt.com','https://claude.ai'}:
            return self.respond(403, {'error':'invalid_origin'})
        incoming = self.read()
        identifier = incoming.get('id')
        method = incoming.get('method')
        result = None
        error = None
        if incoming.get('jsonrpc') != '2.0':
            error = {'code':-32600,'message':'Invalid Request'}
        elif method == 'initialize':
            version = (incoming.get('params') or {}).get('protocolVersion')
            result = {'protocolVersion':version if version in VERSIONS else '2025-11-25',
                      'serverInfo':{'name':'ProsLoop by PreciseFect','version':'1.0.0'},'capabilities':{'tools':{}}}
        elif identifier is None:
            return self.respond(202)
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {'tools':[{'name':name,'description':description,'inputSchema':spec,
                                'annotations':{'readOnlyHint':name in {'list_prospects','get_sequence_context','get_campaign_criteria'},
                                               'destructiveHint':False,'openWorldHint':name=='find_prospects'},
                                '_meta':{'securitySchemes':[{'type':'oauth2','scopes':[SCOPE]}]}}
                               for name,description,spec in TOOLS]}
        elif method == 'tools/call':
            result = self.call_tool(incoming.get('params') or {})
        else:
            error = {'code':-32601,'message':'Method not found'}
        frame = {'jsonrpc':'2.0','id':identifier}
        frame.update({'error':error} if error else {'result':result})
        authenticate = (result or {}).get('_meta', {}).get('mcp/www_authenticate', [])
        if authenticate:
            return self.respond(401, frame, extra={'WWW-Authenticate':authenticate[0]})
        self.respond(200, frame)

    def call_tool(self, params):
        token = self.handler.headers.get('Authorization','').removeprefix('Bearer ')
        row = None
        if TOKEN_STRUCTURE.fullmatch(token):
            with db(self.root) as conn:
                row = conn.execute('SELECT workspace FROM grants WHERE token=? AND kind=? AND expires>?',
                                   (digest(token),'access',int(time.time()))).fetchone()
        if not row:
            signal = f'Bearer resource_metadata="{app.ORIGIN + RESOURCE_META}", error="invalid_token", scope="{SCOPE}"'
            return {'isError':True,'content':[{'type':'text','text':'Connect your ProsLoop account to continue.'}],
                    '_meta':{'mcp/www_authenticate':[signal]}}
        context = pipeline.DATABASE.set(self.root / (row[0]+'.sqlite3'))
        try:
            args = params.get('arguments',{})
            name = params.get('name')
            spec = next((spec for tool,_,spec in TOOLS if tool==name),None)
            if not spec or not isinstance(args,dict) or set(args)!=set(spec['required']):
                raise ValueError('Provide the required arguments for a Loop tool.')
            with app.workspace_lock():
                output = dispatch(name,args)
            return {'content':[{'type':'text','text':json.dumps(output,ensure_ascii=False)}]}
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            return {'isError':True,'content':[{'type':'text','text':str(error)}]}
        finally:
            pipeline.DATABASE.reset(context)
