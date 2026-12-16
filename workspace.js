function control(label,fn,primary=false) {
  const b=el('button',label,primary?'':'secondary');
  b.type='button';
  b.onclick=fn;
  return b;
}

async function workspaceRequest(route,data={}) {
  const response=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json','X-Sales-Token':state.csrf},body:JSON.stringify(data)});
  const result=await response.json();
  if(!response.ok) throw new Error(result.error || 'Please try again.');
  return result;
}

const when=timestamp=>new Date(timestamp*1000).toLocaleDateString(undefined,{year:'numeric',month:'short',day:'numeric',timeZone:'UTC'});
let priceCycle='monthly';

function renderAccount(){
  const v=state.billing;
  const left=v.remaining.research;
  const fraction=v.used.research/v.limits.research;
  $('#balance-link').textContent=left+' lead credits'+(fraction>=.95?' · Nearly used':fraction>=.8?' · Low balance':'');
  $('#balance-link').classList.toggle('balance-low',fraction>=.8);
  const actions=$('#provider-actions');
  actions.replaceChildren(...providerActions(false));
  const chooser=$('#campaign-chooser');
  if(!chooser.contains(document.activeElement)){
    const select=el('select');
    select.setAttribute('aria-label','Current campaign');
    for(const c of state.campaigns){
      const option=new Option(c.name+(c.included?'':' · Paused'),c.id,false,c.active);
      option.disabled=!c.included;
      select.add(option);
    }
    async function change(data){
      if(await action('campaign/switch',{...data,revision:state.setup.revision},'Campaign selected.')){
        fillSettings();
        await load(true);
      } else select.value=state.campaigns.find(c=>c.active).id;
    }
    select.onchange=()=>change({id:select.value});
    chooser.replaceChildren(select,control('New campaign',()=>{
      if(state.campaigns.length>=v.limits.campaigns){location.hash='billing';return;}
      const name=window.prompt('Campaign name. Start with the current targeting and an empty selection.');
      if(name) change({name});
    }),el('span',state.campaigns.length+' of '+v.limits.campaigns+' campaigns · Shared pipeline','hint'));
  }
}

function drawBilling(){
  const root=$('#billing'),v=state.billing;
  const intro=el('header',undefined,'page-head');
  intro.append(el('h1','Subscription & billing'),control('Refresh',()=>load()));
  const overview=el('div',undefined,'panel plan-summary');
  overview.append(el('h2',v.name+' · '+v.status),
    el('p',v.name==='Free'?'75 credits unlock each month, up to 900 per year. Unused free credits expire '+when(v.anniversary)+'.':
    v.status==='complimentary'?'Complimentary Growth access · No subscription charge':v.until?'Paid through '+when(v.until)+' · '+v.cycle:'Account plan'),
    el('p','Next monthly allocation · '+when(v.refresh)+' UTC. Purchased credits remaining · '+v.packs,'hint'));
  const bars=el('div',undefined,'usage-bars');
  for(const [key,label] of Object.entries({research:'LeadEngine',verification:'Paid verification',ai:'AI sequences',emails:'Send attempts',mailboxes:'Mailboxes'})){
    const line=el('div'),used=v.used[key],cap=v.limits[key],bar=el('progress');
    if(cap===null){
      line.append(el('strong',label),el('span',used.toLocaleString()+' used / Unlimited'));
      bars.append(line);
      continue;
    }
    bar.max=cap;bar.value=used;bar.setAttribute('aria-label',label);
    line.append(el('strong',label),el('span',used+' / '+cap),bar);
    if(used/cap>=.8)line.append(el('small',used>=cap?'Allowance used':used/cap>=.95?'95% used':'80% used','balance-low'));
    bars.append(line);
  }
  overview.append(bars);
  const pay=async(route,data)=>{
    if(busy)return;
    busy=true;
    const notice=$('#notice');
    notice.textContent='Contacting Razorpay…';
    try{
      const res=await workspaceRequest('billing/'+route,data);
      if(res.redirect){location.assign(res.redirect);return;}
      notice.textContent=res.message;
      await load();
    }catch(e){notice.textContent=e.message;notice.scrollIntoView({block:'nearest'});}
    finally{busy=false;}
  };
  if(v.subscription_id && v.checkout){
    const manage=el('div',undefined,'actions');
    manage.append(control('Manage payment',()=>pay('manage',{})));
    if(v.status!=='cancelling' && v.until>Date.now()/1000)
      manage.append(control('Cancel renewal',()=>{
        if(confirm('Stop recurring payments after this paid term? Your drafts and contacts will stay in ProsLoop.'))pay('cancel',{confirm:v.subscription_id});
      }));
    overview.append(manage);
  }
  const cycle=el('div',undefined,'actions');
  for(const value of ['monthly','annual']){
    const b=control(value==='monthly'?'Monthly':'Annual · 2 months free',()=>{priceCycle=value;drawBilling();},value===priceCycle);
    b.setAttribute('aria-pressed',String(value===priceCycle));cycle.append(b);
  }
  root.replaceChildren(intro,overview,el('h2','Choose a plan'),cycle);
  if(!v.checkout || v.mode==='test')root.append(el('p',v.checkout?'Razorpay test mode · Use test payment details only.':'Online payments are not configured. Your current allowances remain available.','hint'));
  const plans=el('div',undefined,'pricing-options');
  for(const [name,plan] of Object.entries(v.plans)){
    const card=el('article',undefined,'panel plan-option'+(name==='Founder'?' recommended':''));
    card.append(el('h3',name),el('strong','$'+plan[priceCycle]+(priceCycle==='monthly'?' / month':' / year'),'plan-price'),
      el('p',plan.research.toLocaleString()+' leads / '+(name==='Free'?'year':'month')),
      el('p',plan.verification+' checks · '+plan.ai+' AI sequences / month'),
      el('p',plan.mailboxes+' mailboxes · '+plan.campaigns+' campaigns'),
      el('p',plan.emails===null?'Unlimited emails per month':plan.emails.toLocaleString()+' emails / month'));
    const current=name===v.name, available=v.offers.includes(name+'-'+priceCycle);
    const buy=control(current?'Current plan':name==='Free'?'Included':available?'Continue to Razorpay':'Unavailable',
      ()=>pay('checkout',{tier:name,cycle:priceCycle}),name==='Founder');
    buy.disabled=current||!available||v.name!=='Free';
    card.append(buy);plans.append(card);
  }
  root.append(plans,el('p','USD · Recurring plans renew until cancelled. Credits refresh monthly even on annual plans. Cancel renewal before changing paid plans.','hint'));
  root.append(el('p','Growth has no monthly sending cap. Daily safety limits, mailbox provider limits and approval rules still apply.','hint'));
  const packs=el('div',undefined,'actions');
  for(const [count,price] of Object.entries(v.packs)){
    const b=control(count+' leads · $'+price,()=>pay('checkout',{pack:Number(count)}));
    b.disabled=!v.checkout || v.status==='complimentary';packs.append(b);
  }
  root.append(el('h2','One-time credit packs'),packs,el('h2','Billing history'));
  if(v.pending_checkouts.length){
    const pending=el('section',undefined,'panel');
    pending.append(el('h3','Pending checkouts'));
    for(const order of [...v.pending_checkouts].reverse()){
      const row=el('div',undefined,'actions');
      const label=order.pack ? order.pack+' lead credits' : order.tier+' · '+order.cycle;
      row.append(el('span',label+' · $'+(order.amount/100).toFixed(2)+' · '+when(order.created)),
        control('Check payment status',()=>pay('status',{id:order.id})));
      pending.append(row);
    }
    root.append(pending);
  }
  if(!v.receipts.length)root.append(el('p','No payments yet.','hint'));
  for(const r of [...v.receipts].reverse()){
    const text=[when(r.at),r.payment,'USD '+(r.amount/100).toFixed(2),r.refunded?'Refunded USD '+r.refunded/100:'Paid'].join(' · ');
    const link=el('a','Download receipt');
    link.href='data:text/plain;charset=utf-8,'+encodeURIComponent('ProsLoop payment receipt\n'+text+'\nRazorpay transaction record');
    link.download=r.payment+'.txt';
    const row=el('div',undefined,'actions');row.append(el('span',text),link);root.append(row);
  }
  root.append(el('h2','Recent usage'));
  const log=el('div',undefined,'panel usage-log');
  if(!v.history.length)log.append(el('p','No credits used yet.'));
  for(const r of v.history)log.append(el('p',when(r.at)+' · '+r.kind+' · '+r.units));
  root.append(log);
}

function providerActions(gmail=true){
  const list=[];
  if(gmail){
    const google=control('Connect Gmail',()=>state.hosted?location.assign('/connect-gmail'):action('connect',{}),true);
    google.disabled=!state.google;list.push(google);
  }
  const ms=control('Microsoft 365 / Outlook',()=>mailDialog(true));
  ms.disabled=!state.microsoft;
  if(ms.disabled)ms.title='Microsoft OAuth is not configured on this server.';
  list.push(ms,control('Other mailbox',()=>mailDialog(false)));
  return list;
}

function inputRow(label,name,value='',type='text'){
  const wrap=el('label',label),input=el(type==='textarea'?'textarea':'input');
  if(type!=='textarea')input.type=type;
  input.name=name;input.value=value;
  wrap.append(input);return wrap;
}

function mailDialog(ms,address=''){
  const {body,button,note,dialog}=workflow(ms?'Connect Microsoft':'Connect a mailbox');
  const form=el('form',undefined,'connection-fields');
  form.onsubmit=e=>e.preventDefault();
  form.append(inputRow('Mailbox address','email',address,'email'));
  body.append(form);
  if(ms){
    body.prepend(el('p','Use the address you will authorize. Microsoft must allow IMAP and authenticated SMTP.'));
    button('Continue to Microsoft',async()=>{const r=await workspaceRequest('mail/microsoft',{email:form.elements.email.value.trim()});location.assign(r.redirect);});
    return;
  }
  const presets={gmail:['smtp.gmail.com','imap.gmail.com'],outlook:['smtp.office365.com','outlook.office365.com'],
    godaddy:['smtpout.secureserver.net','imap.secureserver.net'],zoho:['smtp.zoho.com','imap.zoho.com'],hostinger:['smtp.hostinger.com','imap.hostinger.com'],
    titan:['smtp.titan.email','imap.titan.email'],namecheap:['mail.privateemail.com','mail.privateemail.com'],
    workmail:['smtp.mail.us-east-1.awsapps.com','imap.mail.us-east-1.awsapps.com']};
  const preset=el('select');
  preset.setAttribute('aria-label','Server preset');
  preset.add(new Option('Custom servers',''));
  Object.keys(presets).forEach(k=>preset.add(new Option(k==='workmail'?'Amazon WorkMail (US East 1)':k,k)));
  form.append(preset);
  for(const [protocol,label,ports] of [['smtp','Outgoing SMTP',[587,465]],['imap','Incoming IMAP',[993,143]]]){
    const line=el('div',undefined,'grid'),port=el('select'),portLabel=el('label','Port and encryption');
    port.name=protocol+'_port';
    ports.forEach(p=>port.add(new Option(p+([465,993].includes(p)?' · TLS':' · STARTTLS'),p)));
    portLabel.append(port);line.append(inputRow(label,protocol),portLabel);form.append(line);
  }
  preset.onchange=()=>{
    const servers=presets[preset.value]||['',''];
    form.elements.smtp.value=servers[0];form.elements.imap.value=servers[1];
    form.elements.smtp_port.value=['titan','hostinger','namecheap','workmail','godaddy'].includes(preset.value)?'465':'587';
  };
  form.elements.email.onchange=()=>{
    const domain=form.elements.email.value.toLowerCase().split('@')[1];
    if(!form.elements.smtp.value && !form.elements.imap.value){
      preset.value=({ 'gmail.com':'gmail','outlook.com':'outlook','hotmail.com':'outlook','zoho.com':'zoho'})[domain]||'';
      preset.onchange();
    }
  };
  form.append(inputRow('App password','password','','password'));
  form.elements.password.autocomplete='new-password';
  body.append(el('p','Sign in with your full email address. Both servers receive this credential. Check the hostnames first. Testing authenticates without sending mail.','hint'));
  const values=()=>({...Object.fromEntries(new FormData(form)),username:form.elements.email.value});
  button('Test connection',async()=>{note.textContent=(await workspaceRequest('mail/test',values())).message;});
  button('Save mailbox',async()=>{
    await workspaceRequest('mail/save',values());form.reset();dialog.close();await load();
    if(location.hash==='#onboard')drawWelcome();
  });
}

function assistantPrompt(prompt, label) {
  const group=el('div',undefined,'panel');
  group.append(el('h3',label));
  const input=el('textarea');
  input.value=prompt;
  input.readOnly=true;
  input.setAttribute('aria-label',label);
  const status=el('p',undefined,'hint');
  status.setAttribute('role','status');
  group.append(input,control('Copy prompt',async()=>{
    try { await navigator.clipboard.writeText(prompt); status.textContent='Copied.'; }
    catch { input.select(); status.textContent='Use your browser’s copy command.'; }
  }));
  for(const [name,url] of [['ChatGPT','https://chatgpt.com/'],['Claude','https://claude.ai/new']]){
    const link=el('a','Open '+name,'button secondary');
    link.href=url;link.target='_blank';link.rel='noopener noreferrer';
    group.append(link);
  }
  group.append(status);
  return group;
}

function connectionBouncer(){
  const block=el('div',undefined,'panel');
  block.append(el('h3','Bouncer verification'));
  const field=inputRow('Bouncer API key','bouncer_key','','password');
  const input=field.lastChild;
  input.autocomplete='off';
  const feedback=el('p',state.bouncer.connected?'Connected using your Bouncer account':
    state.bouncer.included?'ProsLoop verification available. Connect your own account if you prefer.':'Optional. Connect to verify recipient mailboxes.','hint');
  feedback.setAttribute('role','status');
  input.addEventListener('input',event=>event.stopPropagation());
  async function update(route,payload,button){
    button.disabled=true;
    try {
      const next=await workspaceRequest('bouncer/'+route,payload);
      state.bouncer=next.bouncer;
      state.verify=next.verify;
      input.value='';
      block.replaceWith(connectionBouncer());
    } catch(error){feedback.textContent=error.message;}
    finally{button.disabled=false;}
  }
  const connect=control('Test & connect',()=>update('save',{key:input.value},connect));
  block.append(feedback,field,connect);
  if(state.bouncer.connected){
    const remove=control('Disconnect Bouncer',()=>update('remove',{},remove));
    block.append(remove);
  }
  return block;
}

function drawReports(){
  const root=$('#reports');
  const section=el('div',undefined,'panel');
  section.append(el('h1','Daily campaign reports'));
  const enable=el('input');
  enable.type='checkbox';enable.checked=state.reports.settings.enabled;
  const toggle=el('label',' Generate a daily report');
  toggle.prepend(enable);
  const hourRow=inputRow('Report hour (0–23)','report_hour',state.reports.settings.hour,'number');
  const hour=hourRow.lastChild;hour.min=0;hour.max=23;
  const feedback=el('p','Time zone '+(state.onboarding.timezone||'UTC'),'hint');
  const save=control('Save report schedule',async()=>{
    if(hour.value===''||!hour.checkValidity()){hour.reportValidity();return;}
    try {
      const next=await workspaceRequest('reports/settings',{enabled:enable.checked,hour:Number(hour.value)});
      state.reports=next.reports;
      feedback.textContent='Report schedule saved.';
    } catch(error){feedback.textContent=error.message;}
  },true);
  section.append(toggle,hourRow,save,feedback);
  const report=state.reports.latest;
  if(report){
    section.append(el('h2','Activity for '+report.date+' ('+report.timezone+')'));
    for(const campaign of Object.values(report.campaigns)){
      const card=el('div',undefined,'panel');
      card.append(el('h3',campaign.name),el('p',campaign.accepted+' provider-accepted · '+campaign.pending+
        ' pending at capture · '+campaign.mailbox_issues+' senders need attention'));
      if(campaign.next_due_at)card.append(el('p','Earliest scheduled time '+displayTime(campaign.next_due_at)));
      card.append(el('p',Object.entries(campaign.statuses).map(([status,count])=>count+' '+status).join(' · '),'hint'));
      section.append(card);
    }
  }else section.append(el('p','The first report appears after the next scheduled run.'));
  section.append(assistantPrompt('Use the connected ProsLoop plugin in read-only mode. Call get_daily_campaign_report and summarize accepted sends, pending work, mailbox issues and campaign status counts. Report the date and time zone. If no report is available, state that clearly. Where scheduled tasks support this connector, run this daily at the hour I choose. Never change records or authorize sending.','Read with an assistant'));
  root.replaceChildren(section);
}

const welcomeSteps=['Company','Audience','Connections','Preferences','Review'];
let welcomeVersion=0;
function drawWelcome(){
  const root=$('#onboard'),saved=state.onboarding,profile=state.profile,campaign=state.campaign;
  const version=++welcomeVersion;
  const step=Math.max(0,welcomeSteps.indexOf(saved.step));
  const top=el('header',undefined,'page-head'),layout=el('div',undefined,'welcome-layout');
  const rail=el('aside',undefined,'panel welcome-rail'),form=el('form',undefined,'panel welcome-form');
  const feedback=el('p','Saved','hint');feedback.setAttribute('role','status');
  top.append(el('h1','Set up your workspace'),control('Save & exit',()=>move(step,{skip:true},'pipeline')));
  root.replaceChildren(top,layout);layout.append(rail,form);
  rail.append(el('strong','Step '+(step+1)+' of 5'));
  const meter=el('progress');meter.max=5;meter.value=step+1;rail.append(meter);
  const complete=[!state.setup.errors.company.length,!!campaign.geo,state.mailboxes.some(b=>b.connected),!!saved.days,!!saved.complete];
  welcomeSteps.forEach((name,i)=>{
    const link=control((complete[i]?'✓  ':i+1+'  ')+name,()=>move(i));
    if(i===step)link.setAttribute('aria-current','step');
    rail.append(link);
  });
  rail.append(el('p','No outreach starts here. Review and authorize each campaign separately.','hint'));
  const title=['Tell us about your company','Who should we find?','Connect your mailbox','Set your sending preferences','Review your workspace'][step];
  form.append(el('h2',title));
  const fields=(items,group,source)=>{
    for(const [key,label,type] of items){
      const row=inputRow(label,key,source[key]??'',type);
      row.lastChild.dataset.group=group;
      form.append(row);
    }
  };
  const tips=['Start with your website and what you sell.','Describe ideal prospects and include the roles you want to reach.',
    'Connect a sending mailbox and optionally your own Bouncer account.','Choose the days and time zone for outreach.',
    'Review the details and finish setup. Sending requires separate campaign approval.'];
  const tip=el('details',undefined,'hint');
  tip.append(el('summary','Setup tip'),el('p',tips[step]));form.append(tip);
  if(step===0){
    form.append(assistantPrompt('Use the connected ProsLoop plugin for my workspace. Read the current campaign setup and ask me for missing company and audience details. Show proposed changes and save only after I confirm them. Guide me through mailbox and Bouncer connections in ProsLoop. Do not request credentials in chat or authorize sending.','Set up with ChatGPT or Claude'));
    form.append(el('p','Company details apply across your workspace.','hint'));
    fields([['website','Company website','url']],'profile',profile);
    const hints=el('div',undefined,'suggestions');
    form.append(control('Read my website',async()=>{
      hints.textContent='Reading the public page…';
      try{
        const result=await workspaceRequest('website',{website:form.elements.website.value});
        hints.replaceChildren();
        for(const [name,value] of Object.entries(result)){
          if(!value)continue;
          const row=el('div');
          row.append(el('p',value),control('Apply '+(name==='company'?'name':'description'),()=>{
            const f=form.elements[name];
            if(f.value && !confirm('Replace the current value with this suggestion?'))return;
            f.value=value;f.dispatchEvent(new Event('input',{bubbles:true}));row.remove();
          }));
          hints.append(row);
        }
        if(!hints.children.length)hints.textContent='No company details found. Enter them below.';
      }catch(e){hints.textContent=e.message;}
    }),hints);
    fields([['company','Company name'],['profile','What do you sell?','textarea'],['booking','Booking link (optional)','url']],'profile',profile);
    fields([['industry','Your industry (optional)'],['offer','Why customers choose you (optional)']],'extra',saved);
  }else if(step===1){
    fields([['market','Who do you sell to?']],'profile',profile);
    fields([['geo','Countries or regions'],...audienceFields],'campaign',campaign);
    fields([['pain','Customer pain points (optional)'],['exclude','Exclude company domains (comma separated)']],'extra',saved);
  }else if(step===2){
    form.append(el('p','You can discover prospects and prepare drafts without connecting a mailbox.'));
    for(const b of state.mailboxes)form.append(el('strong',b.email+' · '+(b.connected?'Connected':'Needs attention')));
    const actions=el('div',undefined,'actions');actions.append(...providerActions());form.append(actions);
    if(!state.microsoft)form.append(el('p','Microsoft OAuth is not configured on this server.','hint'));
    form.append(setupLink('Manage accounts and signatures','company/mailboxes'),connectionBouncer());
  }else if(step===3){
    fields([['daily','Daily email limit (1–25)','number'],['cap','Maximum follow-ups (0–5)','number']],'campaign',campaign);
    const zone=el('select'),label=el('label','Time zone');
    zone.name='timezone';zone.dataset.group='extra';
    const local=saved.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';
    for(const z of new Set(['UTC',local,...(Intl.supportedValuesOf?.('timeZone')||[])]))zone.add(new Option(z,z,false,z===local));
    label.append(zone);form.append(label,el('strong','Sending days'));
    const days=el('div',undefined,'actions');
    ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].forEach((name,i)=>{
      const check=el('input'),row=el('label',undefined,'setup-choice');
      check.type='checkbox';check.name='day';check.value=i;check.checked=(saved.days||[0,1,2,3,4,5,6]).includes(i);
      row.append(check,el('span',name));days.append(row);
    });
    form.append(days,el('p','Replies pause follow-ups. Opt-outs, rejections, bounces, booked meetings and the cap stop outreach. Daily limits reset at midnight UTC.','hint'));
    const box=state.mailboxes[0];
    if(box){
      form.append(el('p','Default mailbox · '+box.email));
      fields([['name','Sender name'],['signature','Signature (plain text)','textarea']],'box',box);
    }
  }else{
    const sections=[
      [profile.company,profile.website,profile.profile,profile.booking,saved.offer,saved.industry],
      [profile.market,campaign.geo,campaign.industry,campaign.company_size,campaign.roles,campaign.keywords,saved.pain,saved.exclude],
      state.mailboxes.map(b=>b.email+' · '+(b.connected?'Connected':'Needs attention')),
      [campaign.daily+' per day',campaign.cap+' follow-ups',saved.timezone||'UTC',(saved.days||[0,1,2,3,4,5,6]).map(d=>['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][d]).join(', '),state.mailboxes[0]?.name,state.mailboxes[0]?.signature]
    ];
    sections.forEach((details,i)=>{
      const line=el('div',undefined,'setup-check-row'),text=el('div');
      text.append(el('strong',welcomeSteps[i]),el('p',details.filter(Boolean).join(' · ')||(i===2?'Skipped · Drafts only':'Needs attention')));
      line.append(text,control('Edit',()=>move(i)));form.append(line);
    });
    form.append(el('p',state.billing.name+' · '+state.billing.remaining.research+' LeadEngine credits available'));
    if(state.setup.errors.company.length||!campaign.geo)form.append(el('p','Complete company details and geography to finish.','setup-blocker'));
  }
  let revision=state.setup.revision,timer,chain=Promise.resolve(),moving=false;
  function values(){
    const result={};
    for(const input of form.querySelectorAll('[data-group]')){
      const g=input.dataset.group;
      if(g==='extra')result[input.name]=input.value;
      else (result[g]??={})[input.name]=input.value;
    }
    if(step===3)result.days=new FormData(form).getAll('day').map(Number);
    if(result.box)result.box.id=state.mailboxes[0].id;
    return result;
  }
  function persist(extra={}){
    clearTimeout(timer);
    const patch={...values(),...extra};
    feedback.textContent='Saving…';
    chain=chain.catch(()=>{}).then(async()=>{
      const next=await workspaceRequest('onboarding',{revision,values:patch});
      revision=next.setup.revision;
      if(version===welcomeVersion){state=next;feedback.textContent='Saved';}
    }).catch(e=>{feedback.textContent=e.message+' Your edits remain here. Retry or reload.';throw e;});
    return chain;
  }
  async function move(i,extra={},destination){
    if(moving)return;
    moving=true;
    form.inert=true;
    try{
      await persist({step:welcomeSteps[i],...extra});
      if(version!==welcomeVersion)return;
      fillSettings();
      if(destination){location.hash=destination;render();}
      else drawWelcome();
    }catch{form.inert=false;moving=false;}
  }
  form.oninput=()=>{clearTimeout(timer);feedback.textContent='Unsaved changes';timer=setTimeout(()=>persist().catch(()=>{}),650);};
  const buttons=el('div',undefined,'actions');
  if(step)buttons.append(control('Back',()=>move(step-1)));
  const next=el('button',step===4?'Finish setup':step===2&&!state.mailboxes.length?'Skip for now':'Save & continue');
  buttons.append(next,feedback);
  form.append(buttons);
  form.onsubmit=e=>{e.preventDefault();if(step===4)move(4,{finish:true},'campaign');else move(step+1);};
}


function drawCampaigns(){
  const root=$('#campaigns');
  const header=el('header',undefined,'page-head');
  header.append(el('h1','Campaigns'));
  const create=el('form',undefined,'actions');
  const name=inputRow('Campaign name','campaign_name');
  name.lastChild.required=true;
  name.lastChild.maxLength=70;
  const createButton=el('button','Create campaign');
  create.append(name,createButton);
  create.onsubmit=async event=>{
    event.preventDefault();
    if(await action('campaign/switch',{revision:state.setup.revision,name:name.lastChild.value},'Campaign created.')){
      fillSettings();
      location.hash='setup/campaign';
    }
  };
  header.append(create);
  root.replaceChildren(header);
  for(const campaign of state.campaigns){
    const card=el('article',undefined,'panel');
    const counts=campaign.counts||{};
    card.append(el('h2',campaign.name),el('p',campaign.status+(campaign.active?' · Selected':'')),
      el('p',(counts.prospects||0)+' prospects · '+(counts.accepted||0)+' provider-accepted · '+
        (counts.Queued||0)+' queued · '+(counts.Waiting||0)+' awaiting follow-up'),
      el('p',(counts.Draft||0)+' drafts · '+(counts['Reply to review']||0)+' replies to review · '+
        (counts['Meeting booked']||0)+' meetings booked','hint'));
    const links=el('div',undefined,'actions');
    for(const [label,route] of [['Settings','campaign'],['Add from list','lists'],['Review drafts','setup/review']]){
      const button=control(label,async()=>{
        if(!campaign.active && !await action('campaign/switch',{revision:state.setup.revision,id:campaign.id},
            'Campaign selected.')) return;
        fillSettings();
        location.hash=route;
      });
      button.disabled=!campaign.included;
      links.append(button);
    }
    links.append(control('View pipeline',()=>{
      const filter=$('#pipeline-campaign');
      filter.value=campaign.id;
      filter.onchange();
      location.hash='pipeline';
    }));
    card.append(links);
    root.append(card);
  }
}

let activeContactList='';
function drawContactLists(){
  const root=$('#lists');
  const header=el('header',undefined,'page-head');
  header.append(el('h1','Mailing lists'));
  const create=el('form',undefined,'actions');
  const name=inputRow('List name','list_name');
  name.lastChild.required=true;name.lastChild.maxLength=80;
  create.append(name,el('button','Create list'));
  create.onsubmit=async event=>{
    event.preventDefault();
    if(await action('lists/save',{action:'create',name:name.lastChild.value,
      revision:state.contact_lists.revision},'List created.')){
      activeContactList=state.contact_lists.lists.find(list=>list.name===name.lastChild.value.trim())?.id||'';
      drawContactLists();
    }
  };
  header.append(create);
  root.replaceChildren(header);
  const panel=el('div',undefined,'panel');
  panel.append(el('p','Select contacts in Pipeline and use Add to list to fill a list.'));
  panel.append(setupLink('Open Pipeline','pipeline'));
  root.append(panel);
  if(!state.contact_lists.lists.length)return;
  const chooser=el('select');
  chooser.setAttribute('aria-label','Open mailing list');
  for(const list of state.contact_lists.lists){
    chooser.add(new Option(list.name+' ('+list.prospect_ids.length+')',list.id));
  }
  if(state.contact_lists.lists.some(list=>list.id===activeContactList))chooser.value=activeContactList;
  const list=state.contact_lists.lists.find(record=>record.id===chooser.value);
  activeContactList=list.id;
  chooser.onchange=()=>{activeContactList=chooser.value;drawContactLists();};
  panel.append(chooser,control('Delete list',async()=>{
    if(!window.confirm('Permanently delete '+list.name+'? Its contacts and any approved outreach will stay in ProsLoop.'))return;
    if(await action('lists/delete',{id:list.id,revision:state.contact_lists.revision,confirm:'DELETE LIST'},'List deleted.')){
      activeContactList='';
      drawContactLists();
    }
  }),el('p','Review destination '+state.campaigns.find(c=>c.active)?.name));
  const form=el('form');
  const selectEligible=control('Select up to 20 available drafts',()=>{
    const boxes=[...form.querySelectorAll('input[name="review"]')].filter(input=>!input.disabled);
    boxes.forEach((input,index)=>input.checked=index<Math.max(0,20-state.setup.selected.length));
  });
  form.append(selectEligible);
  const contacts = new Map(state.prospects.map(row=>[row.id,row]));
  for(const id of list.prospect_ids){
    const prospect=contacts.get(id);
    if(!prospect)continue;
    const reason=state.list_availability[id];
    const line=el('div',undefined,'setup-check-row');
    const input=el('input');
    input.type='checkbox';input.name='review';input.value=id;input.disabled=Boolean(reason);
    const label=el('label',undefined,'setup-choice');
    label.append(input,el('span',prospect.name+' · '+prospect.company+' · '+(reason||'Verified draft')));
    line.append(label,setupLink('Open lead','lead/'+id),control('Remove from list',()=>
      action('lists/save',{action:'remove',revision:state.contact_lists.revision,id:list.id,prospect_ids:[id]},
        'Contact removed from list.')));
    form.append(line);
  }
  form.append(el('button','Add selected to campaign review'));
  form.onsubmit=async event=>{
    event.preventDefault();
    const ids=new FormData(form).getAll('review');
    if(!ids.length){$('#notice').textContent='Select at least one available draft.';return;}
    if(await action('lists/review',{id:list.id,prospect_ids:ids,list_revision:state.contact_lists.revision,
      revision:state.setup.revision},'Drafts added for review.'))location.hash='setup/review';
  };
  panel.append(form);
}

function drawDataControls(){
  const root=$('#data');
  const panel=el('div',undefined,'panel');
  panel.append(el('h1','Data controls'));
  if(!state.hosted){
    panel.append(el('p','Workspace export and deletion are available in the hosted app.'));
    root.replaceChildren(panel);
    return;
  }
  const download=el('a','Export workspace JSON','button');
  download.href='/api/data/export';
  const form=el('form');
  const confirm=inputRow('Type DELETE WORKSPACE to confirm','delete_confirmation');
  const feedback=el('p',undefined,'hint');
  feedback.setAttribute('role','status');
  const submit=el('button','Permanently delete workspace','secondary');
  submit.disabled=true;
  confirm.lastChild.oninput=()=>{submit.disabled=confirm.lastChild.value!=='DELETE WORKSPACE';};
  form.append(el('h2','Delete workspace'),
    el('p','This permanently removes workspace records, disconnects ProsLoop access, and cancels pending outreach. Messages already delivered to recipients remain in their mailboxes. Existing backups follow the backup retention policy.'),
    confirm,submit,feedback);
  form.onsubmit=async event=>{
    event.preventDefault();
    submit.disabled=true;
    try {
      const response=await fetch('/api/data/delete-workspace',{
        method:'POST',headers:{'Content-Type':'application/json','X-Sales-Token':state.csrf},
        body:JSON.stringify({confirm:confirm.lastChild.value})
      });
      if(response.redirected&&new URL(response.url).origin===location.origin){
        location.assign(response.url);
        return;
      }
      const result=await response.json();
      throw new Error(result.error||'Workspace deletion could not be confirmed.');
    }catch(error){feedback.textContent=error.message;submit.disabled=false;}
  };
  panel.append(el('p','Download your company profile, campaigns, mailing lists, prospect records and mailbox settings.'),download,form);
  root.replaceChildren(panel);
}

async function drawAdmin(){
  const root=$('#admin');
  const panel=el('div',undefined,'panel');
  panel.append(el('h1','Admin overview'));
  root.replaceChildren(panel);
  if(!state.admin){panel.append(el('p','Administrator access required.'));return;}
  try{
    const response=await fetch('/api/admin/overview');
    const result=await response.json();
    if(!response.ok)throw new Error(result.error||'Admin overview unavailable.');
    const metrics=[['Users represented',result.users],['Workspaces with saved data',result.workspaces],
      ['Campaigns',result.campaigns],['Campaigns with scheduled work',result.active_campaigns],
      ['Prospect records',result.contacts],['Provider-accepted emails',result.provider_accepted],
      ['Queued prospects',result.queued],['Email attempts charged',result.usage.emails||0],
      ['Research credits used',result.usage.research||0],['Verification credits used',result.usage.verification||0],
      ['AI drafts charged',result.usage.ai||0]];
    const list=el('dl');
    for(const [label,value] of metrics)list.append(el('dt',label),el('dd',String(value)));
    panel.append(el('p','Counts cover currently retained workspace records and recorded usage.'),list);
    const roster=el('section',undefined,'panel');
    roster.append(el('h2','Users and workspaces'));
    panel.append(roster);
    drawAdminUsers(roster);
  }catch(error){panel.append(el('p',error.message));}
}

function drawAdminUsers(root){
  const form=el('form',undefined,'actions');
  const field=inputRow('Search email, provider, or company','user_search','','search');
  field.lastChild.maxLength=200;
  form.append(field,el('button','Search'));
  const results=el('div');
  results.setAttribute('aria-live','polite');
  root.append(form,results);
  form.onsubmit=event=>{event.preventDefault();loadPage(1);};

  async function loadPage(page){
    results.replaceChildren(el('p','Loading accounts…','hint'));
    const params=new URLSearchParams({page,query:field.lastChild.value});
    try{
      const response=await fetch('/api/admin/users?'+params);
      const result=await response.json();
      if(!response.ok)throw new Error(result.error||'Unable to load accounts.');
      const table=el('table');
      const head=table.createTHead().insertRow();
      for(const name of ['Account','Signup or first recorded sign-in','Plan','Usage in current billing periods','Campaign activity']){
        const cell=el('th',name);cell.scope='col';head.append(cell);
      }
      const body=table.createTBody();
      for(const user of result.users){
        const row=body.insertRow();
        row.insertCell().append(el('strong',user.email||user.workspace||'Legacy workspace '+user.id),
          el('p',[user.workspace,user.provider,user.identity_status].filter(Boolean).join(' · '),'hint'));
        const timestamp=user.signed_up_at||user.first_sign_in_at;
        row.insertCell().textContent=timestamp ? when(timestamp)+' · '+(user.signed_up_at?'Signup':'Sign-in recorded') : 'Unavailable';
        row.insertCell().textContent=[user.plan,user.plan_status].filter(Boolean).join(' · ');
        const usage=user.usage;
        row.insertCell().textContent=[(usage.emails||0)+' email attempts',(usage.verification||0)+' verifications',
          (usage.research||0)+' research credits',(usage.ai||0)+' AI drafts'].join(' · ');
        const campaignCell=row.insertCell();
        for(const campaign of user.campaigns){
          campaignCell.append(el('p',campaign.name+' · '+campaign.status+' · '+(campaign.counts.accepted||0)+
            ' accepted · '+(campaign.counts.Queued||0)+' queued · '+(campaign.counts.Waiting||0)+' waiting'));
        }
      }
      const controls=el('div',undefined,'actions');
      const prev=control('Previous users',()=>loadPage(page-1));
      const next=control('Next users',()=>loadPage(page+1));
      prev.disabled=page<=1;next.disabled=page*result.page_size>=result.total;
      controls.append(prev,el('span',result.total+' accounts · Page '+page,'hint'),next);
      const wrapper=el('div',undefined,'table-scroll');wrapper.append(table);
      results.replaceChildren(controls,result.users.length?wrapper:el('p','No accounts match this search.'));
    }catch(error){results.replaceChildren(el('p',error.message));}
  }
  loadPage(1);
}
