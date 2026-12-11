"""Reusable first-run setup with explicit website suggestions and workspace revisions."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlsplit
import secrets
import re
from bs4 import BeautifulSoup

import billing
import campaign_setup
import pipeline
from leadengine_fetch import PublicFetcher


def suggest(url):
    if not isinstance(url,str) or len(url)>1024 or urlsplit(url).port not in (None,443):
        raise ValueError('Use a public HTTPS company website.')
    campaign_setup.profile_values({'website':url},partial=True)
    page=PublicFetcher(seconds=8,requests=4).get(url)
    if not page:
        raise ValueError('Could not read this public page. Enter your details manually.')
    soup=BeautifulSoup(page[1],'html.parser')
    name=soup.find('meta',property='og:site_name')
    description=soup.find('meta',attrs={'name':'description'})
    return {'company':str(name.get('content','') if name else soup.title.get_text() if soup.title else '')[:120],
            'profile':str(description.get('content','') if description else '')[:1000]}


def save(state,data):
    campaign_setup.check_revision(state,data.get('revision'))
    values=data.get('values')
    if not isinstance(values,dict):
        raise ValueError('Choose setup fields to save.')
    saved=state.setdefault('onboarding',{})
    for key in ('industry','offer','pain','exclude','timezone','step'):
        if key in values:
            saved[key]=campaign_setup.text_field(values,key,key)
    try:
        ZoneInfo(saved.get('timezone','UTC'))
    except (ZoneInfoNotFoundError,ValueError):
        raise ValueError('Select a valid time zone.') from None
    if 'days' in values:
        days=values['days']
        if not isinstance(days,list) or not days or not all(type(day)==int and 0<=day<=6 for day in days):
            raise ValueError('Choose at least one sending day.')
        saved['days']=sorted(set(days))
    if 'profile' in values or 'campaign' in values:
        campaign_setup.save(state,dict(revision=campaign_setup.revision(state),
                            changes={key:values[key] for key in ('profile','campaign') if key in values}))
    if 'box' in values:
        patch=values['box']
        if not isinstance(patch,dict):
            raise ValueError('Choose a connected mailbox.')
        box=pipeline.mailboxes(state).get(patch.get('id'))
        if not box:
            raise ValueError('Choose a connected mailbox.')
        name=campaign_setup.text_field(patch,'name','Sender name')
        signature=campaign_setup.text_field(patch,'signature','Signature')
        if len(name)>100 or len(signature)>2000 or any(c in name for c in '\r\n'):
            raise ValueError('Use a single-line name up to 100 characters and a signature up to 2,000.')
        if box['signature']!=signature:
            box.update(signature=signature,signature_html='')
        box['name']=name
    if values.get('finish') is True:
        campaign_setup.profile_values(state['profile'])
        campaign_setup.campaign_values(state['campaign'])
        saved['complete']=True
    if values.get('skip') is True:
        saved['dismissed']=True


def campaigns(state):
    active=state.get('campaign_id','main')
    slots=state.get('campaign_slots',{})
    return [{'id':k,'name':v['name'],'active':k==active,'included':i<billing.PLANS[billing.plan_name(state)]['campaigns']}
            for i,(k,v) in enumerate(slots.items() or [('main',{'name':'First campaign'})])]


def switch(state,data):
    campaign_setup.check_revision(state,data.get('revision'))
    current=state.get('campaign_id','main')
    slots=state.setdefault('campaign_slots',{'main':{'name':'First campaign'}})
    if 'name' in data:
        name=data['name']
        if not isinstance(name,str) or not 1<=len(name.strip())<=70:
            raise ValueError('Enter a campaign name up to 70 characters.')
        if len(slots)>=billing.PLANS[billing.plan_name(state)]['campaigns']:
            raise ValueError('Campaign limit reached. Review your plan in Billing.')
        target=secrets.token_hex(8)
        slots[target]={'name':name.strip(),'campaign':dict(state['campaign']),'setup':{},'sending':pipeline.sending_settings(state)}
    else:
        target=data.get('id')
        if not any(row['id']==target and row['included'] for row in campaigns(state)):
            raise ValueError('Choose a campaign included in this plan.')
    slots[current].update(campaign=state['campaign'],setup=state.get('setup',{}),sending=pipeline.sending_settings(state))
    state.update(campaign_id=target, **{key:slots[target][key] for key in ('campaign','setup','sending')})
