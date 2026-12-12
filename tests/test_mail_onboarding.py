"""Offline tests. No network authentication or email delivery."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app, mail_transport as mail, pipeline, onboarding, campaign_setup


def denied(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('Expected an error')


with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,dict(
        LOOP_MAIL_KEY='x'*40,MICROSOFT_CLIENT_ID='fixture',MICROSOFT_CLIENT_SECRET='fixture')):
    path=Path(folder)/('d'*64+'.sqlite3')
    pipeline.DATABASE.set(path)
    state=pipeline.load()
    initial=campaign_setup.revision(state)
    with patch('onboarding.PublicFetcher') as fetch:
        fetch.return_value.get.return_value=('https://example.org','<title>Sample</title>')
        assert onboarding.suggest('https://example.org')['company']=='Sample'
        assert not state['profile']
    onboarding.save(state,dict(revision=initial,values=dict(profile=dict(company='Test'),step='Audience')))
    denied(lambda:onboarding.save(state,dict(revision=initial,values=dict(step='Review'))))
    denied(lambda:onboarding.save(state,dict(revision=campaign_setup.revision(state),values=dict(days=[]))))
    sender='mail@example.org'
    config=dict(email=sender,username=sender,smtp='smtp.example.org',smtp_port=587,
                imap='imap.example.org',imap_port=143,password='fixture_password')
    with patch('socket.getaddrinfo',return_value=[(None,None,None,None,('127.0.0.1',993))]):
        denied(lambda:mail.endpoint('private.example.org',993))
    denied(lambda:mail.custom(state,dict(config,smtp_port=25),True))
    with patch.object(mail,'Incoming') as incoming,patch.object(mail,'Outgoing') as outgoing:
        inbox=incoming.return_value
        inbox.select.return_value=('OK',[])
        mail.custom(state,config,False)
        assert not pipeline.mailboxes(state)
        mail.custom(state,config,True)
        inbox.select.assert_called_with('INBOX',readonly=True)
        inbox.starttls.assert_called_with(mail.TLS)
        outgoing.return_value.starttls.assert_called_with(context=mail.TLS)
        outgoing.return_value.send_message.assert_not_called()
        state=pipeline.load()
        assert b'fixture_password' not in path.read_bytes()
        assert 'fixture_password' not in json.dumps(app.public(state))
        assert pipeline.get_token(state,state['mailboxes'][sender])==config
        inbox.response.return_value=('OK',[b'1'])
        inbox.uid.side_effect=[('OK',[b'12']),('OK',[(b'1 (INTERNALDATE "17-Jul-2026 15:00:01 +0000" BODY[] {100}',
            b'From: reply@example.org\r\nMessage-ID: <fixture@example.org>\r\n\r\nUnsubscribe me please')])]
        state['prospects']=[dict(email='reply@example.org',approved_sender=sender,thread='id',
                                 first_sent=1700000000,seen=[],status='Waiting',due=200)]
        mail.sync(state,config,sender)
        assert state['prospects'][0]['status']=='Opted out'
        assert state['mailboxes'][sender]['imap_cursor']==12
        outgoing.return_value.send_message.assert_not_called()
    lead = state['prospects'][0]
    lead.update(status='Waiting', due=1)
    pipeline.remove_mailbox(state,sender)
    pipeline.remove_mailbox(state,sender)
    pipeline.save(state)
    state=pipeline.load()
    assert not state['tokens'] and state['mailboxes'][sender]['tokens']=={}
    assert not app.public({**state,'prospects':[]})['mailboxes']
    assert state['prospects'][0]['approved_sender']==sender
    assert not pipeline.selected_mailbox(state)
    denied(lambda:pipeline.remove_mailbox(state,'someone@example.org'))
    with patch.object(mail,'validate'):
        mail.custom(state,config,True)
    box=pipeline.load()['mailboxes'][sender]
    assert not box.get('removed') and box['paused']
    path=Path(folder)/('a'*64+'.sqlite3')
    pipeline.DATABASE.set(path)
    state=pipeline.load()
    state['ms_email']=sender
    origin='https://example.org'
    assert mail.start(state,origin)['redirect'].startswith(mail.AUTH)
    params=dict(state=[state['ms_nonce'][0]],code=['fixture'])
    with patch.object(mail,'exchange',return_value=dict(access_token='fake_access',refresh_token='fake_refresh',expires_in=10)) as exchange,patch.object(mail,'validate'):
        denied(lambda:mail.finish(state,dict(state=['invalid']),origin))
        mail.finish(state,params,origin)
        denied(lambda:mail.finish(pipeline.load(),params,origin))
        assert mail.token(state,state['mailboxes'][sender])['access_token']=='fake_access'
        assert exchange.call_count==2
        assert b'fake_refresh' not in path.read_bytes()
    path=Path(folder)/('b'*64+'.sqlite3')
    pipeline.DATABASE.set(path)
    state=pipeline.load()
    pipeline.connect_mailbox(state,sender,dict(refresh_token='gmail_secret'))
    pipeline.save(state)
    assert b'gmail_secret' not in path.read_bytes()
    assert pipeline.load()['tokens']['refresh_token']=='gmail_secret'
print('Passed setup revision, website suggestion, TLS mailbox setup, encryption, opt-out and OAuth replay tests.')
