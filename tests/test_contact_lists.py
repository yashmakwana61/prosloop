"""Validate list membership and draft review with fixture contacts."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import billing
import campaign_setup
import contact_lists as lists
import onboarding
import pipeline
import providers


def blocked(fn, message):
    try:
        fn()
    except ValueError as error:
        assert message in str(error), str(error)
    else:
        raise AssertionError('Expected validation failure')


with tempfile.TemporaryDirectory() as directory, patch.object(billing,'plan_name',return_value='Growth'), \
        patch.object(providers,'send') as send:
    context = pipeline.DATABASE.set(Path(directory) / 'lists.sqlite3')
    try:
        state = pipeline.load()
        state['profile'] = dict(company='Fixture',website='https://example.invalid',
                                profile='Automation',market='Owners')
        pipeline.add(state,[dict(name=f'Lead {index}',email=f'lead{index}@example.invalid',
                                  company='Example',role='Owner',signal='',demo=False,
                                  verification=verdict) for index,verdict in enumerate(['valid','pending','valid'])])
        first,second,third = state['prospects']
        third['status'] = 'Opted out'
        old_revision = lists.public(state)['revision']
        list_id = lists.save(state,{'action':'create','name':'Priority','revision':old_revision})
        blocked(lambda:lists.save(state,{'action':'create','name':'Another','revision':old_revision}),'Lists changed')
        lists.save(state,{'action':'add','id':list_id,'revision':lists.public(state)['revision'],
                          'prospect_ids':[first['id'],second['id'],third['id'],first['id']]})
        pipeline.save(state)
        state = pipeline.load()
        assert lists.public(state)['lists'][0]['prospect_ids']==[first['id'],second['id'],third['id']]
        def review(*ids):
            return lists.review(state,{'id':list_id,'list_revision':lists.public(state)['revision'],
                                       'revision':campaign_setup.revision(state),'prospect_ids':list(ids)})
        blocked(lambda:review(second['id']),'verified drafts')
        blocked(lambda:review(third['id']),'verified drafts')
        review(first['id'])
        onboarding.switch(state,{'revision':campaign_setup.revision(state),'name':'Second campaign'})
        blocked(lambda:review(first['id']),'verified drafts')
        dashboard = lists.overview(state)
        assert len(dashboard)==2 and dashboard[0]['counts']['prospects']==3 and dashboard[1]['active']
        lists.save(state,{'action':'remove','id':list_id,'revision':lists.public(state)['revision'],
                          'prospect_ids':[first['id']]})
        assert state['campaign_slots']['main']['setup']['prospects']==[first['id']]
        assert not state['attempts'] and not send.called
        assert state['prospects'][0]['status']=='Draft'
    finally:
        pipeline.DATABASE.reset(context)
print('Passed list persistence, deduplication, stale edits, cross-campaign review, suppression, and draft-only selection.')
