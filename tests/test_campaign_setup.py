"""Exercise guided setup against a temporary workspace and mock Gmail."""
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import campaign_setup
import connector
import connector_workspace
import pipeline
import providers


def expect_error(callback, message):
    try:
        callback()
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError('Expected: ' + message)


with tempfile.TemporaryDirectory() as scratch:
    context = pipeline.DATABASE.set(Path(scratch) / 'workspace.sqlite3')
    state = pipeline.load()
    first = campaign_setup.review(state, True)
    assert not first['started'] and len(first['errors']['company']) == 4
    app.change(state, '/api/setup', {'revision': first['revision'], 'changes': {
        'profile': {'company': 'Example'}, 'campaign': {'daily': 3}}})
    pipeline.save(state)
    resumed = pipeline.load()
    assert resumed['profile']['company'] == 'Example'
    assert resumed['campaign'] == {'geo': '', 'count': 5, 'daily': 3, 'cap': 2}
    assert campaign_setup.review(resumed, True)['started']
    expect_error(lambda: app.change(resumed, '/api/setup', {
        'revision': first['revision'], 'changes': {'campaign': {'daily': 4}}}), 'another session')
    expect_error(lambda: app.change(resumed, '/api/profile', {'website': 'http://example.invalid',
                 'company': 'Example', 'profile': 'Automation', 'market': 'Founders'}), 'HTTPS')
    app.change(resumed, '/api/profile', {'website': 'https://example.invalid',
               'company': 'Example', 'profile': 'Automation', 'market': 'Founders'})
    app.change(resumed, '/api/campaign', {'geo': 'UK', 'count': 5, 'daily': 3, 'cap': 2})
    pipeline.add(resumed, [dict(email='lead@example.invalid', name='Example Lead', company='Target',
                               role='Founder', signal='Public expansion', verification='valid', demo=False)])
    row = resumed['prospects'][0]
    assert 'calendar:' not in row['draft']
    pipeline.save(resumed)
    with patch.object(providers, 'send', return_value={'threadId': 'mock-thread'}) as send:
        setup = connector.dispatch('get_campaign_setup', {})
        assert setup['company']['market'] == 'Founders'
        assert 'review_token' not in setup
        setup = connector.dispatch('save_campaign_setup', {'revision': setup['revision'],
            'changes': {'prospects': [row['id']]}})
        assert any('Gmail' in error for error in setup['errors']['campaign'])
        state = pipeline.load()
        assert state['prospects'][0]['status'] == 'Draft' and state['attempts'] == []
        assert not send.called
        mailbox = pipeline.connect_mailbox(state, 'sender@example.invalid',
                  {'access_token': 'mock-token', 'expires': time.time() + 3600})
        mailbox.update(signature='Test signature', daily=2, kind='Microsoft')
        reviewed = campaign_setup.review(state, True)
        assert reviewed['sender']['email'] == 'sender@example.invalid'
        assert 'Test signature' in reviewed['prospects'][0]['messages'][0]
        assert not any(reviewed['errors'].values())
        token = reviewed['review_token']
        with patch.object(app, 'LIVE', True):
            approval = connector_workspace.dispatch('get_campaign_send_approval', state, {})
            assert approval['ready'] and '?send_review=' + token in approval['url']
            assert approval['selected'] == [row['id']]
        assert not send.called and state['attempts'] == []
        args = {'prospect_id':row['id']}
        snapshot = connector_workspace.dispatch('get_sequence_draft',state,args)
        edit = {**args,'draft_revision':snapshot['draft_revision'],'subject':'Formatted',
                'initial':'Updated','followups':[],'delays':[],
                'html_bodies':['<p>Updated</p>'],'signature_enabled':[True]}
        connector_workspace.dispatch('save_formatted_sequence_draft',state,edit)
        expect_error(lambda: connector_workspace.dispatch('save_formatted_sequence_draft',state,edit), 'changed')
        assert not send.called and state['prospects'][0]['status'] == 'Draft' 
        lead = state['prospects'][0]
        fields = ('subject', 'draft', 'followup', 'followups', 'followup_delays', 'html_bodies', 'signature_enabled')
        individual_review = {
            'id': lead['id'], 'reviewed_setup': campaign_setup.revision(state),
            'reviewed_draft': {field: lead.get(field) for field in fields},
        }
        expect_error(lambda: app.change(state, '/api/queue', {
            **individual_review, 'reviewed_setup': first['revision']
        }), 'another session')
        lead['draft'] = 'Edited after review'
        expect_error(lambda: app.change(state, '/api/queue', individual_review), 'saved draft has changed')
        assert lead['status'] == 'Draft' and not send.called
        expect_error(lambda: campaign_setup.authorize(state, {'review_token': token}, True), 'review it again')
        current = campaign_setup.review(state, True)
        expect_error(lambda: campaign_setup.authorize(state, current, False), 'unresolved blockers')
        state['prospects'][0]['verification'] = 'unknown'
        expect_error(lambda: campaign_setup.authorize(state, current, True), 'unresolved blockers')
        state['prospects'][0]['verification'] = 'valid'
        with patch.object(app, 'LIVE', True):
            app.change(state, '/api/setup/authorize', {'review_token': current['review_token']})
            app.change(state, '/api/setup/authorize', {'review_token': current['review_token']})
        assert not send.called
        prospect = state['prospects'][0]
        assert prospect['status'] == 'Queued' and prospect['approved_daily'] == 3
        assert prospect['approved_mailbox_daily'] == 2 and prospect['approved_sender'] == mailbox['email']
        pipeline.save(state)
        with patch.object(pipeline, 'sync'):
            pipeline.tick(state, True)
            pipeline.tick(state, True)
        assert send.call_count == 1
        assert 'Edited after review' in send.call_args.args[4]
    pipeline.DATABASE.reset(context)
with tempfile.TemporaryDirectory() as scratch:
    context = pipeline.DATABASE.set(Path(scratch) / 'rotation.sqlite3')
    try:
        state = pipeline.load()
        app.change(state, '/api/profile', {'website':'https://example.org','company':'Example',
                   'profile':'Automation','market':'Founders'})
        app.change(state, '/api/campaign', {'geo':'UK','count':5,'daily':10,'cap':0})
        senders = ['first@example.org','second@example.org']
        for number, sender in enumerate(senders):
            box = pipeline.connect_mailbox(state,sender,{'refresh_token':'fake'})
            box.update(daily=5,signature=f'Signature {number}',kind='Microsoft')
        app.change(state,'/api/sending',{'mode':'rotate','accounts':senders})
        pipeline.add(state,[dict(email=f'lead{n}@example.org',name=f'Lead {n}',company='Example',
                                role='Founder',signal='',verification='valid',demo=False) for n in range(4)])
        rows = state['prospects']
        assert [row['draft_sender'] for row in rows] == senders * 2
        assert all(row['status']=='Draft' and row['due'] is None for row in rows)
        pipeline.save(state)
        state = pipeline.load()
        campaign_setup.save(state,{'revision':campaign_setup.revision(state),
                                    'changes':{'prospects':[row['id'] for row in rows]}})
        with patch.object(providers,'send') as send:
            review = campaign_setup.review(state,True)
            assert [row['sender'] for row in review['prospects']] == senders * 2
            assert 'Signature 1' in review['prospects'][1]['messages'][0]
            token = review['review_token']
            pipeline.mailboxes(state)[senders[1]]['paused'] = True
            expect_error(lambda: campaign_setup.authorize(state,{'review_token':token},True),'review it again')
            pipeline.mailboxes(state)[senders[1]]['paused'] = False
            campaign_setup.authorize(state,{'review_token':token},True)
            assert [row['approved_sender'] for row in state['prospects']] == senders * 2
            assert all(row['status']=='Queued' for row in state['prospects'])
            assert not send.called and not state['attempts']
    finally:
        pipeline.DATABASE.reset(context)

print('Passed new and resumed setup, workspace validation, MCP drafts, Gmail blocker, stale approval, and mock sending retry.')
