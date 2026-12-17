"""Exercise send-only rollout and retained SMTP/IMAP monitoring with fixtures."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import campaign_setup
import pipeline
import providers


with tempfile.TemporaryDirectory() as directory:
    context = pipeline.DATABASE.set(Path(directory) / 'gmail.sqlite3')
    try:
        state = pipeline.load()
        state['profile'] = dict(company='Example', website='https://example.invalid',
                                profile='Automation', market='Operators')
        state['campaign']['geo'] = 'UK'
        now = time.time()
        scope = ' '.join(providers.SCOPES)
        token = {'access_token':'fixture','expires':now+7200,'scope':scope}
        legacy = pipeline.connect_mailbox(state,'legacy@example.invalid',dict(token,
            scope=scope+' https://www.googleapis.com/auth/gmail.readonly'))
        gmail = pipeline.connect_mailbox(state,'gmail@example.invalid',dict(token))
        smtp = pipeline.connect_mailbox(state,'smtp@example.invalid',dict(token))
        smtp['kind'] = 'SMTP / IMAP'
        assert pipeline.gmail_reconnect_required(legacy)
        assert not pipeline.available_sender(state,legacy['email'])
        pipeline.add(state,[dict(email=f'lead{i}@example.invalid',name=f'Lead {i}',company='Example',
                                 role='Owner',signal='',demo=False,verification='valid') for i in range(3)])
        first,second,old = state['prospects']
        message = dict(subject='Hello',draft='Initial',followups=['Follow-up'],delays=[3])
        def queue(row,box):
            pipeline.queue(state,row,message,True,now,sender_override=box['email'])
        queue(first,gmail)
        queue(second,smtp)
        queue(old,gmail)
        old.update(status='Waiting',sent=1,cap=1)
        assert first['cap']==0 and first['followups']==[]
        assert second['cap']==1 and second['followups']==['Follow-up']
        pipeline.save(state)
        with patch.object(pipeline,'sync') as sync, patch.object(providers,'send',return_value={'threadId':'fixture'}) as send:
            pipeline.tick(state,True,now)
        sync.assert_called_once()
        assert sync.call_args.args[2]==smtp['email']
        assert send.call_count==2
        assert first['sent']==1 and first['due'] is None
        assert second['status']=='Waiting' and second['due']>now
        assert old['sent']==1 and old['due'] is None
        assert all(call.args[4]=='Initial' for call in send.call_args_list)
        placed = pipeline.load()
        assert placed['prospects'][0]['status']=='Cap reached'
        assert not providers.gmail_send_granted(scope+' https://mail.google.com/')
    finally:
        pipeline.DATABASE.reset(context)
print('Passed Gmail send-only scope and initial-only approval, blocked legacy grants, stopped Gmail follow-ups, and continued SMTP reply sync.')
