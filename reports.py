"""Workspace-local daily campaign snapshots, without a delivery side effect."""
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import onboarding
import pipeline


def local_time(state, now):
    zone = state.get('onboarding', {}).get('timezone', 'UTC')
    return datetime.fromtimestamp(now, ZoneInfo(zone))


def capture(state, now):
    local = local_time(state, now)
    setting = state.get('report_settings', {})
    period = (local.date() - timedelta(days=1)).isoformat()
    if (not setting.get('enabled') or local.hour < setting['hour']
            or state.get('daily_report', {}).get('date', '') >= period):
        return False
    by_campaign = {campaign['id']: {'name':campaign['name'], 'accepted':0, 'statuses':Counter(),
                                    'pending':0, 'next_due_at':None, 'senders':set()}
                   for campaign in onboarding.campaigns(state)}
    for row in state['prospects']:
        campaign = by_campaign.get(row.get('campaign_id','main'))
        if not campaign or row['demo']:
            continue
        campaign['statuses'][row['status']] += 1
        for event in row.get('send_events', []):
            if event['outcome']=='accepted' and local_time(state,event['accepted_at']).date().isoformat()==period:
                campaign['accepted'] += 1
        if row['status'] in pipeline.READY:
            campaign['pending'] += 1
            if row.get('approved_sender'):
                campaign['senders'].add(row['approved_sender'])
            due = row.get('due')
            if due is not None:
                campaign['next_due_at'] = min(due, campaign['next_due_at'] or due)
    boxes = pipeline.mailboxes(state)
    for campaign in by_campaign.values():
        campaign['mailbox_issues'] = sum(not pipeline.available_sender(state, key) for key in campaign.pop('senders'))
    state['daily_report'] = {'date':period,'generated_at':now,'timezone':str(local.tzinfo),
                             'campaigns':by_campaign}
    return True


def public(state):
    return {'settings':state.get('report_settings',{'enabled':False,'hour':9}),
            'latest':state.get('daily_report')}
