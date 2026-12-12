"""Server-priced Razorpay subscriptions and prepaid lead packs. Never trust a browser callback."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit

import billing
import pipeline
import providers


def enabled():
    mode = os.getenv('RAZORPAY_MODE','test')
    return (mode in ('test','live') and os.getenv('RAZORPAY_KEY_ID','').startswith('rzp_'+mode+'_')
            and bool(os.getenv('RAZORPAY_KEY_SECRET') and os.getenv('RAZORPAY_WEBHOOK_SECRET')))


def plan_id(tier,cycle):
    return os.getenv(f'RAZORPAY_{tier.upper()}_{cycle.upper()}','')


def pending_orders(state):
    mode = os.getenv('RAZORPAY_MODE','test')
    now = time.time()
    return [order for order in state.get('checkout_orders', {}).values()
            if order['mode'] == mode and not order.get('paid') and not order.get('closed')
            and order['created'] + 7 * 86400 > now][-10:]


def options(state):
    return dict(plans=billing.PLANS, packs=billing.PACKS, checkout=enabled(),
                mode=os.getenv('RAZORPAY_MODE','test'),
                offers=[f'{t}-{c}' for t in ('Founder','Growth') for c in ('monthly','annual') if enabled() and plan_id(t,c)],
                receipts=list(state.get('receipts',{}).values())[-30:],
                pending_checkouts=[{key: order[key] for key in ('id','created','amount','tier','cycle','pack') if key in order}
                                   for order in pending_orders(state)],
                subscription_id=state.get('subscription',{}).get('id',''))


def api(path,data=None):
    if not enabled():
        raise ValueError('Checkout is not configured. No payment was taken.')
    raw = os.environ['RAZORPAY_KEY_ID']+':'+os.environ['RAZORPAY_KEY_SECRET']
    auth = 'Basic '+base64.b64encode(raw.encode()).decode()
    return providers.request('https://api.razorpay.com/v1/'+path,data,headers={'Authorization':auth})[1]


def trusted(url):
    parts=urlsplit(url or '')
    if parts.scheme!='https' or parts.hostname not in ('rzp.io','rzp.in','razorpay.com','payments.razorpay.com','invoice.razorpay.com'):
        raise ValueError('No secure Razorpay payment link is available.')
    return url


def action(state,path,data):
    if not enabled() or not re.fullmatch('[a-f0-9]{64}',Path(pipeline.database_path()).stem):
        raise ValueError('Billing is unavailable for this workspace.')
    if path.endswith('/status'):
        order = next((item for item in pending_orders(state) if item['id'] == data.get('id')), None)
        if not order:
            return {'message':'This checkout is no longer pending. Check Billing history and your plan.'}
        info = api(('payment_links/' if 'pack' in order else 'subscriptions/') + order['id'])
        status = info.get('status')
        if status == 'paid' or isinstance(info.get('paid_count'), int) and info['paid_count'] > 0:
            return {'message':'Razorpay recorded a payment. ProsLoop is waiting for verified payment confirmation. If access remains unavailable, contact support with this checkout reference: ' + order['id']}
        if status in ('cancelled','expired','completed'):
            return {'message':'This checkout is closed. Check Billing history before starting another checkout.'}
        return {'message':'Razorpay has not recorded a completed payment for this checkout.'}
    sub=state.get('subscription',{})
    now=int(time.time())
    if path.endswith('/cancel') or path.endswith('/manage'):
        if not sub.get('id'):
            raise ValueError('No active recurring subscription.')
        route='subscriptions/'+sub['id']
        if path.endswith('/manage'):
            return {'redirect':trusted(api(route)['short_url'])}
        if data.get('confirm')!=sub['id']:
            raise ValueError('Review the current subscription first.')
        if sub.get('status')!='cancelling':
            api(route+'/cancel',{'cancel_at_cycle_end':1})
            sub['status']='cancelling'
            pipeline.save(state)
        return {'message':'Cancellation scheduled for the end of the paid term.'}
    if state.get('complimentary_growth') is True:
        raise ValueError('This workspace has complimentary Growth access and does not need checkout.')
    reference=secrets.token_hex(16)
    notes={'workspace':Path(pipeline.database_path()).stem,'ref':reference}
    order={'created':now,'mode':os.getenv('RAZORPAY_MODE','test')}
    if 'pack' in data:
        pack=data['pack']
        if type(pack)!=int or pack not in billing.PACKS:
            raise ValueError('Choose a listed credit pack.')
        order.update(pack=pack,amount=100*billing.PACKS[pack])
    else:
        tier,cycle=data.get('tier'),data.get('cycle')
        if tier not in ('Founder','Growth') or cycle not in ('monthly','annual') or not plan_id(tier,cycle):
            raise ValueError('This plan is not available yet.')
        if sub.get('until',0)>now or sub.get('status') in ('pending','halted','active'):
            raise ValueError('Manage or cancel the existing subscription first.')
        order.update(tier=tier,cycle=cycle,plan=plan_id(tier,cycle),amount=100*billing.PLANS[tier][cycle])
    orders=state.setdefault('checkout_orders',{})
    for old in orders.values():
        if old['mode']!=order['mode'] or old.get('closed') or old.get('paid'):
            continue
        if old.get('pack')==order.get('pack') and old['created']+86400>now:
            if old.get('plan')!=order.get('plan'):
                raise ValueError('An earlier checkout is still pending. Finish it or wait for it to expire.')
            return {'redirect':trusted(old['url'])}
    if 'pack' in order:
        response=api('payment_links',dict(amount=order['amount'],currency='USD',reference_id=reference,
                     description=f"ProsLoop {pack} LeadEngine credits",notes=notes,expire_by=now+86400))
    else:
        spec=api('plans/'+order['plan'])
        if (spec['item']['amount']!=order['amount'] or spec['item']['currency']!='USD'
                or spec['period']!=('yearly' if cycle=='annual' else 'monthly') or spec['interval']!=1):
            raise ValueError('Razorpay plan settings differ from the listed price or cycle.')
        response=api('subscriptions',dict(plan_id=order['plan'],quantity=1,total_count=120 if cycle=='monthly' else 10,
                                         customer_notify=1,notes=notes,expire_by=now+86400))
    order.update(id=response['id'],url=trusted(response['short_url']))
    orders[reference]=order
    pipeline.save(state)
    return {'redirect':order['url']}


def webhook(root,raw,headers,lock):
    if not enabled() or not hmac.compare_digest(hmac.new(os.environ['RAZORPAY_WEBHOOK_SECRET'].encode(),raw,
            hashlib.sha256).hexdigest(),headers.get('X-Razorpay-Signature','')):
        raise ValueError()
    event=json.loads(raw)
    kind=event['event']
    payload=event['payload']
    def entity(key):
        return payload.get(key,{}).get('entity',{})
    refund=kind=='refund.processed'
    if not (kind.startswith('subscription.') or kind=='payment_link.paid' or refund):
        return
    record=entity('subscription') or entity('payment_link')
    payment=entity('payment')
    pid=entity('refund').get('payment_id') if refund else payment.get('id')
    if refund:
        if not re.fullmatch('pay_[a-zA-Z0-9]+',pid or ''):
            raise ValueError()
        for path in root.glob('*.sqlite3'):
            if not re.fullmatch('[0-9a-f]{64}',path.stem):
                continue
            with lock(path):
                context=pipeline.DATABASE.set(path)
                try:
                    state=pipeline.load()
                    receipt=state.get('receipts',{}).get(pid)
                    if receipt and receipt['mode']==os.getenv('RAZORPAY_MODE','test'):
                        current=api('payments/'+pid)
                        amount=current['amount_refunded']
                        if amount<=receipt.get('refunded',0):
                            return
                        if receipt.get('pack'):
                            reversal=receipt['pack']*amount//receipt['amount']
                            with billing.ledger() as db:
                                prior=db.execute("SELECT coalesce(sum(units),0) FROM charges WHERE fingerprint LIKE ?",('refund:'+pid+':%',)).fetchone()[0]
                                if reversal>-prior:
                                    billing.record(db,'pack',receipt['mode'],-reversal-prior,'refund:'+pid+':'+str(amount))
                        elif amount>=receipt['amount'] and state.get('subscription',{}).get('last_payment')==pid:
                            state['subscription'].update(revoked=True,until=0,status='refunded')
                        receipt['refunded']=amount
                        pipeline.save(state)
                        return
                finally:
                    pipeline.DATABASE.reset(context)
        raise RuntimeError('Payment receipt has not arrived yet.')
    notes=record.get('notes') or {}
    workspace=notes.get('workspace','')
    if not workspace:
        return
    if not re.fullmatch('[0-9a-f]{64}',workspace):
        raise ValueError()
    path=root/(workspace+'.sqlite3')
    if not path.is_file():
        raise ValueError()
    with lock(path):
        context=pipeline.DATABASE.set(path)
        try:
            state=pipeline.load()
            order=state.get('checkout_orders',{}).get(notes.get('ref'))
            if not order or order['id']!=record['id'] or order['mode']!=os.getenv('RAZORPAY_MODE','test'):
                raise ValueError()
            receipts=state.setdefault('receipts',{})
            if kind in ('subscription.charged','payment_link.paid'):
                if pid in receipts:
                    return
                if (not re.fullmatch('pay_[a-zA-Z0-9]+',pid or '') or payment['status']!='captured'
                        or payment['currency']!='USD' or payment['amount']!=order['amount']):
                    raise ValueError()
                receipt=dict(mode=order['mode'],payment=pid,amount=order['amount'],at=payment['created_at'],pack=order.get('pack'))
                if 'pack' in order:
                    if kind!='payment_link.paid' or record['status']!='paid' or order.get('paid'):
                        raise ValueError()
                    with billing.ledger() as db:
                        if not db.execute('SELECT 1 FROM charges WHERE fingerprint=?',('purchase:'+pid,)).fetchone():
                            billing.record(db,'pack',order['mode'],order['pack'],'purchase:'+pid)
                else:
                    if kind!='subscription.charged' or record['plan_id']!=order['plan']:
                        raise ValueError()
                    old=state.get('subscription',{})
                    if record['current_end']>max(old.get('paid_through',0),time.time()):
                        state['subscription']=dict(id=record['id'],mode=order['mode'],tier=order['tier'],cycle=order['cycle'],
                            status='active',start=record['current_start'],until=record['current_end'],
                            paid_through=record['current_end'],last_payment=pid)
                order['paid']=True
                receipts[pid]=receipt
            elif kind in ('subscription.cancelled','subscription.expired','subscription.completed','subscription.pending','subscription.halted','subscription.paused','subscription.resumed'):
                current=api('subscriptions/'+order['id'])
                if current['status'] in ('cancelled','expired','completed'):
                    order['closed']=True
                sub=state.get('subscription',{})
                if sub.get('id')==order['id']:
                    sub['status']=current['status']
                    if current['status']=='pending' and not sub.get('grace'):
                        sub['grace']=True
                        sub['until']=sub['paid_through']+3*86400
                    elif current['status']!='pending':
                        sub['until']=min(sub['until'],sub['paid_through'])
            pipeline.save(state)
        finally:
            pipeline.DATABASE.reset(context)
