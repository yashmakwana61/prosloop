"""Workspace contact lists and campaign overview."""
import secrets
from collections import Counter

import campaign_setup
import onboarding
import pipeline


def lists(state):
    return state.get('contact_lists', {})


def public(state):
    records = lists(state)
    existing = {row['id'] for row in state['prospects'] if not row['demo']}
    return {'revision':campaign_setup.stamp(records),
            'lists':[{'id':key,'name':record['name'],
                      'prospect_ids':[identifier for identifier in record['prospect_ids'] if identifier in existing]}
                     for key,record in records.items()]}


def save(state,data):
    if data.get('revision') != public(state)['revision']:
        raise ValueError('Lists changed in another session. Reload before saving.')
    records = state.setdefault('contact_lists',{})
    key = data.get('id')
    existing = records.get(key) if isinstance(key,str) else None
    action = data.get('action')
    if action == 'create':
        name = data.get('name')
        if not isinstance(name,str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError('Enter a list name up to 80 characters.')
        if any(record['name'].casefold()==name.strip().casefold() for record in records.values()):
            raise ValueError('A list with that name already exists.')
        key = secrets.token_hex(8)
        records[key] = {'name':name.strip(),'prospect_ids':[]}
    elif action in ('add','remove') and existing:
        ids = data.get('prospect_ids')
        available = {row['id'] for row in state['prospects'] if not row['demo']}
        if not isinstance(ids,list) or not 1 <= len(ids) <= 100 or any(
                not isinstance(identifier,str) or identifier not in available for identifier in ids):
            raise ValueError('Select up to 100 contacts from this workspace.')
        if action == 'add':
            existing['prospect_ids'] = list(dict.fromkeys([*existing['prospect_ids'],*ids]))
        else:
            removed = set(ids)
            existing['prospect_ids'] = [identifier for identifier in existing['prospect_ids'] if identifier not in removed]
    else:
        raise ValueError('Choose an existing list.')
    return key


def availability(state, row):
    if row['status'] != 'Draft':
        return 'Already active or closed'
    if row.get('verification') != 'valid':
        return 'Needs mailbox verification'
    draft_id = row['id']
    current = state.get('campaign_id','main')
    for key,slot in state.get('campaign_slots',{}).items():
        if key != current and draft_id in slot.get('setup',{}).get('prospects',[]):
            return 'Selected for review in another campaign'
    if draft_id in state.get('setup',{}).get('prospects',[]):
        return 'Already in this review'
    return ''


def review(state,data):
    records = lists(state)
    key = data.get('id')
    record = records.get(key) if isinstance(key,str) else None
    if not record or data.get('list_revision') != public(state)['revision']:
        raise ValueError('The list changed. Reload it before selecting contacts.')
    ids = data.get('prospect_ids')
    members = set(record['prospect_ids'])
    available = {row['id'] for row in state['prospects']
                 if not row['demo'] and row['id'] in members and not availability(state,row)}
    if not isinstance(ids,list) or not ids or any(not isinstance(key,str) or key not in available for key in ids):
        raise ValueError('Choose verified drafts that are available in this list.')
    selected = state.get('setup',{}).get('prospects',[])
    campaign_setup.save(state,{'revision':data.get('revision'),
                              'changes':{'prospects':list(dict.fromkeys([*selected,*ids]))}})


def overview(state):
    campaigns = onboarding.campaigns(state)
    counts = {campaign['id']:Counter() for campaign in campaigns}
    for row in state['prospects']:
        bucket = counts.get(row.get('campaign_id','main'))
        if row['demo'] or bucket is None:
            continue
        bucket['prospects'] += 1
        bucket['accepted'] += row['sent']
        bucket[row['status']] += 1
    for campaign in campaigns:
        metrics = counts[campaign['id']]
        campaign['counts'] = dict(metrics)
        campaign['status'] = ('Paused by plan' if not campaign['included'] else
                              'Running' if metrics['Queued'] or metrics['Waiting'] else
                              'Drafts' if metrics['Draft'] or not metrics['prospects'] else 'No scheduled sends')
    return campaigns
