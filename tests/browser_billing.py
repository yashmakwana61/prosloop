"""Optional offline onboarding smoke test. Install Playwright and Chromium first."""
import sys, tempfile, threading, os
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
import app, pipeline

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw, patch.dict(os.environ, {
        'SALES_DB':str(Path(tmp)/'browser.sqlite3'),'RAZORPAY_KEY_ID':'','LOOP_MAIL_KEY':'a'*40}):
    server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
    app.HOST='127.0.0.1:'+str(server.server_port)
    app.ORIGIN='http://'+app.HOST
    threading.Thread(target=server.serve_forever,daemon=True).start()
    browser=pw.chromium.launch(executable_path=os.getenv('CHROME_BIN'))
    page=browser.new_page()
    page.set_default_timeout(5000)
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.goto(app.ORIGIN+'/#onboard')
    form=page.locator('#onboard form')
    def enter(**fields):
        for k,v in fields.items():
            form.locator('[name='+k+']').fill(v)
    def advance(heading):
        form.locator('button').last.click()
        try:
            form.locator('h2').filter(has_text=heading).wait_for()
        except Exception:
            print(errors,form.inner_text())
            raise
    enter(website='https://example.org',company='Demo',profile='Software')
    advance('Who should')
    enter(market='Directors',geo='Kenya')
    form.get_by_text('Saved',exact=True).wait_for()
    page.reload()
    assert form.locator('[name=geo]').input_value()=='Kenya'
    advance('Connect')
    advance('preferences')
    enter(daily='4',cap='1')
    advance('Review')
    form.get_by_text('Edit',exact=True).nth(1).click()
    assert form.locator('[name=market]').input_value()=='Directors'
    advance('Connect')
    advance('preferences')
    advance('Review')
    form.get_by_text('Finish setup').click()
    page.wait_for_url('**/#campaign')
    saved=pipeline.load()
    assert saved['onboarding']['complete'] and saved['campaign']['daily']==4 and not saved['attempts']
    page.goto(app.ORIGIN+'/#billing')
    page.locator('#billing').get_by_text('Annual',exact=False).first.click()
    page.get_by_text('$190 / year').wait_for()
    assert page.get_by_text('Unavailable',exact=True).first.is_disabled()
    page.set_viewport_size({'width':390,'height':844})
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    assert not errors,errors
    browser.close()
    server.shutdown()
print('Browser passed onboarding, resume, edit, disconnected mailbox, billing and mobile layout.')
