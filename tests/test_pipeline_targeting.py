from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import campaign_setup
import connector

profile = dict(company='Sample', website='https://sample.example', profile='Planning tools', market='Retailers')
state = {'profile': profile, 'campaign': {'geo': 'UK', 'count': 2, 'daily': 5, 'cap': 2},
         'prospects': [], 'sender': '', 'tokens': {}}
app.change(state, '/api/campaign', {**state['campaign'], 'industry': 'Retail', 'company_size': '11–50',
                                   'keywords': 'New locations', 'roles': 'COO, Operations Manager'})
assert campaign_setup.campaign_values(state['campaign']) == state['campaign']
import leadengine_adapter as engine
company = dict(url='https://buyer.example', name='Buyer', description='New locations',
               people=[dict(name='Ada Example',title='Senior Operations Manager',source='https://buyer.example/team'),
                       dict(name='Max Example',title='Account Manager',source='https://buyer.example/team')],
               emails=[dict(email='ada.example@buyer.example',method='mailto',source='https://buyer.example/team'),
                       dict(email='max.example@buyer.example',method='mailto',source='https://buyer.example/team')])
result = engine.candidates_from_company(company, ['COO','Operations Manager'])
assert len(result)==1 and result[0]['role']=='Senior Operations Manager'
assert engine.role_matches('Director of Information Technology','IT Director')
with patch.object(engine,'collect_candidates',return_value=({},[])) as collect:
    snapshot = engine.research_snapshot(state,2)
    assert engine.discover(snapshot, fetcher=object(), searcher=object()) == []
    assert any('New locations' in query for query in collect.call_args.args[0])
    education = dict(state,profile={**profile,'market':'Universities and schools'},
                     campaign={**state['campaign'],'geo':'UAE, Saudi Arabia, Qatar, Kenya, South Africa, Singapore, Malaysia'})
    assert engine.discover(engine.research_snapshot(education,2),fetcher=object(),searcher=object()) == []
    queries = collect.call_args.args[0]
    assert len(queries)==7 and queries[0].startswith('UAE ') and queries[-1].startswith('Malaysia ')

state['prospects'] = [{'id': 'a', 'status': 'Draft', 'demo': False},
                      {'id': 'b', 'status': 'Waiting', 'due': 5, 'demo': False}]
app.change(state, '/api/pipeline/bulk', {'ids': ['a'], 'category': 'Review drafts',
                                        'revision': campaign_setup.revision(state)})
assert state['setup']['prospects'] == ['a'] and state['prospects'][0]['status'] == 'Draft'
try:
    app.change(state, '/api/pipeline/bulk', {'ids': ['a', 'foreign'], 'category': 'Opted out'})
except ValueError:
    assert state['prospects'][0]['status'] == 'Draft'
else:
    raise AssertionError('Unknown prospect was accepted.')
app.change(state, '/api/pipeline/bulk', {'ids': ['a', 'b'], 'category': 'Opted out'})
assert all(row['status'] == 'Opted out' and row['due'] is None for row in state['prospects'])
print('Passed saved targeting, public contact targeting and role matching, bulk draft review, workspace validation, and bulk suppression.')
