"""Encrypted SMTP/IMAP and Microsoft delegated OAuth. No mail is sent during setup."""
import base64
import hashlib
import hmac
import imaplib
import json
import os
import re
import secrets
import smtplib
import socket
import ssl
import time
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken

import billing
import pipeline
import providers
from leadengine_fetch import public_address

AUTH='https://login.microsoftonline.com/common/oauth2/v2.0/'
SCOPE='offline_access https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send'
MS=dict(smtp='smtp.office365.com',smtp_port=587,imap='outlook.office365.com',imap_port=993)
TLS=ssl.create_default_context()


def cipher():
    secret=os.getenv('LOOP_MAIL_KEY') or os.getenv('LOOP_SESSION_KEY','')
    if len(secret)<32:
        raise ValueError('Configure a persistent mailbox encryption key on the server.')
    key=hmac.digest(secret.encode(),('prosloop/mail/v1/'+os.path.basename(pipeline.database_path())).encode(),'sha256')
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value):
    return cipher().encrypt(json.dumps(value).encode()).decode()


def decrypt(value):
    try:
        return json.loads(cipher().decrypt(value.encode()))
    except InvalidToken:
        raise ValueError('Reconnect this mailbox. Its encryption key has changed.') from None


def endpoint(host,port):
    if not isinstance(host,str) or not re.fullmatch(r'(?=.{1,253}$)(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}',host):
        raise ValueError('Enter a public mail server hostname.')
    addresses=socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_STREAM)
    if not addresses or any(not public_address(a[4][0]) or a[4][0]=='168.63.129.16' for a in addresses):
        raise ValueError('Private or reserved mail servers are not allowed.')
    return addresses[0][4][0]


class Outgoing(smtplib.SMTP):
    def _get_socket(self,host,port,timeout):
        sock=socket.create_connection((endpoint(host,port),port),timeout)
        return TLS.wrap_socket(sock,server_hostname=host) if port==465 else sock


class Incoming(imaplib.IMAP4):
    def _create_socket(self,timeout=None):
        sock=socket.create_connection((endpoint(self.host,self.port),self.port),timeout)
        return TLS.wrap_socket(sock,server_hostname=self.host) if self.port==993 else sock


@contextmanager
def connection(config, incoming):
    protocol='IMAP' if incoming else 'SMTP'
    client=None
    stage='server connection and TLS'
    try:
        user=config['username']
        auth='user='+user+'\x01auth=Bearer '+config.get('access_token','')+'\x01\x01'
        if incoming:
            client=Incoming(config['imap'],config['imap_port'],timeout=12)
            if config['imap_port']==143:
                client.starttls(TLS)
            stage='authentication'
            if 'access_token' in config:
                client.authenticate('XOAUTH2',lambda challenge: auth.encode() if not challenge else b'')
            else:
                client.login(user,config['password'])
            stage='read-only inbox access'
            if client.select('INBOX',readonly=True)[0]!='OK':
                raise ValueError('Check permission to read the inbox.')
        else:
            client=Outgoing(config['smtp'],config['smtp_port'],timeout=12)
            client.ehlo()
            if config['smtp_port']==587:
                client.starttls(context=TLS)
                client.ehlo()
            stage='authentication'
            if 'access_token' in config:
                client.auth('XOAUTH2',lambda challenge=None: auth if not challenge else '')
            else:
                client.login(user,config['password'])
        stage='mail operation'
        yield client
    except (OSError,imaplib.IMAP4.error,UnicodeError,smtplib.SMTPException,EOFError) as exc:
        hints = {
            'server connection and TLS': 'Check the server name, port and encryption.',
            'authentication': 'Check the mailbox address, password or app password, and provider permissions.',
            'read-only inbox access': 'Check that IMAP access is enabled for this mailbox.',
        }
        raise ValueError(f'{protocol} {stage} failed. {hints.get(stage, "Check your mailbox provider and try again.")}') from None
    finally:
        if client:
            try:
                client.logout() if incoming else client.quit()
            except Exception:
                pass


def validate(config):
    for incoming in (True,False):
        with connection(config,incoming):
            pass


def mailbox_provider(box):
    kind = box.get('kind', 'Gmail')
    if kind in ('Gmail', 'Microsoft'):
        return kind
    sealed = box.get('tokens', {}).get('sealed')
    if sealed:
        try:
            smtp = decrypt(sealed).get('smtp', '').rstrip('.').casefold()
        except (ValueError, RuntimeError):
            return 'Unknown'
        if smtp == 'smtp.hostinger.com':
            return 'Hostinger'
    return 'Unknown'


def connect(state,config,kind):
    email=config['email']
    billing.require_mailbox(state,email)
    existing=pipeline.mailboxes(state).get(email)
    if existing and existing.get('kind','Gmail')!=kind:
        raise ValueError('Reconnect the same provider to preserve tracking for this mailbox.')
    validate(config)
    box=pipeline.connect_mailbox(state,email,{'sealed':encrypt(config)})
    box['kind']=kind


def custom(state,data,save):
    fields=('smtp','imap','email','username','password')
    if any(not isinstance(data.get(k),str) or not data[k].strip() or len(data[k])>512 or
           re.search(r'[\x00-\x1f]',data[k]) for k in fields):
        raise ValueError('Enter the complete mailbox, login and server details.')
    config={k:data[k].strip() if k!='password' else data[k] for k in fields}
    config['email']=pipeline.email_key(config['email'])
    if not re.fullmatch(r'[^<>\s@]+@[^<>\s@]+\.[^<>\s@]+',config['email']):
        raise ValueError('Enter a valid mailbox email.')
    if config['email']!=config['username'].casefold():
        raise ValueError('Use your complete mailbox address as the login.')
    for name,ports in [('smtp',('465','587')),('imap',('993','143'))]:
        value=str(data.get(name+'_port'))
        if value not in ports:
            raise ValueError('Choose SMTP 465/587 and IMAP 993/143 with TLS.')
        config[name+'_port']=int(value)
    billing.require_mailbox(state,config['email'])
    cipher()
    if save:
        connect(state,config,'SMTP / IMAP')
        pipeline.save(state)
    else:
        validate(config)
    return {'message': 'Mailbox connected.' if save else 'SMTP and IMAP authenticated. No email was sent.'}


def microsoft_ready():
    return bool(os.getenv('MICROSOFT_CLIENT_ID') and os.getenv('MICROSOFT_CLIENT_SECRET'))


def start(state,origin):
    if not microsoft_ready():
        raise ValueError('Microsoft connection is not configured on this server.')
    nonce=secrets.token_urlsafe(32)
    state['ms_nonce']=[nonce,time.time()]
    pipeline.save(state)
    return {'redirect':AUTH+'authorize?'+urlencode(dict(client_id=os.environ['MICROSOFT_CLIENT_ID'],
        state=nonce,scope=SCOPE,redirect_uri=origin+'/oauth/microsoft',response_type='code',prompt='select_account'))}


def exchange(**kwargs):
    return providers.request(AUTH+'token',dict(client_id=os.environ['MICROSOFT_CLIENT_ID'],
        client_secret=os.environ['MICROSOFT_CLIENT_SECRET'],scope=SCOPE,**kwargs),form=True)[1]


def finish(state,params,origin):
    nonce,at=state.get('ms_nonce',('',0))
    if not nonce or time.time()-at>600 or not secrets.compare_digest(nonce,params.get('state',[''])[0]):
        raise ValueError('Microsoft authorization expired. Start again.')
    state.pop('ms_nonce')
    pipeline.save(state)
    token=exchange(grant_type='authorization_code',code=params['code'][0],redirect_uri=origin+'/oauth/microsoft')
    # IMAP authenticates the supplied address with the actual delegated token.
    email=state.pop('ms_email')
    config=dict(MS,email=email,username=email,access_token=token['access_token'],
                refresh_token=token['refresh_token'],expires=time.time()+token['expires_in'])
    connect(state,config,'Microsoft')
    pipeline.save(state)


def token(state,box):
    config=decrypt(box['tokens']['sealed'])
    if 'access_token' in config and config['expires']<time.time()+90:
        fresh=exchange(grant_type='refresh_token',refresh_token=config['refresh_token'])
        config.update(access_token=fresh['access_token'],refresh_token=fresh.get('refresh_token',config['refresh_token']),
                      expires=time.time()+fresh['expires_in'])
        box['tokens']['sealed']=encrypt(config)
        pipeline.save(state)
    return config


def send(config,mail):
    with connection(config,False) as client:
        client.send_message(mail,from_addr=config['email'],to_addrs=[mail['To']])
    return {'threadId':mail.get('In-Reply-To') or mail['Message-ID']}


def sync(state,config,sender):
    leads={p['email'].casefold():p for p in state['prospects'] if p.get('thread')
           and p.get('approved_sender','').casefold()==sender.casefold()
           and p['status'] not in ('Opted out','Rejected','Bounced')}
    if not leads:
        return
    with connection(config,True) as client:
        box=state['mailboxes'][sender.lower()]
        epoch=str(client.response('UIDVALIDITY')[1][0])
        cursor=box.get('imap_cursor',0) if epoch==box.get('imap_epoch') else 0
        since=time.strftime('%d-%b-%Y',time.gmtime(min(p['first_sent'] for p in leads.values())-86400))
        status,data=client.uid('search',None,'SINCE',since,'UID',f'{cursor+1}:*')
        if status!='OK':
            raise ValueError('Cannot check replies. Sending paused.')
        ids=sorted(int(uid) for uid in data[0].split() if int(uid)>cursor)
        for uid in ids[:100]:
            status,parts=client.uid('fetch',str(uid),'(INTERNALDATE BODY.PEEK[]<0.131072>)')
            if status!='OK' or not parts or not isinstance(parts[0],tuple):
                raise ValueError('Could not read an inbox message. Sending paused.')
            msg=BytesParser(policy=policy.default).parsebytes(parts[0][1])
            address=parseaddr(str(msg.get('From','')))[1].casefold()
            bounce=bool(re.search(r'mailer-daemon|postmaster',address)) or msg.get_content_type()=='multipart/report'
            content=msg.get_body(preferencelist=('plain','html'))
            text=str(content.get_content()) if content else str(msg.get('Subject',''))
            text=re.sub('<[^>]+>',' ',text) if content and content.get_content_type()=='text/html' else text
            stamp=imaplib.Internaldate2tuple(parts[0][0])
            if stamp is None:
                raise ValueError('Missing message timestamp. Sending paused.')
            for email,p in leads.items():
                if time.mktime(stamp)+1<p['first_sent'] or not (address==email or (bounce and email in str(msg).casefold())):
                    continue
                mid=str(msg.get('Message-ID') or f'{epoch}:{uid}')
                if mid not in p['seen']:
                    pipeline.apply_reply(p,pipeline.classify(text,bounce),text[:8000])
                    p['seen'].append(mid)
            box.update(imap_cursor=uid,imap_epoch=epoch)
        pipeline.save(state)
        if len(ids)>100:
            raise ValueError('Checking remaining inbox messages. Sending paused.')
