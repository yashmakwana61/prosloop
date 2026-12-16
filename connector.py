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
import campaign_setup
import connector_workspace
import billing
import integrations
import pipeline
import providers

SCOPE = 'loop:drafts'
UPDATE_SCOPES = {
    'update_company_profile': 'Edit company profile fields',
    'update_campaign_settings': 'Edit campaign targeting and sending limits',
    'update_email_signature': 'Replace the selected mailbox text signature',
    'update_email_signature_html': 'Edit formatting or the image in the selected mailbox signature',
}
PERMISSIONS = {**UPDATE_SCOPES, **connector_workspace.SCOPES}
SCOPES = (SCOPE, *PERMISSIONS)


def normalize_scopes(selection):
    requested = set(selection.split())
    if not requested or requested - set(SCOPES):
        raise ValueError('Unknown OAuth scope.')
    return ' '.join(scope for scope in SCOPES if scope in requested)


def scope_for(tool):
    return tool if tool in UPDATE_SCOPES else connector_workspace.TOOL_SCOPES.get(tool,SCOPE)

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


def valid_callback(client, redirect):
    if not redirect:
        return False
    if client_callbacks().get(client) == redirect:
        return True
    review = os.getenv('LOOP_CHATGPT_REVIEW_CALLBACK', '')
    return client == 'loop-chatgpt' and redirect == review and bool(
        re.fullmatch(r'https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]+', review))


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
PROFILE_FIELDS = {key: {'type': 'string', 'description': label, 'maxLength': 2500}
                  for key, label in campaign_setup.PROFILE.items()}
CAMPAIGN_FIELDS = {
    'geo': {'type': 'string', 'description': 'Target geography', 'maxLength': 2500},
    **{key: {'type': 'string', 'description': label, 'maxLength': 250}
       for key, label in providers.TARGET_FIELDS.items()},
    **{key: {'type': 'integer', 'description': label, 'minimum': low, 'maximum': high}
       for key, (low, high, label) in campaign_setup.LIMITS.items()},
}
IMPORT_FIELDS = schema(name=STRING, company=STRING, role=STRING, email=STRING,
                       source=STRING, email_source=STRING, signal=STRING)
BILLING_TOOLS = {
    'get_subscription':'Read the current subscription and plan limits.',
    'get_credit_balance':'Read shared remaining credits and renewal dates in UTC.',
    'get_usage_summary':'Read recent credit charges without contact details.',
    'get_upgrade_link':'Open secure billing in ProsLoop. Does not purchase anything.',
    'estimate_lead_cost':'Estimate the maximum number of new work emails this request can reveal and charge.',
}
TOOLS = [(key, text, schema(count={'type':'integer','minimum':1,'maximum':10}) if key=='estimate_lead_cost' else schema())
         for key,text in BILLING_TOOLS.items()] + [
    ('get_campaign_setup', 'Read saved campaign setup, specific blockers and the review summary. Does not authorize sending.', schema()),
    ('save_campaign_setup', 'Save explicit setup edits. This overwrites the supplied saved company or campaign fields and replaces the sender or selected prospects when supplied. Read the current revision first and confirm the exact changes with the user. Does not queue email.',
     schema(revision=STRING, changes={'type': 'object', 'properties': {
         'profile': {'type': 'object', 'properties': PROFILE_FIELDS, 'additionalProperties': False},
         'campaign': {'type': 'object', 'properties': CAMPAIGN_FIELDS, 'additionalProperties': False}, 'sender': STRING,
         'prospects': {'type': 'array', 'items': STRING}}, 'additionalProperties': False})),

    ('update_company_profile', 'Confirm the exact edits with the user. Read the latest revision from get_campaign_setup. Update only the supplied company profile fields in this workspace. This replaces the saved values for those fields.',
     schema(revision=STRING, changes={'type':'object','properties':PROFILE_FIELDS,'additionalProperties':False,'minProperties':1})),
    ('update_campaign_settings', 'Confirm the exact edits with the user. Read the latest revision from get_campaign_setup. Update only supplied settings for the current campaign. This overwrites saved settings and may affect already-approved scheduling. It cannot authorize a sequence.',
     schema(revision=STRING, changes={'type':'object','properties':CAMPAIGN_FIELDS,'additionalProperties':False,'minProperties':1})),
    ('update_email_signature', 'Confirm the exact replacement with the user. Read the revision and mailbox ID from get_campaign_setup. Replace that mailbox signature with plain text. An empty signature clears it. Does not edit the mailbox name, sender selection, or sending limits.',
     schema(revision=STRING, mailbox_id=STRING, signature={'type':'string','maxLength':2000})),

    ('update_email_signature_html', 'Confirm the exact signature edits with the user. Read the revision and mailbox ID from get_campaign_setup. Update only the supplied HTML, plain-text fallback, or signature image fields. Raw HTML image tags are removed. Use signature_image with a public HTTPS URL and optional alt text for a logo. Set its URL to an empty string to remove it. Does not edit sender selection or authorize email.',
     schema(revision=STRING, mailbox_id=STRING, changes={'type':'object','additionalProperties':False,
        'minProperties':1,'properties':{
           'signature_html':{'type':'string','maxLength':16000},
           'signature':{'type':'string','maxLength':2000},
           'signature_image':{'type':'object','additionalProperties':False,'required':['url'],'properties':{
               'url':{'type':'string','maxLength':2048},'alt':{'type':'string','maxLength':160}}}}})),
    ('import_prospects', 'Save prospects you researched independently. Use only work emails explicitly published at email_source. Imports use no discovery credits and are drafts pending deliverability verification and cannot send email.',
     schema(prospects={'type':'array','minItems':1,'maxItems':20,'items':IMPORT_FIELDS})),
    ('get_campaign_criteria', 'Read the saved target market and geography for independent prospect research.', schema()),
    ('list_prospects', 'List up to 50 prospects and their public research context in the current workspace.', schema()),
    ('get_sequence_context', 'Get the company profile, booking link, prospect evidence, and allowed follow-up count for drafting.', schema(prospect_id=STRING)),
    ('save_sequence_draft', 'Save a reviewed sequence draft in Loop. This cannot queue or send email.', schema(prospect_id=STRING, subject=STRING, initial=STRING, followups={'type':'array','items':STRING})),
]


LEADENGINE_TOOLS = [
    ('find_prospects', 'Search with LeadEngine using the campaign criteria and preview published work emails. Costs one shared credit per newly revealed address. Ask which leads to import with import_public_lead_drafts. No leads are saved by this tool.',
     schema(count={'type':'integer','minimum':1,'maximum':10})),
    ('preview_researched_leads', 'Check ChatGPT-researched contacts against official HTTPS directory pages listing the name, role and work email together. Returns eligible candidate IDs and reasons for exclusions. Ask for selection before import.',
     schema(contacts={'type':'array','minItems':1,'maxItems':10,
                      'items':schema(name=STRING, company=STRING, role=STRING, email=STRING, source=STRING)})),
    ('preview_public_leads', 'One shared credit per new email revealed, even in preview. Search public company websites using saved ProsLoop criteria. Show the named leads, exact published work email sources and fit, and ask which to import. Saves only a temporary workspace preview. Never queues or sends mail.',
     schema(count={'type':'integer','minimum':1,'maximum':10})),
    ('import_public_lead_drafts', 'After the user selects exact candidates from preview_public_leads or preview_researched_leads, recheck their evidence and import them as drafts pending ProsLoop mailbox verification. Never queues or sends mail.',
     schema(preview_id=STRING, candidate_ids={'type':'array','minItems':1,'maxItems':10,'items':STRING})),
]


def available_tools():
    tools = TOOLS + [(name,description,shape) for name,description,shape,_,_ in connector_workspace.TOOLS]
    return tools + LEADENGINE_TOOLS if os.getenv('LOOP_LEADENGINE_ENABLED','1') == '1' else tools


def leadengine_tool(name, args):
    import leadengine_adapter as engine

    if not engine.SEARCH_SLOTS.acquire(blocking=False):
        raise ValueError('Public research is busy. Try again shortly.')
    try:
        if name == 'preview_researched_leads':
            with app.workspace_lock():
                state = pipeline.load()
                engine.research_snapshot(state, 1)
                revision = engine.criteria_revision(state)
            matches, excluded = engine.check_researched(args['contacts'])
            with app.workspace_lock():
                result = engine.save_preview(pipeline.load(), revision, matches, len(args['contacts']), researched=True)
                return dict(result, excluded=excluded)
        if name in {'find_prospects','preview_public_leads'}:
            with app.workspace_lock():
                state = pipeline.load()
                snapshot = engine.research_snapshot(state, args['count'])
                count = billing.begin_search(state, snapshot[2])
                snapshot = (*snapshot[:2], count, *snapshot[3:])
                revision = engine.criteria_revision(state)
            matches = engine.discover(snapshot)
            with app.workspace_lock():
                return engine.save_preview(pipeline.load(), revision, matches[:count], count)
        with app.workspace_lock():
            state = pipeline.load()
            reviewed = engine.reviewed_rows(state, args['preview_id'], args['candidate_ids'])
            researched = state['leadengine_preview'].get('researched', False)
        engine.confirm_evidence(reviewed, researched=researched)
        with app.workspace_lock():
            state = pipeline.load()
            current = engine.reviewed_rows(state, args['preview_id'], args['candidate_ids'])
            if current != reviewed:
                raise ValueError('The preview changed while checking evidence. Run a new preview.')
            return import_prospects(state, current)
    finally:
        engine.SEARCH_SLOTS.release()


def import_prospects(state, prospects):
    campaign_setup.profile_values(state['profile'])
    if not isinstance(prospects, list) or not 1 <= len(prospects) <= 20:
        raise ValueError('Import between 1 and 20 prospects per request.')
    existing = {pipeline.email_key(row['email']) for row in state['prospects']}
    added, duplicates = [], []
    for item in prospects:
        if not isinstance(item, dict) or item.keys() != IMPORT_FIELDS['properties'].keys():
            raise ValueError('Each prospect needs a name, company, role, email, source, email_source and signal.')
        if any(not isinstance(value, str) or not value.strip() or len(value) > 2000 for value in item.values()):
            raise ValueError('Fill all prospect fields with up to 2,000 characters each.')
        row = {key: value.strip() for key, value in item.items()}
        email = pipeline.email_key(row['email'])
        if len(email) > 254 or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', email):
            raise ValueError('Use a valid work email address for each prospect.')
        for key in ('source', 'email_source'):
            url = urlsplit(row[key])
            if url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None:
                raise ValueError('Use public HTTP or HTTPS source pages without embedded credentials.')
        if email in existing or pipeline.suppressed(state,email):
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
    if name in connector_workspace.TOOL_SCOPES:
        return connector_workspace.dispatch(name,state,args)
    if name in BILLING_TOOLS:
        view = billing.summary(state, name=='get_usage_summary')
        if name=='get_upgrade_link':
            return {'url':app.ORIGIN+'/workspace#billing'}
        if name=='estimate_lead_cost':
            count = args['count']
            if type(count) is not int or not 1<=count<=10:
                raise ValueError('Choose 1 to 10 leads.')
            return {'maximum':min(count,state['campaign']['count'],view['remaining']['research']),
                    'available':view['remaining']['research'], 'unit':'new published email revealed'}
        return view
    if name in UPDATE_SCOPES:
        campaign_setup.check_revision(state, args.get('revision'))
        if name in {'update_email_signature','update_email_signature_html'}:
            mailbox_id = args.get('mailbox_id')
            box = pipeline.mailboxes(state).get(mailbox_id) if isinstance(mailbox_id, str) else None
            if not box or box.get('removed') or not box.get('tokens'):
                raise ValueError('Choose a connected mailbox ID from this workspace.')
            if name == 'update_email_signature':
                changes = {'signature':args.get('signature'), 'signature_html':''}
            else:
                changes = args.get('changes')
                if not isinstance(changes, dict) or not changes or changes.keys() - {'signature','signature_html','signature_image'}:
                    raise ValueError('Provide only explicit signature, signature_html, or signature_image edits.')
                if 'signature_image' in changes and (not isinstance(changes['signature_image'], dict) or 'url' not in changes['signature_image']):
                    raise ValueError('Provide a signature image URL. Use an empty URL to remove it.')
            values = pipeline.signature_settings(box,changes)
            box.update(values)
            result = {'mailbox_id':mailbox_id, **values}
        else:
            changes = args.get('changes')
            if not isinstance(changes, dict) or not changes:
                raise ValueError('Provide at least one explicit field to update.')
            key = 'profile' if name == 'update_company_profile' else 'campaign'
            campaign_setup.save(state, {'revision':args['revision'], 'changes':{key:changes}})
            result = {key:state[key]}
        pipeline.save(state)
        return {**result, 'revision':campaign_setup.revision(state)}
    if name in {'get_campaign_setup', 'save_campaign_setup'}:
        if name == 'save_campaign_setup':
            campaign_setup.save(state, args)
            pipeline.save(state)
        result = campaign_setup.review(state, app.LIVE)
        result.pop('review_token', None)
        result['save_fields'] = {
            'changes.profile': campaign_setup.PROFILE,
            'changes.campaign': {key: field['description'] for key, field in CAMPAIGN_FIELDS.items()},
            'limits': {key: [low, high] for key, (low, high, _) in campaign_setup.LIMITS.items()},
        }
        result['mailboxes'] = app.public(state, include_setup=False)['mailboxes']
        for box in result['mailboxes']:
            box.pop('signature', None)
            box.pop('signature_html', None)
            box.pop('signature_image', None)
        return result
    if name == 'get_campaign_criteria':
        return {'target_market': state['profile'].get('market', ''), 'geography': state['campaign'].get('geo', ''),
                **{key: state['campaign'][key] for key in providers.TARGET_FIELDS if state['campaign'].get(key)}}
    if name == 'list_prospects':
        return [integrations.prospect_summary(row) for row in state['prospects'][-50:] if not row['demo']]
    if name == 'import_prospects':
        return import_prospects(state, args['prospects'])
    row = integrations.get_draft(state, args['prospect_id'])
    if row['demo']:
        raise ValueError('Choose a real prospect in Loop.')
    if name == 'get_sequence_context':
        return {'context':{k:state.get('onboarding',{}).get(k,'') for k in ('industry','offer','pain')},'company':state['profile'], 'prospect':dict(integrations.prospect_summary(row), email_source=row.get('email_source', '')),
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
        return key if re.fullmatch('[0-9a-f]{64}', key) and not pipeline.deleted(self.root / (key+'.sqlite3')) else ''

    def get(self, path, query):
        if path in {RESOURCE_META, '/.well-known/oauth-protected-resource'}:
            self.respond(200, {'resource':RESOURCE,'authorization_servers':[app.ORIGIN],
                               'scopes_supported':list(SCOPES),'bearer_methods_supported':['header']})
        elif path == AUTH_META:
            self.respond(200, {'issuer':app.ORIGIN,'authorization_endpoint':app.ORIGIN+'/connectors/authorize',
                               'token_endpoint':app.ORIGIN+'/connectors/token','registration_endpoint':app.ORIGIN+'/connectors/register',
                               'response_types_supported':['code'],'grant_types_supported':['authorization_code','refresh_token'],
                               'token_endpoint_auth_methods_supported':['none'],'code_challenge_methods_supported':['S256'],
                               'scopes_supported':list(SCOPES),'authorization_response_iss_parameter_supported':True})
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
        try:
            scopes = normalize_scopes(query.get('scope', SCOPE))
        except ValueError:
            return self.respond(400, {'error':'invalid_scope'})
        if (not valid_callback(client, redirect) or query.get('response_type') != 'code'
                or query.get('resource',RESOURCE) != RESOURCE
                or query.get('code_challenge_method') != 'S256' or not isinstance(challenge,str)
                or not TOKEN_STRUCTURE.fullmatch(challenge) or len(query.get('state','')) > 1024):
            return self.respond(400, {'error':'invalid_oauth_request'})
        if not workspace:
            page = ('<!doctype html><meta charset=utf-8><title>Connect ProsLoop</title><link rel="icon" type="image/png" href="/favicon.png"><p>'
                    '<a href="/workspace" target="_blank" rel="noopener">Sign in to ProsLoop</a> in the new tab, then reload this page.</p>')
            return self.respond(401, page.encode(), content_type='text/html; charset=utf-8')
        if submit:
            if self.handler.headers.get('Origin') != app.ORIGIN or not hmac.compare_digest(query.get('csrf',''),app.CSRF):
                return self.respond(403, {'error':'invalid_origin'})
            code = secrets.token_urlsafe(32)
            with db(self.root) as conn:
                conn.execute('DELETE FROM grants WHERE expires < ?', (int(time.time()),))
                conn.execute('INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?)',
                             (digest(code),'code',workspace,client,digest(challenge + '\n' + redirect) + ':' + scopes,int(time.time())+180))
            target = redirect + '?' + urlencode({'code':code,'iss':app.ORIGIN,'state':query.get('state','')})
            return self.respond(303, extra={'Location':target})
        fields = {k:query.get(k,'') for k in ('client_id','redirect_uri','code_challenge','code_challenge_method','response_type','state')}
        fields.update(resource=RESOURCE, scope=scopes, csrf=app.CSRF)
        hidden = ''.join(f'<input type="hidden" name="{k}" value="{html.escape(v,quote=True)}">' for k,v in fields.items())
        service = 'Claude' if client == 'loop-claude' else 'ChatGPT'
        permissions = [PERMISSIONS[scope] for scope in scopes.split() if scope in PERMISSIONS]
        if SCOPE in scopes.split():
            permissions.insert(0, 'Research prospects, edit campaign setup, and save sequence drafts')
        permission_list = ''.join(f'<li>{html.escape(item)}</li>' for item in permissions)
        page = ('<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">'
                '<title>Connect ProsLoop</title><link rel="icon" type="image/png" href="/favicon.png"><link rel=stylesheet href=/style.css><body class=auth><main><a class="brand" href="/"><img class="brand-logo" src="/brand/prosloop-light.png" alt="ProsLoop"></a>'
                f'<h1>Connect {service} to ProsLoop</h1><p>This connection can perform the following actions in your workspace.</p><ul>{permission_list}</ul>'
                f'<form method="post" action="/connectors/authorize">{hidden}<button>Allow access</button></form></main></body>')
        # Preserve the browser's Origin on the same-origin form POST only.
        headers = {'Referrer-Policy': 'same-origin'}
        if client == 'loop-chatgpt' and redirect == os.getenv('LOOP_CHATGPT_REVIEW_CALLBACK'):
            # The review callback relays back to the Developer Platform.
            headers['Content-Security-Policy'] = ("default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                                 "form-action 'self' https://chatgpt.com https://platform.openai.com")
        self.respond(200, page.encode(), extra=headers, content_type='text/html; charset=utf-8')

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
            proof, _, granted = row[1].partition(':') if kind == 'code' else ('', '', row[1])
            scopes = granted or SCOPE
            if 'scope' in data:
                try:
                    requested = normalize_scopes(data['scope'])
                except ValueError:
                    return self.respond(400, {'error':'invalid_scope'})
                if not set(requested.split()).issubset(scopes.split()):
                    return self.respond(400, {'error':'invalid_scope'})
                scopes = requested
            if kind == 'code':
                verifier = data.get('code_verifier','')
                redirect = data.get('redirect_uri', '')
                if not PKCE.fullmatch(verifier) or not valid_callback(client, redirect):
                    return self.respond(400, {'error':'invalid_grant'})
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                if not hmac.compare_digest(digest(challenge + '\n' + redirect), proof):
                    return self.respond(400, {'error':'invalid_grant'})
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            conn.execute('DELETE FROM grants WHERE token=?',(digest(value),))
            conn.executemany('INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?)', [
                (digest(access),'access',row[0],client,scopes,now+3600),
                (digest(refresh),'refresh',row[0],client,scopes,now+2592000)])
        self.respond(200, {'access_token':access,'token_type':'Bearer','expires_in':3600,'refresh_token':refresh,'scope':scopes})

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
                                'annotations':{'readOnlyHint':name in connector_workspace.READ_ONLY or name in BILLING_TOOLS or name in {'list_prospects','get_sequence_context','get_campaign_criteria','get_campaign_setup'},
                                               'destructiveHint':name=='save_campaign_setup' or name in UPDATE_SCOPES or (name in connector_workspace.TOOL_SCOPES and name not in connector_workspace.READ_ONLY),'openWorldHint':name in connector_workspace.OPEN_WORLD or name in {tool for tool, _, _ in LEADENGINE_TOOLS}},
                                'securitySchemes':[{'type':'oauth2','scopes':[scope_for(name)]}],
                                '_meta':{'securitySchemes':[{'type':'oauth2','scopes':[scope_for(name)]}]}}
                               for name,description,spec in available_tools()]}
        elif method == 'tools/call':
            result = self.call_tool(incoming.get('params') or {})
        else:
            error = {'code':-32601,'message':'Method not found'}
        frame = {'jsonrpc':'2.0','id':identifier}
        frame.update({'error':error} if error else {'result':result})
        authenticate = (result or {}).get('_meta', {}).get('mcp/www_authenticate', [])
        if authenticate:
            status = 403 if 'error="insufficient_scope"' in authenticate[0] else 401
            return self.respond(status, frame, extra={'WWW-Authenticate':authenticate[0]})
        self.respond(200, frame)

    def call_tool(self, params):
        token = self.handler.headers.get('Authorization','').removeprefix('Bearer ')
        required = scope_for(params.get('name') if isinstance(params.get('name'), str) else '')
        row = None
        if TOKEN_STRUCTURE.fullmatch(token):
            with db(self.root) as conn:
                row = conn.execute('SELECT workspace, proof FROM grants WHERE token=? AND kind=? AND expires>?',
                                   (digest(token),'access',int(time.time()))).fetchone()
        if not row or pipeline.deleted(self.root / (row[0]+'.sqlite3')):
            signal = f'Bearer resource_metadata="{app.ORIGIN + RESOURCE_META}", error="invalid_token", scope="{required}"'
            return {'isError':True,'content':[{'type':'text','text':'Connect your ProsLoop account to continue.'}],
                    '_meta':{'mcp/www_authenticate':[signal]}}
        if required not in (row[1] or SCOPE).split():
            signal = f'Bearer resource_metadata="{app.ORIGIN + RESOURCE_META}", error="insufficient_scope", scope="{required}"'
            return {'isError':True,'content':[{'type':'text','text':'Reconnect ProsLoop with permission for this update.'}],
                    '_meta':{'mcp/www_authenticate':[signal]}}
        context = pipeline.DATABASE.set(self.root / (row[0]+'.sqlite3'))
        try:
            args = params.get('arguments',{})
            name = params.get('name')
            spec = next((spec for tool,_,spec in available_tools() if tool==name),None)
            if not spec or not isinstance(args,dict) or set(args)!=set(spec['required']):
                raise ValueError('Provide the required arguments for a Loop tool.')
            if name in {tool for tool, _, _ in LEADENGINE_TOOLS}:
                output = leadengine_tool(name, args)
            else:
                with app.workspace_lock():
                    output = dispatch(name,args)
            return {'content':[{'type':'text','text':json.dumps(output,ensure_ascii=False)}]}
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            return {'isError':True,'content':[{'type':'text','text':str(error)}]}
        finally:
            pipeline.DATABASE.reset(context)
