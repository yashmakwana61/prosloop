from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import campaign_setup
import connector
import providers

profile = dict(company='Sample', website='https://sample.example', profile='Planning tools', market='Retailers')
state = {'profile': profile, 'campaign': {'geo': 'UK', 'count': 2, 'daily': 5, 'cap': 2},
         'prospects': [], 'sender': '', 'tokens': {}}
app.change(state, '/api/campaign', {**state['campaign'], 'industry': 'Retail', 'company_size': '11–50',
                                   'keywords': 'New locations', 'roles': 'COO, Operations Manager'})
assert campaign_setup.campaign_values(state['campaign']) == state['campaign']
names = ['Account Manager', 'Senior Operations Manager']
contacts = [{'value': f'test{i}@buyer.example', 'first_name': 'Sample', 'position': title,
             'sources': [{'uri': 'https://buyer.example/team'}]} for i, title in enumerate(names)]
with patch.dict('os.environ', {'HUNTER_API_KEY': 'mock', 'BRAVE_API_KEY': ''}), patch.object(
    providers, 'request', side_effect=[(200, {'data': [{'domain': 'buyer.example'}]}),
                                     (200, {'data': {'emails': contacts}})]) as request, patch.object(
    providers, 'verify_email', return_value='valid') as verify:
    result = providers.research(profile, state['campaign'], set())
    assert len(result) == 1 and result[0]['role'] == names[1]
    assert verify.call_count == 1 and 'New locations' in request.call_args_list[0].args[1]['query']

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
print('Passed saved targeting, contact title filtering before verification, bulk draft review, workspace validation, and bulk suppression.')
