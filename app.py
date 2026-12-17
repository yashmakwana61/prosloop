import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import billing
import mail_transport
import onboarding
import reports
import contact_lists
import workspace_data
import payments
import campaign_setup
import integrations
import pipeline as p
import providers
import mailbox_verifier

PORT = int(os.getenv('SALES_PORT', '8000'))
ORIGIN = os.getenv('SALES_ORIGIN', f'http://127.0.0.1:{PORT}')
HOST = urlsplit(ORIGIN).netloc
REDIRECT = ORIGIN + '/oauth/callback'
LIVE = os.getenv('SALES_LIVE') == '1'
def google_ready():
    return bool(os.getenv('GOOGLE_CLIENT_ID') and os.getenv('GOOGLE_CLIENT_SECRET'))
CSRF = secrets.token_urlsafe(32)
LOCKS = [threading.Lock() for _ in range(257)]
ROOT = Path(__file__).resolve().parent


def workspace_lock(path=None):
    return LOCKS[hash(str(Path(path or p.database_path()).resolve())) % len(LOCKS)]


def public(state, *, include_setup=True):
    boxes = p.mailboxes(state)
    view = billing.summary(state,True)
    date = datetime.now(timezone.utc).date().isoformat()
    usage = p.daily_usage(state, date)
    now = time.time()
    real_attempts = sum(usage.values())
    queue = {row['id']:p.queue_details(state,row,LIVE,usage,view['remaining']['emails'],now)
             for row in state['prospects'] if row['status'] in p.READY}
    scheduled = {key:detail['reason'] for key,detail in queue.items()}
    return {**{key: state[key] for key in ('profile', 'campaign', 'prospects', 'sender', 'notice')},
            'draft_senders': {row['id']:p.draft_sender(state,row) for row in state['prospects'] if row['status']=='Draft'},
            'mailboxes': [{'id': key, **{field: box[field] for field in ('email', 'name', 'signature', 'signature_html', 'daily', 'paused')},
                           'effective_daily':p.mailbox_daily(box), 'limit_mode':box.get('limit_mode','custom'),
                           'health_check':box.get('health_check'), 'next_attempt_at':p.next_mailbox_attempt(box) if box.get('last_attempt_at') else None,
                           'signature_image':box.get('signature_image',{}), 'kind':box.get('kind','Gmail'), 'send_only':p.send_only(box),
                           'gmail_reconnect':p.gmail_reconnect_required(box), 'provider':mail_transport.mailbox_provider(box), 'included':billing.mailbox_allowed(state,key), 'connected': bool(box.get('tokens')) and not p.gmail_reconnect_required(box) and not box.get('error'), 'used': usage.get(key, 0),
                           'last_sync': box.get('last_sync'), 'sync_issue':box.get('sync_issue') or ('delayed' if box.get('error') else '')}
                          for key, box in boxes.items() if not box.get('removed')],
            **({'setup': campaign_setup.review(state, LIVE)} if include_setup else {}),
            'sending': p.sending_settings(state), 'next_sender': p.selected_mailbox(state),
            'scheduler_at': state.get('scheduler_at'),
            'daily_send_attempts': real_attempts, 'scheduled_status':scheduled,'queue_details':queue,
            'booking': {key: state.get('calendly', {}).get(key) for key in ('enabled', 'last_received')},
            'board_order': state.get('board_order', []),
            'live': LIVE, 'google': google_ready(), 'google_redirect': REDIRECT, 'hosted': ORIGIN.startswith('https://'), 'csrf': CSRF, 'verify': mailbox_verifier.available() or bool(state.get('bouncer_connection')),
            'bouncer':{'connected':bool(state.get('bouncer_connection')),'included':bool(os.getenv('BOUNCER_API_KEY'))},
            'reports':reports.public(state),
            'admin':workspace_data.is_admin(Path(p.database_path()).stem) and ORIGIN.startswith('https:'),
            'research': True, 'sandbox': os.getenv('LOOP_DRAFT_SANDBOX') == '1',
            'campaigns':contact_lists.overview(state), 'contact_lists':contact_lists.public(state),
            'list_availability':{row['id']:contact_lists.availability(state,row) for row in state['prospects'] if not row['demo']}, 'microsoft':mail_transport.microsoft_ready(),
            'billing': {**view, **payments.options(state)}, 'onboarding':state.get('onboarding',{}),
            'integrations': {'plan': dict(view['limits'],name=view['name']), 'usage': view['used'],
                             'ai_configured': bool(os.getenv('OPENAI_API_KEY'))} if ORIGIN.startswith('https://') else None}


def fields(data, keys):
    result = {key: str(data.get(key, '')).strip() for key in keys}
    if not all(result.values()) or any(len(s) > 2500 for s in result.values()):
        raise ValueError('Complete every field with no more than 2,500 characters.')
    return result


def bounded(data, key, low, high):
    value = int(data[key])
    if not low <= value <= high:
        raise ValueError(f'{key} must be between {low} and {high}.')
    return value


def verify_prospect_mailbox(state, prospect_id):
    connection = state.get('bouncer_connection')
    if not mailbox_verifier.available() and not connection:
        raise ValueError('Mailbox verification is unavailable. Configure Bouncer or the in-house checker.')
    prospect = integrations.get_draft(state,prospect_id)
    if prospect['demo']:
        raise ValueError('Choose a real prospect.')
    cached = (prospect.get('bouncer_check') in ('deliverable','undeliverable','risky','unknown')
              and time.time() - prospect.get('mailbox_checked_at',0) < 900)
    cached = cached or (bool(prospect.get('mailbox_check'))
                        and time.time() - prospect.get('mailbox_checked_at',0) < 120)
    if not cached:
        if connection:
            key = mail_transport.decrypt(connection)['api_key']
            result,bouncer = mailbox_verifier.verify_with_fallback(prospect['email'],key=key)
        else:
            if os.getenv('BOUNCER_API_KEY'):
                billing.allowance(state,'verification')
            result,bouncer = mailbox_verifier.verify_with_fallback(prospect['email'])
        if not connection and bouncer and bouncer != 'unavailable':
            billing.spend(state,'verification')
        prospect.update(mailbox_check=result,bouncer_check=bouncer,mailbox_checked_at=int(time.time()))
        if bouncer == 'deliverable':
            prospect['verification'] = 'valid'
        elif bouncer == 'undeliverable' or result == 'invalid':
            prospect['verification'] = 'invalid'
        elif bouncer in {'risky','unknown'}:
            prospect['verification'] = bouncer
    return {key:prospect.get(key) for key in ('id','verification','mailbox_check','bouncer_check')}


def change(state, path, data):
    if path in {'/api/profile', '/api/campaign', '/api/sending'} and 'setup_revision' in data:
        campaign_setup.check_revision(state, data['setup_revision'])
    if path == '/api/setup':
        campaign_setup.save(state, data)
    elif path == '/api/setup/authorize':
        campaign_setup.authorize(state, data, LIVE)
    elif path == '/api/profile':
        state['profile'] = campaign_setup.profile_values(data)
    elif path == '/api/campaign':
        targeting = {key: state['campaign'][key] for key in (*providers.TARGET_FIELDS, *campaign_setup.HOURS) if key in state['campaign']}
        state['campaign'] = campaign_setup.campaign_values({**targeting, **data})
    elif path == '/api/pipeline/bulk':
        ids = data.get('ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(not isinstance(id_, str) for id_ in ids):
            raise ValueError('Select 1 to 100 prospects.')
        selected = set(ids)
        rows = [row for row in state['prospects'] if row['id'] in selected]
        if len(rows) != len(selected):
            raise ValueError('One or more selected prospects are unavailable. Refresh the pipeline.')
        category = data.get('category')
        if category == 'Review drafts':
            draft_ids = list(dict.fromkeys([*state.get('setup', {}).get('prospects', []), *(row['id'] for row in rows)]))
            campaign_setup.save(state, {'revision': data.get('revision'), 'changes': {'prospects': draft_ids}})
        elif category in ('Meeting booked', 'Rejected', 'Opted out', 'Bounced'):
            for row in rows:
                p.apply_reply(row, category, row.get('reply', ''))
        else:
            raise ValueError('Choose a bulk action.')
    elif path == '/api/demo':
        campaign_setup.profile_values(state['profile'])
        campaign_setup.campaign_values(state['campaign'])
        p.add(state, p.demo_prospects(state['campaign'], state['profile']))
    elif path == '/api/tick':
        p.tick(state, LIVE)
    elif path == '/api/mailbox/remove':
        p.remove_mailbox(state, data.get('id'))
    elif path == '/api/mailbox':
        boxes = p.mailboxes(state)
        key = data.get('id')
        if not isinstance(key, str) or key not in boxes or boxes[key].get('removed'):
            raise ValueError('Choose a mailbox in this workspace.')
        name = str(data.get('name', '')).strip()
        if len(name) > 100 or '\r' in name or '\n' in name:
            raise ValueError('Use a single-line sender name up to 100 characters.')
        signature = p.signature_settings(boxes[key], {
            'signature':data.get('signature',''), 'signature_html':data.get('signature_html',''),
            **({'signature_image':data['signature_image']} if 'signature_image' in data else {})
        })
        mode = data.get('limit_mode',boxes[key].get('limit_mode','custom'))
        if mode not in {'managed','custom'}:
            raise ValueError('Choose managed pacing or a custom mailbox limit.')
        boxes[key].update(name=name, **signature,limit_mode=mode,
                          daily=bounded(data, 'daily', 1, 25), paused=data.get('paused') is True)
    elif path == '/api/sending':
        mode, accounts = data.get('mode'), data.get('accounts')
        boxes = p.mailboxes(state)
        if mode not in ('single', 'rotate') or not isinstance(accounts, list) or any(
                not isinstance(key, str) or key not in boxes or boxes[key].get('removed') for key in accounts):
            raise ValueError('Choose mailboxes from this workspace.')
        accounts = list(dict.fromkeys(accounts))
        if (mode == 'single' and len(accounts) != 1) or (mode == 'rotate' and len(accounts) < 2):
            raise ValueError('Choose one mailbox for single-sender mode or at least two for distribution.')
        state['sending'] = {'mode': mode, 'accounts': accounts}
    else:
        prospect = next((row for row in state['prospects'] if row['id'] == data.get('id')), None)
        if not prospect:
            raise ValueError('Prospect was not found.')
        if path == '/api/test-send':
            p.send_test(state, prospect, data)
        elif path == '/api/reconcile':
            p.reconcile_send(state, prospect, retry=data.get('retry') is True)
        elif path == '/api/ai-draft' and ORIGIN.startswith('https://'):
            integrations.ai_draft(state, integrations.get_draft(state, prospect['id']))
        elif path == '/api/draft':
            integrations.save_draft(state, integrations.get_draft(state, prospect['id']), data.get('subject'),
                                    data.get('draft'), data.get('followups'), data.get('delays'), data.get('html_bodies'),
                                    data.get('signature_enabled'))
        elif path == '/api/queue':
            if 'reviewed_setup' in data:
                campaign_setup.check_revision(state, data['reviewed_setup'])
                reviewed_draft = data.get('reviewed_draft')
                keys = ('subject', 'draft', 'followup', 'followups', 'followup_delays', 'html_bodies', 'signature_enabled')
                if reviewed_draft != {key: prospect.get(key) for key in keys}:
                    raise ValueError('The saved draft has changed. Reload and review it again.')
            p.queue(state, prospect, data, LIVE, time.time())
        elif path == '/api/reply' and prospect['demo'] and prospect['sent']:
            reply = fields(data, ('reply',))['reply']
            p.apply_reply(prospect, p.classify(reply, data.get('bounce') is True), reply)
        elif path == '/api/stop':
            category = data.get('category')
            if category not in {'Meeting booked', 'Opted out', 'Rejected', 'Bounced'}:
                raise ValueError('Choose a valid outcome.')
            p.apply_reply(prospect, category)
        elif path == '/api/board-move':
            if prospect['status'] != data.get('status'):
                raise ValueError('This prospect changed while you were moving it. Refresh and try again.')
            category = data.get('category')
            if category is not None:
                if category not in {'Meeting booked', 'Opted out', 'Rejected', 'Bounced'} or prospect['status'] in {
                        'Meeting booked', 'Opted out', 'Rejected', 'Bounced'}:
                    raise ValueError('This prospect cannot move to that status.')
                p.apply_reply(prospect, category, prospect.get('reply', ''))
            ids = [row['id'] for row in state['prospects']]
            current = set(ids)
            order = dict.fromkeys(key for key in state.get('board_order', []) if key in current)
            order.update(dict.fromkeys(ids))
            order = [key for key in order if key != prospect['id']]
            anchor = data.get('anchor')
            if anchor is not None and anchor not in order:
                raise ValueError('The drop target changed. Refresh and try again.')
            index = order.index(anchor) + (data.get('after') is True) if anchor is not None else len(order)
            order.insert(index, prospect['id'])
            state['board_order'] = order
        else:
            raise ValueError('Action unavailable.')


BRAND_ASSETS = {
    '/favicon.png': 'brand/prosloop-favicon.png',
    '/favicon.ico': 'brand/prosloop-favicon.png',
    '/brand/prosloop-light.png': 'brand/logo-light.png',
    '/brand/prosloop-dark.png': 'brand/logo-dark.png',
    '/brand/prosloop-mark.png': 'brand/logo-mark.png',
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # OAuth codes and query parameters stay out of logs.
        pass

    def respond(self, status, data=b'', kind='application/json; charset=utf-8', location=None, extra=None):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if 'Referrer-Policy' not in (extra or {}):
            self.send_header('Referrer-Policy', 'no-referrer')
        if 'Content-Security-Policy' not in (extra or {}):
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' https:; style-src-attr 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self' https://chatgpt.com https://claude.ai")
        if location:
            self.send_header('Location', location)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get('Host') == HOST

    def do_GET(self):
        if not self.valid_host():
            return self.respond(403, {'error': 'Use the 127.0.0.1 address from the terminal.'})
        url = urlsplit(self.path)
        if url.path in BRAND_ASSETS:
            return self.respond(200, (ROOT / BRAND_ASSETS[url.path]).read_bytes(), 'image/png')
        asset = {'/': ('index.html', 'text/html'), '/workspace': ('index.html', 'text/html'),
                 '/welcome': ('landing.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/workspace.js': ('workspace.js','text/javascript'),
                 '/style.css': ('style.css', 'text/css'),
                 '/theme.js': ('theme.js', 'application/javascript'),
                 '/vendor/quill.js': ('vendor/quill.js', 'application/javascript'),
                 '/vendor/quill.snow.css': ('vendor/quill.snow.css', 'text/css'),
                 '/google-g.png': ('google-g.png', 'image/png')}.get(url.path)
        if asset:
            return self.respond(200, (ROOT / asset[0]).read_bytes(), asset[1] + '; charset=utf-8')
        if url.path == '/api/state':
            with workspace_lock():
                return self.respond(200, public(p.load()))
        if url.path == '/oauth/callback':
            with workspace_lock():
                state = p.load()
                params = parse_qs(url.query)
                reference, created, *mailbox_hint = state.get('oauth') or ('', 0)
                supplied = params.get('state', [''])[0]
                if not reference or not secrets.compare_digest(reference, supplied) or time.time() - created > 600:
                    return self.respond(400, {'error': 'Gmail connection request expired or does not match.'})
                state['oauth'] = ''
                try:
                    token = providers.exchange(code=params['code'][0], redirect_uri=REDIRECT, grant_type='authorization_code')
                    if not providers.gmail_send_granted(token.get('scope')) or not token.get('refresh_token'):
                        raise ValueError('Allow Gmail sending and offline access. Revoke older Gmail inbox access before reconnecting.')
                    sender = providers.verified_email(token['access_token'])
                    if mailbox_hint and mailbox_hint[0] and mailbox_hint[0] != sender.lower():
                        raise ValueError('Choose the same Gmail address to reconnect this mailbox.')
                    p.connect_mailbox(state, sender, dict(token, expires=time.time() + token['expires_in']))
                    state['notice'] = 'Gmail connected.'
                except ValueError as error:
                    state['notice'] = str(error)
                except (KeyError, RuntimeError):
                    state['notice'] = 'Gmail could not be connected. Check your OAuth setup and allow Gmail sending.'
                p.save(state)
            return self.respond(303, location='/')
        self.respond(404, {'error': 'Page not found.'})

    def booking_event(self):
        secret = os.getenv('BOOKING_WEBHOOK_SECRET')
        timestamp = self.headers.get('X-Booking-Timestamp', '')
        signature = self.headers.get('X-Booking-Signature', '')
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not secret or abs(time.time() - int(timestamp)) > 300 or not 0 < size <= 4096:
                return self.respond(403, {'error': 'Booking event could not be authenticated.'})
            body = self.rfile.read(size)
            expected = hmac.new(secret.encode(), timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return self.respond(403, {'error': 'Booking event could not be authenticated.'})
            data = json.loads(body)
            if not isinstance(data, dict) or data.get('event') != 'booking.confirmed':
                raise ValueError('Expected a booking.confirmed event.')
            email = fields(data, ('email',))['email'].lower()
            with workspace_lock():
                state = p.load()
                for prospect in state['prospects']:
                    if not prospect['demo'] and prospect['email'] == email:
                        p.apply_reply(prospect, 'Meeting booked', 'Confirmed by booking integration.')
                p.save(state)
            self.respond(200, {'received': True})
        except (ValueError, TypeError):
            self.respond(400, {'error': 'Invalid booking event.'})

    def do_POST(self):
        if self.valid_host() and self.path == '/webhooks/booking':
            return self.booking_event()
        if not self.valid_host() or self.headers.get('Origin') != ORIGIN or not secrets.compare_digest(
                self.headers.get('X-Sales-Token', ''), CSRF):
            return self.respond(403, {'error': 'Open this app directly and reload the page.'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            limit = 3 * 1024 * 1024 if self.path.startswith('/api/import/') else 640 * 1024 if self.path in {'/api/draft', '/api/queue'} else 128 * 1024 if self.path == '/api/test-send' else 65536
            if not 0 < size <= limit:
                raise ValueError('Invalid request size.')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError('Invalid request.')
            path = urlsplit(self.path).path
            if path == '/api/verify':
                with workspace_lock():
                    state = p.load()
                    verify_prospect_mailbox(state,data.get('id'))
                    p.save(state)
                    return self.respond(200,public(state))
            if path in ('/api/research', '/api/research/import'):
                import connector
                if path == '/api/research':
                    return self.respond(200, connector.leadengine_tool('preview_public_leads', {'count': 10}))
                return self.respond(200, connector.leadengine_tool('import_public_lead_drafts', data))
            if path in ('/api/import/columns', '/api/import/test', '/api/import/commit'):
                import lead_import
                table = lead_import.parse(data)
                if path.endswith('/columns'):
                    return self.respond(200, {'headers': table[0], 'example': next(filter(any, table[1:]))})
                with workspace_lock():
                    result = lead_import.process(p.load(), table, data, CSRF, path.endswith('/commit'))
                return self.respond(200, result)
            with workspace_lock():
                state = p.load()
                if path == '/api/sequence/preview':
                    prospect = next((row for row in state['prospects'] if row['id'] == data.get('id')), None)
                    if not prospect:
                        raise ValueError('Choose a prospect in this workspace.')
                    if prospect['status'] != 'Draft':
                        markup = prospect.get('html_bodies') or []
                        index = data.get('index', 0)
                        if type(index) is not int or not 0 <= index < len(markup):
                            raise ValueError('No formatted content is available for this step.')
                        fragment = p.clean_email_bodies([markup[index]], 1, allow_signature_images=True, inline_styles=True)[0]
                    else:
                        sample = dict(prospect, demo=True)
                        p.queue(state, sample, dict(data, followups=[], delays=[]), False, 0)
                        fragment = sample['html_bodies'][0]
                    return self.respond(200, {'html':providers.styled_email(fragment)})
                if path == '/api/data/delete-contacts':
                    if data.get('confirm') != 'DELETE CONTACTS':
                        raise ValueError('Confirm contact deletion first.')
                    workspace_data.delete_contacts(state,data.get('prospect_ids'))
                    p.save(state)
                    return self.respond(200,public(state))
                if path == '/api/lists/delete':
                    index = contact_lists.public(state)
                    identifier = data.get('id')
                    if data.get('revision') != index['revision'] or data.get('confirm') != 'DELETE LIST':
                        raise ValueError('Reload the list and confirm deletion.')
                    if not isinstance(identifier,str) or identifier not in contact_lists.lists(state):
                        raise ValueError('Choose an existing list.')
                    del contact_lists.lists(state)[identifier]
                    p.save(state)
                    return self.respond(200,public(state))
                if path in {'/api/lists/save','/api/lists/review'}:
                    if path.endswith('/review'):
                        contact_lists.review(state,data)
                    else:
                        contact_lists.save(state,data)
                    p.save(state)
                    return self.respond(200,public(state))
                if path == '/api/campaign/switch':
                    onboarding.switch(state,data)
                    p.save(state)
                    return self.respond(200,public(state))
                if path == '/api/onboarding':
                    onboarding.save(state,data)
                    p.save(state)
                    return self.respond(200,public(state))
                if path in {'/api/bouncer/save','/api/bouncer/remove','/api/reports/settings'}:
                    if path == '/api/bouncer/save':
                        key = mailbox_verifier.validate_bouncer_key(data.get('key'))
                        state['bouncer_connection'] = mail_transport.encrypt({'api_key':key})
                    elif path == '/api/bouncer/remove':
                        state.pop('bouncer_connection',None)
                    else:
                        if type(data.get('enabled')) is not bool or type(data.get('hour')) is not int:
                            raise ValueError('Choose whether to enable reports and enter an hour from 0 to 23.')
                        state['report_settings'] = {'enabled':data['enabled'],'hour':bounded(data,'hour',0,23)}
                    p.save(state)
                    return self.respond(200,public(state))
                if path == '/api/website':
                    return self.respond(200,onboarding.suggest(data.get('website')))
                if path in ('/api/mail/test','/api/mail/save'):
                    return self.respond(200, mail_transport.custom(state,data,path.endswith('/save')))
                if path == '/api/mail/microsoft':
                    email=data.get('email','')
                    if not isinstance(email,str) or not re.fullmatch(r'[^<>\s@]+@[^<>\s@]+\.[^<>\s@]+',email):
                        raise ValueError('Enter the Microsoft mailbox email.')
                    state['ms_email']=email.lower()
                    billing.require_mailbox(state,email.lower())
                    return self.respond(200,mail_transport.start(state,ORIGIN))
                if path in ('/api/billing/checkout','/api/billing/cancel','/api/billing/manage','/api/billing/status'):
                    return self.respond(200, payments.action(state,path,data))
                if path == '/api/google-client':
                    if google_ready():
                        raise ValueError('Google OAuth is already configured.')
                    web = data.get('web')
                    if not isinstance(web, dict):
                        raise ValueError('Choose a Google OAuth credentials file for a Web application.')
                    credentials = fields(web, ('client_id', 'client_secret'))
                    if not credentials['client_id'].endswith('.apps.googleusercontent.com'):
                        raise ValueError('This is not a Google OAuth client ID.')
                    redirects = web.get('redirect_uris', [])
                    if not isinstance(redirects, list) or REDIRECT not in redirects:
                        raise ValueError(f'Register {REDIRECT} as an authorized redirect URI and download the updated JSON.')
                    state['google_client'] = credentials
                    p.save(state)
                    os.environ.update(GOOGLE_CLIENT_ID=credentials['client_id'],
                                      GOOGLE_CLIENT_SECRET=credentials['client_secret'])
                    return self.respond(200, public(state))
                if path == '/api/connect':
                    if not google_ready():
                        raise ValueError('Configure Google OAuth credentials first.')
                    reference = secrets.token_urlsafe(32)
                    mailbox = data.get('mailbox', '')
                    if not isinstance(mailbox, str) or (mailbox and mailbox not in p.mailboxes(state)):
                        raise ValueError('Choose a mailbox in this workspace.')
                    state['oauth'] = [reference, time.time(), mailbox]
                    p.save(state)
                    query = dict(client_id=os.environ['GOOGLE_CLIENT_ID'], redirect_uri=REDIRECT,
                                           scope=' '.join([*providers.IDENTITY_SCOPES,*providers.SCOPES]), state=reference, access_type='offline',
                                           prompt='consent select_account', response_type='code')
                    if mailbox:
                        query['login_hint'] = mailbox
                    return self.respond(200, {'redirect': 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(query)})
                state['notice'] = ''
                change(state, path, data)
                p.save(state)
                self.respond(200, public(state))
        except (KeyError, ValueError, RuntimeError, TypeError) as error:
            self.respond(400, {'error': str(error)})


def scheduler():
    while True:
        time.sleep(30)
        with workspace_lock():
            state = p.load()
            try:
                p.tick(state, LIVE)
            except (ValueError, RuntimeError, KeyError) as error:
                state['notice'] = f'Inbox sync paused sending. {error}'
                p.save(state)


if __name__ == '__main__':
    stored_client = p.load().get('google_client')
    if stored_client and not google_ready():
        os.environ.update(GOOGLE_CLIENT_ID=stored_client['client_id'],
                          GOOGLE_CLIENT_SECRET=stored_client['client_secret'])
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    threading.Thread(target=scheduler, daemon=True).start()
    print(f'Sales Agent at {ORIGIN} ({"live authorization enabled" if LIVE else "draft/test mode"})', flush=True)
    server.serve_forever()

