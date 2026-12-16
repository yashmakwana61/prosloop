"""Conservative, opt-in SMTP checks that never submit message content."""
from collections import OrderedDict
from functools import lru_cache
from ipaddress import ip_address
import os
import re
import secrets
import smtplib
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import urlencode

import providers

try:
    from dns import exception, resolver
except ImportError:
    resolver = None


_ADDRESS = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
_DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_locks = Lock()
_slots = BoundedSemaphore(2)
_last_probe = OrderedDict()


def address_parts(value):
    local, separator, domain = value.strip().rpartition('@')
    try:
        domain = domain.encode('idna').decode().lower()
    except UnicodeError:
        return None
    if (not separator or not _ADDRESS.fullmatch(local) or not _DOMAIN.fullmatch(domain)
            or len(local) > 64 or len(local) + len(domain) > 253):
        return None
    return local, domain


def enabled():
    return resolver is not None and address_parts(os.getenv('LOOP_VERIFIER_FROM', '')) is not None


def available():
    return enabled() or bool(os.getenv('BOUNCER_API_KEY'))


def validate_bouncer_key(key):
    if not isinstance(key,str) or not 8 <= len(key.strip()) <= 256 or any(c.isspace() for c in key.strip()):
        raise ValueError('Enter a Bouncer API key.')
    key = key.strip()
    try:
        _, result = providers.request('https://api.usebouncer.com/v1.1/credits',headers={'x-api-key':key},timeout=10)
    except (RuntimeError,OSError,ValueError):
        raise ValueError('Bouncer could not validate this key. Check the key and try again.') from None
    if not isinstance(result,dict) or type(result.get('credits')) is not int:
        raise ValueError('Bouncer did not return a credit balance.')
    return key


def verify_with_fallback(email, *, key=None):
    if address_parts(email) is None:
        return 'invalid', ''
    result = verify(email) if enabled() else 'unknown'
    key = os.getenv('BOUNCER_API_KEY') if key is None else key
    if not key or result not in {'unknown', 'catch_all'}:
        return result, ''
    query = urlencode({'email': email, 'timeout': 10})
    try:
        _, payload = providers.request(
            'https://api.usebouncer.com/v1/email/verify?' + query, headers={'x-api-key': key})
    except RuntimeError as error:
        if str(error).endswith(('HTTP 401', 'HTTP 403')):
            raise ValueError('Bouncer rejected its API key. Check the server configuration.') from None
        if str(error).endswith('HTTP 402'):
            raise ValueError('Bouncer verification credits are exhausted.') from None
        return result, 'unavailable'
    if isinstance(payload, list):
        payload = payload[0] if payload else None
    status = payload.get('status') if isinstance(payload, dict) else None
    return result, status if status in ('deliverable', 'undeliverable', 'risky', 'unknown') else 'unknown'


def mail_hosts(domain):
    try:
        answers = resolver.resolve(domain, 'MX', lifetime=3, search=False)
    except resolver.NoAnswer:
        return [domain]
    names = [str(record.exchange).rstrip('.') for record in sorted(answers, key=lambda item: item.preference)]
    return [name for name in names if name][:3]


def public_ip(host):
    try:
        answers = resolver.resolve(host, 'A', lifetime=2, search=False)
    except (resolver.NoAnswer, resolver.NXDOMAIN):
        return None
    for record in answers:
        address = ip_address(record.address)
        if address.version == 4 and address.is_global and not address.is_multicast:
            return str(address)
    return None


def smtp_result(ip, recipient, domain, sender, sender_domain):
    with smtplib.SMTP(ip, 25, local_hostname=sender_domain, timeout=3) as session:
        session.ehlo_or_helo_if_needed()
        if session.mail(sender)[0] != 250:
            return 'unknown'
        code, message = session.rcpt(recipient)
        if code == 550 and re.match(rb'5\.1\.1(?:\b|$)', message):
            return 'invalid'
        if code not in (250, 251) or session.rset()[0] != 250 or session.mail(sender)[0] != 250:
            return 'unknown'
        random_address = f'prosloop-check-{secrets.token_hex(12)}@{domain}'
        code, message = session.rcpt(random_address)
        if code in (250, 251):
            return 'catch_all'
        if code == 550 and re.match(rb'5\.1\.1(?:\b|$)', message):
            return 'likely_deliverable'
        return 'unknown'


@lru_cache(maxsize=2048)
def _check(recipient, domain, sender, sender_domain, cache_window):
    try:
        hosts = mail_hosts(domain)
    except resolver.NXDOMAIN:
        return 'invalid'
    except exception.DNSException:
        return 'unknown'
    if not hosts:
        return 'invalid'
    for host in hosts:
        try:
            address = public_ip(host)
            if address:
                return smtp_result(address, recipient, domain, sender, sender_domain)
        except (exception.DNSException, OSError, smtplib.SMTPException):
            continue
    return 'unknown'


def verify(email):
    parsed = address_parts(email)
    if parsed is None:
        return 'invalid'
    sender_parts = address_parts(os.getenv('LOOP_VERIFIER_FROM', ''))
    if resolver is None or sender_parts is None:
        raise ValueError('In-house mailbox verification is not configured.')
    local, domain = parsed
    sender_local, sender_domain = sender_parts
    now = monotonic()
    if not _slots.acquire(blocking=False):
        raise ValueError('Mailbox verification is busy. Try again shortly.')
    try:
        with _locks:
            previous = _last_probe.get(domain)
            if previous and previous[0] != local and now - previous[1] < 15:
                raise ValueError('Wait 15 seconds before checking another address on this domain.')
            _last_probe[domain] = (local, now)
            _last_probe.move_to_end(domain)
            if len(_last_probe) > 512:
                _last_probe.popitem(last=False)
        return _check(f'{local}@{domain}', domain, f'{sender_local}@{sender_domain}',
                      sender_domain, int(now // 900))
    finally:
        _slots.release()
