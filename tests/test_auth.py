import http.client
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(SALES_ORIGIN='https://loop.precisefect.com', LOOP_SESSION_KEY='test-only-session-key-has-enough-characters',
                  GOOGLE_CLIENT_ID='fake', GOOGLE_CLIENT_SECRET='fake', LOOP_APPLE_CLIENT_ID='fake')
import hosted

with tempfile.TemporaryDirectory() as scratch:
    hosted.ROOT = Path(scratch)
    server = hosted.app.ThreadingHTTPServer(('127.0.0.1', 0), hosted.Hosted)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, cookie='', data=None, extra_headers=None):
        headers = {'Host':'loop.precisefect.com', 'Cookie':cookie}
        if data is not None:
            headers.update({'Origin':hosted.app.ORIGIN,'Content-Type':'application/x-www-form-urlencoded'})
        headers.update(extra_headers or {})
        with_connection = http.client.HTTPConnection('127.0.0.1', server.server_port)
        try:
            with_connection.request('GET' if data is None else 'POST', path,
                                    body=None if data is None else urlencode(data), headers=headers)
            response=with_connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            with_connection.close()

    def begin(path, cookie=''):
        status, _, headers = call(path, cookie)
        assert status == 303
        return headers['Set-Cookie'].split(';')[0], parse_qs(urlsplit(headers['Location']).query)

    def google(route, cookie='', with_gmail=False):
        challenge, query = begin(route, cookie)
        assert ('gmail.readonly' in query['scope'][0]) == with_gmail
        token=dict(scope=query['scope'][0], refresh_token='mock', access_token='mock', expires_in=3600)
        email = 'google@example.com'
        with patch.object(hosted.providers, 'exchange', return_value=token), patch.object(
                hosted.providers, 'request', return_value=(200,dict(email=email,email_verified=True,sub='google-sub'))), patch.object(
                hosted.providers,'gmail',return_value={'emailAddress':email}) as gmail:
            status,_,headers=call('/oauth/callback?' + urlencode(dict(state=query['state'][0],code='mock')),
                                  '; '.join(filter(None,[challenge,cookie])))
            assert gmail.called == with_gmail
        assert status == 303
        assert 'HttpOnly' in headers['Set-Cookie'] and 'Secure' in headers['Set-Cookie']
        return headers['Set-Cookie'].split(';')[0]

    assert call('/api/state')[0] == 401
    assert call('/oauth/callback?state=bad&code=bad')[0] == 400
    with patch.dict(os.environ, {'LOOP_OWNER_GOOGLE_EMAIL':'google@example.com'}):
        google_cookie=google('/login')
    assert json.loads(call('/api/state',google_cookie)[1])['billing']['status'] == 'complimentary'
    assert json.loads(call('/api/state',google_cookie)[1])['sender'] == ''
    google_connected=google('/login?gmail=1', with_gmail=True)
    assert json.loads(call('/api/state',google_connected)[1])['sender'] == 'google@example.com'

    email='email@example.com'
    password='long test password'
    with patch.object(hosted.accounts,'smtp_ready',return_value=True), patch.object(hosted.accounts,'send_verification') as mail:
        assert call('/signup',data=dict(email=email,password=password))[0] == 200
        token=parse_qs(urlsplit(mail.call_args.args[1]).query)['token'][0]
        assert call('/signup',data=dict(email=email,password=password))[0] == 200
        assert mail.call_count == 1
    assert call('/login/email',data=dict(email=email,password=password))[0] == 400
    assert call('/verify-email?token='+token)[0] == 200
    assert call('/login/email',data=dict(email=email,password=password))[0] == 400
    status,_,headers=call('/verify-email',data=dict(email=email,password=password,token=token))
    assert status == 303
    assert call('/verify-email',data=dict(email=email,password=password,token=token))[0] == 400
    email_cookie=headers['Set-Cookie'].split(';')[0]
    assert call('/login/email',data=dict(email=email,password=password))[0] == 303
    assert json.loads(call('/api/state',email_cookie)[1])['sender'] == ''
    assert json.loads(call('/api/state',email_cookie)[1])['billing']['name'] == 'Free'
    assert call('/api/state',email_cookie+'x')[0] == 401

    with patch.object(hosted.accounts,'apple_ready',return_value=True), patch.object(
            hosted.accounts,'apple_identity',return_value='apple-sub') as verify:
        challenge, query = begin('/login/apple')
        assert query['response_mode'] == ['form_post']
        assert call('/oauth/apple/callback',challenge,dict(code='mock',state='bad'))[0] == 400
        status,_,headers = call('/oauth/apple/callback',challenge,dict(code='mock',state=query['state'][0]))
        assert status == 303 and verify.call_args.args[1] == query['nonce'][0]
        apple_cookie=headers['Set-Cookie'].split(';')[0]
    assert json.loads(call('/api/state',apple_cookie)[1])['sender'] == ''
    linked_cookie = google('/connect-gmail', apple_cookie, with_gmail=True)
    assert json.loads(call('/api/state',linked_cookie)[1])['sender'] == 'google@example.com'
    assert json.loads(call('/api/state',email_cookie)[1])['sender'] == ''
    assert b'refresh_token' not in call('/api/state',google_connected)[1]
    assert call('/logout',apple_cookie,{})[0] == 303
    status, _, headers = call('/logout', apple_cookie, {}, {'Origin': 'null', 'Sec-Fetch-Site': 'same-origin'})
    assert status == 303 and 'Max-Age=0' in headers['Set-Cookie']
    assert call('/logout', apple_cookie, {}, {'Origin': 'null', 'Sec-Fetch-Site': 'cross-site'})[0] == 403
    assert call('/logout', apple_cookie, {}, {'Origin': 'null'})[0] == 403
    assert call('/logout', apple_cookie, {}, {'Origin': 'https://other.example', 'Sec-Fetch-Site': 'same-origin'})[0] == 403
    server.shutdown()
print('Passed optional Gmail scopes, later mailbox connection, Apple callback state, email verification, replay rejection, logout and workspace isolation.')
