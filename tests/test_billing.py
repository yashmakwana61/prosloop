"""Offline credit, concurrency, Razorpay, renewal and refund regression tests."""
import json
import hashlib
import hmac
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app, billing, payments, pipeline, onboarding, campaign_setup


def denied(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('Expected denial')


def leads(offset,count):
    return [dict(email=f'person{i}@example.org') for i in range(offset,offset+count)]


with tempfile.TemporaryDirectory() as folder:
    root=Path(folder)
    path=root/('9'*64+'.sqlite3')
    pipeline.DATABASE.set(path)
    state=pipeline.load()
    pipeline.save(state)
    anchor=int(datetime(2024,2,29,14,tzinfo=timezone.utc).timestamp())
    with patch('billing.time.time',return_value=anchor):
        assert billing.summary(state)['remaining']['research']==75
        def failed_write(db,rows):
            raise ValueError('Simulated storage failure')
        denied(lambda:billing.reveal(state,leads(0,1),persist=failed_write))
        assert billing.summary(state)['used']['research']==0
        assert billing.reveal(state,leads(0,1))[1]==1
        assert billing.reveal(state,[dict(email=' PERSON0@EXAMPLE.ORG ')])[1]==0
        def concurrent(i):
            pipeline.DATABASE.set(path)
            return billing.reveal(state,leads(1+20*i,20))[1]
        with ThreadPoolExecutor(8) as pool:
            assert sum(pool.map(concurrent,range(8)))==74
        denied(lambda:billing.begin_search(state,10))
        assert billing.reveal(state,leads(200,4))==([],0)
    for month in range(1,12):
        with patch('billing.time.time',return_value=billing.shift(anchor,month)):
            assert billing.summary(state)['remaining']['research']==75
            assert billing.reveal(state,leads(month*1000,100))[1]==75
            assert billing.summary(state)['used']['research']==75*(month+1)
    with patch('billing.time.time',return_value=billing.shift(anchor,12)-1):
        denied(lambda:billing.begin_search(state,1))
        assert billing.summary(state)['used']['research']==900
    with patch('billing.time.time',return_value=billing.shift(anchor,12)):
        assert billing.summary(state)['remaining']['research']==75
        assert billing.reveal(state,leads(0,1))[1]==0
    with patch('billing.time.time',return_value=anchor):
        growth=dict(state,subscription=dict(start=anchor,until=billing.shift(anchor,1),tier='Growth'))
        with billing.ledger() as db:
            billing.record(db,'emails',str(anchor),20000)
        assert billing.allowance(growth,'emails',100)==100
        billing.spend(growth,'emails')
        view=billing.summary(growth)
        assert view['remaining']['emails'] is None and view['used']['emails']==20001
        denied(lambda:billing.spend(state,'emails'))
        denied(lambda:billing.spend(dict(state,subscription=dict(growth['subscription'],tier='Founder')),'emails'))
    pipeline.connect_mailbox(state,'a@example.org',{'access_token':'test'})
    denied(lambda:pipeline.connect_mailbox(state,'b@example.org',{'access_token':'test'}))
    denied(lambda:onboarding.switch(state,dict(revision=campaign_setup.revision(state),name='Denied')))
    state=pipeline.load()
    now=int(time.time())
    env=dict(RAZORPAY_KEY_ID='rzp_test_fixture',RAZORPAY_KEY_SECRET='fixture',RAZORPAY_MODE='test',
             RAZORPAY_WEBHOOK_SECRET='fixturehook',RAZORPAY_FOUNDER_MONTHLY='plan_1')
    def event(name,entities,invalid=False):
        raw=json.dumps(dict(event=name,payload={k:{'entity':v} for k,v in entities.items()})).encode()
        signature=hmac.new(b'fixturehook',raw,hashlib.sha256).hexdigest()
        payments.webhook(root,raw,{'X-Razorpay-Signature':'bad' if invalid else signature},app.workspace_lock)
    with patch.dict(os.environ,env),patch.object(payments,'api') as provider:
        provider.side_effect=[dict(item=dict(amount=1900,currency='USD'),period='monthly',interval=1),
                              dict(id='sub_1',short_url='https://rzp.io/sub')]
        action=lambda:payments.action(state,'/api/billing/checkout',dict(tier='Founder',cycle='monthly',amount=1))
        assert action()==action() and provider.call_count==2
        assert billing.plan_name(state)=='Free'
        with patch.dict(os.environ, {'LOOP_OWNER_WORKSPACE':path.stem}):
            owner_access = billing.summary(state)
            assert owner_access['name']=='Growth' and owner_access['status']=='complimentary'
            assert owner_access['limits']['mailboxes']==10 and owner_access['remaining']['emails'] is None
            denied(lambda:payments.action(state,'/api/billing/checkout',dict(pack=250)))
            assert provider.call_count==2
            other=pipeline.DATABASE.set(root/('4'*64+'.sqlite3'))
            try:
                assert billing.plan_name(state)=='Free'
            finally:
                pipeline.DATABASE.reset(other)
        notes=provider.call_args.args[1]['notes']
        assert payments.options(state)['pending_checkouts'][0]['id']=='sub_1'
        provider.side_effect=[dict(status='active',paid_count=1)]
        assert 'waiting for verified' in payments.action(state,'/api/billing/status',{'id':'sub_1'})['message']
        assert billing.plan_name(state)=='Free'
        sub=dict(id='sub_1',notes=notes,plan_id='plan_1',current_start=now,current_end=now+30*86400)
        payment=dict(id='pay_1',amount=1900,status='captured',currency='USD',created_at=now)
        charge=lambda:event('subscription.charged',dict(subscription=sub,payment=payment))
        denied(lambda:event('subscription.charged',dict(subscription=sub,payment=payment),True))
        denied(lambda:event('subscription.charged',dict(subscription=sub,payment=dict(payment,amount=1))))
        charge();charge()
        state=pipeline.load()
        assert len(state['receipts'])==1 and billing.plan_name(state)=='Founder'
        onboarding.switch(state,dict(revision=campaign_setup.revision(state),name='Second'))
        assert len(onboarding.campaigns(state))==2
        pipeline.save(state)
        billing.spend(state,'ai')
        charge()
        assert billing.summary(pipeline.load())['used']['ai']==1
        provider.side_effect=None
        provider.return_value=dict(id='plink_2',short_url='https://rzp.io/top')
        payments.action(state,'/api/billing/checkout',dict(pack=250))
        link=dict(id='plink_2',notes=provider.call_args.args[1]['notes'],status='paid')
        pack=dict(payment=dict(payment,id='pay_2',amount=700),payment_link=link)
        event('payment_link.paid',pack);event('payment_link.paid',pack)
        assert billing.summary(pipeline.load())['packs']==250
        with patch.dict(os.environ,RAZORPAY_MODE='live'):
            assert billing.plan_name(pipeline.load())=='Free'
            assert billing.summary(pipeline.load())['packs']==0
        provider.return_value={'amount_refunded':700}
        event('refund.processed',dict(refund=dict(payment_id='pay_2')))
        event('refund.processed',dict(refund=dict(payment_id='pay_2')))
        assert billing.summary(pipeline.load())['packs']==0
        provider.return_value={'amount_refunded':1900}
        event('refund.processed',dict(refund=dict(payment_id='pay_1')))
        assert billing.plan_name(pipeline.load())=='Free'
        charge()
        assert billing.plan_name(pipeline.load())=='Free'
        # A later valid paid cycle can recover an account after a refund.
        sub.update(current_start=now+30*86400,current_end=now+60*86400)
        payment.update(id='pay_3',created_at=sub['current_start'])
        with patch('time.time',return_value=sub['current_start']):
            charge()
            assert billing.plan_name(pipeline.load())=='Founder'
            provider.return_value={'status':'pending'}
            for _ in range(2):
                event('subscription.pending',dict(subscription=sub))
            assert pipeline.load()['subscription']['until']==sub['current_end']+3*86400
            provider.return_value={'status':'cancelled'}
            event('subscription.cancelled',dict(subscription=sub))
            assert pipeline.load()['subscription']['until']==sub['current_end']
        with patch('time.time',return_value=sub['current_end']),patch.dict(os.environ,RAZORPAY_GROWTH_ANNUAL='plan_year'):
            assert billing.plan_name(pipeline.load())=='Free'
            provider.side_effect=[dict(item=dict(amount=49000,currency='USD'),period='yearly',interval=1),
                                  dict(id='sub_2',short_url='https://rzp.io/annual')]
            assert payments.action(pipeline.load(),'/api/billing/checkout',dict(tier='Growth',cycle='annual'))['redirect'].endswith('annual')
print('Passed 900 annual credits, monthly grants, concurrent requests, duplicates, mailbox and campaign caps, signed payments, retries and refunds.')
