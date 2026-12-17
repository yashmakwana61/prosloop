"""Exercise the sequence workspace against a disposable local database."""
import html
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import pipeline


with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
    os.environ['BOUNCER_API_KEY'] = 'fixture'
    os.environ['SALES_DB'] = str(Path(directory) / 'sequence.sqlite3')
    state = pipeline.load()
    state['profile'] = dict(company='Example', website='https://example.org',
                            profile='Software', market='Founders')
    pipeline.add(state, [dict(name='Ada Example', email='ada@example.org', company='Example',
                              role='Founder', signal='', source='https://example.org', demo=False)])
    lead = state['prospects'][0]
    lead.update(subject='A question for {{company}}', draft='Hello {{first_name}}\nNext paragraph',
                followups=['Quick follow-up'], followup_delays=[3])
    pipeline.connect_mailbox(state,'test@example.org',{'access_token':'fixture','scope':'https://www.googleapis.com/auth/gmail.send'})
    pipeline.save(state)
    for index in range(1, 65):
        pipeline.add(state, [dict(name=f'Prospect {index:02}', email=f'lead{index}@example.org',
                                  company='Example', role='Founder', signal='', demo=False)])
    pipeline.save(state)
    server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
    app.HOST = f'127.0.0.1:{server.server_port}'
    app.ORIGIN = f'http://{app.HOST}'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = playwright.chromium.launch(executable_path=os.getenv('CHROME_BIN'))
    page = browser.new_page(viewport={'width': 1440, 'height': 900})
    page.set_default_timeout(5000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    image = 'https://example.org/logo.png'
    page.route(image, lambda route: route.fulfill(path=str(Path('brand/logo-mark.png').resolve()),
                                                content_type='image/png'))
    page.goto(app.ORIGIN + '/#company/mailboxes')
    page.locator('.mailbox-card > summary').click()
    page.get_by_text('Signature image', exact=True).click()
    page.get_by_label('Public HTTPS image URL').fill(image)
    page.get_by_label('Image description').fill('Example company logo')
    page.get_by_role('button', name='Save mailbox', exact=True).click()
    page.get_by_text('Mailbox saved.', exact=True).wait_for()
    page.goto(app.ORIGIN + '/#lead/' + lead['id'])
    composer = page.locator('#lead-compose-panel')
    composer.get_by_role('button', name='HTML source', exact=True).click()
    source = composer.get_by_role('textbox', name='Email HTML source')
    actual = html.unescape(source.input_value()).replace('\xa0', ' ')
    assert actual.splitlines() == ['<p>Hello {{first_name}}</p>', '<p>Next paragraph</p>'], actual
    assert source.get_attribute('wrap') == 'soft'
    edited_html = '<p>Hello {{first_name}}</p>\n\n<p>Next paragraph</p>'
    source.fill(edited_html)
    composer.get_by_role('button', name='Visual editor', exact=True).click()
    composer.get_by_role('button', name='HTML source', exact=True).click()
    assert source.input_value() == edited_html
    composer.get_by_role('button', name='Visual editor', exact=True).click()
    composer.get_by_role('textbox', name='Subject').fill('Hello from {{company}}')
    composer.get_by_role('button', name='Preview email').click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_text('Hello from Example', exact=True).wait_for()
    logo = dialog.get_by_role('img', name='Example company logo')
    logo.wait_for()
    logo.evaluate('(img) => img.decode()')
    assert pipeline.load()['mailboxes']['test@example.org']['signature_image']['url'] == image
    dialog.get_by_role('button', name='Close', exact=True).click()
    composer.get_by_role('button', name='HTML source', exact=True).click()
    source.fill('<style>.intro{color:#123456}</style><p class="intro" style="font-size:20px">Hello {{first_name}}</p><p>Next paragraph</p>')
    composer.get_by_role('button', name='Format HTML').click()
    assert '</style>\n<p' in source.input_value()
    composer.get_by_role('button', name='Preview email').click()
    frame = dialog.frame_locator('iframe[title="Rendered email preview"]')
    intro = frame.get_by_text('Hello Ada',exact=True)
    intro.wait_for()
    assert intro.evaluate('(node) => getComputedStyle(node).color') == 'rgb(18, 52, 86)'
    assert intro.evaluate('(node) => getComputedStyle(node).fontSize') == '20px'
    dialog.get_by_role('button', name='Mobile',exact=True).click()
    assert dialog.locator('iframe').bounding_box()['width'] <= 375
    dialog.get_by_role('button', name='Desktop',exact=True).click()
    assert dialog.locator('iframe').bounding_box()['width'] > 375
    dialog.get_by_role('button', name='Close',exact=True).click()
    page.get_by_role('button', name='Review & authorize', exact=True).click()
    review = page.locator('#send-review')
    assert review.get_by_role('button', name='Authorize sending', exact=True).is_disabled()
    review.get_by_text('Save draft changes before authorizing.').wait_for()
    review.get_by_role('button', name='Preview follow-up 1').click()
    dialog.get_by_text('Quick follow-up', exact=True).wait_for()
    dialog.get_by_role('button', name='Close', exact=True).click()
    page.get_by_role('button', name='Save draft', exact=True).click()
    page.get_by_text('Draft saved.', exact=True).wait_for()
    assert '<style>' in pipeline.load()['prospects'][0]['html_bodies'][0]
    reason = ('Recipient mailbox verification is required.' if app.public(pipeline.load())['verify']
              else 'Mailbox verification is unavailable.')
    review.get_by_text(reason).wait_for()
    page.get_by_role('button', name='Activity', exact=True).click()
    page.get_by_text('No email activity yet.').wait_for()
    assert composer.is_hidden()
    current = pipeline.load()
    assert current['prospects'][0]['status'] == 'Draft' and not current['attempts']
    assert current['prospects'][0]['subject'] == 'Hello from {{company}}'
    for theme, width in [('light', 390), ('dark', 1440)]:
        page.set_viewport_size({'width': width, 'height': 844})
        page.goto(app.ORIGIN + '/?theme=' + theme + '#lead/' + lead['id'])
        composer.get_by_role('button', name='Preview email').wait_for()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert page.locator('html').get_attribute('data-theme') == theme
        if width < 640:
            page.get_by_label('Sequence step', exact=True).select_option('1')
            composer.get_by_role('heading', name='Follow-up 1', exact=True).wait_for()
    assert not errors, errors
    page.goto(app.ORIGIN + '/#pipeline')
    table = page.get_by_role('table', name='Prospect pipeline')
    range_label = page.locator('#pipeline-page-range')
    range_label.get_by_text('1–25 of 65', exact=False).wait_for()
    assert table.get_by_role('checkbox').count() == 25
    assert not page.get_by_role('button', name='Kanban').count()
    table.get_by_role('checkbox').first.check()
    page.get_by_role('button', name='Next page').click()
    range_label.get_by_text('26–50 of 65', exact=False).wait_for()
    table.get_by_role('checkbox').first.check()
    page.get_by_text('2 selected · 1 off this page', exact=True).wait_for()
    page.get_by_label('Bulk action').select_option('Verify mailboxes')
    page.get_by_role('button', name='Apply', exact=True).click()
    with patch.object(app.mailbox_verifier, 'verify_with_fallback', return_value=('unknown','deliverable')) as verify:
        page.get_by_role('dialog').get_by_role('button', name='Verify 2 mailboxes').click()
        page.get_by_text('Verification finished.', exact=False).wait_for()
        assert verify.call_count == 2
    page.get_by_role('dialog').get_by_role('button', name='Close', exact=True).click()
    assert sum(row.get('verification') == 'valid' for row in pipeline.load()['prospects']) == 2
    page.get_by_role('button', name='Next page').click()
    range_label.get_by_text('51–65 of 65', exact=False).wait_for()
    assert table.get_by_role('checkbox').count() == 15
    assert page.get_by_role('button', name='Next page').is_disabled()
    page.get_by_label('Rows per page').select_option('50')
    range_label.get_by_text('1–50 of 65', exact=False).wait_for()
    page.get_by_label('Group by').select_option('company')
    table.get_by_text('Example · 65', exact=True).wait_for()
    page.get_by_label('Search leads').fill('Prospect 64')
    range_label.get_by_text('1–1 of 1', exact=False).wait_for()
    assert table.get_by_role('checkbox').count() == 1
    assert not errors, errors
    browser.close()
    server.shutdown()
print('Passed sequence workspace, list pagination, cross-page selection, grouping, and search.')
