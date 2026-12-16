"""Validate onboarding integrations and daily reporting without live network calls."""
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import connector_workspace
import mail_transport
import mailbox_verifier
import pipeline
import providers
import reports


with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'LOOP_MAIL_KEY':'fixture-key-' * 5}):
    session = pipeline.DATABASE.set(Path(directory) / 'fixture.sqlite3')
    try:
        state = pipeline.load()
        key = 'bouncer-fixture-secret'
        with patch.object(providers, 'request', return_value=(200, {'credits':10})) as call:
            assert mailbox_verifier.validate_bouncer_key(key) == key
            assert call.call_args.kwargs['headers'] == {'x-api-key':key}
            assert call.call_args.args[0].endswith('/credits')
        state['bouncer_connection'] = mail_transport.encrypt({'api_key':key})
        pipeline.save(state)
        assert key.encode() not in Path(pipeline.database_path()).read_bytes()
        loaded = pipeline.load()
        view = app.public(loaded)
        assert view['bouncer']['connected'] and view['verify']
        assert key not in str(view) and 'bouncer_connection' not in view
        prospect = dict(id='fixture',email='lead@example.invalid',demo=False,status='Draft',verification='pending')
        loaded['prospects'] = [prospect]
        with patch.object(mailbox_verifier,'verify_with_fallback',return_value=('unknown','deliverable')) as verify:
            assert app.verify_prospect_mailbox(loaded,'fixture')['verification'] == 'valid'
            verify.assert_called_once_with('lead@example.invalid',key=key)
        now = datetime(2026,12,16,4,tzinfo=timezone.utc).timestamp()
        loaded['onboarding'] = {'timezone':'Asia/Kolkata'}
        loaded['report_settings'] = {'enabled':True,'hour':9}
        yesterday = now - pipeline.DAY
        prospect.update(status='Waiting',sent=1,due=now+600,send_events=[
            {'id':'fixture-id','outcome':'accepted','accepted_at':yesterday}])
        assert not reports.capture(loaded,now-3600)
        assert reports.capture(loaded,now)
        assert not reports.capture(loaded,now+600)
        pipeline.save(loaded)
        result = connector_workspace.dispatch('get_daily_campaign_report',pipeline.load(),{})
        assert result['latest']['date']=='2026-12-15'
        assert result['latest']['campaigns']['main']['accepted']==1
        assert result['latest']['campaigns']['main']['pending']==1
        assert key not in str(result) and 'lead@example.invalid' not in str(result)
    finally:
        pipeline.DATABASE.reset(session)
print('Passed Bouncer key validation and storage, verification credential routing, and workspace-local daily reporting.')
