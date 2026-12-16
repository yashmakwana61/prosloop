"""Hosted email credentials and Apple identity verification."""
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path

import providers


def workspace(provider, subject):
    identity = subject if provider == 'google' else provider + ':' + subject
    return hashlib.sha256(identity.encode()).hexdigest()


@contextmanager
def database(root):
    db = sqlite3.connect(root / 'accounts.db')
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                email TEXT PRIMARY KEY, verifier TEXT NOT NULL, pending_token TEXT,
                expires INTEGER NOT NULL, created INTEGER NOT NULL, blocked_until INTEGER NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0)""")
            yield db
    finally:
        db.close()


def email_address(value):
    email = value.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
        raise ValueError('Enter a valid email address.')
    return email


def password_hash(password, salt=None):
    if not 12 <= len(password) <= 256 or len(password.encode()) > 1024:
        raise ValueError('Use a password with 12 to 256 characters.')
    salt = secrets.token_hex(16) if salt is None else salt
    return salt + ':' + hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768, r=8,
                                       p=1, maxmem=64 * 1024 * 1024).hex()


def smtp_ready():
    return all(os.getenv(key) for key in ('LOOP_SMTP_HOST', 'LOOP_SMTP_USER', 'LOOP_SMTP_PASSWORD', 'LOOP_SMTP_FROM'))


def send_verification(email, url):
    msg = EmailMessage()
    msg['From'], msg['To'], msg['Subject'] = os.environ['LOOP_SMTP_FROM'], email, 'Verify your ProsLoop account'
    msg.set_content(f'Open this link and enter the password you chose to verify your ProsLoop account.\n\n{url}\n\nThis link expires in 30 minutes.')
    context = ssl.create_default_context()
    port = int(os.getenv('LOOP_SMTP_PORT', '465'))
    smtp = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    args = {'context': context} if port == 465 else {}
    with smtp(os.environ['LOOP_SMTP_HOST'], port, timeout=12, **args) as client:
        if port != 465:
            client.starttls(context=context)
        client.login(os.environ['LOOP_SMTP_USER'], os.environ['LOOP_SMTP_PASSWORD'])
        client.send_message(msg)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def signup(root, email, password, origin):
    if not smtp_ready():
        raise ValueError('Email signup is being configured.')
    email = email_address(email)
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    verifier = password_hash(password)
    with database(root) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT pending_token, created FROM accounts WHERE email=?', (email,)).fetchone()
        if row and (row[0] is None or row[1] + 120 > now):
            return
        db.execute('INSERT OR REPLACE INTO accounts VALUES (?, ?, ?, ?, ?, 0, 0)',
                   (email, verifier, digest(token), now + 1800, now))
    try:
        send_verification(email, origin + '/verify-email?token=' + token)
    except (OSError, smtplib.SMTPException):
        with database(root) as db:
            db.execute('DELETE FROM accounts WHERE email=? AND pending_token=?', (email, digest(token)))
        raise ValueError('The verification email could not be sent. Try again later.') from None


def authenticate(root, email, password, token=''):
    email = email_address(email)
    now = int(time.time())
    result = None
    with database(root) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT verifier, pending_token, expires, blocked_until, failures FROM accounts WHERE email=?',
                         (email,)).fetchone()
        if row and row[3] > now:
            raise ValueError('Too many attempts. Try again in a few minutes.')
        salt = row[0].split(':')[0] if row else '0' * 32
        calculated = password_hash(password, salt)
        if row and hmac.compare_digest(calculated, row[0]):
            if token and row[1] and row[2] >= now and hmac.compare_digest(digest(token), row[1]):
                db.execute('UPDATE accounts SET pending_token=NULL, expires=0, failures=0, blocked_until=0 WHERE email=?', (email,))
                result = workspace('email', email)
            elif not token and row[1] is None:
                db.execute('UPDATE accounts SET failures=0, blocked_until=0 WHERE email=?', (email,))
                result = workspace('email', email)
        if row and not result:
            failures = row[4] + 1
            db.execute('UPDATE accounts SET failures=?, blocked_until=? WHERE email=?',
                       (0 if failures >= 5 else failures, now + 300 if failures >= 5 else 0, email))
    if not result:
        raise ValueError('Check your credentials and use the latest verification link if your email is pending.')
    return result


def apple_ready():
    keyfile = os.getenv('LOOP_APPLE_KEY_FILE')
    return bool(keyfile and Path(keyfile).is_file() and all(
        os.getenv(key) for key in ('LOOP_APPLE_CLIENT_ID', 'LOOP_APPLE_TEAM_ID', 'LOOP_APPLE_KEY_ID')))


def apple_identity(code, nonce, redirect):
    import jwt

    issuer = 'https://appleid.apple.com'
    client_id = os.environ['LOOP_APPLE_CLIENT_ID']
    now = int(time.time())
    key = Path(os.environ['LOOP_APPLE_KEY_FILE']).read_bytes()
    secret = jwt.encode(dict(iss=os.environ['LOOP_APPLE_TEAM_ID'], sub=client_id, aud=issuer,
                             iat=now, exp=now + 300), key, algorithm='ES256',
                        headers={'kid': os.environ['LOOP_APPLE_KEY_ID']})
    _, response = providers.request(issuer + '/auth/token', dict(client_id=client_id, client_secret=secret,
                                    code=code, grant_type='authorization_code', redirect_uri=redirect), form=True)
    token = response['id_token']
    try:
        header = jwt.get_unverified_header(token)
        _, jwks = providers.request(issuer + '/auth/keys')
        jwk = next(item for item in jwks['keys'] if item['kid'] == header['kid'] and item['kty'] == 'RSA')
        identity = jwt.decode(token, jwt.PyJWK.from_dict(jwk).key, audience=client_id, issuer=issuer,
                              algorithms=['RS256'], options={'require': ['exp', 'iat', 'sub', 'nonce']})
        if not hmac.compare_digest(identity['nonce'], nonce):
            raise ValueError('Apple nonce did not match.')
        address = identity.get('email')
        verified = identity.get('email_verified') in (True,'true')
        return {'subject':identity['sub'],'email':address if verified and isinstance(address,str) else ''}
    except (jwt.InvalidTokenError, StopIteration, TypeError):
        raise ValueError('Apple identity could not be verified.') from None
