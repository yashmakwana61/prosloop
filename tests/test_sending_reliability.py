"""Exercise durable outreach reservations without delivering any email."""
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import billing
import pipeline as p
import providers


def queued_workspace(count, emails):
    state = p.load()
    app.change(state,'/api/profile',{'company':'Example','website':'https://example.invalid',
               'profile':'Automation','market':'Founders'})
    app.change(state,'/api/campaign',{'geo':'UK','count':5,'cap':1,'daily':25})
    for email in emails:
        p.connect_mailbox(state,email,{'access_token':'fixture'}).update(daily=5,kind='Microsoft')
    if len(emails)>1:
        app.change(state,'/api/sending',{'mode':'rotate','accounts':emails})
    p.add(state,[dict(email=f'lead{n}@example.invalid',name=f'Lead {n}',company='Example',
                      role='Founder',signal='',verification='valid',demo=False) for n in range(count)])
    for row in state['prospects']:
        p.queue(state,row,{'subject':'Fixture','draft':'Hello','followups':['Follow-up'],'delays':[3]},True,NOW)
    p.save(state)
    return state


NOW = datetime(2026,12,14,8,tzinfo=timezone.utc).timestamp()
with tempfile.TemporaryDirectory() as scratch, patch.object(billing,'plan_name',return_value='Growth'), \
        patch.object(p,'get_token',return_value='fixture'), patch.object(p,'sync'):
    ctx = p.DATABASE.set(Path(scratch) / 'full.sqlite3')
    addresses = [f'mailbox{n}@example.invalid' for n in range(5)]
    state = queued_workspace(30,addresses)
    p.mailboxes(state)[addresses[0]]['health_accepted'] = 99
    p.mailboxes(state)[addresses[0]]['limit_mode'] = 'managed'
    assert p.mailbox_daily(p.mailboxes(state)[addresses[0]]) == 25
    p.save(state)
    with patch.object(providers,'send',return_value={'threadId':'fixture'}) as send:
        with patch.object(p.time,'time',return_value=NOW+7):
            p.tick(state,True,NOW)
        assert send.call_count == 5
        state = p.load()
        detail = p.queue_details(state,state['prospects'][5],True,p.daily_usage(state,'2026-12-14'),None,NOW+30)
        assert detail['blocker']=='MAILBOX_PACING'
        assert detail['next_eligible_at']==NOW+p.MAILBOX_GAP
        p.tick(state,True,NOW+30)
        assert send.call_count == 5
        for slot in range(1,5):
            at = NOW+slot*p.MAILBOX_GAP
            with patch.object(p.time,'time',return_value=at+7):
                p.tick(state,True,at)
            state = p.load()
        assert send.call_count == 25
        assert p.mailboxes(state)[addresses[0]]['health_check']['accepted']==100
        for address in addresses:
            assert sum(call.args[1] == address for call in send.call_args_list) == 5
        waiting = [row for row in state['prospects'] if row['status']=='Waiting']
        queued = [row for row in state['prospects'] if row['status']=='Queued']
        assert len(waiting)==25 and len(queued)==5
        assert waiting[0]['due']==NOW+7+3*p.DAY
        usage = p.daily_usage(state,'2026-12-14')
        detail = p.queue_details(state,queued[0],True,usage,None,NOW+5*p.MAILBOX_GAP)
        assert detail['blocker'] in {'MAILBOX_DAILY_LIMIT_REACHED','CAMPAIGN_DAILY_LIMIT_REACHED'}
        assert detail['next_eligible_at']==NOW+16*3600
        assert billing.email_reconciliation(state)['accepted_linked_this_period']==25
        state['campaign'].update(start_hour=9,end_hour=10)
        assert not p.within_sending_hours(state,state['campaign'],NOW)
        assert p.next_sending_day(state,NOW,state['campaign']) == NOW+3600
    p.DATABASE.reset(ctx)

    ctx = p.DATABASE.set(Path(scratch) / 'race.sqlite3')
    state = queued_workspace(1,addresses[:1])
    stale = p.load()
    row = state['prospects'][0]
    assert p.reserve_send(state,row,addresses[0],'main',NOW,'<first@fixture>')
    assert not p.reserve_send(stale,stale['prospects'][0],addresses[0],'main',NOW,'<duplicate@fixture>')
    with patch.object(providers,'send') as send:
        p.tick(p.load(),True,NOW)
        assert not send.called
    report = billing.email_reconciliation(p.load())
    assert report['usage_attempts_this_period']==report['unconfirmed_linked_this_period']==1
    assert report['provider_accepted_lifetime']==0
    p.DATABASE.reset(ctx)

print('Passed 25-slot rotation, limits, next eligibility, restart, acceptance timing, duplicate reservation and usage reconciliation.')
