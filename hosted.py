"""HTTPS reverse-proxy entry point for isolated Gmail workspaces."""
import hashlib
import html
import hmac
import json
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import mail_transport
import payments
import accounts
import app
import connector
import pipeline
import providers
import reports
import workspace_data

ROOT = Path(os.getenv('LOOP_DATA', '/data'))
SCOPES = ['openid', 'email', *providers.SCOPES]
AUTH = 'https://accounts.google.com/o/oauth2/v2/auth'
USERINFO = 'https://openidconnect.googleapis.com/v1/userinfo'
APPLE_REDIRECT = app.ORIGIN + '/oauth/apple/callback'
ATTEMPTS = []
AUTH_LOCK = threading.Lock()
WORKER_HEARTBEAT = time.monotonic()


def landing_page():
    page = (app.ROOT / 'landing.html').read_text(encoding='utf-8')
    checkout_url = os.getenv('PROSLOOP_RAZORPAY_TEST_CHECKOUT_URL', '').strip()
    if not re.fullmatch(r'https://(?:rzp\.io|rzp\.in)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+', checkout_url):
        return page.encode('utf-8')
    checkout = (
        f'<p><a class="landing-secondary" href="{html.escape(checkout_url, quote=True)}">'
        'Open Razorpay test checkout <span aria-hidden="true">↗</span></a></p>'
        '<p>Use Razorpay test payment details. Test payments do not activate a workspace.</p>'
    )
    return page.replace('<!-- razorpay-test-checkout -->', checkout, 1).encode('utf-8')


def auth_page(title, body, description=''):
    title = html.escape(title)
    intro = f'<p class="entry-description">{html.escape(description)}</p>' if description else ''
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><link rel="icon" type="image/png" href="/favicon.png"><link rel="apple-touch-icon" href="/brand/prosloop-mark.png">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="referrer" content="same-origin">'
            f'<title>{title} | ProsLoop</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css"></head>'
            '<body class="auth-entry"><div class="entry-shell"><div class="entry-left">'
            '<header class="entry-header"><a class="brand" href="/"><img class="brand-logo brand-logo-light" src="/brand/prosloop-light.png" alt="ProsLoop"><img class="brand-logo brand-logo-dark" src="/brand/prosloop-dark.png" alt="ProsLoop"></a>'
            '<a class="entry-home" href="/">← Home</a></header>'
            f'<main class="entry-content"><h1>{title}</h1>{intro}{body}</main>'
            '<footer class="entry-footer"><span>By PreciseFect</span><nav aria-label="Legal">'
            '<a href="/privacy">Privacy Policy</a><a href="/terms">Terms of Service</a></nav></footer></div>'
            '<aside class="entry-preview" aria-labelledby="entry-preview-title">'
            '<div class="entry-preview-copy"><h2 id="entry-preview-title">See where every lead stands.</h2>'
            '<p>Review your drafts, track replies, and see when a follow-up is due.</p></div>'
            '<div class="entry-board"><div class="entry-board-header"><strong>Live pipeline</strong><span>Example workspace</span></div>'
            '<ul class="entry-board-list">'
            '<li><span class="entry-initial">N</span><div><strong>Northstar Studio</strong><small>Sequence ready to review</small></div><span class="entry-stage">Draft</span></li>'
            '<li><span class="entry-initial entry-initial-green">F</span><div><strong>Fieldwork Labs</strong><small>First email sent</small></div><span class="entry-stage entry-stage-waiting">Waiting</span></li>'
            '<li><span class="entry-initial entry-initial-gold">C</span><div><strong>Cedar &amp; Co.</strong><small>Follow-ups paused</small></div><span class="entry-stage entry-stage-reply">Replied</span></li>'
            '</ul></div></aside></div></body></html>').encode()


def email_form(route, label, autocomplete, token=''):
    hidden = f'<input type="hidden" name="token" value="{html.escape(token, quote=True)}">' if token else ''
    password_hint = '<small id="password-hint">Use at least 12 characters.</small>' if autocomplete == 'new-password' else ''
    password_rules = ' minlength="12" aria-describedby="password-hint"' if password_hint else ''
    return (f'<form class="entry-form" method="post" action="{route}">{hidden}'
            '<label for="entry-email">Email</label>'
            '<input id="entry-email" name="email" type="email" autocomplete="email" maxlength="254" placeholder="you@company.com" required>'
            '<label for="entry-password">Password</label>'
            f'<input id="entry-password" name="password" type="password" autocomplete="{autocomplete}" maxlength="256"{password_rules} required>'
            f'{password_hint}<button type="submit">{label}<span aria-hidden="true">↗</span></button></form>')


def login_page(notice='', *, signup=False):
    status = f'<p class="entry-notice" role="status">{html.escape(notice)}</p>' if notice else ''
    providers = ''
    if app.google_ready():
        providers += ('<a class="entry-provider entry-google-provider" href="/login">'
                      '<img src="/google-g.png" width="20" height="20" alt="">Continue with Google</a>')
    if accounts.apple_ready():
        providers += '<a class="entry-provider" href="/login/apple">Continue with Apple</a>'
    email_ready = not signup or accounts.smtp_ready()
    body = status
    if providers:
        body += f'<div class="entry-providers">{providers}</div>'
        if email_ready:
            body += '<p class="entry-divider"><span>or use email</span></p>'
    if signup:
        if email_ready:
            body += email_form('/signup', 'Send verification email', 'new-password')
        else:
            body += '<p class="entry-notice">Email signup is currently unavailable.</p>'
        body += '<p class="entry-switch">Already have an account? <a href="/workspace">Sign in</a></p>'
        return auth_page('Create your account', body, 'Set up your ProsLoop workspace.')
    body += email_form('/login/email', 'Sign in', 'current-password')
    body += '<p class="entry-switch">New to ProsLoop? <a href="/signup">Create an account</a></p>'
    if app.google_ready():
        body += '<p class="entry-optional"><a href="/login?gmail=1">Sign in and connect Gmail</a></p>'
    return auth_page('Sign in to ProsLoop', body, 'Pick up where you left off in your workspace.')


def sign(value, expires):
    data = f'{value}.{expires}'
    signature = hmac.new(os.environ['LOOP_SESSION_KEY'].encode(), data.encode(), hashlib.sha256).hexdigest()
    return f'{data}.{signature}'


class Hosted(app.Handler):
    def cookie_value(self, name):
        try:
            value, expiry, _ = SimpleCookie(self.headers.get('Cookie', ''))[name].value.split('.')
            original = SimpleCookie(self.headers.get('Cookie', ''))[name].value
            if int(expiry) > time.time() and hmac.compare_digest(original, sign(value, int(expiry))):
                return value
        except (KeyError, ValueError):
            pass
        return ''

    def redirect(self, target, name, value, age, same_site="Lax"):
        cookie = f'{name}={sign(value, int(time.time()) + age)}; Secure; HttpOnly; SameSite={same_site}; Path=/; Max-Age={age}'
        self.send_response(303)
        self.send_header('Location', target)
        self.send_header('Set-Cookie', cookie)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def start_login(self, params, connect=False):
        if not app.google_ready():
            return self.respond(503, login_page('Google sign-in is being configured.'), 'text/html; charset=utf-8')
        current = self.cookie_value('__Host-loop-session') if connect else ''
        if connect and not re.fullmatch('[0-9a-f]{64}', current):
            return self.respond(401, login_page('Sign in before connecting Gmail.'), 'text/html; charset=utf-8')
        gmail = connect or params.get('gmail') == ['1']
        purpose = 'connect_' + current if connect else 'gmail' if gmail else 'signin'
        mailbox = params.get('mailbox', [''])[0] if connect else ''
        if mailbox and not re.fullmatch(r'[^\s@]+@[^\s@]+', mailbox):
            return self.respond(400, login_page('Choose a valid Gmail mailbox.'), 'text/html; charset=utf-8')
        if mailbox and len(mailbox) <= 254:
            purpose += ':' + mailbox.encode().hex()
        state = secrets.token_urlsafe(32)
        query = dict(client_id=os.environ['GOOGLE_CLIENT_ID'], redirect_uri=app.REDIRECT,
                     scope=' '.join(SCOPES if gmail else ['openid', 'email']), state=state, response_type='code',
                     prompt='consent select_account' if gmail else 'select_account')
        if gmail:
            query['access_type'] = 'offline'
        if mailbox and len(mailbox) <= 254:
            query['login_hint'] = mailbox
        self.redirect(AUTH + '?' + urlencode(query), '__Host-loop-oauth-' + state, purpose + '~' + state, 600)

    def callback(self, params):
        state = params.get('state', [''])[0]
        reference = self.cookie_value('__Host-loop-oauth-' + state) if re.fullmatch(r'[A-Za-z0-9_-]{43}', state) else ''
        purpose, _, expected = reference.partition('~')
        if not expected or not secrets.compare_digest(state, expected):
            return self.respond(400, login_page('The Google sign-in request expired. Try again.'), 'text/html; charset=utf-8')
        connect = purpose.startswith('connect_')
        purpose, _, mailbox_hint = purpose.partition(':')
        workspace = self.cookie_value('__Host-loop-session') if connect else ''
        if connect and (not re.fullmatch('[0-9a-f]{64}', workspace) or purpose != 'connect_' + workspace):
            return self.respond(400, login_page('Sign in again before connecting Gmail.'), 'text/html; charset=utf-8')
        try:
            token = providers.exchange(code=params['code'][0], redirect_uri=app.REDIRECT, grant_type='authorization_code')
            bearer = {'Authorization': 'Bearer ' + token['access_token']}
            _, identity = providers.request(USERINFO, headers=bearer)
            if identity.get('email_verified') is not True or not identity.get('sub'):
                raise ValueError('Google identity could not be verified.')
            if not connect:
                workspace = accounts.workspace('google', identity['sub'])
            gmail_granted = (purpose != 'signin' and set(providers.SCOPES).issubset(token.get('scope', '').split())
                             and bool(token.get('refresh_token')))
            if gmail_granted:
                sender = providers.gmail(token['access_token'], 'profile')['emailAddress']
                if identity['email'].lower() != sender.lower():
                    raise ValueError('Gmail identity could not be verified.')
                if mailbox_hint and bytes.fromhex(mailbox_hint).decode() != sender.lower():
                    return self.respond(400, login_page('Choose the same Gmail address to reconnect this mailbox.'), 'text/html; charset=utf-8')
            with app.workspace_lock(ROOT / (workspace + '.sqlite3')):
                context = pipeline.DATABASE.set(ROOT / (workspace + '.sqlite3'))
                try:
                    local = pipeline.load()
                    if not connect:
                        workspace_data.record_identity(local,'Google',identity['email'])
                    if gmail_granted:
                        pipeline.connect_mailbox(local, sender, dict(token, expires=time.time() + token['expires_in']))
                        local['notice'] = 'Gmail connected.'
                    elif purpose != 'signin':
                        local['notice'] = 'Gmail permissions were skipped. You can connect Gmail from onboarding.'
                    pipeline.save(local)
                finally:
                    pipeline.DATABASE.reset(context)
            self.redirect('/workspace#company', '__Host-loop-session', workspace, 86400 * 7)
        except (RuntimeError, ValueError, KeyError) as error:
            m=re.fullmatch(r'(oauth2|openidconnect|gmail)\.googleapis\.com returned HTTP ([1-5][0-9]{2})',str(error))
            print('Google sign-in:',*(m.groups() if m else ('callback','-')),flush=True)
            self.respond(400, login_page('Google sign-in could not be completed. Try again.'), 'text/html; charset=utf-8')

    def start_apple(self):
        if not accounts.apple_ready():
            return self.respond(503, login_page('Apple sign-in is being configured.'), 'text/html; charset=utf-8')
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        params = dict(client_id=os.environ['LOOP_APPLE_CLIENT_ID'], redirect_uri=APPLE_REDIRECT,
                      response_type='code', response_mode='form_post', scope='email', state=state, nonce=nonce)
        self.redirect('https://appleid.apple.com/auth/authorize?' + urlencode(params),
                      '__Host-loop-apple', state + '~' + nonce, 600, 'None')

    def form(self):
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= 16000 or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            raise ValueError('Invalid form submission.')
        return {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode()).items()}

    def finish_apple(self):
        try:
            fields = self.form()
            state, _, nonce = self.cookie_value('__Host-loop-apple').partition('~')
            if not nonce or not hmac.compare_digest(state, fields.get('state', '')):
                raise ValueError('The Apple sign-in request expired.')
            apple = accounts.apple_identity(fields['code'], nonce, APPLE_REDIRECT)
            identity = accounts.workspace('apple', apple['subject'])
            path = ROOT / (identity + '.sqlite3')
            with app.workspace_lock(path):
                context = pipeline.DATABASE.set(path)
                try:
                    state = pipeline.load()
                    workspace_data.record_identity(state,'Apple',apple['email'])
                    pipeline.save(state)
                finally:
                    pipeline.DATABASE.reset(context)
            self.redirect('/workspace#company', '__Host-loop-session', identity, 86400 * 7)
        except (ImportError, KeyError, OSError, RuntimeError, ValueError):
            self.respond(400, login_page('Apple sign-in could not be completed. Try again.'), 'text/html; charset=utf-8')

    def email_action(self):
        if self.headers.get('Origin') != app.ORIGIN:
            return self.respond(403, {'error': 'Open Loop directly and try again.'})
        try:
            with AUTH_LOCK:
                now = time.monotonic()
                ATTEMPTS[:] = [stamp for stamp in ATTEMPTS if now - stamp < 60]
                if len(ATTEMPTS) >= 60:
                    raise ValueError('Too many requests. Try again shortly.')
                ATTEMPTS.append(now)
            data = self.form()
            email, password = data.get('email', ''), data.get('password', '')
            identifier = accounts.workspace('email',accounts.email_address(email))
            if pipeline.deleted(ROOT / (identifier + '.sqlite3')):
                raise ValueError('This ProsLoop workspace was deleted.')
            if self.path == '/signup':
                accounts.signup(ROOT, email, password, app.ORIGIN)
                return self.respond(200, login_page('Check your inbox for a verification link. You can also sign in if your account is already verified.'), 'text/html; charset=utf-8')
            token = data.get('token', '') if self.path == '/verify-email' else ''
            if self.path == '/verify-email' and not re.fullmatch('[A-Za-z0-9_-]{43}', token):
                raise ValueError('The verification link is invalid.')
            workspace = accounts.authenticate(ROOT, email, password, token)
            self.redirect('/workspace#company', '__Host-loop-session', workspace, 86400 * 7)
        except ValueError as error:
            if self.path in {'/signup', '/login/email'}:
                return self.respond(400, login_page(str(error), signup=self.path == '/signup'), 'text/html; charset=utf-8')
            message = f'<p class="entry-notice" role="status">{html.escape(str(error))}</p><a href="/workspace">Return to sign-in</a>'
            self.respond(400, auth_page('Check your details', message), 'text/html; charset=utf-8')

    def private(self, handler):
        workspace = self.cookie_value('__Host-loop-session')
        if not re.fullmatch('[0-9a-f]{64}', workspace):
            return self.respond(401, {'error': 'Sign in with Gmail to open your workspace.'})
        path = ROOT / (workspace + '.sqlite3')
        if pipeline.deleted(path):
            return self.respond(410, {'error':'This ProsLoop workspace was deleted.'})
        context = pipeline.DATABASE.set(path)
        try:
            return handler()
        finally:
            pipeline.DATABASE.reset(context)

    def calendly_settings(self):
        path = pipeline.database_path()
        with app.workspace_lock():
            state = pipeline.load()
            settings = state.setdefault('calendly', {})
            if self.command == 'POST':
                settings.setdefault('signing_key', secrets.token_urlsafe(32))
                settings['enabled'] = True
                pipeline.save(state)
        return self.respond(200, {
            'enabled': bool(settings.get('enabled')), 'signing_key': settings.get('signing_key', ''),
            'url': f'{app.ORIGIN}/webhooks/calendly/{Path(path).stem}',
            'last_received': settings.get('last_received'),
        })

    def calendly_webhook(self, workspace):
        path = ROOT / (workspace + '.sqlite3')
        if not path.is_file():
            return self.respond(404, {'error': 'Booking integration unavailable.'})
        try:
            values = dict(part.strip().split('=', 1) for part in self.headers.get('Calendly-Webhook-Signature', '').split(','))
            timestamp, signature = values['t'], values['v1']
            size = int(self.headers.get('Content-Length', '0'))
            if abs(time.time() - int(timestamp)) > 300 or not 0 < size <= 65536:
                raise ValueError()
        except (KeyError, ValueError):
            return self.respond(403, {'error': 'Invalid Calendly signature.'})
        body = self.rfile.read(size)
        context = pipeline.DATABASE.set(path)
        try:
            with app.workspace_lock():
                state = pipeline.load()
                settings = state.get('calendly', {})
                key = settings.get('signing_key')
                if not settings.get('enabled') or not key:
                    return self.respond(404, {'error': 'Booking integration unavailable.'})
                expected = hmac.new(key.encode(), timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected, signature):
                    return self.respond(403, {'error': 'Invalid Calendly signature.'})
                event = json.loads(body)
                if event['event'] != 'invitee.created':
                    return self.respond(200, {'received': True})
                invitee = event['payload']
                email, event_id = invitee['email'].strip().lower(), invitee['uri']
                if not email or not isinstance(event_id, str) or not event_id.startswith('https://api.calendly.com/'):
                    raise ValueError()
                seen = settings.setdefault('seen', [])
                if event_id not in seen:
                    for prospect in state['prospects']:
                        if not prospect['demo'] and prospect['email'].lower() == email:
                            pipeline.apply_reply(prospect, 'Meeting booked', 'Confirmed by Calendly.')
                    settings['seen'] = (seen + [event_id])[-1000:]
                    settings['last_received'] = time.time()
                    pipeline.save(state)
            return self.respond(200, {'received': True})
        except (ValueError, TypeError, KeyError, AttributeError):
            return self.respond(400, {'error': 'Invalid Calendly event.'})
        finally:
            pipeline.DATABASE.reset(context)

    def do_GET(self):
        if not self.valid_host():
            return self.respond(403, {'error': 'Use the Loop domain.'})
        url = urlsplit(self.path)
        if url.path == '/.well-known/openai-apps-challenge':
            challenge = os.getenv('LOOP_OPENAI_DOMAIN_CHALLENGE', '')
            if re.fullmatch(r'[A-Za-z0-9_-]{43}', challenge):
                return self.respond(200, challenge.encode('ascii'), 'text/plain; charset=utf-8')
            return self.respond(404, {'error': 'Domain challenge is not configured.'})
        if url.path == '/healthz':
            ready = time.monotonic() - WORKER_HEARTBEAT < 180
            return self.respond(200 if ready else 503, {'ok': ready})
        if url.path == '/api/data/export':
            def download():
                with app.workspace_lock():
                    result = workspace_data.export(pipeline.load())
                return self.respond(200,result,extra={'Content-Disposition':'attachment; filename="prosloop-workspace.json"'})
            return self.private(download)
        if url.path in {'/api/admin/overview','/api/admin/users'}:
            identity = self.cookie_value('__Host-loop-session')
            if not workspace_data.is_admin(identity) or pipeline.deleted(ROOT / (identity + '.sqlite3')):
                return self.respond(403,{'error':'Administrator access required.'})
            if url.path.endswith('/overview'):
                return self.respond(200,workspace_data.aggregate(ROOT))
            params = parse_qs(url.query)
            try:
                page = int(params.get('page',['1'])[0])
                result = workspace_data.user_page(ROOT,page,params.get('query',[''])[0])
            except ValueError as error:
                return self.respond(400,{'error':str(error)})
            return self.respond(200,result)
        if url.path == '/api/calendly':
            return self.private(self.calendly_settings)
        params = parse_qs(url.query)
        if connector.Connector(self, ROOT).get(url.path, {k:v[0] for k,v in params.items()}):
            return
        if url.path == '/login':
            return self.start_login(params)
        if url.path == '/connect-gmail':
            return self.start_login(params, connect=True)
        if url.path == '/login/apple':
            return self.start_apple()
        if url.path == '/signup':
            return self.respond(200, login_page(signup=True), 'text/html; charset=utf-8')
        if url.path == '/verify-email':
            token = params.get('token', [''])[0]
            if not re.fullmatch('[A-Za-z0-9_-]{43}', token):
                return self.respond(400, login_page('The verification link is invalid.'), 'text/html; charset=utf-8')
            return self.respond(200, auth_page('Verify your email',
                                email_form('/verify-email', 'Verify email', 'current-password', token),
                                'Enter the email and password you used to sign up.'), 'text/html; charset=utf-8')
        if url.path == '/oauth/microsoft':
            def complete():
                with app.workspace_lock():
                    try:
                        mail_transport.finish(pipeline.load(),params,app.ORIGIN)
                        return self.respond(303,location='/workspace#company/mailboxes')
                    except (ValueError, KeyError, RuntimeError):
                        return self.respond(400,{'error':'Microsoft connection failed. Check mailbox address, OAuth consent and SMTP/IMAP access.'})
            return self.private(complete)
        if url.path == '/oauth/callback':
            return self.callback(params)
        if url.path == '/':
            return self.respond(200, landing_page(), 'text/html; charset=utf-8')
        if url.path in {'/privacy', '/terms'}:
            return self.respond(200, (app.ROOT / (url.path[1:] + '.html')).read_bytes(), 'text/html; charset=utf-8')
        if url.path == '/workspace':
            if not self.cookie_value('__Host-loop-session'):
                return self.respond(200, login_page(), 'text/html; charset=utf-8')
            return self.private(super().do_GET)
        if url.path in app.BRAND_ASSETS or url.path in {'/welcome', '/app.js', '/workspace.js', '/theme.js', '/style.css', '/google-g.png',
                        '/vendor/quill.js', '/vendor/quill.snow.css'}:
            return super().do_GET()
        return self.private(super().do_GET)

    def delete_workspace(self):
        if self.headers.get('Origin') != app.ORIGIN or not hmac.compare_digest(
                self.headers.get('X-Sales-Token',''),app.CSRF):
            return self.respond(403,{'error':'Open ProsLoop directly before deleting a workspace.'})
        try:
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size <= 200:
                raise ValueError('Confirm workspace deletion first.')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data,dict) or data.get('confirm') != 'DELETE WORKSPACE':
                raise ValueError('Confirm workspace deletion first.')
            with app.workspace_lock():
                state = pipeline.load()
                subscription = state.get('subscription',{})
                checkout_pending = any(not item.get('paid') and not item.get('closed') and
                                       item.get('created',0)+86400 > time.time()
                                       for item in state.get('checkout_orders',{}).values())
                if subscription.get('status') in {'active','pending','cancelling','halted'} or checkout_pending:
                    raise ValueError('Resolve the active subscription or pending checkout in Billing before deletion.')
                identity = Path(pipeline.database_path()).stem
                with connector.db(ROOT) as db:
                    db.execute('DELETE FROM grants WHERE workspace=?',(identity,))
                workspace_data.revoke_identity(ROOT,identity)
                pipeline.erase_workspace()
            return self.redirect('/', '__Host-loop-session', '', 0)
        except (ValueError,TypeError) as error:
            return self.respond(400,{'error':str(error)})

    def do_POST(self):
        if not self.valid_host():
            return self.respond(403, {'error': 'Use the Loop domain.'})
        if self.path == '/api/data/delete-workspace':
            return self.private(self.delete_workspace)
        if self.path == '/webhooks/razorpay':
            try:
                size = int(self.headers.get('Content-Length','0'))
                if not 0 < size <= 262144:
                    raise ValueError()
                payments.webhook(ROOT, self.rfile.read(size), self.headers, app.workspace_lock)
                return self.respond(200, {'ok':True})
            except (ValueError, TypeError, KeyError, AttributeError):
                return self.respond(400, {'error':'Invalid billing event.'})
            except RuntimeError:
                return self.respond(503, {'error':'Please retry this event.'})
        webhook = re.fullmatch(r'/webhooks/calendly/([0-9a-f]{64})', urlsplit(self.path).path)
        if webhook:
            return self.calendly_webhook(webhook[1])
        if self.path == '/api/calendly':
            if self.headers.get('Origin') != app.ORIGIN or not secrets.compare_digest(self.headers.get('X-Sales-Token', ''), app.CSRF):
                return self.respond(403, {'error': 'Open this app directly and reload the page.'})
            return self.private(self.calendly_settings)
        if connector.Connector(self, ROOT).post(urlsplit(self.path).path):
            return
        if self.path == '/oauth/apple/callback':
            return self.finish_apple()
        if self.path in {'/signup', '/login/email', '/verify-email'}:
            return self.email_action()
        if self.path == '/logout':
            origin = self.headers.get('Origin')
            # A native form under no-referrer can send an opaque Origin.
            same_origin_form = origin in (None, 'null') and self.headers.get('Sec-Fetch-Site') == 'same-origin'
            if origin == app.ORIGIN or same_origin_form:
                return self.redirect('/', '__Host-loop-session', '', 0)
            return self.respond(403, {'error': 'Open ProsLoop directly before signing out.'})
        if self.path in {'/api/connect', '/api/google-client', '/webhooks/booking'}:
            return self.respond(404, {'error': 'Route unavailable in hosted mode.'})
        return self.private(super().do_POST)


def run_workspace(path):
    lock = app.workspace_lock(path)
    if not lock.acquire(blocking=False):
        return False
    context = pipeline.DATABASE.set(path)
    try:
        if pipeline.deleted(path):
            return True
        state = pipeline.load()
        pipeline.tick(state, app.LIVE)
        if reports.capture(state,time.time()):
            pipeline.save(state)
        if app.LIVE:
            overdue = [p['due'] for p in state['prospects'] if not p['demo'] and p['status'] in pipeline.READY and p.get('due')]
            now = time.time()
            if overdue and now - min(overdue) > 900 and now - state.get('overdue_alert_at', 0) > 3600:
                print('ProsLoop scheduler: a workspace has outreach more than 15 minutes overdue.', flush=True)
                state['overdue_alert_at'] = now
                pipeline.save(state)
        return True
    finally:
        pipeline.DATABASE.reset(context)
        lock.release()


def worker():
    global WORKER_HEARTBEAT
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='prosloop-scheduler') as pool:
        pending = {}
        while True:
            completed = [path for path, future in pending.items() if future.done()]
            for path in completed:
                try:
                    processed = pending.pop(path).result()
                except Exception as error:
                    print(f'ProsLoop scheduler: workspace processing failed ({type(error).__name__}).', flush=True)
                else:
                    if processed:
                        WORKER_HEARTBEAT = time.monotonic()
            paths = [path for path in ROOT.glob('*.sqlite3') if re.fullmatch(r'[0-9a-f]{64}', path.stem)]
            if not paths:
                WORKER_HEARTBEAT = time.monotonic()
            for path in paths:
                if path not in pending:
                    pending[path] = pool.submit(run_workspace, path)
            time.sleep(30)


if __name__ == '__main__':
    if urlsplit(app.ORIGIN).scheme != 'https' or len(os.environ.get('LOOP_SESSION_KEY', '')) < 32:
        raise SystemExit('Set an HTTPS SALES_ORIGIN and a strong LOOP_SESSION_KEY.')
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    server = app.ThreadingHTTPServer(('0.0.0.0', app.PORT), Hosted)
    threading.Thread(target=worker, daemon=True).start()
    server.serve_forever()

