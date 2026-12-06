const $ = (s) => document.querySelector(s);
const el = (tag, text, css) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (css) node.className = css;
  return node;
};
let state;
let busy = false;
let selectedId = null;
let leadStep = 0;
let mailboxViewVersion = '';
let pipelineFilter = 'all';
function screen() {
  let destination = location.hash.slice(1);
  let lead = /^lead\/([a-z0-9]+)$/.exec(destination);
  if (selectedId && selectedId !== lead?.[1] && $('#detail-content form[data-edited]') &&
      !window.confirm('Leave this draft without saving your changes?')) {
    destination = 'lead/' + selectedId;
    history.replaceState(history.state, '', '#' + destination);
    lead = /^lead\/([a-z0-9]+)$/.exec(destination);
  }
  const previous = selectedId;
  selectedId = lead?.[1] || null;
  const name = lead ? 'lead' : ['company', 'campaign', 'pipeline'].includes(destination)
    ? destination : state && !state.profile.company ? 'company' : 'pipeline';
  document.querySelectorAll('.workspace-main > section').forEach(s => s.hidden = s.id !== name);
  document.querySelectorAll('nav a').forEach(a => {
    if (a.hash === '#' + (lead ? 'pipeline' : name)) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  if (state && selectedId && selectedId !== previous) {
    leadStep = 0;
    renderLead();
    $('#detail-title').focus();
  } else if (!selectedId && previous) {
    $('#detail-content').replaceChildren();
    renderPipeline(state.prospects, true);
    document.getElementById('prospect-' + previous)?.focus();
  }
}
window.addEventListener('hashchange', screen);
screen();

async function load(fill = false, keepLead = false) {
  const response = await fetch('/api/state');
  if (!response.ok) throw new Error('Could not load the workspace.');
  state = await response.json();
  if (fill) {
    for (const [selector, values] of [['#profile', state.profile], ['#settings', state.campaign]]) {
      for (const [name, value] of Object.entries(values)) $(selector).elements[name].value = value;
    }
    $('#notice').textContent = state.notice;
    screen();
  }
  render(keepLead);
}
async function action(path, data = {}, success = 'Saved.') {
  if (busy) return;
  busy = true;
  $('#notice').textContent = path === 'research' ? 'Researching companies and verifying emails…' : 'Working…';
  try {
    const response = await fetch(path.startsWith('/') ? path : '/api/' + path, {method:'POST', headers:{
      'Content-Type':'application/json','X-Sales-Token':state.csrf}, body:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    if (result.redirect) { location.assign(result.redirect); return; }
    await load(false, path === 'test-send');
    $('#notice').textContent = result.message || (['test-send', 'reconcile'].includes(path) && result.notice) || success;
    return true;
  } catch (error) { $('#notice').textContent = error.message; }
  finally { busy = false; }
}
function bindForm(selector, route, message) {
  $(selector).addEventListener('submit', e => {
    e.preventDefault();
    if (!state || busy) return;
    action(route, Object.fromEntries(new FormData(e.currentTarget)), message).then(saved => {
      if (saved && route === 'profile') updateProfileStatus('Saved');
    });
  });
}
bindForm('#profile','profile','Company saved.');
function updateProfileStatus(saved = '') {
  if (!state) return;
  const values = new FormData($('#profile'));
  const changed = Object.entries(state.profile).some(([name, value]) => values.get(name) !== value);
  $('#profile-save').textContent = changed ? 'Unsaved changes' : saved;
}
$('#profile').addEventListener('input', () => updateProfileStatus());
bindForm('#settings','campaign','Campaign settings saved.');
for (const [id, route, message] of [['connect','connect'],['research','research'],['demo','demo','Sample prospects are in your pipeline.'],['tick','tick','Pipeline checked.']]) {
  $('#' + id).addEventListener('click', () => {
    if (id === 'connect' && state?.hosted) location.assign('/connect-gmail');
    else if (state) action(route, {}, message);
  });
}

$('#gmail-client').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const file = form.elements.credentials.files[0];
  if (!file || file.size > 16000) {
    $('#notice').textContent = 'Choose the Google OAuth JSON credentials file.';
    return;
  }
  try {
    const credentials = JSON.parse(await file.text());
    await action('google-client', credentials, 'Google credentials saved. Select Connect Gmail to continue.');
    if (state.google) form.reset();
  } catch {
    $('#notice').textContent = 'The credentials file could not be read as JSON.';
  }
});

$('#disconnect-connectors').addEventListener('click', () => action('/connectors/disconnect'));
$('#calendly-connect').onclick = async () => {
  if (!state || busy) return;
  const button = $('#calendly-connect');
  button.disabled = true;
  try {
    const response = await fetch('/api/calendly', {
      method:state.booking?.enabled ? 'GET' : 'POST', headers:{'X-Sales-Token':state.csrf},
    });
    const setup = await response.json();
    if (!response.ok) throw new Error(setup.error || 'Calendly setup failed.');
    state.booking = {enabled:setup.enabled, last_received:setup.last_received};
    $('#calendly-url').value = setup.url;
    $('#calendly-secret').value = setup.signing_key;
    $('#calendly-config').hidden = false;
    renderBooking();
  } catch (error) {
    $('#notice').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
$('#calendly-reveal').onclick = event => {
  const field = $('#calendly-secret');
  field.type = field.type === 'password' ? 'text' : 'password';
  event.currentTarget.setAttribute('aria-pressed', String(field.type === 'text'));
  event.currentTarget.textContent = field.type === 'text' ? 'Hide signing key' : 'Show signing key';
};

function renderBooking() {
  $('#calendly-panel').hidden = !state.hosted;
  const booking = state.booking;
  $('#calendly-connect').textContent = booking?.enabled ? 'Show webhook setup' : 'Set up Calendly';
  $('#calendly-status').textContent = booking?.last_received ? 'Last booking event: ' + displayTime(booking.last_received) :
    booking?.enabled ? 'Webhook configured in ProsLoop. Waiting for Calendly’s first booking event.' :
    'Confirm bookings automatically with a signed Calendly webhook.';
}

function displayTime(timestamp) {
  return new Date(timestamp * 1000).toLocaleString();
}

function renderHealth(rows) {
  const due = rows.filter(p => !p.demo && ['Queued', 'Waiting'].includes(p.status) && p.due && p.due * 1000 < Date.now())
    .map(p => p.due);
  const scheduler = state.scheduler_at ? 'Scheduler checked ' + displayTime(state.scheduler_at) : 'Waiting for the first scheduler check';
  const stalled = state.scheduler_at && Date.now() - state.scheduler_at * 1000 > 180000;
  const oldest = due.length ? ' · Oldest overdue: ' + displayTime(Math.min(...due)) : '';
  $('#scheduler-health').textContent = (stalled ? 'Scheduler may be delayed · ' : '') + scheduler + oldest;
}
$('#sending-settings').addEventListener('submit', async event => {
  event.preventDefault();
  const data = new FormData(event.currentTarget);
  await action('sending', {mode:data.get('mode'), accounts:data.getAll('accounts')}, 'Sending accounts saved.');
});
$('#sending-settings').elements.mode.addEventListener('change', () => {
  const selected = new FormData($('#sending-settings')).getAll('accounts');
  renderSenderChoices(selected, $('#sending-settings').elements.mode.value);
});

function renderSenderChoices(selected, mode) {
  const boxes = state.mailboxes || [];
  const container = $('#campaign-mailboxes');
  container.replaceChildren();
  if (!boxes.length) {
    const link = el('a', 'Add a Gmail mailbox in Settings');
    link.href = '#company';
    container.append(link);
  }
  for (const [index, mailbox] of boxes.entries()) {
    const label = el('label', undefined, 'mailbox-choice');
    const input = el('input');
    input.type = mode === 'rotate' ? 'checkbox' : 'radio';
    input.name = 'accounts';
    input.value = mailbox.id;
    input.checked = mode === 'rotate' ? selected.includes(mailbox.id) :
      mailbox.id === (selected[0] || boxes[0]?.id);
    input.id = 'campaign-mailbox-' + index;
    const caption = el('span');
    caption.append(el('strong', mailbox.email), el('small', `${mailbox.used}/${mailbox.daily} today · ${mailboxStatus(mailbox)}`));
    label.append(input, caption);
    container.append(label);
  }
  $('#sending-settings button').disabled = !boxes.length;
}

function mailboxStatus(mailbox) {
  return !mailbox.connected ? 'Reconnect needed' : mailbox.paused ? 'Paused' : 'Connected';
}

function renderMailboxCards(boxes) {
  const container = $('#mailbox-list');
  const open = [...container.querySelectorAll('details[open]')].map(row => row.dataset.mailbox);
  container.replaceChildren();
  for (const box of boxes) {
    const card = el('details', undefined, 'mailbox-card');
    card.dataset.mailbox = box.id;
    const summary = el('summary');
    const identity = el('span');
    identity.append(el('strong', box.name || box.email), el('small', box.name ? box.email : 'Gmail'));
    summary.append(identity, el('span', mailboxStatus(box), 'pill ' + (box.connected && !box.paused ? 'booked' : 'review')));
    card.append(summary, el('p', `${box.used} of ${box.daily} sends used today`, 'hint'));
    card.append(el('p', box.last_sync ? 'Last inbox sync: ' + displayTime(box.last_sync) : 'No successful inbox sync yet.', 'hint'));
    const form = el('form');
    const displayLabel = el('label', 'Sender name');
    const display = el('input');
    display.value = box.name; display.maxLength = 100;
    displayLabel.append(display);
    const limitLabel = el('label', 'Daily mailbox limit');
    const limit = el('input');
    limit.type = 'number'; limit.min = 1; limit.max = 25; limit.required = true; limit.value = box.daily;
    limitLabel.append(limit);
    const pauseLabel = el('label', 'Pause sending', 'mailbox-choice');
    const paused = el('input');
    paused.type = 'checkbox'; paused.checked = box.paused;
    pauseLabel.prepend(paused);
    const signatureEditor = el('div', undefined, 'mailbox-signature');
    form.append(displayLabel, limitLabel, pauseLabel, el('div', 'Email signature', 'email-editor-label'), signatureEditor);
    card.append(form);
    container.append(card);
    const signature = new Quill(signatureEditor, {theme:'snow', placeholder:'Name, role, company, and contact details',
      formats:['bold','italic','underline','link'], modules:{toolbar:[['bold','italic','underline','link']]}});
    signature.root.setAttribute('role', 'textbox');
    signature.root.setAttribute('aria-label', 'Email signature for ' + box.email);
    if (box.signature_html) signature.setContents(signature.clipboard.convert({html:box.signature_html}), 'silent');
    else signature.setText(box.signature, 'silent');
    const buttons = el('div', undefined, 'actions');
    buttons.append(el('button', 'Save mailbox'));
    if (state.hosted && state.google) {
      const reconnect = el('a', 'Reconnect Gmail', 'text-link');
      reconnect.href = '/connect-gmail?' + new URLSearchParams({mailbox:box.id});
      buttons.append(reconnect);
    } else if (state.google) {
      const reconnect = el('button', 'Reconnect Gmail', 'secondary');
      reconnect.type = 'button';
      reconnect.onclick = () => action('connect', {mailbox:box.id});
      buttons.append(reconnect);
    }
    form.append(buttons);
    form.onsubmit = event => {
      event.preventDefault();
      action('mailbox', {id:box.id, name:display.value, daily:limit.value, paused:paused.checked,
        signature:signature.getText().slice(0,-1), signature_html:signature.getSemanticHTML()}, 'Mailbox saved.');
    };
    card.open = open.includes(box.id);
  }
}

function render(keepLead = false) {
  $('#mode').textContent = state.live ? 'Live sending enabled' : 'Draft / test mode';
  $('#workspace-account').textContent = state.profile.company || 'Your workspace';
  const boxes = state.mailboxes || [];
  $('#mail-badge').textContent = boxes.length ? boxes.length + (boxes.length === 1 ? ' mailbox' : ' mailboxes') : 'No mailboxes';
  const sending = state.sending || {mode:'single', accounts:[]};
  const mailboxHash = JSON.stringify([boxes, sending]);
  if (mailboxViewVersion !== mailboxHash) {
    renderMailboxCards(boxes);
    mailboxViewVersion = mailboxHash;
    $('#sending-settings').elements.mode.value = sending.mode;
    renderSenderChoices(sending.accounts, sending.mode);
  }
  const { daily, cap } = state.campaign;
  $('#campaign-summary').textContent = cap
    ? `Up to ${daily} emails per day and ${cap} follow-up${cap === 1 ? '' : 's'} per prospect. The default delay is three days.`
    : `Up to ${daily} emails per day. Only the initial email is sent.`;
  $('#connect').disabled = !state.google;
  $('#logout').hidden = !state.hosted;
  $('#gmail-client').hidden = state.google;
  $('#gmail-redirect').textContent = state.google_redirect;
  $('#research').disabled = !state.research;
  $('#mail-status').textContent = state.google ? 'Manage sending limits and signatures for your Gmail accounts.' :
    'Google OAuth credentials are needed to connect Gmail.';
  $('#integrations-panel').hidden = !state.hosted;
  $('#connector-url').textContent = location.origin + '/mcp';
  const credits = state.integrations;
  $('#research-status').textContent = !state.research ? 'Use sample prospects now. Hunter credentials are needed for real research.' :
    credits ? credits.plan.name + ' plan · ' + (credits.plan.research - credits.usage.research) + ' company lookups left this month.' :
    'Search by target market and geography, then verify business emails.';
  const rows = state.prospects;
  renderBooking();
  renderHealth(rows);
  $('#metrics').replaceChildren(...[
    ['Total prospects', rows.length, '◎'], ['In sequence', rows.filter(p => ['Queued','Waiting'].includes(p.status)).length, '↗'],
    ['Meetings booked', rows.filter(p => p.status === 'Meeting booked').length, '✓']
  ].map(([label, value, symbol]) => {
    const card = el('div', undefined, 'metric');
    const icon = el('span', symbol, 'metric-icon');
    icon.setAttribute('aria-hidden', 'true');
    card.append(icon, el('span', label, 'metric-label'), el('strong', value));
    return card;
  }));
  for (const button of document.querySelectorAll('[data-filter]')) {
    let badge = button.querySelector('.filter-count');
    if (!badge) {
      badge = el('span', undefined, 'filter-count');
      button.append(badge);
    }
    badge.textContent = rows.filter(pipelineViews[button.dataset.filter]).length;
  }
  renderPipeline(rows);
  if (selectedId && ((busy && !keepLead) || !$('#detail-content').children.length)) renderLead();
}

function statusClass(status) {
  if (status === 'Draft') return 'draft';
  if (status === 'Meeting booked') return 'booked';
  if (['Queued', 'Waiting'].includes(status)) return 'active';
  if (['Opted out', 'Rejected', 'Bounced', 'Cap reached'].includes(status)) return 'stopped';
  return 'review';
}

const pipelineViews = {
  all: () => true,
  review: p => ['Draft', 'Reply to review', 'Delivery needs review'].includes(p.status),
  scheduled: p => ['Queued', 'Waiting'].includes(p.status),
  replied: p => Boolean(p.reply) && p.status !== 'Delivery needs review',
  booked: p => p.status === 'Meeting booked',
  stopped: p => statusClass(p.status) === 'stopped',
};

let pipelineView = 'list';
let boardDrag = null;
const manualOutcomes = ['Meeting booked', 'Rejected', 'Opted out', 'Bounced'];
let listGrouping = 'none';
let boardGrouping = 'status';
const groupControl = $('#pipeline-group');
const verificationControl = $('#pipeline-verification');
const searchControl = $('#pipeline-search');
const verificationLabels = {verified: 'Verified', pending: 'Needs verification', sample: 'Sample'};
const verificationKey = p => p.demo ? 'sample' : p.verification === 'valid' ? 'verified' : 'pending';
const pipelineStages = ['Draft', 'Queued', 'Waiting', 'Reply to review', 'Meeting booked',
  'Delivery needs review', 'Opted out', 'Rejected', 'Bounced', 'Cap reached'];

function refreshPipeline() {
  if (state) renderPipeline(state.prospects, true);
}
for (const button of document.querySelectorAll('[data-view]')) {
  button.addEventListener('click', () => {
    pipelineView = button.dataset.view;
    for (const choice of document.querySelectorAll('[data-view]')) {
      choice.setAttribute('aria-pressed', String(choice === button));
    }
    groupControl.options[0].disabled = pipelineView === 'kanban';
    groupControl.value = pipelineView === 'kanban' ? boardGrouping : listGrouping;
    refreshPipeline();
  });
}
groupControl.addEventListener('change', () => {
  if (pipelineView === 'kanban') boardGrouping = groupControl.value;
  else listGrouping = groupControl.value;
  refreshPipeline();
});
verificationControl.addEventListener('change', refreshPipeline);
searchControl.addEventListener('input', refreshPipeline);

function setPipelineFilter(filter) {
  pipelineFilter = filter;
  for (const button of document.querySelectorAll('[data-filter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.filter === filter));
  }
  refreshPipeline();
}
for (const button of document.querySelectorAll('[data-filter]')) {
  button.addEventListener('click', () => setPipelineFilter(button.dataset.filter));
}
$('#review-drafts').addEventListener('click', () => setPipelineFilter('review'));
$('#review-sending').addEventListener('click', event => {
  event.preventDefault();
  location.hash = 'pipeline';
  screen();
  setPipelineFilter('review');
  const draft = state?.prospects.find(p => p.status === 'Draft');
  if (!draft) return;
  selectProspect(draft.id);
  if (selectedId === draft.id) $('#send-review')?.focus();
});

function selectProspect(id) {
  location.hash = 'lead/' + id;
  screen();
}

function renderLead() {
  const prospect = state.prospects.find(row => row.id === selectedId);
  $('#detail-title').textContent = prospect?.name || 'Lead unavailable';
  $('#detail-content').replaceChildren(prospect ? prospectDetail(prospect) : el('p', 'This lead is unavailable in your workspace.'));
}

function renderPipeline(rows, force = false) {
  const container = $('#prospects');
  const focusId = container.contains(document.activeElement) ? document.activeElement.id : '';
  const edited = $('#detail-content form[data-edited]');
  const focusedDetails = $('#detail-content').contains(document.activeElement);
  if (!force && !busy && (focusId || edited || focusedDetails || boardDrag)) return;

  const total = rows.length;
  const terms = searchControl.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const verification = verificationControl.value;
  rows = rows.filter(p => {
    if (!pipelineViews[pipelineFilter](p) || (verification !== 'all' && verificationKey(p) !== verification)) return false;
    const text = [p.name, p.company, p.role, p.email].join(' ').toLowerCase();
    return terms.every(term => text.includes(term));
  });
  const count = rows.length === total ? String(total) : rows.length + ' of ' + total;
  $('#pipeline-count').textContent = count + (total === 1 ? ' prospect' : ' prospects');

  if (rows.length) {
    if (pipelineView === 'kanban') {
      const ranks = new Map((state.board_order || []).map((id, index) => [id, index]));
      rows.sort((a, b) => (ranks.get(a.id) ?? Infinity) - (ranks.get(b.id) ?? Infinity));
    }
    const groups = groupProspects(rows, groupControl.value);
    const view = pipelineView === 'kanban' ? renderBoard(groups) : renderList(groups);
    const scrollLeft = container.firstElementChild?.className === view.className ? container.firstElementChild.scrollLeft : 0;
    container.replaceChildren(view);
    view.scrollLeft = scrollLeft;
  } else {
    const empty = el('div', undefined, 'empty-state');
    const link = el('a', 'Go to Campaign', 'text-link');
    link.href = '#campaign';
    if (total) {
      const clear = el('button', 'Clear search and filters', 'secondary');
      clear.type = 'button';
      clear.onclick = () => {
        searchControl.value = '';
        verificationControl.value = 'all';
        setPipelineFilter('all');
        searchControl.focus();
      };
      empty.append(el('p', 'No prospects match your search and filters.'), clear);
    }
    else empty.append(el('p', 'No prospects yet. Research your market or load a sample to try the pipeline.'), link);
    container.replaceChildren(empty);
  }
  if (focusId && !force) document.getElementById(focusId)?.focus();
}

function groupProspects(rows, grouping) {
  if (grouping === 'none') return [['', rows]];
  const groups = new Map();
  if (pipelineView === 'kanban' && grouping === 'status' && pipelineFilter === 'all') {
    for (const label of manualOutcomes) groups.set(label, [label, []]);
  }
  for (const prospect of rows) {
    const label = grouping === 'company' ? prospect.company.trim() || 'No company' :
      grouping === 'verification' ? verificationLabels[verificationKey(prospect)] : prospect.status;
    const key = grouping === 'company' ? label.toLowerCase() : label;
    if (!groups.has(key)) groups.set(key, [label, []]);
    groups.get(key)[1].push(prospect);
  }
  const order = grouping === 'status' ? pipelineStages : grouping === 'verification' ? Object.values(verificationLabels) : [];
  const rank = label => order.includes(label) ? order.indexOf(label) : order.length;
  return [...groups.values()].sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b));
}

function prospectButton(p, card = false) {
  const button = el('button', undefined, card ? 'prospect-button board-card' : 'prospect-button');
  button.type = 'button';
  button.id = 'prospect-' + p.id;
  button.setAttribute('aria-controls', 'lead');
  const initials = p.name.trim().split(/\s+/).slice(0, 2).map(part => part[0]).join('').toUpperCase();
  const avatar = el('span', initials || '·', 'avatar');
  avatar.setAttribute('aria-hidden', 'true');
  const who = el('span');
  who.append(el('strong', p.name), el('small', p.company));
  button.append(avatar, who);
  button.onclick = () => selectProspect(p.id);
  return button;
}

function nextAction(p) {
  if (statusClass(p.status) === 'stopped') return 'No further emails';
  if (!p.demo && p.approved_sender && ['Queued', 'Waiting'].includes(p.status)) {
    const sender = state.mailboxes?.find(box => box.id === p.approved_sender.toLowerCase());
    if (!sender?.connected) return 'Reconnect mailbox';
    if (sender.paused) return 'Mailbox paused';
    if (sender.used >= sender.daily) return 'Daily mailbox limit';
    if (state.daily_send_attempts >= state.campaign.daily) return 'Daily campaign limit';
  }
  if (p.due) return 'Due ' + new Date(p.due * 1000).toLocaleDateString(undefined, {month:'short', day:'numeric'});
  return {Draft: 'Review draft', 'Reply to review': 'Review reply', 'Delivery needs review': 'Review delivery'}[p.status] || '—';
}

function renderList(groups) {
  const scroll = el('div', undefined, 'table-scroll');
  const table = el('table');
  table.setAttribute('aria-label', 'Prospect pipeline');
  const headings = table.createTHead().insertRow();
  for (const title of ['Prospect', 'Email check', 'Status', 'Next action', 'Last activity']) {
    const label = el('th', title);
    label.scope = 'col';
    headings.append(label);
  }
  for (const [name, rows] of groups) {
    const body = table.createTBody();
    if (name) {
      const heading = el('th', name + ' · ' + rows.length, 'pipeline-group-heading');
      heading.scope = 'rowgroup';
      heading.colSpan = 5;
      body.insertRow().append(heading);
    }
    for (const p of rows) {
      const tr = body.insertRow();
      tr.dataset.selected = String(p.id === selectedId);
      tr.insertCell().append(prospectButton(p));
      tr.insertCell().textContent = verificationLabels[verificationKey(p)];
      tr.insertCell().append(el('span', p.status, 'pill ' + statusClass(p.status)));
      tr.insertCell().textContent = nextAction(p);
      tr.insertCell().textContent = p.status === 'Delivery needs review' ? 'Delivery issue' :
        p.reply ? 'Reply recorded' : p.sent ? p.sent + ' sent' : '—';
    }
  }
  scroll.append(table);
  return scroll;
}

function renderBoard(groups) {
  const board = el('div', undefined, 'pipeline-board');
  for (const [name, rows] of groups) {
    const column = el('section', undefined, 'board-column');
    column.dataset.boardGroup = name;
    column.dataset.lastCard = rows.at(-1)?.id || '';
    if (groupControl.value === 'status') column.dataset.stage = statusClass(name);
    const title = el('h3', name);
    title.append(el('span', rows.length, 'board-count'));
    const list = el('ul');
    if (!rows.length) list.append(el('li', 'No prospects', 'board-empty'));
    for (const [index, p] of rows.entries()) {
      const item = el('li');
      item.dataset.boardId = p.id;
      const card = prospectButton(p, true);
      card.setAttribute('aria-keyshortcuts', 'Alt+ArrowUp Alt+ArrowDown');
      const grip = el('span', '⠿', 'card-grip');
      grip.setAttribute('aria-hidden', 'true');
      grip.title = 'Drag card';
      card.append(grip);
      bindCardDrag(grip, card, p, name, board);
      card.addEventListener('keydown', async event => {
        if (!event.altKey || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
        event.preventDefault();
        const after = event.key === 'ArrowDown';
        const target = rows[index + (after ? 1 : -1)];
        if (target) {
          await action('board-move', {id:p.id, status:p.status, anchor:target.id, after}, 'Card reordered.');
          document.getElementById(card.id)?.focus();
        }
      });
      const metadata = el('span', undefined, 'board-card-meta');
      metadata.append(el('span', p.status, 'pill ' + statusClass(p.status)), el('small', nextAction(p)));
      card.append(metadata);
      item.append(card);
      list.append(item);
    }
    column.append(title, list);
    board.append(column);
  }
  return board;
}

function bindCardDrag(grip, card, prospect, group, board) {
  let preview = null;
  let marker = null;
  let suppressClick = false;
  const targetAt = event => {
    const target = document.elementFromPoint(event.clientX, event.clientY);
    const column = target?.closest('[data-board-group]');
    if (!column || !board.contains(column) || !canDrop(column.dataset.boardGroup)) return null;
    return {column, item: target.closest('[data-board-id]')};
  };
  card.addEventListener('click', event => {
    if (suppressClick && event.detail || grip.contains(event.target)) event.stopImmediatePropagation();
    suppressClick = false;
  }, true);
  card.addEventListener('pointerdown', event => {
    if (event.button !== 0 || boardDrag || busy) return;
    suppressClick = false;
    if (event.pointerType === 'touch' && !grip.contains(event.target)) return;
    card.setPointerCapture(event.pointerId);
    boardDrag = {prospect, group, pointer:event.pointerId, x:event.clientX, y:event.clientY};
  });
  card.addEventListener('pointermove', event => {
    if (boardDrag?.pointer !== event.pointerId || !moved(event)) return;
    if (!preview) {
      preview = el('div', undefined, 'card-drag-preview');
      preview.setAttribute('aria-hidden', 'true');
      preview.append(el('strong', prospect.name), el('small', prospect.company));
      document.body.append(preview);
      card.classList.add('is-dragging');
    }
    preview.style.left = event.clientX + 'px';
    preview.style.top = event.clientY + 'px';
    const drop = targetAt(event);
    board.querySelector('.drop-target')?.classList.remove('drop-target');
    marker?.classList.remove('drop-before', 'drop-after');
    marker = drop?.item?.dataset.boardId === prospect.id ? null : drop?.item;
    drop?.column.classList.add('drop-target');
    if (marker) marker.classList.add(isAfter(marker, event) ? 'drop-after' : 'drop-before');
  });
  card.addEventListener('pointerup', event => {
    if (boardDrag?.pointer !== event.pointerId) return;
    suppressClick = Boolean(preview) || moved(event);
    const drop = suppressClick ? targetAt(event) : null;
    clear();
    if (!drop) return;
    const {column, item} = drop;
    const targetGroup = column.dataset.boardGroup;
    const anchor = item?.dataset.boardId || column.dataset.lastCard || null;
    if (anchor === prospect.id) return;
    const after = !item || isAfter(item, event);
    const category = group === targetGroup ? null : targetGroup;
    if (category && !window.confirm(`Record “${category}” for ${prospect.name}? This stops any remaining follow-ups.`)) return;
    action('board-move', {id:prospect.id, status:prospect.status, anchor, after, category},
      category ? 'Outcome recorded.' : 'Card reordered.');
  });
  card.addEventListener('lostpointercapture', event => {
    if (boardDrag?.pointer === event.pointerId) clear();
  });
  const moved = event => Math.hypot(event.clientX - boardDrag.x, event.clientY - boardDrag.y) >= 5;
  function isAfter(item, event) {
    const bounds = item.getBoundingClientRect();
    return event.clientY > bounds.top + bounds.height / 2;
  }
  function clear() {
    boardDrag = null;
    preview?.remove();
    preview = null;
    marker?.classList.remove('drop-before', 'drop-after');
    marker = null;
    card.classList.remove('is-dragging');
    board.querySelector('.drop-target')?.classList.remove('drop-target');
  }
}

function canDrop(target) {
  return Boolean(boardDrag && (boardDrag.group === target ||
    (groupControl.value === 'status' && manualOutcomes.includes(target) &&
      !manualOutcomes.includes(boardDrag.prospect.status))));
}

function sequenceEditor(p, editable, form) {
  const max = Number(state.campaign.cap);
  const legacyCount = editable ? Number(max > 0 && Boolean(p.followup?.trim())) : (p.cap ?? max);
  const followups = p.followups ?? Array.from({length:legacyCount}, () => p.followup);
  const steps = [{body:p.draft || '', html:p.html_bodies?.[0], signature:p.signature_enabled?.[0] ?? true},
    ...followups.map((body, i) => ({body, html:p.html_bodies?.[i + 1], delay:p.followup_delays?.[i] ?? 3,
      signature:p.signature_enabled?.[i + 1] ?? true}))];
  const mailbox = leadMailbox(p);
  const expectedSender = state.next_sender || '';
  let subject = p.subject || '';
  const editor = el('div', undefined, 'sequence-editor');
  const rail = el('nav', undefined, 'sequence-steps');
  rail.setAttribute('aria-label', 'Email steps');
  const composer = el('div', undefined, 'sequence-composer');
  editor.append(rail, composer);
  const fields = {first_name:p.name.trim().split(/\s+/)[0], full_name:p.name, company:p.company,
    role:p.role, booking_link:state.profile.booking};
  const dirty = () => { form.dataset.edited = ''; };
  const labelFor = index => index ? 'Follow-up ' + index : 'Initial email';
  const payload = () => ({id:p.id, subject, draft:steps[0].body, followups:steps.slice(1).map(step => step.body),
    delays:steps.slice(1).map(step => step.delay), html_bodies:steps.map(step => step.html ?? plainEmailMarkup(step.body)),
    signature_enabled:steps.map(step => step.signature), expected_sender:expectedSender});

  function redraw() {
    leadStep = Math.min(leadStep, steps.length - 1);
    const step = steps[leadStep];
    const index = leadStep;
    rail.replaceChildren(el('h3', 'Sequence steps'));
    steps.forEach((entry, position) => {
      const select = el('button', undefined, 'secondary sequence-step');
      select.type = 'button';
      select.setAttribute('aria-pressed', String(position === index));
      select.append(el('strong', labelFor(position)), el('small', position ? `Wait ${entry.delay || '—'} days` : 'On authorization'));
      select.onclick = () => { leadStep = position; redraw(); rail.children[position + 1].focus(); };
      rail.append(select);
    });
    if (editable) {
      const add = el('button', '+ Add follow-up', 'secondary sequence-add');
      add.type = 'button';
      add.disabled = steps.length - 1 >= max;
      add.onclick = () => {
        steps.push({body:'', delay:3, signature:true});
        leadStep = steps.length - 1;
        dirty();
        redraw();
        composer.querySelector('.ql-editor').focus();
      };
      const count = el('p', `${steps.length - 1} of ${max} follow-ups`, 'hint');
      rail.append(add, count);
      if (add.disabled) {
        count.append(document.createTextNode(' · '));
        const settings = el('a', 'Change limit in Campaign');
        settings.href = '#campaign';
        count.append(settings);
      }
    }
    const heading = el('div', undefined, 'sequence-heading');
    heading.append(el('h3', labelFor(index)));
    if (editable && index) {
      const controls = el('div', undefined, 'actions');
      for (const [label, target] of [['Move up', index - 1], ['Move down', index + 1], ['Remove', null]]) {
        const button = el('button', label, 'secondary');
        button.type = 'button';
        button.disabled = target !== null && (target < 1 || target >= steps.length);
        button.onclick = () => {
          steps.splice(index, 1);
          if (target !== null) steps.splice(target, 0, step);
          leadStep = target ?? index - 1;
          dirty();
          redraw();
          rail.children[leadStep + 1].focus();
        };
        controls.append(button);
      }
      heading.append(controls);
    }
    composer.replaceChildren(heading);
    let subjectField;
    let insertInSubject = false;
    if (index) {
      const timing = el('label', 'Wait after previous email (days)');
      const days = el('input');
      days.type = 'number'; days.min = 1; days.max = 30; days.step = 1;
      days.value = step.delay; days.disabled = !editable;
      days.oninput = () => {
        step.delay = days.valueAsNumber;
        rail.children[index + 1].querySelector('small').textContent = `Wait ${days.value || '—'} days`;
      };
      timing.append(days);
      composer.append(timing, el('p', 'Continues the initial email thread.', 'hint'));
    } else {
      const label = el('label', 'Subject');
      const input = el('input');
      input.value = subject; input.maxLength = 200; input.readOnly = !editable;
      subjectField = input;
      input.onfocus = () => { insertInSubject = true; };
      input.oninput = () => { subject = input.value; updatePreview(); };
      label.append(input);
      composer.append(label);
    }
    const label = el('div', 'Message', 'email-editor-label');
    const modes = el('div', undefined, 'email-editor-modes');
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', 'Message editor mode');
    const visual = el('button', 'Visual editor', 'secondary');
    const html = el('button', 'HTML source', 'secondary');
    visual.type = html.type = 'button';
    modes.append(visual, html);
    const visualPane = el('div');
    const body = el('div', undefined, 'email-rich-editor');
    visualPane.append(body);
    const sourcePane = el('div', undefined, 'email-source-pane');
    const source = el('textarea');
    source.setAttribute('aria-label', 'Email HTML source');
    source.setAttribute('aria-describedby', 'email-source-help');
    source.spellcheck = false;
    source.readOnly = !editable;
    source.maxLength = 16000;
    const sourceHelp = el('p', 'Use email HTML for headings, paragraphs, links, lists, quotes, and text formatting. Insert personalization into the message text, such as {{first_name}}.', 'hint');
    sourceHelp.id = 'email-source-help';
    sourcePane.append(source, sourceHelp);
    composer.append(label, modes, visualPane, sourcePane);
    const quill = new Quill(body, {
      theme: 'snow',
      readOnly: !editable,
      placeholder: 'Write your email…',
      formats: ['bold','italic','underline','strike','link','header','blockquote','list'],
      modules: {toolbar: editable && [
        [{header:[false, 2, 3]}], ['bold','italic','underline','strike'],
        [{list:'ordered'}, {list:'bullet'}, 'blockquote'], ['link','clean']
      ], history: {userOnly:true}},
    });
    quill.root.setAttribute('role', 'textbox');
    quill.root.setAttribute('aria-label', 'Message');
    quill.root.setAttribute('aria-multiline', 'true');
    if (!editable) quill.root.setAttribute('aria-readonly', 'true');
    if (step.html) quill.setContents(quill.clipboard.convert({html:step.html}), 'silent');
    else quill.setText(step.body || '', 'silent');
    let lastSelection = {index:Math.max(0, quill.getLength() - 1), length:0};
    quill.on('selection-change', range => {
      if (range) {
        lastSelection = range;
        insertInSubject = false;
      }
    });
    quill.on('text-change', () => {
      step.body = quill.getText().slice(0, -1);
      step.html = quill.getSemanticHTML();
      delete step.source;
      dirty();
      updatePreview();
    });
    const showMode = useSource => {
      step.sourceMode = useSource;
      visualPane.hidden = useSource;
      sourcePane.hidden = !useSource;
      visual.setAttribute('aria-pressed', String(!useSource));
      html.setAttribute('aria-pressed', String(useSource));
      if (useSource) source.value = step.source ?? step.html ?? quill.getSemanticHTML();
    };
    visual.onclick = () => { showMode(false); quill.focus(); };
    html.onclick = () => { showMode(true); source.focus(); };
    source.onfocus = () => { insertInSubject = false; };
    source.oninput = () => {
      step.source = source.value;
      const template = document.createElement('template');
      template.innerHTML = source.value;
      template.content.querySelectorAll('script,style,iframe,object,embed,svg,math,template').forEach(node => node.remove());
      quill.setContents(quill.clipboard.convert({html:template.innerHTML}), 'silent');
      lastSelection = {index:Math.max(0, quill.getLength() - 1), length:0};
      step.body = quill.getText().slice(0, -1);
      step.html = quill.getSemanticHTML();
      dirty();
      updatePreview();
    };
    showMode(Boolean(step.sourceMode));
    if (editable) {
      const tools = el('div', undefined, 'actions email-editor-tools');
      const historyTools = el('div', undefined, 'actions');
      for (const [label, method] of [['Undo','undo'],['Redo','redo']]) {
        const button = el('button', label, 'secondary');
        button.type = 'button';
        button.onclick = () => { quill.history[method](); quill.focus(); };
        historyTools.append(button);
      }
      visualPane.append(historyTools);
      const insert = el('select');
      insert.setAttribute('aria-label', 'Insert personalization');
      insert.append(new Option('Insert personalization', ''));
      for (const [key, name] of [['first_name','First name'],['full_name','Full name'],['company','Company'],['role','Job title'],['booking_link','Booking link']]) {
        insert.append(new Option(name, key));
      }
      insert.append(new Option('Mailbox signature', 'signature'));
      insert.onchange = () => {
        if (!insert.value) return;
        const token = '{{' + insert.value + '}}';
        if (insertInSubject && subjectField && insert.value !== 'signature') {
          subjectField.setRangeText(token, subjectField.selectionStart, subjectField.selectionEnd, 'end');
          subjectField.dispatchEvent(new Event('input', {bubbles:true}));
          subjectField.focus();
        } else if (step.sourceMode) {
          source.setRangeText(token, source.selectionStart, source.selectionEnd, 'end');
          source.dispatchEvent(new Event('input', {bubbles:true}));
          source.focus();
        } else {
          const {index, length} = lastSelection;
          const Delta = Quill.import('delta');
          quill.updateContents(new Delta().retain(index).delete(length).insert(token, quill.getFormat(index, 0)), 'user');
          quill.setSelection(index + token.length, 0, 'user');
        }
        insert.value = '';
      };
      tools.prepend(insert);
      composer.append(tools);
      const signature = el('input');
      signature.type = 'checkbox'; signature.checked = step.signature;
      signature.onchange = () => { step.signature = signature.checked; updatePreview(); };
      const signatureLabel = el('label', 'Include mailbox signature', 'mailbox-choice');
      signatureLabel.prepend(signature);
      composer.append(signatureLabel);
    }
    const preview = el('details', undefined, 'sequence-preview');
    preview.open = true;
    const previewSubject = el('strong');
    const previewText = el('div', undefined, 'email-preview-body ql-editor');
    const warnings = el('p', '', 'hint');
    preview.append(el('summary', 'Preview email'), el('p', 'From: ' + senderLabel(p, mailbox), 'hint'),
      el('p', 'To: ' + p.email, 'hint'), previewSubject, previewText, warnings);
    if (editable && mailbox?.connected && !mailbox.paused) {
      const test = el('button', 'Send test to my mailbox', 'secondary');
      test.type = 'button';
      test.title = 'Send only to ' + mailbox.email;
      test.onclick = () => {
        if (!window.confirm(`Send a test of this step to ${mailbox.email}?`)) return;
        action('test-send', {id:p.id, mailbox:mailbox.id, subject, draft:step.body,
          html_bodies:[step.html ?? plainEmailMarkup(step.body)], signature_enabled:[step.signature]}, 'Test email sent.');
      };
      preview.append(test);
    }
    composer.append(preview);
    function updatePreview() {
      const missing = new Set();
      const resolve = (value, body = false) => value.replace(/\{\{\s*([a-z_]+)\s*\}\}/gi, (token, key) => {
        const field = key.toLowerCase();
        if (body && field === 'signature') return token;
        if (!Object.hasOwn(fields, field) || !fields[field]) { missing.add(key); return token; }
        return fields[field];
      });
      previewSubject.textContent = resolve(subject);
      previewText.replaceChildren(...Array.from(quill.root.childNodes, node => node.cloneNode(true)));
      const walker = document.createTreeWalker(previewText, NodeFilter.SHOW_TEXT);
      const nodes = [];
      while (walker.nextNode()) nodes.push(walker.currentNode);
      let placed = false;
      for (const node of nodes) {
        const text = resolve(node.nodeValue, true);
        const tokens = text.split(/(\{\{\s*signature\s*\}\})/gi);
        if (!editable || tokens.length === 1) { node.nodeValue = text; continue; }
        placed = true;
        if (tokens.length === 3 && !tokens[0].trim() && !tokens[2].trim() && node.parentElement.matches('p') &&
            node.parentElement.childNodes.length === 1) {
          node.parentElement.replaceWith(...(step.signature ? signatureContent(mailbox) : []));
        } else {
          node.replaceWith(...tokens.map((part, index) => index % 2 ? step.signature ? mailbox?.signature || '' : '' : part));
        }
      }
      if (editable && step.signature && !placed && mailbox?.signature) {
        previewText.append(el('br'), ...signatureContent(mailbox));
      }
      const cautions = missing.size ? ['Missing personalization: ' + [...missing].join(', ') + '.'] : [];
      const firstLine = mailbox?.signature?.split('\n')[0]?.trim();
      if (editable && step.signature && !placed && firstLine && step.body.split('\n').some(line => line.trim() === firstLine)) {
        cautions.push('This draft may already contain the mailbox signature.');
      }
      warnings.textContent = cautions.join(' ');
    }
    updatePreview();
  }

  redraw();
  return {editor, payload};
}

function leadMailbox(prospect) {
  const key = prospect.approved_sender?.toLowerCase() || state.next_sender;
  return state.mailboxes?.find(box => box.id === key);
}

function senderLabel(prospect, mailbox) {
  const email = prospect.approved_sender || mailbox?.email;
  const name = prospect.approved_sender ? prospect.approved_name : mailbox?.name;
  return email ? name ? `${name} <${email}>` : email : prospect.demo ? 'Sample sender' : 'No sender available';
}

function signatureContent(mailbox) {
  if (!mailbox?.signature) return [];
  const template = document.createElement('template');
  template.innerHTML = mailbox.signature_html || plainEmailMarkup(mailbox.signature);
  return Array.from(template.content.childNodes);
}

function plainEmailMarkup(message) {
  return String(message || '').split('\n').map(line => {
    const paragraph = el('p', line);
    if (!line) paragraph.append(el('br'));
    return paragraph.outerHTML;
  }).join('');
}

function prospectDetail(p) {
  const layout = el('div', undefined, 'lead-layout');
  const node = el('aside', undefined, 'panel lead-context');
  const workspace = el('div', undefined, 'panel lead-sequence');
  layout.append(workspace, node);
  node.append(el('h2', 'Prospect'), el('span', p.status, 'pill ' + statusClass(p.status)),
    el('p', [p.role, p.company].filter(Boolean).join(' · ')), el('p', p.email));
  if (p.signal) node.append(el('p',p.signal));
  for (const [name, raw] of [['Company research',p.source],['Email source',p.email_source]]) {
    if (!raw) continue;
    let url;
    try { url = new URL(raw); } catch { continue; }
    if (!['https:','http:'].includes(url.protocol)) continue;
    const link = el('a',name); link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
    const line = el('p'); line.append(link); node.append(line);
  }
  const activity = el('section', undefined, 'prospect-activity');
  activity.append(el('h3', 'Activity'));
  const events = el('ul');
  if (p.sent) events.append(el('li', p.sent + (p.sent === 1 ? ' email sent' : ' emails sent')));
  if (p.due) events.append(el('li', 'Next send: ' + new Date(p.due * 1000).toLocaleString()));
  if (p.reply) events.append(el('li', (p.status === 'Delivery needs review' ? 'Delivery issue: ' : 'Latest outcome: ') + p.reply));
  if (!events.children.length) events.append(el('li', 'No email activity yet.'));
  activity.append(events);
  if (p.status === 'Delivery needs review') {
    const pending = p.pending_send;
    activity.append(el('p', pending ? 'Sending is paused while you check the original message.' :
      'This older send has no stored message ID. Check the sending mailbox manually.'));
    if (pending) {
      const check = el('button', 'Check Gmail for original', 'secondary');
      check.type = 'button';
      check.onclick = () => action('reconcile', {id:p.id}, 'Delivery checked.');
      activity.append(check);
      if (pending.not_found_at && Date.now() / 1000 - pending.not_found_at >= 120 &&
          Date.now() / 1000 - pending.at >= 300) {
        const retry = el('button', 'Recheck and queue retry', 'secondary');
        retry.type = 'button';
        retry.onclick = () => {
          if (window.confirm('Retry only if Gmail still cannot find the original email?')) {
            action('reconcile', {id:p.id, retry:true}, 'Retry checked.');
          }
        };
        activity.append(retry);
      } else if (pending.not_found_at) {
        activity.append(el('p', 'If Gmail is still indexing the message, wait a few minutes before checking again.', 'hint'));
      }
    }
  }
  node.append(activity);
  const form = el('form');
  form.addEventListener('input', () => form.dataset.edited = '');
  const editable = p.status === 'Draft';
  if (editable || p.subject) {
    workspace.append(el('h2', 'Email sequence'));
    const {editor, payload} = sequenceEditor(p, editable, form);
    form.append(editor);
    if (editable) {
      const save = el('button', 'Save draft', 'secondary');
      save.type = 'button';
      save.onclick = () => action('draft', payload(), 'Draft saved.');
      form.append(save);
      const credits = state.integrations;
      if (credits) {
        if (credits.plan.ai) {
          const generate = el('button', 'Draft sequence with AI', 'secondary');
          generate.type = 'button';
          generate.disabled = !credits.ai_configured || credits.usage.ai >= credits.plan.ai;
          generate.onclick = () => {
            if (form.dataset.edited === undefined || window.confirm('Replace the current draft with a new AI draft?')) {
              action('ai-draft', {id:p.id}, 'AI draft saved for review.');
            }
          };
          form.append(generate, el('p', (credits.plan.ai - credits.usage.ai) + ' AI drafts left this month.', 'hint'));
        } else {
          form.append(el('p', 'Use the Claude or ChatGPT connector to save a draft, or edit it here. In-app AI drafting is included on Pro.', 'hint'));
        }
      }
      if (!p.demo && p.verification !== 'valid') {
        const detail = p.verification && p.verification !== 'source' ? 'Last verification: ' + p.verification + '.' : 'Published by the institution. Mailbox deliverability is pending.';
        form.append(el('p', detail, 'hint'));
        if (p.mailbox_check && !p.bouncer_check) {
          const labels = {likely_deliverable:'Likely deliverable', invalid:'Invalid', catch_all:'Catch-all', unknown:'Unknown'};
          form.append(el('p', 'In-house check: ' + (labels[p.mailbox_check] || 'Unknown') + '. Live sending still requires separate verification.', 'hint'));
        }
        if (state.verify) {
          const verify = el('button', 'Verify mailbox', 'secondary');
          verify.type = 'button';
          verify.onclick = () => {
            if (form.hasAttribute('data-edited')) {
              $('#notice').textContent = 'Save your draft changes before verifying the mailbox.';
              return;
            }
            action('verify', {id:p.id}, 'Verification result recorded.');
          };
          form.append(verify);
        }
      }
      if (p.bouncer_check) {
        const labels = {deliverable:'Deliverable', undeliverable:'Undeliverable', risky:'Risky', unknown:'Unknown', unavailable:'Unavailable'};
        form.append(el('p', 'Bouncer check: ' + (labels[p.bouncer_check] || 'Unknown') + '.', 'hint'));
      }
      const review = el('section', undefined, 'send-review');
      review.id = 'send-review';
      review.tabIndex = -1;
      const {daily, cap} = state.campaign;
      const mailbox = leadMailbox(p);
      const blocked = !p.demo && (!state.live ? 'This workspace is in draft mode.' :
        !state.next_sender ? 'Choose an available Gmail mailbox in Campaign to send this sequence.' :
        p.verification !== 'valid' ? 'Verify this mailbox before sending.' : '');
      review.append(el('h3', 'Review sending'), el('p', 'To: ' + p.email),
        el('p', p.demo ? 'Sample sequence · simulated sending' : 'From: ' + senderLabel(p, mailbox)),
        el('p', `${daily} emails per day · ${cap} follow-up${Number(cap) === 1 ? '' : 's'} max`, 'hint'));
      if (blocked) {
        const reason = el('p', blocked);
        if (state.live && !state.next_sender) {
          const fix = el('a', ' Open Campaign');
          fix.href = '#campaign';
          reason.append(fix);
        }
        review.append(reason);
      }
      const button = el('button',p.demo ? 'Queue simulated sequence' : 'Authorize sending');
      button.disabled = Boolean(blocked);
      review.append(button);
      form.append(review);
      form.addEventListener('submit',e => {
        e.preventDefault();
        action('queue', payload(), 'Sequence queued.');
      });
    }
    workspace.append(form);
  } else {
    workspace.append(el('h2', 'Email sequence'), el('p', 'No sequence is available for this lead.'));
  }
  const end = ['Opted out','Rejected','Bounced','Meeting booked'];
  if (!end.includes(p.status)) {
    const outcomes = el('div',undefined,'outcomes'), select = el('select');
    select.setAttribute('aria-label','Pipeline outcome');
    for (const value of end) select.add(new Option(value));
    const apply = el('button','Record outcome','secondary');
    apply.onclick = () => {
      if (form.hasAttribute('data-edited')) {
        $('#notice').textContent = 'Save your draft changes before recording an outcome.';
        return;
      }
      action('stop',{id:p.id,category:select.value},'Outcome recorded.');
    };
    outcomes.append(select,apply); node.append(outcomes);
    if (p.demo && p.sent) {
      const reply = el('input'); reply.placeholder = 'e.g. Please remove me'; reply.setAttribute('aria-label','Sample reply');
      const simulate = el('button','Classify sample reply','secondary');
      simulate.onclick = () => action('reply',{id:p.id,reply:reply.value},'Sample reply classified.');
      const sample = el('div', undefined, 'sample-reply');
      sample.append(reply, simulate);
      node.append(sample);
    }
  }
  return layout;
}
load(true).catch(error => $('#notice').textContent = error.message);
setInterval(() => { if (!busy && !$('#pipeline').hidden) load().catch(() => {}); }, 12000);
