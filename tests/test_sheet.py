import base64
import io
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import connector
import leadengine_adapter as engine
import lead_import
import pipeline


def rejected(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('Expected invalid import to fail')


with tempfile.TemporaryDirectory() as scratch:
    os.environ['SALES_DB'] = str(Path(scratch) / 'sheet.sqlite3')
    state = pipeline.load()
    app.change(state, '/api/profile', {'website':'https://example.org', 'company':'Sample',
                                      'profile':'Automation', 'market':'Founders'})
    app.change(state, '/api/campaign', {'geo':'UK','count':5,'daily':3,'cap':2})
    pipeline.save(state)
    raw = b'Email,Name,Company\n A@Example.org ,Alex,Example\na@example.org,Duplicate,Other\n'
    data = {'file':base64.b64encode(raw).decode(),'format':'csv','mapping':{'email':0,'name':1,'company':2}}
    table = lead_import.parse(data)
    book = Workbook()
    for row in table:
        book.active.append(row)
    def read_book():
        buf = io.BytesIO()
        book.save(buf)
        return lead_import.parse({'file':base64.b64encode(buf.getvalue()),'format':'xlsx'})
    assert read_book() == table
    book.active['B2'] = '=1+2'
    rejected(read_book)
    def run(rows, commit=False):
        return lead_import.process(pipeline.load(), rows, data, 'test-key', commit)
    result = run(table)
    assert result['skipped'] == [3] and result['count'] == 1 and result['token']
    bad = table + [['broken', 'A', 'B']]
    assert 'Row 4' in run(bad)['errors'][0] and not run(bad)['token']
    rejected(lambda:run(table, True))
    data['token'] = result['token']
    rejected(lambda:run(bad, True))
    rejected(lambda:run(table + [['new@example.org','Name','Company']], True))
    assert not pipeline.load()['prospects']
    assert run(table, True)['count'] == 1
    rejected(lambda:run(table, True))
    contact = dict(name='Alex',company='Org',role='Director',signal='Public page',
                   source='https://example.org',email_source='https://example.org',email='A@EXAMPLE.ORG')
    with patch.object(engine,'discover',return_value=[contact,dict(contact,email='b@example.org'),dict(contact,email='B@example.org')]):
        preview = connector.leadengine_tool('preview_public_leads',{'count':10})
    assert preview['found'] == 1
    args = dict(preview_id=preview['preview_id'],candidate_ids=[preview['candidates'][0]['candidate_id']])
    with patch.object(engine, 'confirm_evidence') as check:
        assert len(connector.leadengine_tool('import_public_lead_drafts',args)['imported']) == 1
        assert not connector.leadengine_tool('import_public_lead_drafts',args)['imported']
        assert check.called
    leads = pipeline.load()['prospects']
    assert len(leads) == 2 and all(p['status']=='Draft' and not p['due'] and not p['sent'] and p['verification']!='valid' for p in leads)
    print('Passed CSV, Excel, validation, token, retry, cross-source duplicate and draft checks.')
