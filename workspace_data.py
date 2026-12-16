"""Workspace data portability, contact deletion, and aggregate admin reporting."""
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import sqlite3
from contextlib import closing

import accounts
import contact_lists
import os
import pipeline

EXPORT_FIELDS = ('profile','campaign','campaign_slots','onboarding','sending','prospects',
                 'contact_lists','daily_report','report_settings')
CONTACT_FIELDS = ('id','campaign_id','name','company','email','role','signal','source','email_source',
                  'verification','status','due','sent','subject','draft','followup','followups',
                  'followup_delays','html_bodies','signature_enabled','reply','approved_sender',
                  'first_sent','send_events')


def export(state):
    result = {key:state[key] for key in EXPORT_FIELDS if key in state and key != 'prospects'}
    result['prospects'] = [{key:row[key] for key in CONTACT_FIELDS if key in row}
                           for row in state['prospects'] if not row['demo']]
    result['mailboxes'] = [{key:box.get(key) for key in ('email','name','signature','signature_html',
                            'signature_image','kind','daily','paused','limit_mode')}
                           for box in pipeline.mailboxes(state).values() if not box.get('removed')]
    return {'version':1,'exported_at':datetime.now(timezone.utc).isoformat(),'workspace':result}


def delete_contacts(state, ids):
    if not isinstance(ids,list) or not 1 <= len(ids) <= 100 or any(not isinstance(key,str) for key in ids):
        raise ValueError('Select up to 100 contacts.')
    targets = set(ids)
    known = {row['id'] for row in state['prospects'] if not row['demo']}
    if not targets <= known:
        raise ValueError('Some selected contacts are unavailable. Reload the pipeline.')
    for row in state['prospects']:
        if row['id'] in targets and (row['sent'] or row['status'] in
                                      {'Opted out','Rejected','Bounced','Reply to review','Meeting booked','Delivery needs review'}):
            pipeline.keep_suppression(state,row['email'])
    state['prospects'] = [row for row in state['prospects'] if row['id'] not in targets]
    for record in contact_lists.lists(state).values():
        record['prospect_ids'] = [key for key in record['prospect_ids'] if key not in targets]
    for draft in [state.get('setup',{}), *(slot.get('setup',{}) for slot in state.get('campaign_slots',{}).values())]:
        if 'prospects' in draft:
            draft['prospects'] = [key for key in draft['prospects'] if key not in targets]


def is_admin(workspace):
    configured = {item.strip() for item in os.getenv('LOOP_ADMIN_WORKSPACES','').split(',')}
    return bool(re.fullmatch('[0-9a-f]{64}',workspace) and workspace in configured)


def revoke_identity(root, workspace):
    # Store no provider identity in the tombstone. The workspace ID is already an opaque hash.
    with accounts.database(root) as db:
        matches = [(email,) for (email,) in db.execute('SELECT email FROM accounts')
                   if accounts.workspace('email',email) == workspace]
        db.executemany('DELETE FROM accounts WHERE email=?',matches)


def aggregate(root):
    totals = dict(workspaces=0,active_campaigns=0,campaigns=0,contacts=0,provider_accepted=0,
                  queued=0,usage={})
    users = set()
    with accounts.database(root) as db:
        verified = [accounts.workspace('email',email) for (email,) in
                    db.execute('SELECT email FROM accounts WHERE pending_token IS NULL')]
    users.update(identity for identity in verified if not pipeline.deleted(root / (identity + '.sqlite3')))
    for path in Path(root).glob('*.sqlite3'):
        if not re.fullmatch('[0-9a-f]{64}',path.stem) or pipeline.deleted(path):
            continue
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'workspace' not in tables:
                continue
            row = db.execute('SELECT data FROM workspace WHERE id=1').fetchone()
            if not row:
                continue
            state = json.loads(row[0])
            totals['workspaces'] += 1
            users.add(path.stem)
            totals['campaigns'] += len(state.get('campaign_slots',{})) or 1
            live = set()
            for lead in state.get('prospects',[]):
                if lead.get('demo'):
                    continue
                totals['contacts'] += 1
                totals['provider_accepted'] += lead.get('sent',0)
                totals['queued'] += int(lead['status']=='Queued')
                if lead['status'] in pipeline.READY:
                    live.add(lead.get('campaign_id','main'))
            totals['active_campaigns'] += len(live)
            if 'charges' in tables:
                for kind, units in db.execute("SELECT kind,sum(units) FROM charges WHERE kind IN ('emails','verification','research','ai') GROUP BY kind"):
                    totals['usage'][kind] = totals['usage'].get(kind,0) + units
    totals['users'] = len(users)
    return totals
