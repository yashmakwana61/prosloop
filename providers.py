"""Provider adapters. Uses only Python's standard library."""
import base64
import html
import json
import os
import re
import time
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

GMAIL = 'https://gmail.googleapis.com/gmail/v1/users/me/'
TOKEN = 'https://oauth2.googleapis.com/token'
SCOPES = ['https://www.googleapis.com/auth/gmail.' + name for name in ('readonly', 'send')]


class ProviderError(RuntimeError):
    def __init__(self, host, status, code=None):
        super().__init__(f'{host} returned HTTP {status}')
        self.host = host
        self.status = status
        self.code = code


def request(url, data=None, headers=None, form=False, timeout=24):
    headers = dict(headers or {})
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        data = (urlencode(data) if form else json.dumps(data)).encode()
    try:
        with urlopen(Request(url, data, headers), timeout=timeout) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        host = urlsplit(url).hostname
        code = None
        if host == 'oauth2.googleapis.com':
            try:
                value = json.loads(error.read(4096)).get('error')
                if value in ('invalid_grant', 'invalid_client', 'unauthorized_client'):
                    code = value
            except (OSError, ValueError, AttributeError):
                pass
        raise ProviderError(host, error.code, code) from None
    except (OSError, ValueError):
        raise RuntimeError(f'{urlsplit(url).hostname} did not return a usable response') from None


def domain(url):
    return (urlsplit(url).hostname or '').lower().removeprefix('www.')


def plain(s):
    return html.unescape(re.sub(r'<[^>]+>', '', s or '')).strip()


def verify_email(email):
    key = os.getenv('HUNTER_API_KEY')
    if not key:
        raise ValueError('Set HUNTER_API_KEY to verify mailbox deliverability.')
    url = 'https://api.hunter.io/v2/email-verifier?' + urlencode({'email': email, 'api_key': key})
    try:
        status, result = request(url)
        if status == 202:
            time.sleep(2)
            status, result = request(url)
        return result.get('data', {}).get('status', 'unknown') if status == 200 else 'unknown'
    except RuntimeError as error:
        if str(error).endswith('HTTP 451'):
            return 'opted_out'
        if str(error).endswith('HTTP 222'):
            return 'unknown'
        raise


TARGET_FIELDS = {'industry': 'Industries', 'company_size': 'Company size',
                 'roles': 'Buyer titles', 'keywords': 'Buying signals or keywords'}


def research(profile, campaign, existing, charge=None, check=None):
    brave, hunter = os.getenv('BRAVE_API_KEY'), os.getenv('HUNTER_API_KEY')
    if not hunter:
        raise ValueError('Set HUNTER_API_KEY to run real research.')
    query = f'{profile["market"]} companies in {campaign["geo"]}'
    for key in ('industry', 'company_size', 'keywords'):
        if campaign.get(key):
            query += f' {TARGET_FIELDS[key]}: {campaign[key]}'
    roles = [re.compile(r'(?<!\w)' + re.escape(role.strip().casefold()) + r'(?!\w)')
             for role in campaign.get('roles', '').split(',') if role.strip()]
    if brave:
        _, payload = request('https://api.search.brave.com/res/v1/web/search?' +
                             urlencode({'q': query + ' official website', 'count': 20}),
                             headers={'X-Subscription-Token': brave})
        results = payload.get('web', {}).get('results', [])
    else:
        _, payload = request('https://api.hunter.io/v2/discover?' + urlencode({'api_key': hunter}),
                             {'query': query, 'limit': 20})
        results = [{'url':'https://' + item['domain'], 'description':''} for item in payload.get('data', [])
                   if isinstance(item.get('domain'), str)]
    seen = {domain(profile['website'])}
    found = []
    lookups = 0
    for result in results:
        site = domain(result['url'])
        if not site or site in seen:
            continue
        seen.add(site)
        if charge:
            if lookups >= campaign['count']:
                break
            charge()
            lookups += 1
        _, payload = request('https://api.hunter.io/v2/domain-search?' + urlencode({
            'domain': site, 'api_key': hunter, 'limit': 5, 'type': 'personal',
            'required_field': 'full_name,position',
            **({} if roles else {'seniority': 'executive,senior'})}))
        company = payload.get('data', {})
        for contact in company.get('emails', []):
            title = contact.get('position') or ''
            if roles and not any(role.search(title.casefold()) for role in roles):
                continue
            email = (contact.get('value') or '').lower()
            sources = [s['uri'] for s in contact.get('sources', []) if s.get('uri')]
            if not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', email) or email in existing or not sources:
                continue
            verification = (check or verify_email)(email)
            if verification == 'valid':
                name = ' '.join(filter(None, (contact.get('first_name'), contact.get('last_name')))) or email.split('@')[0]
                found.append(dict(email=email, name=name, company=company.get('organization') or site,
                                  role=contact['position'], signal=plain(result.get('description'))[:240],
                                  source=result['url'], email_source=sources[0], demo=False, verification='valid'))
                existing.add(email)
            if charge or verification == 'valid':
                break
        if len(found) >= campaign['count']:
            break
    return found


def exchange(**params):
    return request(TOKEN, dict(client_id=os.environ['GOOGLE_CLIENT_ID'],
                               client_secret=os.environ['GOOGLE_CLIENT_SECRET'], **params), form=True)[1]


def gmail(token, path, data=None):
    return request(GMAIL + path, data, {'Authorization': 'Bearer ' + token})[1]


def styled_email(html_body):
    # Editor blank paragraphs would otherwise stack with client margins.
    compact = re.sub(r'<p>(?:\s|&nbsp;|<br\s*/?>)*</p>', '', html_body, flags=re.I)
    def paragraph(match):
        attrs = match[1] or ''
        if re.search(r'\bstyle="', attrs, flags=re.I):
            return '<p' + re.sub(r'\bstyle="', 'style="margin:0 0 10px;', attrs, count=1, flags=re.I) + '>'
        return '<p' + attrs + ' style="margin:0 0 10px;">'
    compact = re.sub(r'<p(\s[^>]*)?>', paragraph, compact, flags=re.I)
    return ('<div style="font-family:Arial,Helvetica,sans-serif;'
            'font-size:16px;line-height:22px;">' + compact + '</div>')


def send(token, sender, prospect, subject, body, message_id, *, html_body=None, sender_name=''):
    mail = EmailMessage()
    mail['From'], mail['To'], mail['Subject'] = formataddr((sender_name, sender)), prospect['email'], subject
    mail['Message-ID'] = message_id
    if prospect.get('last_message'):
        mail['In-Reply-To'] = prospect['last_message']
        mail['References'] = ' '.join(dict.fromkeys([prospect['first_message'], prospect['last_message']]))
    mail.set_content(body)
    if html_body:
        mail.add_alternative(styled_email(html_body), subtype='html')
    if isinstance(token,dict):
        from mail_transport import send as smtp_send
        return smtp_send(token,mail)
    payload = {'raw': base64.urlsafe_b64encode(mail.as_bytes()).decode()}
    if prospect.get('thread'):
        payload['threadId'] = prospect['thread']
    return gmail(token, 'messages/send', payload)


def headers(message):
    return {h['name'].lower(): h['value'] for h in message.get('payload', {}).get('headers', [])}


def find_sent_message(token, message_id, sender, recipient):
    query = urlencode({'q': 'in:sent rfc822msgid:' + message_id.strip('<>'), 'maxResults': 10})
    for candidate in gmail(token, 'messages?' + query).get('messages', []):
        message = gmail(token, 'messages/' + candidate['id'] + '?format=metadata')
        details = headers(message)
        if ('SENT' in message.get('labelIds', []) and details.get('message-id') == message_id
                and parseaddr(details.get('from', ''))[1].lower() == sender.lower()
                and parseaddr(details.get('to', ''))[1].lower() == recipient.lower()):
            return message
    return None


def body_text(part):
    if part.get('mimeType') == 'text/plain':
        value = part.get('body', {}).get('data', '')
        return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)).decode(errors='replace')
    return '\n'.join(filter(None, map(body_text, part.get('parts', []))))


def replies(token, prospect, sender):
    thread = gmail(token, 'threads/' + prospect['thread'] + '?format=full')
    for msg in thread.get('messages', []):
        h = headers(msg)
        source = parseaddr(h.get('from', ''))[1].lower()
        if msg['id'] in prospect['seen'] or source == sender.lower() or 'SENT' in msg.get('labelIds', []):
            continue
        bounce = bool(re.search(r'mailer-daemon|postmaster', source, re.I)) or h.get('content-type', '').lower().startswith('multipart/report')
        if source == prospect['email'] or bounce:
            payload = msg.get('payload', {})
            text = body_text(payload) or msg.get('snippet', '')
            yield msg['id'], text, bounce
