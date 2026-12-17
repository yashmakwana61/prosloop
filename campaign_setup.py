"""Saved setup and authorization for the workspace's single campaign."""
import hashlib
import json
import os
import time
from urllib.parse import urlsplit

import pipeline
from providers import TARGET_FIELDS

PROFILE = {'company': 'Company name', 'website': 'Company website',
           'profile': 'What you sell', 'market': 'Who you sell to', 'booking': 'Booking link'}
MAX_PROSPECTS = 25 if os.getenv('LOOP_DRAFT_SANDBOX') == '1' else 20
LIMITS = {'count': (1, MAX_PROSPECTS, 'Prospect count'), 'daily': (1, 25, 'Daily email limit'),
          'cap': (0, 5, 'Follow-up cap')}
HOURS = {'start_hour':(0,23),'end_hour':(1,24)}


def text_field(data, key, label):
    value = data.get(key, '')
    if not isinstance(value, str) or len(value.strip()) > 2500:
        raise ValueError(f'{label} must be text of up to 2,500 characters.')
    return value.strip()


def profile_values(data, partial=False):
    result = {key: text_field(data, key, label) for key, label in PROFILE.items()}
    for key, label in PROFILE.items():
        value = result[key]
        if not value and key != 'booking' and not partial:
            raise ValueError(f'Enter {label.lower()}.')
        if value and key in {'website', 'booking'}:
            url = urlsplit(value)
            if url.scheme != 'https' or not url.hostname or url.username is not None or any(c.isspace() for c in value):
                raise ValueError(f'{label} must be a complete HTTPS URL.')
    return result


def campaign_values(data, partial=False):
    result = {'geo': text_field(data, 'geo', 'Geography')}
    for key, label in TARGET_FIELDS.items():
        value = text_field(data, key, label)
        if len(value) > 250:
            raise ValueError(f'{label} must be 250 characters or fewer.')
        if value:
            result[key] = value
    if not partial and not result['geo']:
        raise ValueError('Enter geography.')
    for key, (low, high, label) in LIMITS.items():
        value = data.get(key)
        if type(value) not in (str, int) or not str(value).isdigit() or not low <= int(value) <= high:
            raise ValueError(f'{label} must be between {low} and {high}.')
        result[key] = int(value)
    for key, (low, high) in HOURS.items():
        if key in data:
            value = data[key]
            if type(value) not in (str,int) or not str(value).isdigit() or not low <= int(value) <= high:
                raise ValueError('Enter sending hours from 0 to 24.')
            result[key] = int(value)
    if result.get('start_hour',0) >= result.get('end_hour',24):
        raise ValueError('The sending window must end after it starts.')
    return result


def stamp(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def revision(state):
    return stamp([state['profile'], state['campaign'], pipeline.sending_settings(state),
                  state.get('setup', {}),state.get('onboarding',{}),state.get('campaign_id','main'),[(k,b.get('name'),b.get('signature'),b.get('signature_html'),b.get('signature_image'),b.get('removed'),b.get('daily'),
                               b.get('paused'), b.get('limit_mode','custom'), bool(b.get('tokens')), bool(b.get('error')),
                               pipeline.gmail_reconnect_required(b))
                               for k,b in state.get('mailboxes',{}).items()]])


def check_revision(state, expected):
    if revision(state) != expected:
        raise ValueError('Setup changed in another session. Reload saved setup before applying your edits.')


def save(state, data):
    check_revision(state, data.get('revision'))
    patch = data.get('changes')
    if not isinstance(patch, dict) or patch.keys() - {'profile', 'campaign', 'sender', 'prospects'}:
        raise ValueError('Provide explicit changes to the company, campaign, sender, or selected prospects.')
    draft = dict(state.get('setup', {}))
    if 'profile' in patch:
        values = patch['profile']
        if not isinstance(values, dict) or values.keys() - PROFILE.keys():
            raise ValueError('Use changes.profile with these fields: ' + ', '.join(PROFILE) + '.')
        state['profile'] = profile_values({**state['profile'], **values}, partial=True)
    if 'campaign' in patch:
        values = patch['campaign']
        if not isinstance(values, dict) or values.keys() - (LIMITS.keys() | HOURS.keys() | TARGET_FIELDS.keys() | {'geo'}):
            raise ValueError('Use changes.campaign with these fields: ' + ', '.join(['geo', *LIMITS, *TARGET_FIELDS]) + '.')
        state['campaign'] = campaign_values({**state['campaign'], **values}, partial=True)
    if 'sender' in patch:
        sender = patch['sender']
        if not isinstance(sender, str) or sender and sender not in pipeline.mailboxes(state):
            raise ValueError('Choose a sending account in this workspace.')
        draft['sender'] = sender
    if 'prospects' in patch:
        ids = patch['prospects']
        available = {row['id'] for row in state['prospects'] if row['status'] == 'Draft' and not row['demo']}
        if not isinstance(ids, list) or len(ids) > 20 or any(not isinstance(i, str) or i not in available for i in ids):
            raise ValueError('Select up to 20 real prospects with saved drafts.')
        draft['prospects'] = list(dict.fromkeys(ids))
    state['setup'] = draft


def sender(state):
    return state.get('setup', {}).get('sender', pipeline.selected_mailbox(state))


def message_payload(state, row):
    followups = row.get('followups')
    if followups is None:
        followups = [row['followup']] if row.get('followup') and state['campaign']['cap'] else []
    return {'subject': row.get('subject', ''), 'draft': row.get('draft', ''),
            'followups': followups, 'delays': row.get('followup_delays') or [3] * len(followups),
            'html_bodies': row.get('html_bodies'), 'signature_enabled': row.get('signature_enabled')}


def review(state, live):
    draft = state.get('setup', {})
    selected = draft.get('prospects', [])
    rotate = pipeline.sending_settings(state)['mode'] == 'rotate'
    key = pipeline.selected_mailbox(state) if rotate else sender(state)
    mailbox = pipeline.mailboxes(state).get(key, {})
    import billing
    connected = pipeline.available_sender(state,key)
    errors = {'company': [], 'campaign': [], 'prospects': []}
    for field, label in PROFILE.items():
        if field != 'booking' and not state['profile'].get(field):
            errors['company'].append(f'Enter {label.lower()}.')
    try:
        profile_values(state['profile'], partial=True)
    except ValueError as error:
        errors['company'].append(str(error))
    try:
        campaign_values(state['campaign'])
    except ValueError as error:
        errors['campaign'].append(str(error))
    if not connected:
        errors['campaign'].append('Choose an active, connected Gmail, Outlook or SMTP mailbox.')
    if not live:
        errors['campaign'].append('Sending is disabled in this workspace. Enable live mode before authorizing.')
    if not selected:
        errors['prospects'].append('Select at least one prospect with a saved email draft.')
    rows = {row['id']: row for row in state['prospects']}
    prospects = []
    rendered_markup = []
    assignments = []
    for id_ in selected:
        row = rows.get(id_)
        if not row or row['demo'] or row['status'] != 'Draft':
            errors['prospects'].append(f'{(row or {}).get("name", id_)} no longer has a draft. Update your selection.')
            continue
        assigned = pipeline.draft_sender(state,row,assignments) if rotate else key
        if not row.get('draft_sender') or assigned != row['draft_sender']:
            assignments.append(assigned)
        assigned_box = pipeline.mailboxes(state).get(assigned,{})
        payload = message_payload(state, row)
        if row.get('verification') != 'valid':
            errors['prospects'].append(f'Verify the email address for {row["name"]}.')
        try:
            sample = dict(row, demo=True, demo_original=row['demo'])
            pipeline.queue(state, sample, payload, False, 0, sender_override=assigned)
            messages = [sample['draft'], *sample['followups']]
            subject = sample['subject']
            formatted = pipeline.clean_email_bodies(sample['html_bodies'], len(messages), allow_signature_images=True)
            rendered_markup.append(sample['html_bodies'])
        except (ValueError, TypeError, KeyError) as error:
            errors['prospects'].append(f'{row["name"]}: {error}')
            messages, subject, formatted = [], payload['subject'], []
        prospects.append({'id': id_, 'name': row['name'], 'email': row['email'], 'company': row['company'],
                          'verification': row.get('verification'), 'subject': subject, 'messages': messages,
                          'formatted': formatted, 'delays': payload['delays'],
                          'sender': assigned, 'sender_email':assigned_box.get('email',''),
                          'sender_name':assigned_box.get('name',''), 'send_only':pipeline.send_only(assigned_box), 'sender_daily':pipeline.mailbox_daily(assigned_box) if assigned_box else None})
    sending = {'id': key, 'email': mailbox.get('email', ''), 'name': mailbox.get('name', ''), 'mode': 'rotate' if rotate else 'single',
               'connected': connected, 'daily': pipeline.mailbox_daily(mailbox) if mailbox else None}
    result = {'revision': revision(state), 'started': 'setup' in state, 'selected': selected,
              'company': state['profile'], 'campaign': state['campaign'], 'sender': sending,
              'prospects': prospects, 'errors': errors, 'last_authorized': draft.get('last_authorized', 0)}
    result['checklist'] = {key: 'Needs attention' if messages else 'Complete' for key, messages in errors.items()}
    result['checklist']['review'] = 'Needs attention' if any(errors.values()) else 'Complete'
    result['checklist']['booking'] = 'Complete' if state['profile'].get('booking') else 'Optional'
    if not any(errors.values()):
        result['review_token'] = stamp([result, rendered_markup])
    return result


def authorize(state, data, live):
    token = data.get('review_token')
    draft = state.get('setup', {})
    if isinstance(token, str) and token == draft.get('authorized_token'):
        return
    current = review(state, live)
    if not isinstance(token, str) or token != current.get('review_token'):
        raise ValueError('Setup changed or has unresolved blockers. Open Review & authorize and review it again.')
    rows = {row['id']: row for row in state['prospects']}
    queued = {}
    now = time.time()
    for reviewed in current['prospects']:
        id_ = reviewed['id']
        row = rows[id_]
        candidate = dict(row)
        pipeline.queue(state, candidate, message_payload(state, row), live, now, sender_override=reviewed['sender'])
        candidate['approved_daily'] = state['campaign']['daily']
        candidate['approved_mailbox_daily'] = reviewed['sender_daily']
        queued[id_] = candidate
    for id_, candidate in queued.items():
        rows[id_].update(candidate)
    state['setup'] = {**draft, 'prospects': [], 'authorized_token': token, 'last_authorized': len(queued)}
