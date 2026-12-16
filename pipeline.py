"""Single-operator sales pipeline and durable scheduler."""
import json
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import make_msgid
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import providers
import email_styles
import billing
import mail_transport

DATABASE = ContextVar('database', default=None)


def database_path():
    return DATABASE.get() or os.getenv('SALES_DB', 'sales.sqlite3')


DAY = 86400
STOPS = {'Opted out', 'Rejected', 'Bounced', 'Cap reached', 'Meeting booked'}
READY = {'Queued', 'Waiting'}


def classify(text, bounce=False):
    if bounce:
        return 'Bounced'
    text = re.split(r'(?im)^\s*>|^On .+ wrote:|^-----Original Message-----|^From:', text, maxsplit=1)[0].lower()
    if re.search(r'unsubscribe|opt[ -]out|remove me|stop (emailing|contacting|sending)|do not (email|contact|send)|don.t (email|contact|send)|no (more|further) emails|take me off', text):
        return 'Opted out'
    if re.search(r'not interested|no thanks|no thank you|not a fit|please pass|we.ll pass|decline|not (?:moving|going) (?:forward|ahead)', text):
        return 'Rejected'
    if re.search(r'\b(?:haven.t|not|never|can.t|cannot)\b.{0,30}\bbooked\b|\bbooked (?:up|out|solid)\b', text):
        return 'Reply to review'
    if re.search(r'\b(?:i|we)(?:.ve| have)?\s+(?:just )?booked (?:a|the|my|our) (?:call|meeting|time|slot)\b|\b(?:meeting|call) (?:is )?(?:confirmed|booked)\b', text):
        return 'Meeting booked'
    return 'Reply to review'


def deleted(path=None):
    path = Path(path or database_path())
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_deleted'").fetchone())


def erase_workspace():
    with closing(sqlite3.connect(database_path(),timeout=10)) as db, db:
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS workspace_deleted (id INTEGER PRIMARY KEY)')
        for table in ('workspace','charges','meter'):
            db.execute('DROP TABLE IF EXISTS ' + table)


def load():
    if deleted():
        raise ValueError('This ProsLoop workspace was deleted.')
    with closing(sqlite3.connect(database_path())) as db:
        db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        row = db.execute('SELECT data FROM workspace WHERE id=1').fetchone()
    if row:
        state=json.loads(row[0])
        for item in [state,*state.get('mailboxes',{}).values()]:
            if item.get('tokens',{}).get('encrypted_gmail'):
                item['tokens']=mail_transport.decrypt(item['tokens']['encrypted_gmail'])
        return state
    return {
        'profile': {}, 'campaign': {'count': 5, 'geo': '', 'daily': 5, 'cap': 2},
        'prospects': [], 'tokens': {}, 'sender': '', 'oauth': '', 'notice': '', 'attempts': []}


def save(state, *, transaction=None):
    if os.getenv('LOOP_MAIL_KEY') or len(os.getenv('LOOP_SESSION_KEY',''))>=32:
        state={**state,'mailboxes':{k:dict(v) for k,v in mailboxes(state).items()}}
        for item in [state,*state['mailboxes'].values()]:
            if item.get('tokens') and not item['tokens'].get('sealed'):
                item['tokens']={'encrypted_gmail':mail_transport.encrypt(item['tokens'])}
    sql = 'INSERT OR REPLACE INTO workspace VALUES (1, ?)'
    params = (json.dumps(state),)
    if transaction is not None:
        if transaction.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_deleted'").fetchone():
            raise ValueError('This ProsLoop workspace was deleted.')
        transaction.execute(sql,params)
        return
    with closing(sqlite3.connect(database_path())) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_deleted'").fetchone():
            raise ValueError('This ProsLoop workspace was deleted.')
        db.execute(sql,params)


def mailboxes(state):
    if 'mailboxes' not in state:
        state['mailboxes'] = {}
        if state.get('sender') and state.get('tokens'):
            box = connect_mailbox(state, state['sender'], state['tokens'])
            box['daily'] = state['campaign']['daily']
    return state['mailboxes']


def connect_mailbox(state, email, tokens):
    boxes = mailboxes(state)
    key = email.lower()
    billing.require_mailbox(state,key)
    box = boxes.setdefault(key, dict(email=email, name='', signature='', signature_html='', daily=5, paused=False))
    if box.get('kind') and not tokens.get('sealed'):
        raise ValueError('Reconnect this account using the original provider.')
    box.update(tokens=tokens, error=False)
    box.pop('sync_issue', None)
    box.pop('removed', None)
    state['sender'] = state.get('sender') or email
    if key == state['sender'].lower():
        state['tokens'] = tokens
    return box


def signature_values(value):
    if not isinstance(value, str) or len(value.strip()) > 2000:
        raise ValueError('Use a text signature of up to 2,000 characters.')
    return value.strip()


def remove_mailbox(state, key):
    boxes = mailboxes(state)
    if not isinstance(key, str) or key not in boxes:
        raise ValueError('Choose a mailbox in this workspace.')
    box = boxes[key]
    if box.get('removed'):
        return
    # Keep the sender assignment on existing sequences. Reconnecting the
    # original mailbox still requires explicitly resuming its sending.
    box.update(tokens={}, paused=True, removed=True, error=False)
    box.pop('sync_issue', None)
    if state.get('sender', '').lower() == key:
        state.update(sender='', tokens={})


def sending_settings(state):
    accounts = [key for key, box in mailboxes(state).items() if not box.get('removed')]
    return state.get('sending', {'mode': 'single', 'accounts': accounts[:1]})


def selected_mailbox(state, assignments=()):
    boxes = mailboxes(state)
    selected = sending_settings(state)
    eligible = [key for key in selected['accounts'] if key in boxes and available_sender(state, key)]
    if not eligible:
        return ''
    if selected['mode'] == 'single':
        return eligible[0]
    usage = daily_usage(state, datetime.now(timezone.utc).date().isoformat())
    eligible = [key for key in eligible if usage.get(key, 0) < mailbox_daily(boxes[key])] or eligible
    assigned = {key: 0 for key in eligible}
    for prospect in state['prospects']:
        key = (prospect.get('approved_sender') or prospect.get('draft_sender', '')).lower()
        if key in assigned and not prospect.get('demo'):
            assigned[key] += 1
    for key in assignments:
        if key in assigned:
            assigned[key] += 1
    return min(eligible, key=lambda key: assigned[key] / mailbox_daily(boxes[key]))


def available_sender(state, key):
    box = mailboxes(state).get(key, {})
    return (bool(box.get('tokens')) and billing.mailbox_allowed(state, key)
            and not any(box.get(flag) for flag in ('paused', 'error', 'removed', 'sync_issue')))


def draft_sender(state, row, assignments=()):
    settings = sending_settings(state)
    if settings['mode'] == 'rotate':
        key = row.get('draft_sender')
        if key in settings['accounts'] and available_sender(state, key):
            return key
    return selected_mailbox(state, assignments)


def daily_usage(state, date):
    counts = {}
    for attempt in state['attempts']:
        if attempt[0] == date and not attempt[1]:
            key = attempt[2] if len(attempt) > 2 else state.get('sender', '').lower()
            counts[key] = counts.get(key, 0) + 1
    return counts


def demo_prospects(campaign, profile):
    return [dict(email=f'prospect{i}@example.invalid', name=['Avery', 'Jordan', 'Morgan', 'Riley', 'Taylor'][i % 5],
                 company=f'Sample Company {i}', role='Operations Director',
                 signal=f'Operates in {campaign["geo"]} and is evaluating {profile["market"]} workflows.',
                 source='', email_source='', demo=True) for i in range(1, campaign['count'] + 1)]


def email_key(value):
    return value.strip().casefold()


def suppression_fingerprint(key, address):
    return hmac.new(key.encode(),email_key(address).encode(),hashlib.sha256).hexdigest()


def suppressed(state,address):
    key = state.get('suppression_key')
    return bool(key and suppression_fingerprint(key,address) in state.get('suppressed_addresses',[]))


def keep_suppression(state,address):
    key = state.setdefault('suppression_key',secrets.token_hex(32))
    fingerprint = suppression_fingerprint(key,address)
    saved = state.setdefault('suppressed_addresses',[])
    if fingerprint not in saved:
        saved.append(fingerprint)


def add(state, prospects):
    existing = {email_key(p['email']) for p in state['prospects']}
    for p in prospects:
        p['email'] = email_key(p['email'])
        if not p['email'] or p['email'] in existing or suppressed(state,p['email']):
            continue
        existing.add(p['email'])
        p.update(campaign_id=state.get('campaign_id','main'),id=secrets.token_hex(8), status='Draft', due=None, sent=0, seen=[], reply='',
                 subject='', draft='', followup='', cap=None)
        p['subject'], p['draft'], p['followup'] = draft(p, state['profile'])
        if not p['demo'] and sending_settings(state)['mode'] == 'rotate':
            p['draft_sender'] = selected_mailbox(state)
        state['prospects'].append(p)


def draft(p, profile):
    company = profile['company']
    greeting = f'Hi {p["name"]},'
    detail = (f'Given your role as {p["role"]} at {p["company"]}, I thought this might be relevant.'
              if p['role'] else f'I thought this might be relevant to {p["company"]}.')
    if p['signal']:
        detail += f' I found this in my research on {p["company"]}: {p["signal"]}'
    footer = f'{company}\n{profile["website"]}\n\nIf you’d prefer I stop emailing, just reply and let me know.'
    booking = profile.get('booking')
    invitation = f'If it’s relevant, here’s my calendar: {booking}' if booking else 'Would a short conversation be useful?'
    next_step = f' You can pick a time here: {booking}' if booking else ''
    first = f'{greeting}\n\n{detail}\n\n{profile["profile"]}\n\n{invitation}\n\n{footer}'
    followup = f'{greeting}\n\nWould a short conversation about {profile["market"]} be useful for {p["company"]}?{next_step}\n\n{footer}'
    return f'A quick question for {p["company"]}', first, followup


def step_delays(data, count):
    delays = data.get('delays')
    if delays is None:
        return [3] * count
    if not isinstance(delays, list) or len(delays) != count or any(
            type(days) is not int or not 1 <= days <= 30 for days in delays):
        raise ValueError('Set each follow-up delay to 1–30 days.')
    return delays


def personalize(state, prospect, message, keep_signature=False):
    names = prospect['name'].split()
    fields = {'first_name': names[0] if names else '', 'full_name': prospect['name'],
              'company': prospect['company'], 'role': prospect.get('role'),
              'booking_link': state['profile'].get('booking')}

    def replace(match):
        if keep_signature and match[1].lower() == 'signature':
            return match[0]
        value = fields.get(match[1].lower())
        if not value:
            raise ValueError(f'Missing personalization value: {match[1]}.')
        return value

    return re.sub(r'\{\{\s*([a-z_]+)\s*\}\}', replace, message, flags=re.IGNORECASE)


def signature_image_values(image):
    if not isinstance(image, dict) or set(image) - {'url', 'alt'}:
        raise ValueError('Provide an image URL and optional alternative text.')
    url, alt = image.get('url', ''), image.get('alt', '')
    if not isinstance(url, str) or not isinstance(alt, str) or len(url) > 2048 or len(alt) > 160:
        raise ValueError('Use an HTTPS image URL and alternative text up to 160 characters.')
    if not url:
        return {}
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
        valid = (parts.scheme == 'https' and parts.username is None and parts.password is None
                 and parts.port in (443, None) and re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,63}', host)
                 and not host.endswith(('.localhost', '.local'))
                 and not any(ord(char) < 33 or ord(char) == 127 or char in '<>\\"' for char in url))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('Enter a public HTTPS image URL without credentials.')
    return {'url': url, 'alt': alt.strip()}


def signature_settings(mailbox, changes):
    text = signature_values(changes.get('signature', mailbox.get('signature', '')))
    html_body = changes.get('signature_html', mailbox.get('signature_html', ''))
    markup = clean_email_bodies([html_body], 1, inline_styles=True)[0]
    if not text and markup and 'signature_html' in changes and 'signature' not in changes:
        raise ValueError('Add a plain-text signature fallback with the HTML.')
    image = (signature_image_values(changes['signature_image']) if 'signature_image' in changes
             else mailbox.get('signature_image', {}))
    return {'signature':text, 'signature_html':markup if text else '', 'signature_image':image}


def signature_image_html(image):
    if not image:
        return ''
    url, alt = escape(image['url'], quote=True), escape(image['alt'], quote=True)
    return f'<img src="{url}" alt="{alt}" width="160" referrerpolicy="no-referrer">'


class EmailMarkup(HTMLParser):
    tags = {'p', 'br', 'strong', 'b', 'em', 'i', 'u', 's', 'a', 'ul', 'ol', 'li', 'blockquote', 'h2', 'h3', 'div', 'span', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th'}

    def __init__(self, render_text: Callable[[str], str], allow_signature_images=False):
        super().__init__()
        self.render_text = render_text
        self.allow_signature_images = allow_signature_images
        self.parts = []
        self.open_tags = []
        self.style_source = None
        self.ignored = None

    def handle_starttag(self, tag, attrs):
        if self.ignored or self.style_source is not None:
            return
        if tag in {'script','iframe','object','svg','template'}:
            self.ignored = tag
            return
        if tag == 'style':
            self.style_source = []
            return
        if tag == 'img' and self.allow_signature_images:
            attributes = dict(attrs)
            self.parts.append(signature_image_html(signature_image_values({
                'url':attributes.get('src') or '', 'alt':attributes.get('alt') or ''})))
            return
        if tag not in self.tags:
            return
        if tag == 'br':
            self.parts.append('<br>')
            return
        values = dict(attrs)
        attributes = ''
        for key in ('class', 'id'):
            value = values.get(key) or ''
            if value and len(value) <= 160 and re.fullmatch(r'[a-zA-Z0-9_ -]+', value):
                attributes += f' {key}="{escape(value, quote=True)}"'
        inline = email_styles.declaration_text(email_styles.declarations(values.get('style') or ''))
        if inline:
            attributes += f' style="{escape(inline, quote=True)}"'
        for key in ('colspan', 'rowspan'):
            value = values.get(key) or ''
            if tag in {'td','th'} and value.isascii() and value.isdigit() and 0 < int(value) <= 20:
                attributes += f' {key}="{int(value)}"'
        if tag == 'a':
            href = dict(attrs).get('href', '') or ''
            try:
                link = urlsplit(href)
                if (link.scheme in {'http', 'https'} and link.hostname) or (link.scheme == 'mailto' and link.path):
                    attributes += f' href="{escape(href, quote=True)}"'
            except ValueError:
                pass
        self.open_tags.append(tag)
        self.parts.append(f'<{tag}{attributes}>')

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
            return
        if self.style_source is not None:
            if tag == 'style':
                rules = email_styles.stylesheet(''.join(self.style_source))
                if rules:
                    self.parts.append(f'<style>{rules}</style>')
                self.style_source = None
            return
        if tag in self.open_tags:
            while self.open_tags:
                current = self.open_tags.pop()
                self.parts.append(f'</{current}>')
                if current == tag:
                    break

    def handle_data(self, data):
        if self.style_source is not None:
            self.style_source.append(data)
        elif not self.ignored:
            self.parts.append(escape(self.render_text(data), quote=False))

    def output(self):
        self.close()
        self.parts.extend(f'</{tag}>' for tag in reversed(self.open_tags))
        return ''.join(self.parts)


def clean_email_bodies(bodies, count, render_text=lambda value: value, *, allow_signature_images=False, inline_styles=False):
    if bodies is None:
        return None
    if not isinstance(bodies, list) or len(bodies) != count or any(
            not isinstance(body, str) or len(body) > 16000 for body in bodies):
        raise ValueError('Formatted email bodies must match the sequence and be at most 16,000 characters each.')
    result = []
    for body in bodies:
        parser = EmailMarkup(render_text, allow_signature_images)
        parser.feed(body)
        cleaned = parser.output()
        result.append(email_styles.inline(cleaned) if inline_styles else cleaned)
    return result


def signature_preferences(flags, count):
    if flags is None:
        return [True] * count
    if not isinstance(flags, list) or len(flags) != count or any(type(flag) is not bool for flag in flags):
        raise ValueError('Signature preferences must match the email steps.')
    return flags


def queue(state, p, data, live, now, *, sender_override=None):
    if p['status'] != 'Draft':
        raise ValueError('Only a draft can be authorized.')
    if not p['demo'] and suppressed(state,p['email']):
        raise ValueError('This address is suppressed.')
    if not p['demo'] and p.get('verification') != 'valid':
        raise ValueError('Verify mailbox deliverability before authorizing a real sequence.')
    sender_key = draft_sender(state, p) if sender_override is None else sender_override
    if not p['demo'] and not (live and sender_key):
        raise ValueError('Choose a connected Gmail mailbox and enable live mode before authorizing a real sequence.')
    if not p['demo'] and 'expected_sender' in data and data['expected_sender'] != sender_key:
        raise ValueError('The available sender changed. Refresh and review the sender before authorizing.')
    if not p['demo']:
        billing.require_mailbox(state,sender_key)
        billing.allowance(state,'emails')
    mailbox = mailboxes(state).get(sender_key, {})
    subject, first, followup = (str(data.get(key, '')).strip() for key in ('subject', 'draft', 'followup'))
    if not subject or '\n' in subject or '\r' in subject or not first or (state['campaign']['cap'] and not followup and data.get('followups') is None):
        raise ValueError('Enter a subject and both messages before authorizing the sequence.')
    followups = data.get('followups')
    if followups is not None:
        if not isinstance(followups, list) or len(followups) > state['campaign']['cap'] or any(
                not isinstance(item, str) or not item.strip() or len(item) > 8000 for item in followups):
            raise ValueError('Review the follow-up drafts and campaign cap.')
        followups = [item.strip() for item in followups]
    delays = step_delays(data, len(followups or []))
    signature_flags = signature_preferences(data.get('signature_enabled'), 1 + len(followups or []))
    signature = mailbox.get('signature', '')
    signature_html = mailbox.get('signature_html') or '<br>'.join(escape(line) for line in signature.splitlines())
    image_markup = signature_image_html(mailbox.get('signature_image'))
    if image_markup:
        signature_html += '<div>' + image_markup + '</div>'
    supplied_html = data.get('html_bodies')
    if supplied_html is None and image_markup and followups is not None and any(signature_flags):
        supplied_html = ['<p>' + escape(message).replace('\n', '<br>') + '</p>'
                         for message in [first, *followups]]
    token = re.compile(r'\{\{\s*signature\s*\}\}', re.I)

    def signed(text, enabled, formatted=False):
        block = signature_html if formatted else signature
        if token.search(text):
            inserted = False

            def replace(match):
                nonlocal inserted
                if inserted or not enabled:
                    return ''
                inserted = True
                if formatted and not match[1] and image_markup:
                    # Keep the logo block outside an inline placeholder.
                    return '<br>'.join(escape(line) for line in signature.splitlines())
                return block

            pattern = r'(<p>\s*\{\{\s*signature\s*\}\}\s*</p>)|\{\{\s*signature\s*\}\}' if formatted else token
            rendered = re.sub(pattern,replace,text,flags=re.I if formatted else 0)
            if formatted and inserted and image_markup and image_markup not in rendered:
                rendered += '<div>' + image_markup + '</div>'
            return rendered
        if enabled and block:
            if formatted and text.rstrip().endswith(block):
                return text
            if not formatted and (text.strip() == block.strip() or text.rstrip().endswith('\n' + block.strip())):
                return text
            return text + ('<br><br>' if formatted else '\n\n') + block
        return text

    if data.get('delays') is not None:
        subject = personalize(state, p, subject)
        first = signed(personalize(state, p, first, keep_signature=True), signature_flags[0])
        followups = [signed(personalize(state, p, message, keep_signature=True), signature_flags[index])
                     for index, message in enumerate(followups or [], 1)]
        followup = followups[0] if followups else ''
    else:
        first = signed(first, signature_flags[0])
        if followups is None:
            followup = signed(followup, True) if followup else ''
        else:
            followups = [signed(message, signature_flags[index]) for index, message in enumerate(followups, 1)]
    if len(subject) > 200 or '\n' in subject or '\r' in subject or any(
            len(message) > 10000 for message in [first, followup, *(followups or [])]):
        raise ValueError('The personalized subject or message exceeds the allowed length.')
    html_bodies = clean_email_bodies(supplied_html, 1 + len(followups or []),
                                   lambda text: personalize(state, p, text, keep_signature=True), inline_styles=True)
    if html_bodies:
        html_bodies = [signed(message, enabled, True) for message, enabled in zip(html_bodies, signature_flags)]
    if not p['demo'] and not campaign_allowed(state,state.get('campaign_id','main')):
        raise ValueError('This campaign is paused by your plan.')
    p.update(campaign_id=state.get('campaign_id','main'),status='Queued', due=now, followups=followups, subject=subject, draft=first, followup=followup,
             cap=state['campaign']['cap'] if followups is None else len(followups), approved_sender=mailbox.get('email', ''),
             approved_name=mailbox.get('name', ''),
             followup_delays=delays, html_bodies=html_bodies)


def apply_reply(p, category, text=''):
    permanently_suppressed = {'Opted out', 'Rejected', 'Bounced'}
    if p['status'] in permanently_suppressed:
        return
    if p['status'] in STOPS and category not in permanently_suppressed | {'Meeting booked'}:
        return
    p.update(status=category, due=None, reply=text[:2000])


def get_token(state, mailbox):
    if 'sealed' in mailbox['tokens']:
        return mail_transport.token(state,mailbox)
    token = mailbox['tokens']
    if token.get('expires', 0) <= time.time() + 60:
        if not token.get('refresh_token'):
            raise providers.ProviderError('oauth2.googleapis.com', 400, 'invalid_grant')
        refreshed = providers.exchange(refresh_token=token['refresh_token'], grant_type='refresh_token')
        token.update(refreshed, expires=time.time() + refreshed['expires_in'])
        save(state)
    return token['access_token']


def send_test(state, prospect, data):
    key = data.get('mailbox')
    box = mailboxes(state).get(key) if isinstance(key, str) else None
    if not box or not box.get('tokens') or box.get('paused'):
        raise ValueError('Choose an available connected mailbox for this test.')
    billing.require_mailbox(state,key)
    sample = dict(prospect, demo=True, status='Draft')
    now = time.time()
    queue(state, sample, dict(data, followups=[], delays=[]), False, now, sender_override=key)
    date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    usage = state.get('test_sends', {})
    counts = usage.get('counts', {}) if usage.get('date') == date else {}
    if counts.get(key, 0) >= 5:
        raise ValueError('This mailbox has reached its limit of five test emails today.')
    token = get_token(state, box)
    counts[key] = counts.get(key, 0) + 1
    message_id = make_msgid(domain='sales-agent.local')
    billing.spend(state,'emails',key='test:' + message_id)
    state['test_sends'] = {'date': date, 'counts': counts}
    save(state)
    try:
        providers.send(token, box['email'], {'email':box['email']}, '[Test] ' + sample['subject'][:193],
                       sample['draft'], message_id, sender_name=box['name'],
                       html_body=(sample.get('html_bodies') or [None])[0])
    except (RuntimeError, KeyError, ValueError) as error:
        raise ValueError('The mailbox did not confirm the test. Check the mailbox before trying again.') from error
    state['notice'] = f'Test sent to {box["email"]}.'


def campaign_for(state,prospect):
    key=prospect.get('campaign_id','main')
    if key==state.get('campaign_id','main'):
        return state['campaign']
    return state['campaign_slots'][key]['campaign']


def complete_send(state, prospect, message_id, sent_at, thread=None):
    if thread:
        prospect['thread'] = thread
    if not prospect['sent']:
        prospect.update(first_message=message_id, first_sent=sent_at)
    delays = prospect.get('followup_delays') or []
    delay = delays[prospect['sent']] if prospect['sent'] < len(delays) else 3
    prospect.update(last_message=message_id, sent=prospect['sent'] + 1, status='Waiting', due=sent_at + delay * DAY)
    prospect.pop('pending_send', None)
    if not prospect['demo']:
        box = mailboxes(state).get(prospect.get('approved_sender','').lower())
        if box is not None:
            accepted = box.get('health_accepted',0) + 1
            box['health_accepted'] = accepted
            if accepted % 100 == 0:
                rows = [p for p in state['prospects'] if p.get('approved_sender','').lower() == prospect['approved_sender'].lower()]
                unresolved = sum(p['status']=='Delivery needs review' for p in rows)
                bounces = sum(p['status']=='Bounced' for p in rows)
                issue = box.get('sync_issue') or ''
                box['health_check'] = {'at':sent_at,'accepted':accepted,'uncertain':unresolved,'bounced':bounces,
                                       'sync_issue':issue,'status':'Needs attention' if unresolved or bounces or issue else 'No alerts'}
    for event in reversed(prospect.get('send_events',[])):
        if event['id'] == message_id:
            event.update(outcome='accepted',accepted_at=sent_at,provider_id=thread)
            break
    if prospect['sent'] - 1 >= min(prospect['cap'], campaign_for(state,prospect)['cap']):
        apply_reply(prospect, 'Cap reached')
    save(state)


def reconcile_send(state, prospect, retry=False):
    pending = prospect.get('pending_send')
    if prospect['status'] != 'Delivery needs review' or not pending:
        raise ValueError('No pending message ID is available for this lead.')
    box = mailboxes(state).get(prospect['approved_sender'].lower())
    if not box or not box.get('tokens'):
        raise ValueError('Reconnect the original sending mailbox before checking delivery.')
    now = time.time()
    if retry:
        raise ValueError('ProsLoop cannot retry an uncertain delivery. Confirm the outcome with your mailbox provider.')
    token = get_token(state, box)
    if isinstance(token,dict):
        raise ValueError('Delivery is uncertain. Check your SMTP logs manually. Automatic retry is disabled to avoid duplicates.')
    match = providers.find_sent_message(token, pending['id'], box['email'], prospect['email'])
    if match:
        sent_at = int(match.get('internalDate') or pending['at'] * 1000) / 1000
        complete_send(state, prospect, pending['id'], sent_at, match['threadId'])
        prospect['reply'] = ''
        state['notice'] = 'Original email found in Gmail. Delivery recorded without resending.'
    else:
        pending.setdefault('not_found_at', now)
        state['notice'] = 'The original email was not found in Gmail. Sending remains paused for this lead.'


def sync(state, token, sender):
    if isinstance(token,dict):
        return mail_transport.sync(state,token,sender)
    for p in state['prospects']:
        if (not p.get('thread') or p.get('approved_sender', '').lower() != sender.lower()
                or p['status'] in {'Opted out', 'Rejected', 'Bounced'}):
            continue
        for message_id, reply, bounce in providers.replies(token, p, sender):
            apply_reply(p, classify(reply, bounce), reply)
            p['seen'].append(message_id)
            save(state)
        if p['status'] in READY | {'Reply to review', 'Cap reached', 'Meeting booked'} and time.time() - p['first_sent'] < 30 * DAY:
            # Delivery failures and fresh replies can sometimes arrive outside the original thread.
            recipient = p['email']
            query = (f'{{from:({recipient}) from:mailer-daemon from:postmaster}} '
                     f'after:{int(p["first_sent"])}')
            from urllib.parse import urlencode
            page = ''
            while True:
                results = providers.gmail(token, 'messages?' + urlencode({'q': query, 'pageToken': page}))
                for result in results.get('messages', []):
                    if result['id'] in p['seen'] or result['threadId'] == p['thread']:
                        continue
                    msg = providers.gmail(token, 'messages/' + result['id'] + '?format=full')
                    payload = msg.get('payload', {})
                    h = providers.headers(msg)
                    reply = providers.body_text(payload) or msg.get('snippet', '')
                    bounce = bool(re.search(r'mailer-daemon|postmaster', h.get('from', ''), re.I))
                    if not bounce or recipient in (reply + ' ' + msg.get('snippet', '')).lower():
                        apply_reply(p, classify(reply, bounce), reply)
                    p['seen'].append(result['id'])
                    save(state)
                page = results.get('nextPageToken')
                if not page:
                    break


def campaign_allowed(state, key):
    slots = list(state.get('campaign_slots',{'main':{}}))
    return key in slots[:billing.PLANS[billing.plan_name(state)]['campaigns']]


MAILBOX_GAP = 300
MANAGED_DAILY = 25


def mailbox_daily(box):
    return MANAGED_DAILY if box.get('limit_mode') == 'managed' else box['daily']


def next_mailbox_attempt(box):
    return box.get('last_attempt_at', 0) + MAILBOX_GAP


def within_sending_hours(state, campaign, now):
    from zoneinfo import ZoneInfo
    timezone_name = state.get('onboarding', {}).get('timezone', 'UTC')
    hour = datetime.fromtimestamp(now, ZoneInfo(timezone_name)).hour
    return campaign.get('start_hour', 0) <= hour < campaign.get('end_hour', 24)


def permitted_day(state,now):
    from zoneinfo import ZoneInfo
    settings=state.get('onboarding',{})
    return datetime.fromtimestamp(now,ZoneInfo(settings.get('timezone','UTC'))).weekday() in settings.get('days',list(range(7)))


def campaign_attempts(state, date, campaign_id, demo=False):
    # Older daily entries lack a campaign ID. Count them conservatively until reset.
    return sum(attempt[0] == date and attempt[1] == demo
               and (len(attempt) < 4 or attempt[3] == campaign_id)
               for attempt in state['attempts'])


def reserve_send(state, prospect, key, campaign_id, now, message_id):
    date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    if prospect['demo']:
        state['attempts'].append([date, True, key, campaign_id])
        prospect.update(status='Delivery needs review', due=None)
        save(state)
        return True
    with billing.ledger() as db:
        data = db.execute('SELECT data FROM workspace WHERE id=1').fetchone()
        saved = json.loads(data[0]) if data else {}
        current = next((row for row in saved.get('prospects',[]) if row['id']==prospect['id']),None)
        if (not current or current['status'] not in READY or current['sent'] != prospect['sent']
                or current.get('approved_sender') != prospect.get('approved_sender')
                or [a for a in saved.get('attempts',[]) if a[0] == date] != state['attempts']):
            return False
        box = mailboxes(state)[key]
        if now < next_mailbox_attempt(box):
            return False
        billing.charge(state,'emails',db,'send:' + message_id)
        box['last_attempt_at'] = now
        state['attempts'].append([date,False,key,campaign_id])
        event = {'id':message_id,'at':now,'step':prospect['sent'],'sender':key,
                 'campaign_id':campaign_id,'outcome':'uncertain'}
        prospect.update(status='Delivery needs review',due=None,pending_send=event)
        prospect.setdefault('send_events',[]).append(event)
        save(state,transaction=db)
        return True


def sending_blocker(state, prospect, live, counts, attempts, credits, now):
    if prospect['status'] not in READY:
        return ''
    campaign = campaign_for(state, prospect)
    due = prospect.get('due')
    if not prospect['demo']:
        if not live:
            return 'Live sending is disabled'
        if not campaign_allowed(state, prospect.get('campaign_id', 'main')):
            return 'Campaign paused by your plan'
        key = prospect.get('approved_sender', '').lower()
        box = mailboxes(state).get(key, {})
        if not box.get('tokens') or box.get('sync_issue') == 'reauthorize':
            return 'Reconnect sending mailbox'
        if box.get('sync_issue') == 'configuration':
            return 'Mailbox authorization setup needs attention'
        if box.get('error'):
            return 'Inbox sync delayed · retrying automatically'
        if box.get('paused'):
            return 'Sending mailbox paused'
        if not billing.mailbox_allowed(state, key):
            return 'Sending mailbox exceeds plan limit'
        if credits == 0:
            return 'Monthly sending allowance reached'
        if not permitted_day(state, now):
            return 'Outside scheduled sending days'
        if not within_sending_hours(state,campaign,now):
            return 'Outside campaign sending hours'
        if (due or 0) <= now < next_mailbox_attempt(box):
            return 'Waiting for mailbox spacing'
        if due and due <= now and counts.get(key, 0) >= min(mailbox_daily(box), prospect.get('approved_mailbox_daily') or mailbox_daily(box)):
            return 'Daily mailbox limit reached · resets at 00:00 UTC'
    if due and due > now:
        return ''
    if attempts >= min(campaign['daily'], prospect.get('approved_daily', campaign['daily'])):
        return 'Daily campaign limit reached · resets at 00:00 UTC'
    return 'Waiting for the next scheduler check'


BLOCK_CODES = {
    'Live sending is disabled':'LIVE_DISABLED',
    'Campaign paused by your plan':'CAMPAIGN_PAUSED',
    'Reconnect sending mailbox':'MAILBOX_DISCONNECTED',
    'Mailbox authorization setup needs attention':'MAILBOX_AUTH_CONFIGURATION',
    'Inbox sync delayed · retrying automatically':'MAILBOX_SYNC_DELAYED',
    'Sending mailbox paused':'MAILBOX_PAUSED',
    'Sending mailbox exceeds plan limit':'MAILBOX_PLAN_LIMIT',
    'Monthly sending allowance reached':'MONTHLY_ALLOWANCE_REACHED',
    'Outside scheduled sending days':'OUTSIDE_SENDING_DAYS',
    'Outside campaign sending hours':'OUTSIDE_SENDING_HOURS',
    'Waiting for mailbox spacing':'MAILBOX_PACING',
    'Daily mailbox limit reached · resets at 00:00 UTC':'MAILBOX_DAILY_LIMIT_REACHED',
    'Daily campaign limit reached · resets at 00:00 UTC':'CAMPAIGN_DAILY_LIMIT_REACHED',
    'Waiting for the next scheduler check':'AWAITING_WORKER',
}


def next_sending_day(state, start, campaign):
    # Hourly increments handle local day changes across fractional offsets and DST.
    def allowed(at):
        return permitted_day(state,at) and within_sending_hours(state,campaign,at)

    if allowed(start):
        return start
    end = start + 8 * DAY
    low, high = start, start + 3600
    while high <= end and not allowed(high):
        low, high = high, high + 3600
    if high > end:
        return None
    low, high = int(low), int(high)
    while high - low > 1:
        midpoint = (high + low) // 2
        if allowed(midpoint):
            high = midpoint
        else:
            low = midpoint
    return high


def queue_details(state, row, live, counts, credits, now):
    date = datetime.fromtimestamp(now,timezone.utc).date().isoformat()
    attempts = campaign_attempts(state,date,row.get('campaign_id','main'),row['demo'])
    reason = sending_blocker(state,row,live,counts,attempts,credits,now)
    code = BLOCK_CODES.get(reason,'SCHEDULED')
    due = row.get('due')
    campaign = campaign_for(state,row)
    next_at = due
    if code in {'MAILBOX_DAILY_LIMIT_REACHED','CAMPAIGN_DAILY_LIMIT_REACHED'}:
        next_at = next_sending_day(state,(int(now)//DAY+1)*DAY,campaign)
    elif code in {'OUTSIDE_SENDING_DAYS','OUTSIDE_SENDING_HOURS'}:
        next_at = next_sending_day(state,max(now,due or 0),campaign)
    elif code == 'MAILBOX_PACING':
        next_at = next_sending_day(state,next_mailbox_attempt(mailboxes(state)[row['approved_sender'].lower()]),campaign)
    elif code not in {'SCHEDULED','AWAITING_WORKER'}:
        next_at = None
    return {'id':row['id'],'status':row['status'],'sender':row.get('approved_sender',''),
            'step':row['sent'],'due':due,'next_eligible_at':next_at,'blocker':code,'reason':reason}


def tick(state, live=False, now=None):
    now = time.time() if now is None else now
    boxes = mailboxes(state)
    tokens = {}
    active = {p.get('approved_sender', '').lower() for p in state['prospects']
              if p.get('thread') or (live and not p['demo'] and p['status'] in READY)}
    for key in active & boxes.keys():
        box = boxes[key]
        if not box.get('tokens') or box.get('sync_issue') == 'reauthorize':
            continue
        try:
            token = get_token(state, box)
            sync(state, token, box['email'])
            box['last_sync'] = time.time()
            if box.get('error'):
                box['error'] = False
                box.pop('sync_issue', None)
                save(state)
            if not box.get('paused') and billing.mailbox_allowed(state,key):
                tokens[key] = token
        except (RuntimeError, ValueError, KeyError) as error:
            issue = 'delayed'
            if isinstance(error, providers.ProviderError):
                if error.code == 'invalid_grant':
                    issue = 'reauthorize'
                elif error.code in {'invalid_client', 'unauthorized_client'}:
                    issue = 'configuration'
                elif error.host == 'gmail.googleapis.com' and error.status == 401:
                    box['tokens']['expires'] = 0
            box.update(error=True, sync_issue=issue)
            save(state)
    date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    state['attempts'] = [a for a in state['attempts'] if a[0] == date]
    counts = daily_usage(state, date)
    for p in state['prospects']:
        if p['status'] not in READY:
            continue
        campaign_id=p.get('campaign_id','main')
        campaign=campaign_for(state,p)
        if not p['demo'] and not campaign_allowed(state,campaign_id):
            continue
        if p['sent'] and p['sent'] - 1 >= min(p['cap'], campaign['cap']):
            apply_reply(p, 'Cap reached')
            save(state)
            continue
        key = p.get('approved_sender', '').lower()
        if not p['demo'] and (not permitted_day(state,now) or not within_sending_hours(state,campaign,now)):
            continue
        if p['due'] > now or (not p['demo'] and not (live and key in tokens)):
            continue
        limit = min(campaign['daily'], p.get('approved_daily', campaign['daily']))
        if campaign_attempts(state,date,campaign_id,p['demo']) >= limit:
            continue
        if not p['demo']:
            if now < next_mailbox_attempt(boxes[key]):
                continue
            effective_daily = mailbox_daily(boxes[key])
            mailbox_limit = min(effective_daily, p.get('approved_mailbox_daily') or effective_daily)
            if counts.get(key, 0) >= mailbox_limit:
                continue
        message_id = make_msgid(domain='sales-agent.local')
        try:
            if not reserve_send(state,p,key,campaign_id,now,message_id):
                return
        except ValueError:
            state['notice'] = 'Monthly sending allowance reached. Reply tracking remains active.'
            break
        if not p['demo']:
            counts[key] = counts.get(key, 0) + 1
        thread = None
        if not p['demo']:
            try:
                html_bodies = p.get('html_bodies')
                formatting = {'html_body': html_bodies[p['sent']]} if html_bodies else {}
                if p.get('approved_name'):
                    formatting['sender_name'] = p['approved_name']
                result = providers.send(tokens[key], boxes[key]['email'], p, p['subject'],
                                        (p['followups'][p['sent'] - 1] if p.get('followups') is not None else p['followup'])
                                        if p['sent'] else p['draft'], message_id, **formatting)
                thread = result['threadId']
            except (RuntimeError, ValueError, KeyError) as error:
                p['pending_send']['error_category'] = type(error).__name__
                p['reply'] = 'The provider did not confirm acceptance. Check delivery before retrying.'
                save(state)
                continue
        complete_send(state, p, message_id, time.time(), thread)
    state['scheduler_at'] = time.time()
    save(state)
