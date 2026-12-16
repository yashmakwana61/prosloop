import base64
import hashlib
from email import policy
from email.parser import BytesParser
import hmac
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(SALES_ORIGIN='https://loop.precisefect.com',
                  LOOP_SESSION_KEY='test-session-key-for-local-pilot-testing-only')

import backup
import hosted
import pipeline as p
import providers
import mail_transport


def draft(identifier, email):
    return dict(id=identifier, name='Pilot Contact', company='Example', email=email, role='Founder',
                status='Draft', demo=False, verification='valid', sent=0, seen=[], reply='')


def message():
    return dict(subject='Hello {{first_name}}', draft='Hello {{first_name}}', followups=['A follow-up'],
                delays=[2], html_bodies=['<p><strong>Hello {{first_name}}</strong></p>', '<p>A follow-up</p>'])


def assert_email_typography():
    styled = ('<style>.intro {color:#123456;font-size:18px;background-image:url(https://evil.example/x)}'
              '@media screen {p{position:fixed}}</style><p class="intro" onclick="bad()" style="font-size:20px">'
              '<strong>Hello</strong></p><table style="width:100%"><tr><td>Test</td></tr></table><script>bad()</script>')
    stored = p.clean_email_bodies([styled],1)[0]
    assert '<style>' in stored and 'background-image' not in stored and 'bad()' not in stored
    rendered = p.clean_email_bodies([stored],1,inline_styles=True)[0]
    assert '<style>' not in rendered and 'color:#123456' in rendered and 'font-size:20px' in rendered
    assert 'width:100%' in rendered and '<table' in rendered
    body = '<p>Hello<br>Second line</p><p><br></p><p>&nbsp;</p><p>Example signature</p><img src="https://example.org/logo.png" width="160">'
    args = ('sender@example.org', {'email':'recipient@example.org'}, 'Subject', 'Plain message', '<fixture@example.org>')
    with patch.object(providers, 'gmail') as gmail, patch.object(mail_transport, 'send') as smtp:
        providers.send('mock', *args, html_body=body)
        encoded = gmail.call_args.args[2]['raw']
        gmail_message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(encoded))
        providers.send({'fixture':True}, *args, html_body=body)
        smtp_message = smtp.call_args.args[1]
    for mail in (gmail_message,smtp_message):
        html = mail.get_body(preferencelist=('html',)).get_content()
        assert 'font-size:16px;line-height:22px;' in html
        assert html.count('style="margin:0 0 10px;"') == 2
        assert '<p><br></p>' not in html and '&nbsp;' not in html
        assert 'Hello<br>Second line' in html and 'Example signature' in html
        assert 'https://example.org/logo.png' in html
        assert mail.get_body(preferencelist=('plain',)).get_content().strip() == 'Plain message'


assert_email_typography()

with tempfile.TemporaryDirectory() as scratch:
    base = Path(scratch)
    hosted.ROOT = base / 'data'
    hosted.ROOT.mkdir()
    workspace = 'a' * 64
    os.environ['LOOP_PAID_WORKSPACES'] = workspace  # two-mailbox Founder fixture
    db = hosted.ROOT / (workspace + '.sqlite3')
    context = p.DATABASE.set(db)
    server = hosted.app.ThreadingHTTPServer(('127.0.0.1', 0), hosted.Hosted)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = '__Host-loop-session=' + hosted.sign(workspace, int(time.time()) + 3600)

    def call(path, data=None, headers=None):
        request_headers = {'Host': 'loop.precisefect.com', **(headers or {})}
        if data is None:
            body = None
        else:
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            request_headers['Content-Type'] = 'application/json'
        connection = http.client.HTTPConnection('127.0.0.1', server.server_port)
        try:
            connection.request('GET' if data is None else 'POST', path, body, request_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    private = {'Cookie': session}
    authorized = {**private, 'Origin': hosted.app.ORIGIN, 'X-Sales-Token': hosted.app.CSRF}
    try:
        now = time.time()
        state = p.load()
        state['profile'] = {'booking':'https://example.invalid/book'}
        first = p.connect_mailbox(state, 'first@example.invalid', {'access_token':'mail-one','expires':now+7200})
        second = p.connect_mailbox(state, 'second@example.invalid', {'access_token':'mail-two','expires':now+7200})
        first.update(name='Pilot Sender', signature='Pilot Team', signature_html='<p><em>Pilot Team</em></p>', daily=1)
        first['signature_image'] = p.signature_image_values({'url':'https://example.org/logo.png','alt':'Pilot & Team'})
        for url in ('http://example.org/logo.png','data:image/png;base64,eA==','https://user@example.org/logo.png',
                    'https://127.0.0.1/logo.png','https://example.org/x"onerror="x'):
            try:
                p.signature_image_values({'url':url})
            except ValueError:
                pass
            else:
                raise AssertionError('Unsafe signature image URL accepted')
        second.update(daily=1)
        state['sending'] = {'mode':'rotate', 'accounts':[first['email'], second['email']]}
        lead = draft('lead-one', 'lead@example.invalid')
        booking_lead = draft('lead-two', 'book@example.invalid')
        state['prospects'] = [lead, booking_lead]
        p.save(state)
        message_with_image = dict(message(),html_bodies=None,signature_enabled=[True,False])
        sample = dict(lead,demo=True)
        p.queue(state,sample,message_with_image,False,now,sender_override=first['email'])
        assert 'https://example.org/logo.png' in sample['html_bodies'][0]
        assert 'alt="Pilot &amp; Team"' in sample['html_bodies'][0]
        assert '<img' not in sample['html_bodies'][1] and '<img' not in sample['draft']
        cleaned = p.clean_email_bodies(sample['html_bodies'],2,allow_signature_images=True)
        assert '<img' in cleaned[0] and '<img' not in p.clean_email_bodies(sample['html_bodies'],2)[0]
        with patch.object(providers, 'send') as unexpected_send:
            pending = p.load()
            row = pending['prospects'][0]
            p.queue(pending, row, message(), True, now)
            box = pending['mailboxes'][row['approved_sender']]
            with patch.object(p, 'sync', side_effect=providers.ProviderError('gmail.googleapis.com', 503)):
                p.tick(pending, True, now)
            assert box['sync_issue'] == 'delayed' and row['status'] == 'Queued'
            assert 'retrying' in p.sending_blocker(pending, row, True, {}, 0, 100, now)
            with patch.object(p, 'get_token', side_effect=providers.ProviderError('oauth2.googleapis.com', 400, 'invalid_grant')):
                p.tick(pending, True, now)
            assert box['sync_issue'] == 'reauthorize' and row['status'] == 'Queued'
            assert 'Reconnect' in p.sending_blocker(pending, row, True, {}, 0, 100, now)
            assert not unexpected_send.called
        p.save(state)
        with patch.object(providers, 'send', return_value={'threadId':'test-thread'}) as send:
            status, result = call('/api/test-send', dict(message(), id=lead['id'], mailbox=first['email'],
                html_bodies=message()['html_bodies'][:1], signature_enabled=[True],
                to='external@example.invalid'), authorized)
            assert status == 200 and 'first@example.invalid' in result['notice']
            assert send.call_args.args[2] == {'email':first['email']}
            assert '[Test] Hello Pilot' == send.call_args.args[3]
            assert 'Pilot Team' in send.call_args.kwargs['html_body']
            assert p.load()['prospects'][0]['status'] == 'Draft'
            assert p.load()['attempts'] == []
        assert call('/api/test-send', {}, private)[0] == 403

        state = p.load()
        lead, booking_lead = state['prospects']
        p.queue(state, lead, message(), True, now)
        p.queue(state, booking_lead, message(), True, now + 300)
        assert lead['approved_sender'] != booking_lead['approved_sender']
        p.save(state)
        with patch.object(providers, 'send', side_effect=RuntimeError('timeout')), patch.object(providers, 'gmail'):
            p.tick(state, True, now)
        lead = p.load()['prospects'][0]
        pending = lead['pending_send']
        assert lead['status'] == 'Delivery needs review' and pending['id']
        assert call('/api/state', headers=private)[1]['scheduler_at'] is not None

        with patch.object(providers, 'find_sent_message', return_value=None), patch.object(providers, 'send') as send:
            assert call('/api/reconcile', {'id':lead['id']}, authorized)[0] == 200
            assert call('/api/reconcile', {'id':lead['id'], 'retry':True}, authorized)[0] == 400
            assert not send.called and p.load()['prospects'][0]['status'] == 'Delivery needs review'
        with patch.object(providers, 'find_sent_message', return_value={
                'threadId':'original-thread', 'internalDate':str(int(now * 1000))}), patch.object(providers, 'send') as send:
            assert call('/api/reconcile', {'id':lead['id']}, authorized)[0] == 200
            restored_lead = p.load()['prospects'][0]
            assert restored_lead['last_message'] == pending['id'] and restored_lead['sent'] == 1
            assert restored_lead['thread'] == 'original-thread' and not send.called
        retry_state = p.load()
        held = retry_state['prospects'][0]
        held.update(status='Delivery needs review', due=None,
                    pending_send={'id':'<retry@pilot.invalid>', 'at':now-600, 'not_found_at':now-300})
        p.save(retry_state)
        with patch.object(providers, 'find_sent_message', return_value=None), patch.object(providers, 'send') as send:
            assert call('/api/reconcile', {'id':lead['id'], 'retry':True}, authorized)[0] == 400
            unresolved = p.load()['prospects'][0]
            assert unresolved['status'] == 'Delivery needs review'
            assert unresolved['approved_sender'] == first['email']
            assert unresolved['pending_send']['id'] == '<retry@pilot.invalid>' and not send.called

        status, setup = call('/api/calendly', {}, authorized)
        assert status == 200 and setup['url'].endswith(workspace)
        assert call('/api/calendly')[0] == 401
        event = json.dumps({'event':'invitee.created', 'payload':{
            'email':booking_lead['email'], 'uri':'https://api.calendly.com/scheduled_events/pilot/invitees/one'}}).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(setup['signing_key'].encode(), stamp.encode() + b'.' + event, hashlib.sha256).hexdigest()
        route = '/webhooks/calendly/' + workspace
        signed = {'Calendly-Webhook-Signature':f't={stamp},v1={signature}'}
        assert call(route, event, {'Calendly-Webhook-Signature':f't={stamp},v1=wrong'})[0] == 403
        old = str(int(time.time()) - 600)
        stale = hmac.new(setup['signing_key'].encode(), old.encode() + b'.' + event, hashlib.sha256).hexdigest()
        assert call(route, event, {'Calendly-Webhook-Signature':f't={old},v1={stale}'})[0] == 403
        assert call(route, event, signed)[0] == 200
        assert call(route, event, signed)[0] == 200
        current = p.load()
        assert current['prospects'][1]['status'] == 'Meeting booked' and current['prospects'][1]['due'] is None
        assert len(current['calendly']['seen']) == 1
        assert call('/healthz')[0] == 200
        with patch.object(hosted, 'WORKER_HEARTBEAT', time.monotonic() - 181):
            assert call('/healthz')[0] == 503

        snapshot, recovered = base / 'backup', base / 'restored'
        assert backup.backup(hosted.ROOT, snapshot) == 1
        assert backup.restore(snapshot, recovered) == 1
        recovery_context = p.DATABASE.set(recovered / db.name)
        try:
            recovered_state = p.load()
            assert recovered_state['prospects'][1]['status'] == 'Meeting booked'
            assert len(recovered_state['mailboxes']) == 2
        finally:
            p.DATABASE.reset(recovery_context)
        with (snapshot / db.name).open('ab') as file:
            file.write(b'tampered')
        try:
            backup.restore(snapshot, base / 'invalid-restore')
        except ValueError:
            assert not (base / 'invalid-restore').exists()
        else:
            raise AssertionError('A modified backup was restored.')
    finally:
        server.shutdown()
        p.DATABASE.reset(context)

print('Passed self-test email, uncertain delivery reconciliation, scheduler health, signed booking and database restore.')
