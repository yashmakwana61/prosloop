"""One transactional entitlement ledger per authenticated workspace. All times UTC."""
import calendar
import hashlib
import os
import re
import sqlite3
import time
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

import pipeline

PLANS = {
    'Free': dict(research=900, verification=25, ai=5, mailboxes=1, emails=500, campaigns=1, monthly=0, annual=0),
    'Founder': dict(research=1000, verification=500, ai=200, mailboxes=3, emails=5000, campaigns=5, monthly=19, annual=190),
    'Growth': dict(research=3500, verification=2000, ai=1000, mailboxes=10, emails=None, campaigns=20, monthly=49, annual=490),
}
PACKS = {250:7, 1000:19, 3000:49}


def managed():
    return bool(re.fullmatch('[a-f0-9]{64}', Path(pipeline.database_path()).stem)) or os.getenv('LOOP_MANAGED') == '1'


def shift(start, months):
    dt = datetime.fromtimestamp(start, timezone.utc)
    year, m = divmod(dt.year * 12 + dt.month - 1 + months, 12)
    return int(dt.replace(year=year, month=m+1, day=min(dt.day, calendar.monthrange(year, m+1)[1])).timestamp())


def period(start, now):
    first, today = (datetime.fromtimestamp(t, timezone.utc) for t in (start, now))
    n = max(0, (today.year-first.year)*12+today.month-first.month)
    return max(0, n-int(shift(start, n)>now))


@contextmanager
def ledger():
    with closing(sqlite3.connect(pipeline.database_path(),timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_deleted'").fetchone():
            raise ValueError('This ProsLoop workspace was deleted.')
        db.execute('CREATE TABLE IF NOT EXISTS meter (id INTEGER PRIMARY KEY CHECK(id=1), anchor INTEGER NOT NULL)')
        db.execute('INSERT OR IGNORE INTO meter VALUES (1,?)',(int(time.time()),))
        db.execute('CREATE TABLE IF NOT EXISTS charges (id INTEGER PRIMARY KEY, at INTEGER, kind TEXT, bucket TEXT, units INTEGER, fingerprint TEXT UNIQUE)')
        db.execute('CREATE INDEX IF NOT EXISTS charge_period ON charges(bucket,kind)')
        yield db


def complimentary_growth():
    owner = os.getenv('LOOP_OWNER_WORKSPACE', '').strip()
    return bool(re.fullmatch('[a-f0-9]{64}', owner) and Path(pipeline.database_path()).stem == owner)


def plan_name(state):
    if complimentary_growth():
        return 'Growth'
    sub = state.get('subscription', {})
    if sub.get('mode') and sub['mode']!=os.getenv('RAZORPAY_MODE','test'):
        return 'Free'
    if sub.get('until',0)>time.time() and sub.get('tier') in PLANS and not sub.get('revoked'):
        return sub['tier']
    workspace = Path(pipeline.database_path()).stem
    if not sub and workspace and workspace in os.getenv('LOOP_PAID_WORKSPACES','').split(','):
        return 'Founder'
    return 'Free'


def balance(state, db, history=False):
    now = int(time.time())
    anchor = db.execute('SELECT anchor FROM meter').fetchone()[0]
    name = plan_name(state)
    free = name == 'Free'
    complimentary = complimentary_growth()
    start = anchor if free or complimentary else state.get('subscription',{}).get('start',anchor)
    n = period(start, now)
    month = str(shift(start,n))
    year = 'year-'+str(shift(anchor, n-n%12)) if free else month
    limits = dict(PLANS[name])
    if free:
        limits['research'] = min(900,75*(1+n%12))
    used = {}
    for kind in ('ai','verification','emails','research'):
        bucket = year if kind=='research' else month
        used[kind] = db.execute('SELECT coalesce(sum(units),0) FROM charges WHERE kind=? AND bucket=?',(kind,bucket)).fetchone()[0]
    used['mailboxes'] = sum(bool(b.get('tokens')) for b in state.get('mailboxes',{}).values())
    remaining = {k:None if limits[k] is None else max(0,limits[k]-v) for k,v in used.items()}
    packs = db.execute("SELECT coalesce(sum(units),0) FROM charges WHERE kind='pack' AND bucket=?",(os.getenv('RAZORPAY_MODE','test'),)).fetchone()[0]
    remaining['research'] += max(0,packs)
    sub = state.get('subscription',{})
    result = dict(name=name, limits=limits, used=used, remaining=remaining, packs=max(0,packs),
                  refresh=shift(start,n+1), anniversary=shift(anchor,12*(1+period(anchor,now)//12)),
                  status='complimentary' if complimentary else (sub.get('status','active') if sub.get('until',0)>now else ('expired' if sub.get('until') else 'active')),
                  until=None if complimentary else sub.get('until'), cycle=None if complimentary else sub.get('cycle'), month=month, research_bucket=year)
    if history:
        result['history'] = [dict(at=a,kind=k,units=u) for a,k,u in db.execute(
            "SELECT at,kind,units FROM charges WHERE kind!='search' ORDER BY id DESC LIMIT 40")]
    return result


def summary(state, history=False):
    with ledger() as db:
        return balance(state,db,history)


def record(db, kind, bucket, units, key=None):
    db.execute('INSERT INTO charges(at,kind,bucket,units,fingerprint) VALUES(?,?,?,?,?)',
               (int(time.time()),kind,bucket,units,key))


def allowance(state, kind, requested=1):
    if type(requested) is not int or requested<1:
        raise ValueError('Choose a positive count.')
    left = summary(state)['remaining'][kind]
    if left is None:
        return requested
    if not left:
        raise ValueError(f'No {kind} credits left. Check Subscription & Billing for renewal or upgrade options.')
    return min(requested,left)


def charge(state, kind, db, key=None):
    view = balance(state,db)
    if kind not in ('verification','ai','emails') or view['remaining'][kind]==0:
        raise ValueError(f'No {kind} credits left. Open Subscription & Billing.')
    record(db,kind,view['month'],1,key)


def spend(state, kind, key=None):
    with ledger() as db:
        charge(state, kind, db, key)


def email_reconciliation(state):
    events = {event['id']:event for row in state['prospects'] for event in row.get('send_events',[])}
    with ledger() as db:
        month = balance(state,db)['month']
        charges = db.execute("SELECT fingerprint FROM charges WHERE kind='emails' AND bucket=?",
                             (month,)).fetchall()
    linked = [key[5:] for (key,) in charges if key and key.startswith('send:')]
    return {
        'usage_attempts_this_period':len(charges),
        'self_test_attempts_this_period':sum(bool(key and key.startswith('test:')) for (key,) in charges),
        'legacy_usage_attempts_this_period':sum(key is None for (key,) in charges),
        'accepted_linked_this_period':sum(events.get(key,{}).get('outcome')=='accepted' for key in linked),
        'unconfirmed_linked_this_period':sum(events.get(key,{}).get('outcome')=='uncertain' for key in linked),
        'unmatched_linked_charges_this_period':sum(key not in events for key in linked),
        'provider_accepted_lifetime':sum(row['sent'] for row in state['prospects'] if not row['demo']),
    }


def begin_search(state, count):
    count = allowance(state,'research',count)
    with ledger() as db:
        now = int(time.time())
        db.execute("DELETE FROM charges WHERE kind='search' AND at<?",(now-3600,))
        if db.execute("SELECT count(*) FROM charges WHERE kind='search'").fetchone()[0]>=60:
            raise ValueError('Too many searches. Please try again in an hour.')
        record(db,'search','',0)
    return count


def reveal(state, rows, *, persist=None):
    """Commit charges before exposing results. Concurrent searches cannot overspend."""
    with ledger() as db:
        view = balance(state,db)
        base = max(0,view['limits']['research']-view['used']['research'])
        packs = view['packs']
        included, charged = [], 0
        seen = {pipeline.email_key(p['email']) for p in state['prospects']}
        for row in rows:
            address = pipeline.email_key(row['email'])
            if address in seen or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', address):
                continue
            seen.add(address)
            key = 'lead:'+hashlib.sha256(address.encode()).hexdigest()
            if not db.execute('SELECT 1 FROM charges WHERE fingerprint=?',(key,)).fetchone():
                if base:
                    record(db,'research',view['research_bucket'],1,key)
                    base -= 1
                elif packs:
                    record(db,'pack',os.getenv('RAZORPAY_MODE','test'),-1,key)
                    packs -= 1
                else:
                    continue
                charged += 1
            included.append(row)
        if persist:
            persist(db,included)
        return included,charged


def mailbox_allowed(state, key):
    if not managed():
        return True
    connected = [k for k,b in state.get('mailboxes',{}).items() if b.get('tokens')]
    return key in (connected if key in connected else connected+[key])[:PLANS[plan_name(state)]['mailboxes']]


def require_mailbox(state,key):
    if not mailbox_allowed(state,key):
        raise ValueError('Mailbox limit reached. Upgrade in Subscription & Billing or reconnect an included mailbox.')
