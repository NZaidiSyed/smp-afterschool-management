(() => {
  const $=id=>document.getElementById(id),safe=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const weekdays=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
  const iso=day=>`${day.getFullYear()}-${String(day.getMonth()+1).padStart(2,'0')}-${String(day.getDate()).padStart(2,'0')}`;
  const today=iso(new Date()),date=value=>new Date(value+'T12:00:00'),offset=(value,n)=>{const d=date(value);d.setDate(d.getDate()+n);return iso(d);};
  const currentMonday=()=>{const d=new Date();d.setDate(d.getDate()-(d.getDay()+6)%7);return iso(d)};
  const currentMonthStr=()=>{const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`;};
  const offsetMonth=(ym,delta)=>{const [y,m]=ym.split('-').map(Number);const d=new Date(y,m-1+delta,1);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`;};
  const mondayOfDay=dayStr=>{const d=date(dayStr);d.setDate(d.getDate()-(d.getDay()+6)%7);return iso(d);};

  let week=currentMonday(),month=currentMonthStr(),viewMode='week',data=null,monthData=null,rows=[],dirty=false,availabilityDirty=false,busy=false,copyPayload=null,copyMonthPayload=null,importState=null,tab='schedule',availabilitySelection=null,pendingAvailability=[];
  let availabilityMonth=currentMonthStr(), availabilityCalendar=null;
  let messageData=null, messageRequest=null, messagePage=0, loadVersion=0;
  const messageSelection=new Set();
  const selectedAvailabilityDays=new Set();
  $('availabilityMonth').value=availabilityMonth;
  $('weekStart').value=week;$('monthPick').value=month;$('availabilityDate').value=today;
  const staffName=id=>(data||monthData)?.staff.find(s=>s.id===id)?.name||'Archived staff';
  const summary=s=>`${s.day} · ${s.start}–${s.end} · ${s.kind}`;
  const setMessage=(text,error=false)=>{$('message').textContent=text;$('message').className=error?'error':'success';};
  let switchedAccount=false;
  const sessionParams=new URLSearchParams(location.search);
  const staffSessionRequired=sessionParams.get('staff_session')==='1';
  const centreSessionRequired=sessionParams.get('centre')==='1';
  function sessionToken(){
    if(document.getElementById('centreLogout'))return '';
    if(switchedAccount||staffSessionRequired)return localStorage.getItem('sb_jwt')||'';
    // Reuse the authenticated centre session when embedded in Staff Administration.
    try { const token=new URLSearchParams(parent.location.search).get('access_token');if(token)return token; } catch {}
    if(centreSessionRequired)return '';
    const staffToken=localStorage.getItem('sb_jwt');if(staffToken)return staffToken;
    try {return JSON.parse(sessionStorage.getItem('smp_mock_session')||localStorage.getItem('smp_mock_session')||'null')?.access_token||'';}catch{return '';}
  }
  async function api(path,payload,raw=false){
    const headers={'Content-Type':'application/json'},token=sessionToken();if(token)headers.Authorization='Bearer '+token;
    if(staffSessionRequired&&!token)throw Error('Your staff session has ended. Sign in with your PIN to open Schedule Builder.');
    const response=await fetch('/api/scheduling'+path,{method:payload?'POST':'GET',headers,body:payload?JSON.stringify(payload):undefined,signal:AbortSignal.timeout(20000)});
    if(raw){if(!response.ok){let msg='Request failed';try{const err=await response.json();msg=err.error||msg;}catch{}throw Error(msg);}return response;}
    const result=await response.json();if(!response.ok)throw Object.assign(new Error(result.error||'Request failed'),{status:response.status});return result;
  }
  async function operation(fn,dialog,keepOpen=false){
    if(busy)return;busy=true;document.querySelectorAll('button').forEach(b=>b.disabled=true);
    try{await fn();if(dialog&&!keepOpen)$(dialog).close();}catch(error){setMessage(error.message,true);if(dialog){let n=$(dialog).querySelector('.dialog-error');if(!n){n=document.createElement('p');n.className='dialog-error';n.setAttribute('role','alert');$(dialog).append(n)}n.textContent=error.message;}}
    finally{busy=false;document.querySelectorAll('button').forEach(b=>b.disabled=false);setControls();}
  }
  function setControls(){
    if(!data)return;
    $('managerActions').hidden=!data.actor.manager;
    $('monthManagerActions').hidden=!data.actor.manager;
    $('saveDraft').disabled=!dirty||busy;
    $('publishOpen').disabled=dirty||busy;
    $('copyConfirm').disabled=!copyPayload||busy;
    $('copyMonthConfirm').disabled=!copyMonthPayload||busy;
    $('importConfirm').disabled=!importState?.preview||busy;
    $('swapOpen').disabled=!data.actor.staff_id||busy;
    $('exportIcsBtn').disabled=(!data.actor.staff_id&&!data.actor.manager)||busy;
    $('availabilityAddWeek').disabled=pendingAvailability.length>=51||busy;
    $('messageSend').disabled=!messageSelection.size||busy;
    $('messagePrevious').disabled=!messagePage||busy;
    $('messageNext').disabled=!messageData?.more_receipts||busy;
  }
  async function load(){
    loadVersion++;
    data=await api('?week_start='+encodeURIComponent(week));rows=structuredClone(data.shifts);dirty=false;availabilityDirty=false;pendingAvailability=[];
    if(viewMode==='month'){monthData=await api('/month?month='+encodeURIComponent(month));}
    selectedAvailabilityDays.clear();
    if(tab==='availability')await fetchAvailabilityMonth();
    if(tab==='inbox')messageData=await api('/messages?page='+messagePage);
    render();
  }
  async function loadMonthOnly(){
    monthData=await api('/month?month='+encodeURIComponent(month));
    render();
  }
  function issues(checks){return checks.conflicts.length||checks.warnings.length?'<div class="issues"><strong>'+checks.conflicts.length+' conflicts · '+checks.warnings.length+' warnings</strong><ul>'+checks.conflicts.map(c=>'<li>'+safe(c)+'</li>').join('')+checks.warnings.map(c=>'<li>'+safe(c)+'</li>').join('')+'</ul></div>':'<p class="muted">No availability or overlap conflicts detected.</p>';}
  function render(){
    const activeData=data||monthData;
    $('uatNote').hidden=!activeData.uat;$('loginOpen').hidden=!!document.getElementById('centreHeader')||window.parent!==window;$('workspaceLabel').textContent='STAFF ADMINISTRATION'+(activeData.uat?' · LOCAL UAT':'');
    document.body.dataset.schedulerRole=activeData.actor.manager?'manager':'staff';
    $('scheduleTitle').textContent = 'Schedule Builder';
    $('scheduleIntro').textContent = activeData.actor.manager ? 'Plan and publish weekly or monthly team schedules.' : 'View the published team schedule, check availability, and manage shift swaps.';
    $('scheduleEditHint').hidden = !activeData.actor.manager;
    $('monthEditHint').hidden = !activeData.actor.manager;
    $('actor').textContent = (activeData.staff.find(person=>person.id===activeData.actor.staff_id)?.name || activeData.actor.name)+' · '+(activeData.actor.manager?'Manager':'Staff');

    $('viewModeWeek').classList.toggle('active',viewMode==='week');
    $('viewModeMonth').classList.toggle('active',viewMode==='month');
    $('weeklyWorkspace').hidden=viewMode!=='week';
    $('monthlyWorkspace').hidden=viewMode!=='month';

    if(data){
      $('weekStatus').innerHTML=`<span class="badge ${data.has_unpublished_changes||dirty?'warning':''}">${data.actor.manager?(dirty?'Unsaved local edits':data.has_unpublished_changes?'Draft changes pending publication':'Saved'):'Published schedule'}</span><span>Draft revision ${data.actor.manager?data.revision:'—'}</span><span>Published revision ${data.published_revision||'none'}</span><span>${rows.length} shifts · ${(rows.reduce((a,s)=>a+(time(s.end)-time(s.start)-s.break_minutes)/60,0)).toFixed(1)} paid hours</span>`;
      $('issues').innerHTML=data.actor.manager?issues(data.checks):'';
      renderGrid();
      $('receiptsPanel').hidden=$('auditPanel').hidden=!data.actor.manager;
      $('receipts').innerHTML=data.receipts.length?'<ul>'+data.receipts.map(r=>`<li>${safe(staffName(r.staff_id))}: ${r.acknowledged_at?'Acknowledged':r.read_at?'Read — acknowledgement pending':'Available in inbox — unread'}</li>`).join('')+'</ul>':'<p class="muted">No publication notifications for this week.</p>';
      $('audit').innerHTML='<ul>'+data.audit.map(a=>`<li>${safe(a.created_at)} · ${safe(a.actor)} · ${safe(a.action.replaceAll('_',' '))}</li>`).join('')+'</ul>';
      const selected=$('availabilityStaff').value;
      $('availabilityStaff').innerHTML=data.staff.map(s=>`<option value="${safe(s.id)}">${safe(s.name)}</option>`).join('');
      const preferred=selected||data.actor.staff_id;
      if(data.staff.some(person=>person.id===preferred))$('availabilityStaff').value=preferred;
      renderAvailability();renderAvailabilityCalendar();renderSwaps();renderInbox();
    }
    if(viewMode==='month'&&monthData){renderMonth();}
    setControls();
  }
  function renderGrid(){
    const accessible=data.staff;
    const hoursFor=id=>rows.filter(s=>s.staff_id===id).reduce((sum,s)=>sum+(time(s.end)-time(s.start)-s.break_minutes)/60,0);
    const query=$('staffSearch').value.trim().toLocaleLowerCase(),filter=$('staffFilter').value,sort=$('staffSort').value;
    const staff=accessible.filter(p=>p.name.toLocaleLowerCase().includes(query)&&(filter==='all'||(filter==='scheduled'?rows.some(s=>s.staff_id===p.id):!rows.some(s=>s.staff_id===p.id)))).sort((a,b)=>sort==='hours'?hoursFor(b.id)-hoursFor(a.id)||a.name.localeCompare(b.name): (sort==='last'?a.name.trim().split(/\s+/).at(-1):a.name).localeCompare(sort==='last'?b.name.trim().split(/\s+/).at(-1):b.name));
    $('weekRange').textContent=date(week).toLocaleDateString(undefined,{month:'short',day:'numeric'})+' – '+date(offset(week,6)).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});
    $('teamCount').textContent=`Team members (${staff.length}/${accessible.length})`;
    $('clearFilters').disabled=!query&&filter==='all'&&sort==='first';
    $('scheduleGrid').innerHTML='<thead><tr><th>Staff / paid hours</th>'+weekdays.map((d,i)=>`<th scope="col" class="${offset(week,i)===today?'today-column':''}"><span>${d.slice(0,3)}</span><strong class="day-number">${date(offset(week,i)).getDate()}</strong></th>`).join('')+'</tr></thead><tbody>'+staff.map(person=>{
      const mine=rows.filter(s=>s.staff_id===person.id),hours=mine.reduce((a,s)=>a+(time(s.end)-time(s.start)-s.break_minutes)/60,0);
      return `<tr><td><div class="staff-identity"><span class="avatar" aria-hidden="true">${safe(person.name.split(/\s+/).map(n=>n[0]).slice(0,2).join(''))}</span><div>${safe(person.name)}<p class="muted">${hours.toFixed(1)} paid hours</p></div></div></td>`+weekdays.map((_,i)=>{const day=offset(week,i);return '<td class="'+(day===today?'today-column':'')+'">'+mine.filter(s=>s.day===day).map(s=>`<button type="button" class="shift-card" data-edit="${safe(s.id)}"><strong>${safe(s.start)}–${safe(s.end)}</strong>${safe(s.kind)}<small>${safe(s.location)}${s.break_minutes?' · '+s.break_minutes+'m break':''}</small></button>`).join('')+(data.actor.manager?`<button type="button" class="add-shift" data-staff="${safe(person.id)}" data-day="${day}">+ Add shift</button>`:'')+'</td>';}).join('')+'</tr>';
    }).join('')+(!staff.length?'<tr><td colspan="8" class="empty">No team members match these filters. Reset filters to see the team.</td></tr>':'')+'</tbody>';
    $('mobileMyShifts').innerHTML=rows.length?rows.map(s=>`<article class="request-card"><strong>${safe(s.day)} · ${safe(s.start)}–${safe(s.end)}</strong><p>${safe(staffName(s.staff_id))} · ${safe(s.kind)} · ${safe(s.location)}</p>${s.notes?`<small>${safe(s.notes)}</small>`:''}</article>`).join(''):'<p class="empty">No published team shifts this week.</p>';
  }
  function renderMonth(){
    if(!monthData)return;
    const isMgr=monthData.actor.manager;
    const query=($('monthStaffSearch')?.value||'').trim().toLocaleLowerCase();
    const shifts=monthData.shifts.filter(s=>!query||staffName(s.staff_id).toLocaleLowerCase().includes(query)||String(s.kind||'').toLocaleLowerCase().includes(query)||String(s.location||'').toLocaleLowerCase().includes(query));
    const pubIds=new Set((monthData.published_shifts||[]).map(s=>s.id));
    $('monthTitle').textContent=monthData.month_label;
    const totalHours=shifts.reduce((a,s)=>a+(time(s.end)-time(s.start)-(s.break_minutes||0))/60,0);
    const pubWeeks=monthData.weeks.filter(w=>w.published_revision>0&&!w.has_unpublished_changes).length;
    const pendingWeeks=monthData.weeks.filter(w=>w.revision>0&&(w.has_unpublished_changes||!w.published_revision)).length;
    $('monthStatus').innerHTML=`<span class="badge ${pendingWeeks?'warning':''}">${isMgr?(pendingWeeks?`${pendingWeeks} week(s) have unpublished drafts`:`${pubWeeks}/${monthData.weeks.length} weeks published`):'Published monthly schedule'}</span><span>${shifts.length} shifts</span><span>${totalHours.toFixed(1)} paid hours</span>`;
    $('monthIssues').innerHTML=isMgr?issues(monthData.checks):'';

    const byStaff=new Map();
    shifts.forEach(s=>{byStaff.set(s.staff_id,(byStaff.get(s.staff_id)||0)+(time(s.end)-time(s.start)-(s.break_minutes||0))/60);});
    const visibleStaff=monthData.staff.filter(st=>byStaff.has(st.id));
    $('monthStaffHours').innerHTML=visibleStaff.map(st=>`<span class="hours-chip"><span>${safe(st.name)}</span><strong>${(byStaff.get(st.id)||0).toFixed(1)}h</strong></span>`).join('');

    const firstD=date(monthData.first_day),lastD=date(monthData.last_day);
    const gridStart=date(mondayOfDay(monthData.first_day));
    const lastSunOffset=(6-lastD.getDay()+7)%7; // Sunday end
    const gridEnd=new Date(lastD);gridEnd.setDate(lastD.getDate()+((6-((lastD.getDay()+6)%7))));

    let rowsHtml='<thead><tr>'+weekdays.map(w=>`<th scope="col">${w.slice(0,3)}</th>`).join('')+'</tr></thead><tbody>';
    const cursor=new Date(gridStart);
    while(cursor<=gridEnd){
      rowsHtml+='<tr>';
      for(let c=0;c<7;c++){
        const dIso=iso(cursor);
        const inMonth=cursor>=firstD&&cursor<=lastD;
        const dayShifts=inMonth?shifts.filter(s=>s.day===dIso):[];
        const cls=[!inMonth?'out-month':'',dIso===today?'today-cell':''].filter(Boolean).join(' ');
        rowsHtml+=`<td class="${cls}">`+
          `<div class="month-day-head"><span class="month-day-num">${cursor.getDate()}</span>${inMonth&&isMgr?`<button type="button" class="month-add-btn" data-jump-week="${mondayOfDay(dIso)}">Edit week</button>`:''}</div>`+
          dayShifts.map(s=>{
            const isDraft=isMgr&&!pubIds.has(s.id);
            const who=staffName(s.staff_id)+' · ';
            return `<button type="button" class="month-shift-pill${isDraft?' draft':''}" data-jump-week="${mondayOfDay(dIso)}"><strong>${safe(who)}${safe(s.start)}–${safe(s.end)}</strong><span>${safe(s.kind)}${s.location?' · '+safe(s.location):''}</span></button>`;
          }).join('')+
          '</td>';
        cursor.setDate(cursor.getDate()+1);
      }
      rowsHtml+='</tr>';
    }
    rowsHtml+='</tbody>';
    $('monthGrid').innerHTML=rowsHtml;

    $('mobileMonthList').innerHTML=shifts.length
      ? shifts.map(s=>`<article class="request-card"><strong>${safe(date(s.day).toLocaleDateString(undefined,{weekday:'short',month:'short',day:'numeric'}))} · ${safe(s.start)}–${safe(s.end)}</strong><p>${safe(staffName(s.staff_id))} · ${safe(s.kind)}${s.location?' · '+safe(s.location):''}</p>${s.notes?`<small>${safe(s.notes)}</small>`:''}</article>`).join('')
      : `<p class="empty">No shifts ${isMgr?'drafted or published':'published'} for ${safe(monthData.month_label)}.</p>`;
  }
  function time(v){const [h,m]=v.split(':').map(Number);return h*60+m;}
  async function fetchAvailabilityMonth() {
    const requestedMonth=availabilityMonth;
    const calendar=await api('/availability/month?month='+encodeURIComponent(requestedMonth));
    if(requestedMonth===availabilityMonth)availabilityCalendar=calendar;
  }

  function availabilityForDate(staffId, day) {
    const override=availabilityCalendar.days.find(row=>row.staff_id===staffId&&row.day===day);
    const profile=data.availability.filter(row=>row.staff_id===staffId&&row.effective_from<=day
      &&(!row.effective_to||row.effective_to>=day)).at(-1);
    const weekday=(date(day).getDay()+6)%7;
    const inherited=profile?JSON.parse(profile.windows_json)[weekday]:null;
    return { override, windows:override?.windows??inherited };
  }

  function canEditCalendar() {
    const staffId=$('availabilityStaff').value;
    return Boolean(staffId&&(data.actor.manager||data.actor.staff_id===staffId)&&!availabilityCalendar?.frozen);
  }

  function renderAvailabilityCalendar() {
    if(!availabilityCalendar||tab!=='availability')return;
    const staffId=$('availabilityStaff').value;
    const editable=canEditCalendar();
    const frozen=availabilityCalendar.frozen;
    const first=availabilityMonth+'-01', end=offsetMonth(availabilityMonth,1)+'-01';
    $('availabilityMonthTitle').textContent=date(first).toLocaleDateString(undefined,{month:'long',year:'numeric'});
    $('availabilityLockState').textContent=frozen?'Frozen · Read only':editable?'Open for edits':'Read only';
    $('availabilityFreeze').hidden=!availabilityCalendar.can_freeze;
    $('availabilityFreeze').textContent=frozen?'Reopen month':'Freeze month';
    const cells=weekdays.map(label=>`<div class="calendar-weekday" title="${label}">${label.slice(0,3)}</div>`);
    let day=mondayOfDay(first);
    do{
      if(day<first||day>=end){
        cells.push('<div class="calendar-day outside-month" aria-hidden="true"></div>');
      }else{
        const {override,windows}=availabilityForDate(staffId,day);
        const state=windows==null?'unknown':windows.length?'available':'unavailable';
        const text=state==='available'?`${windows[0].start}–${windows[0].end}`:state==='unavailable'?'Unavailable':'No hours';
        const recurring=windows!=null&&override?.windows==null;
        const label=`${day}, ${text}${recurring?' (recurring)':''}`;
        const content=`<span class="calendar-day-number" ${day===today?'aria-current="date"':''}>${date(day).getDate()}</span>
          <span class="calendar-hours ${state}${recurring?' recurring':''}">${safe(text)}</span>`;
        cells.push(editable
          ?`<button type="button" class="calendar-day" data-availability-day="${day}" aria-label="${safe(label)}" aria-pressed="${selectedAvailabilityDays.has(day)}">${content}</button>`
          :`<div class="calendar-day" aria-label="${safe(label)}">${content}</div>`);
      }
      day=offset(day,1);
    }while(day<end||date(day).getDay()!==1);
    $('availabilityCalendar').innerHTML=cells.join('');
    updateAvailabilitySelection();
  }

  function updateAvailabilitySelection() {
    const count=selectedAvailabilityDays.size;
    $('availabilitySelectionActions').hidden=!count||!canEditCalendar();
    $('availabilitySelectedCount').textContent=`${count} ${count===1?'date':'dates'} selected`;
  }

  function updateDayTimeInputs() {
    const available=$('availabilityDayState').value==='available';
    $('availabilityDayTimes').hidden=!available;
    $('availabilityDayStart').disabled=$('availabilityDayEnd').disabled=!available;
  }

  function renderAvailability(copiedWindows) {
    const id=$('availabilityStaff').value,effective=$('availabilityDate').value;
    const canEdit=Boolean(id&&(data.actor.manager||data.actor.staff_id===id))
      && !(availabilityCalendar?.frozen && effective.slice(0,7)===availabilityMonth);
    availabilitySelection={id,effective};
    const profile=data.availability.filter(a=>a.staff_id===id&&a.effective_from<=effective
      &&(!a.effective_to||a.effective_to>=effective)).at(-1);
    const exact=profile?.effective_from===effective;
    const windows=(profile&&exact?JSON.parse(profile.windows_json):copiedWindows)
      ?? (profile?JSON.parse(profile.windows_json):{});
    $('availabilityEnd').min=effective;
    $('availabilityEnd').value=(exact||!canEdit)?profile?.effective_to||'':'';
    $('availabilityEnd').disabled=!canEdit;
    $('availabilityActions').hidden=!canEdit;
    $('availabilityStatus').textContent=profile
      ? `Showing hours effective ${profile.effective_from}${profile.effective_to?' through '+profile.effective_to:''}.`
      : 'No availability recorded for this date.';
    const disabled=canEdit?'':'disabled';
    $('availabilityGrid').innerHTML='<thead><tr><th>Day</th><th>Availability</th><th>From</th><th>Until</th></tr></thead><tbody>'+weekdays.map((day,i)=>{
      const value=windows[i],state=value==null?'unknown':value.length?'available':'unavailable';
      return `<tr data-weekday="${i}"><td>${day}</td><td><select ${disabled} aria-label="${day} availability"><option value="unknown" ${state==='unknown'?'selected':''}>Not provided</option><option value="available" ${state==='available'?'selected':''}>Available</option><option value="unavailable" ${state==='unavailable'?'selected':''}>Unavailable</option></select></td><td><input ${disabled} aria-label="${day} available from" type="time" data-start value="${safe(value?.[0]?.start||'15:00')}"></td><td><input ${disabled} aria-label="${day} available until" type="time" data-end value="${safe(value?.[0]?.end||'20:00')}"></td></tr>`;
    }).join('')+'</tbody>';
    renderAvailabilityQueue();
  }

  function renderAvailabilityQueue() {
    const queue=$('availabilityQueue');
    queue.hidden=!pendingAvailability.length;
    queue.innerHTML=pendingAvailability.map((entry,index)=>`<li>${safe(entry.effective_from)} through ${safe(entry.effective_to)} · Pending save <button type="button" class="secondary" data-remove-availability="${index}" aria-label="Remove pending availability starting ${safe(entry.effective_from)}">Remove</button></li>`).join('');
    $('availabilitySave').textContent=pendingAvailability.length?`Save ${pendingAvailability.length+1} availability ranges`:'Save availability';
    setControls();
  }

  function availabilityEntry() {
    const sid=$('availabilityStaff').value,effective=$('availabilityDate').value;
    const old=data.availability.find(r=>r.staff_id===sid&&r.effective_from===effective);
    const windows={};
    $('availabilityGrid').querySelectorAll('[data-weekday]').forEach(row=>{
      const state=row.querySelector('select').value;
      windows[row.dataset.weekday]=state==='unknown'?null:state==='unavailable'?[]:[
        {start:row.querySelector('[data-start]').value,end:row.querySelector('[data-end]').value}
      ];
    });
    return {effective_from:effective,effective_to:$('availabilityEnd').value||null,revision:old?.revision||0,windows};
  }
  function renderSwaps(){
    $('swapCount').textContent=data.swaps.filter(s=>['awaiting_colleague','awaiting_manager'].includes(s.status)).length||'';
    $('swapList').innerHTML=data.swaps.length?data.swaps.map(r=>{
      const source=JSON.parse(r.source_json),target=r.target_json?JSON.parse(r.target_json):null;let buttons='';
      if(r.target_id===data.actor.staff_id&&r.status==='awaiting_colleague')buttons+=`<button data-swap-action="accept" data-id="${safe(r.id)}">Accept request</button><button data-swap-action="decline" data-id="${safe(r.id)}" class="secondary">Decline</button>`;
      if(r.owner_id===data.actor.staff_id&&['awaiting_colleague','awaiting_manager'].includes(r.status))buttons+=`<button data-swap-action="cancel" data-id="${safe(r.id)}" class="secondary">Cancel request</button>`;
      if(data.actor.manager&&['awaiting_colleague','awaiting_manager'].includes(r.status))buttons+=`${r.status==='awaiting_manager'?`<button data-swap-action="approve" data-id="${safe(r.id)}" class="primary">Approve change</button>`:''}<button data-swap-action="reject" data-id="${safe(r.id)}" class="danger">Reject</button>`;
      return `<article class="request-card"><header><strong>${safe(staffName(r.owner_id))} → ${safe(staffName(r.target_id))}</strong><span class="badge warning">${safe(r.status.replaceAll('_',' '))}</span></header><p>${safe(summary(source))}${target?'<br>Exchange: '+safe(summary(target)):'<br>Cover request — no return shift'}</p><p>${safe(r.reason)}</p>${r.decision_reason?'<p>Decision: '+safe(r.decision_reason)+'</p>':''}<div class="inline-actions">${buttons}</div></article>`;
    }).join(''):'<p class="empty">No shift requests yet.</p>';
  }
  function formatNotificationTime(value) {
    return new Date(value).toLocaleString();
  }

  function renderInbox(){
    $('unreadCount').textContent=data.inbox.filter(n=>!n.read_at).length||'';
    $('inboxList').innerHTML=data.inbox.length?data.inbox.map(n=>{
      const isMessage=Boolean(n.sender_name);
      const status=n.acknowledged_at?'Acknowledged':n.read_at?(isMessage?'Read confirmed':'Read'):'Unread';
      return `<article class="notification ${n.read_at?'':'unread'}">
        <header><strong>${safe(n.title)}</strong><span class="muted">${safe(formatNotificationTime(n.created_at))}</span></header>
        ${isMessage?`<div class="muted">From ${safe(n.sender_name)}</div>`:''}
        <p class="message-body">${safe(n.body)}</p><span class="badge">${status}</span>
        <div class="inline-actions">
          ${!n.read_at?`<button data-notification="${safe(n.id)}" data-action="read" class="secondary">${isMessage?'Confirm read':'Mark read'}</button>`:''}
          ${n.schedule_revision&&!n.acknowledged_at?`<button data-notification="${safe(n.id)}" data-action="acknowledge">Acknowledge revision ${n.schedule_revision}</button>`:''}
        </div>
      </article>`;
    }).join(''):'<p class="empty">Your inbox is empty.</p>';

    $('messageTracking').hidden=!data.actor.manager;
    $('messagePaging').hidden=!messagePage&&!messageData?.more_receipts;
    $('messagePage').textContent=`Page ${messagePage+1}`;
    if(!data.actor.manager||!messageData){
      $('messageReceipts').replaceChildren();
      return;
    }
    const expanded=new Set([...$('messageReceipts').querySelectorAll('details[open]')].map(item=>item.dataset.message));
    $('messageReceipts').innerHTML=messageData.receipts.map(message=>{
      const confirmed=message.recipients.filter(recipient=>recipient.read_at).length;
      return `<details data-message="${safe(message.id)}" ${expanded.has(message.id)?'open':''}>
        <summary><strong>${safe(message.title)}</strong> · ${confirmed} of ${message.recipients.length} confirmed</summary>
        <div class="muted">${safe(message.sender_name)} · ${safe(formatNotificationTime(message.created_at))}</div>
        <ul class="message-status-list">${message.recipients.map(recipient=>`<li>${safe(recipient.name)} · ${recipient.read_at?'Confirmed '+safe(formatNotificationTime(recipient.read_at)):'Pending'}</li>`).join('')}</ul>
      </details>`;
    }).join('')||'<p class="empty">No school messages sent yet.</p>';
  }

  function renderMessageRecipients() {
    const names=new Map(messageData.recipients.map(person=>[person.id,person.name]));
    $('messageRecipient').innerHTML='<option value="">Choose a colleague</option>'
      +'<option value="all">All</option>'+messageData.recipients
        .map(person=>`<option value="${safe(person.id)}">${safe(person.name)}</option>`).join('');
    $('messageRecipients').innerHTML=[...messageSelection].map(id=>{
      const label=id==='all'? `All · ${names.size} colleagues in this branch`:names.get(id);
      return `<li>${safe(label)} <button type="button" class="secondary" data-remove-recipient="${safe(id)}" aria-label="Remove ${safe(label)}">Remove</button></li>`;
    }).join('');
    setControls();
  }
  function buildShareSummary(){
    if(viewMode==='month'&&monthData){
      const list=monthData.actor.manager?(monthData.published_shifts.length?monthData.published_shifts:monthData.shifts):monthData.shifts;
      const lines=[`SMP Schedule — ${monthData.month_label}`,''];
      if(!list.length){lines.push('No shifts scheduled for this month.');}
      else{
        list.forEach(s=>{
          const who=`${staffName(s.staff_id)} · `;
          lines.push(`• ${s.day} | ${s.start}–${s.end} | ${who}${s.kind}${s.location?' ('+s.location+')':''}`);
        });
      }
      return lines.join('\n');
    }
    const list=data.actor.manager?(data.team_shifts?.length?data.team_shifts:rows):rows;
    const lines=[`SMP Schedule — Week of ${week}`,''];
    if(!list.length){lines.push('No shifts scheduled for this week.');}
    else{
      list.forEach(s=>{
        const who=`${staffName(s.staff_id)} · `;
        lines.push(`• ${s.day} | ${s.start}–${s.end} | ${who}${s.kind}${s.location?' ('+s.location+')':''}`);
      });
    }
    return lines.join('\n');
  }
  async function changeWeek(value){if(date(value).getDay()!==1){$('weekStart').value=week;setMessage('Choose a Monday for the week start.',true);return;}if(dirty&&!confirm('Discard unsaved local edits?')){$('weekStart').value=week;return;}$('weekStart').value=week=value;await operation(load);}
  async function changeMonth(value){if(!/^\d{4}-\d{2}$/.test(value))return;$('monthPick').value=month=value;viewMode='month';await operation(loadMonthOnly);}
  $('viewModeWeek').onclick=()=>{viewMode='week';render();};
  $('viewModeMonth').onclick=()=>{if(dirty){setMessage('Save your draft before switching to Monthly view.',true);return;}viewMode='month';operation(loadMonthOnly);};
  $('prevMonth').onclick=()=>changeMonth(offsetMonth(month,-1));
  $('nextMonth').onclick=()=>changeMonth(offsetMonth(month,1));
  $('thisMonth').onclick=()=>changeMonth(currentMonthStr());
  $('monthPick').onchange=()=>changeMonth($('monthPick').value);
  $('monthStaffSearch').oninput=()=>renderMonth();
  $('monthGrid').onclick=event=>{
    const btn=event.target.closest('[data-jump-week]');
    if(!btn)return;
    viewMode='week';week=btn.dataset.jumpWeek;$('weekStart').value=week;operation(load);
  };
  $('copySummaryBtn').onclick=async()=>{
    const txt=buildShareSummary();
    $('shareSummaryText').value=txt;
    try{if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(txt);setMessage('Schedule summary copied to clipboard.');return;}}catch{}
    $('shareSummaryDialog').showModal();
  };
  $('shareSummaryCopy').onclick=async()=>{
    $('shareSummaryText').select();
    try{await navigator.clipboard.writeText($('shareSummaryText').value);setMessage('Schedule summary copied to clipboard.');$('shareSummaryDialog').close();}catch{document.execCommand('copy');setMessage('Schedule summary copied.');$('shareSummaryDialog').close();}
  };
  $('exportIcsBtn').onclick=()=>operation(async()=>{
    const activeData=data||monthData;
    const scope=activeData?.actor.manager?'team':'mine';
    const qs=viewMode==='month'?`month=${encodeURIComponent(month)}&scope=${scope}`:`week_start=${encodeURIComponent(week)}&scope=${scope}`;
    const resp=await api('/calendar.ics?'+qs,null,true);
    const blob=await resp.blob();
    const url=URL.createObjectURL(blob);
    const a=document.createElement('a');a.href=url;a.download=`smp-schedule-${viewMode==='month'?month:week}.ics`;document.body.append(a);a.click();a.remove();URL.revokeObjectURL(url);
    setMessage('Calendar .ics file downloaded. Import into Apple Calendar, Google Calendar, or Outlook.');
  });

  $('staffSearch').oninput=()=>{if(data)renderGrid();};
  $('staffFilter').onchange=$('staffSort').onchange=()=>{if(data)renderGrid();};
  $('clearFilters').onclick=()=>{$('staffSearch').value='';$('staffFilter').value='all';$('staffSort').value='first';renderGrid();};
  $('printSchedule').onclick=()=>window.print();
  $('prevWeek').onclick=()=>changeWeek(offset(week,-7));$('nextWeek').onclick=()=>changeWeek(offset(week,7));$('thisWeek').onclick=()=>changeWeek(currentMonday());$('weekStart').onchange=()=>changeWeek($('weekStart').value);
  document.querySelectorAll('[data-tab]').forEach(button=>button.onclick=()=>{if(dirty){setMessage('Save your draft before switching sections.',true);return;}if(availabilityDirty&&!confirm('Discard unsaved availability changes?'))return;availabilityDirty=false;tab=button.dataset.tab;document.querySelectorAll('.section,.tabs button').forEach(n=>n.classList.remove('active'));button.classList.add('active');$(tab).classList.add('active');operation(load);});
  document.querySelectorAll('[data-close]').forEach(button=>button.onclick=()=>$(button.dataset.close).close());
  $('scheduleGrid').onclick=event=>{
    const button=event.target.closest('button');if(!button||!data.actor.manager)return;
    const shift=button.dataset.edit?rows.find(r=>r.id===button.dataset.edit):{staff_id:button.dataset.staff,day:button.dataset.day,start:'15:00',end:'20:00',break_minutes:0,kind:'Teaching'};
    const form=$('shiftForm');form.reset();form.elements.staff_id.innerHTML=data.staff.map(s=>`<option value="${safe(s.id)}">${safe(s.name)}</option>`).join('');
    if(shift.kind&&![...form.elements.kind.options].some(o=>o.value===shift.kind))form.elements.kind.add(new Option(shift.kind,shift.kind));
    for(const key of ['id','staff_id','day','start','end','break_minutes','kind','location','notes'])form.elements[key].value=shift[key]??'';
    $('deleteShift').hidden=!shift.id;$('shiftTitle').textContent=shift.id?'Edit shift':'Add shift';$('shiftDialog').showModal();
  };
  $('shiftForm').onsubmit=event=>{event.preventDefault();const s=Object.fromEntries(new FormData(event.target));if(time(s.end)<=time(s.start)||Number(s.break_minutes)>=time(s.end)-time(s.start)){alert('End must follow start; breaks must be shorter than the shift.');return;}s.break_minutes=Number(s.break_minutes);s.id=s.id||crypto.randomUUID();rows=rows.filter(r=>r.id!==s.id);rows.push(s);dirty=true;$('shiftDialog').close();render();};
  $('deleteShift').onclick=()=>{rows=rows.filter(s=>s.id!==$('shiftForm').elements.id.value);dirty=true;$('shiftDialog').close();render();};
  $('saveDraft').onclick=()=>operation(async()=>{await api('/draft',{week_start:week,revision:data.revision,shifts:rows});await load();setMessage('Draft saved in the database. Published shifts have not changed.');});
  $('copyOpen').onclick=()=>{if(dirty){setMessage('Save or discard local edits before copying a week.',true);return;}copyPayload=null;$('copyConfirm').disabled=true;$('copySource').value=offset(week,-7);$('copyTarget').textContent='Target week: '+week;$('copyPreview').textContent='';$('copyDialog').showModal();};
  ['copySource','copyVersion','copyMode'].forEach(id=>$(id).onchange=()=>{copyPayload=null;$('copyConfirm').disabled=true;$('copyPreview').textContent='Options changed. Preview again.';});
  $('copyForm').onsubmit=event=>{event.preventDefault();operation(async()=>{const payload={week_start:week,revision:data.revision,source_week:$('copySource').value,source_version:$('copyVersion').value,mode:$('copyMode').value};const preview=await api('/copy-preview',payload);copyPayload={...payload,source_revision:preview.source_revision};$('copyPreview').innerHTML=`<p><strong>${preview.shifts.length} shifts in the resulting draft.</strong></p>`+issues(preview);},'copyDialog',true);};
  $('copyConfirm').onclick=()=>operation(async()=>{await api('/copy',copyPayload);await load();copyPayload=null;setMessage('Week copied to the selected draft. Review conflicts before publishing.');},'copyDialog');
  $('publishOpen').onclick=()=>{$('publishReview').innerHTML=`<p>Week of ${week} · ${rows.length} shifts · draft revision ${data.revision}</p>`+issues(data.checks);$('acceptWarnings').checked=false;$('publishDialog').showModal();};
  $('publishForm').onsubmit=event=>{event.preventDefault();operation(async()=>{const result=await api('/publish',{week_start:week,revision:data.revision,accept_warnings:$('acceptWarnings').checked});await load();setMessage(`${result.message} ${result.notifications_created} notification(s) created.`);},'publishDialog');};

  const readFileBase64=file=>new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>{const res=String(r.result||'');resolve(res.includes(',')?res.split(',',2)[1]:res);};r.onerror=()=>reject(Error('Could not read the selected file.'));r.readAsDataURL(file);});
  function renderImportPreview(preview){
    const weeksHtml=(preview.weeks||[]).map(w=>`<li><strong>${safe(w.week_start)}</strong> (${safe((w.sheets||[]).join(', '))}): ${w.shift_count} shift(s)</li>`).join('');
    const matchedHtml=(preview.matched_staff||[]).map(s=>`<span class="badge">${safe(s.name)}</span>`).join(' ')||'<span class="muted">None</span>';
    const newHtml=(preview.new_staff||[]).map(s=>`<span class="badge warning">${safe(s.name)} · ${safe(s.role_title||'Teaching Assistant')} · Enrol first</span>`).join(' ')||'<span class="muted">None (all matched)</span>';
    const skippedCount=(preview.placeholders_skipped||[]).length;
    const warnItems=[...(preview.warnings||[]),...((preview.unparsed_cells||[]).slice(0,5).map(u=>`Skipped unparsed cell (${u.sheet} row ${u.row}): ${u.raw}`))];
    const warnHtml=warnItems.length?`<div class="issues"><strong>Notes</strong><ul>${warnItems.map(w=>`<li>${safe(w)}</li>`).join('')}</ul></div>`:'';
    $('importPreview').innerHTML=`<div class="import-summary"><p><strong>${safe(preview.filename)}</strong> → <strong>${preview.total_shifts}</strong> shift(s) across <strong>${(preview.weeks||[]).length}</strong> week(s) (month ${safe(preview.inferred_month)})${skippedCount?` · ${skippedCount} placeholder slot(s) skipped`:''}</p><ul>${weeksHtml}</ul><p><strong>Matched existing staff (${(preview.matched_staff||[]).length}):</strong> ${matchedHtml}</p><p><strong>Unmatched staff (${(preview.new_staff||[]).length}):</strong> ${newHtml}</p>${warnHtml}</div>`;
  }
  function openImportDialog(){
    if(dirty){setMessage('Save or discard local draft edits before importing.',true);return;}
    importState=null;
    $('importForm').reset();
    $('importTargetMonth').value=month||'';
    $('importStartWeek').value='';
    $('importCreateStaff').checked=!document.getElementById('centreLogout');
    $('importAutoAvail').checked=true;
    $('importPreview').textContent='';
    $('importConfirm').disabled=true;
    const err=$('importDialog').querySelector('.dialog-error');if(err)err.remove();
    $('importDialog').showModal();
  }
  $('importOpen').onclick=openImportDialog;
  $('importMonthOpen').onclick=openImportDialog;
  ['importFile','importTargetMonth','importStartWeek'].forEach(id=>$(id).onchange=()=>{importState=null;$('importConfirm').disabled=true;$('importPreview').textContent=$('importFile').files[0]?'Click Preview workbook to inspect sheets and staff matches.':'';});
  $('importForm').onsubmit=event=>{
    event.preventDefault();
    const file=$('importFile').files[0];
    if(!file){setMessage('Choose an .xlsx, .xlsm, or .csv file.',true);return;}
    operation(async()=>{
      const file_b64=await readFileBase64(file);
      const payload={file_b64,filename:file.name,target_month:$('importTargetMonth').value,start_week:$('importStartWeek').value};
      const preview=await api('/import-preview',payload);
      importState={file_b64,filename:file.name,preview};
      renderImportPreview(preview);
    },'importDialog',true);
  };
  $('importConfirm').onclick=()=>operation(async()=>{
    if(!importState?.file_b64)throw Error('Preview the workbook first.');
    const res=await api('/import',{
      file_b64:importState.file_b64,
      filename:importState.filename,
      target_month:$('importTargetMonth').value,
      start_week:$('importStartWeek').value,
      mode:$('importMode').value,
      create_missing_staff:$('importCreateStaff').checked,
      auto_availability:$('importAutoAvail').checked,
    });
    if(res.first_week){week=res.first_week;$('weekStart').value=week;}
    if(res.inferred_month){month=res.inferred_month;$('monthPick').value=month;}
    importState=null;
    await load();
    const newCount=(res.created_staff||[]).length;
    setMessage(`Imported ${res.shifts_imported} shift(s) across ${res.weeks_updated} week draft(s).`+(newCount?` Added ${newCount} new staff member(s) with default PIN 1111.`:''));
    if(newCount){try{window.parent?.postMessage({type:'smp-scheduling-staff-updated',created:res.created_staff},'*');}catch(_){}}
  },'importDialog');

  $('copyMonthOpen').onclick=()=>{copyMonthPayload=null;$('copyMonthConfirm').disabled=true;$('copyMonthSource').value=offsetMonth(month,-1);$('copyMonthTarget').textContent='Target month: '+month;$('copyMonthPreview').textContent='';$('copyMonthDialog').showModal();};
  ['copyMonthSource','copyMonthVersion','copyMonthMode'].forEach(id=>$(id).onchange=()=>{copyMonthPayload=null;$('copyMonthConfirm').disabled=true;$('copyMonthPreview').textContent='Options changed. Preview again.';});
  $('copyMonthForm').onsubmit=event=>{event.preventDefault();operation(async()=>{const payload={target_month:month,source_month:$('copyMonthSource').value,source_version:$('copyMonthVersion').value,mode:$('copyMonthMode').value};const preview=await api('/copy-month-preview',payload);copyMonthPayload=payload;$('copyMonthPreview').innerHTML=`<p><strong>${preview.shifts.length} shifts in ${month} after copy.</strong></p>`+issues(preview);},'copyMonthDialog',true);};
  $('copyMonthConfirm').onclick=()=>operation(async()=>{const res=await api('/copy-month',copyMonthPayload);copyMonthPayload=null;await load();setMessage(`Copied into ${res.weeks_updated} week draft(s) for ${month}. Review and publish month when ready.`);},'copyMonthDialog');
  $('publishMonthOpen').onclick=()=>{
    if(!monthData)return;
    const pending=monthData.weeks.filter(w=>w.revision>0&&(w.has_unpublished_changes||!w.published_revision));
    $('publishMonthReview').innerHTML=`<p>${safe(monthData.month_label)} · ${monthData.shifts.length} shifts · ${pending.length} week(s) pending publication</p>`+issues(monthData.checks);
    $('acceptMonthWarnings').checked=false;$('publishMonthDialog').showModal();
  };
  $('publishMonthForm').onsubmit=event=>{event.preventDefault();operation(async()=>{const res=await api('/publish-month',{month,accept_warnings:$('acceptMonthWarnings').checked});await load();setMessage(`${res.message} ${res.notifications_created} notification(s) created.`);},'publishMonthDialog');};

  function changeAvailabilityMonth(value) {
    if(!/^\d{4}-\d{2}$/.test(value)){
      $('availabilityMonth').value=availabilityMonth;
      return;
    }
    operation(async()=>{
      if(availabilityDirty&&!confirm('Discard unsaved recurring availability changes?')){
        $('availabilityMonth').value=availabilityMonth;
        return;
      }
      const next=await api('/availability/month?month='+encodeURIComponent(value));
      availabilityMonth=next.month;
      availabilityCalendar=next;
      $('availabilityMonth').value=availabilityMonth;
      selectedAvailabilityDays.clear();
      pendingAvailability=[];
      availabilityDirty=false;
      renderAvailability();
      renderAvailabilityCalendar();
    });
  }
  $('availabilityMonth').onchange=event=>changeAvailabilityMonth(event.target.value);
  $('availabilityPrev').onclick=()=>changeAvailabilityMonth(offsetMonth(availabilityMonth,-1));
  $('availabilityNext').onclick=()=>changeAvailabilityMonth(offsetMonth(availabilityMonth,1));
  $('availabilityToday').onclick=()=>changeAvailabilityMonth(currentMonthStr());
  $('availabilityCalendar').onclick=event=>{
    const button=event.target.closest('[data-availability-day]');
    if(!button||!canEditCalendar())return;
    const day=button.dataset.availabilityDay;
    if(selectedAvailabilityDays.has(day))selectedAvailabilityDays.delete(day);
    else selectedAvailabilityDays.add(day);
    button.setAttribute('aria-pressed',String(selectedAvailabilityDays.has(day)));
    updateAvailabilitySelection();
  };
  $('availabilityClear').onclick=()=>{selectedAvailabilityDays.clear();renderAvailabilityCalendar();};
  $('availabilityEditDays').onclick=()=>{
    if(!selectedAvailabilityDays.size||!canEditCalendar())return;
    const days=[...selectedAvailabilityDays].sort();
    const {windows}=availabilityForDate($('availabilityStaff').value,days[0]);
    $('availabilityDaySummary').textContent=days.length===1?days[0]:`${days.length} selected dates in ${$('availabilityMonthTitle').textContent}`;
    $('availabilityDayState').value=days.length===1&&windows?.length===0?'unavailable':'available';
    $('availabilityDayStart').value=windows?.[0]?.start||'15:00';
    $('availabilityDayEnd').value=windows?.[0]?.end||'20:00';
    $('availabilityDayDialog').querySelector('.dialog-error')?.remove();
    updateDayTimeInputs();
    $('availabilityDayDialog').showModal();
  };
  $('availabilityDayState').onchange=updateDayTimeInputs;
  $('availabilityDayForm').onsubmit=event=>{
    event.preventDefault();
    operation(async()=>{
      const staffId=$('availabilityStaff').value;
      const state=$('availabilityDayState').value;
      const days=[...selectedAvailabilityDays].map(day=>({
        day,state,start:$('availabilityDayStart').value,end:$('availabilityDayEnd').value,
        revision:availabilityForDate(staffId,day).override?.revision||0
      }));
      const result=await api('/availability/days',{staff_id:staffId,month:availabilityMonth,days});
      await fetchAvailabilityMonth();
      selectedAvailabilityDays.clear();
      renderAvailabilityCalendar();
      setMessage(`Saved availability for ${result.days_saved} ${result.days_saved===1?'date':'dates'}.`);
    },'availabilityDayDialog');
  };
  $('availabilityFreeze').onclick=()=>operation(async()=>{
    if(availabilityDirty&&!confirm('Discard unsaved recurring availability changes?'))return;
    const next=await api('/availability/freeze',{month:availabilityMonth,frozen:!availabilityCalendar.frozen});
    await fetchAvailabilityMonth();
    availabilityDirty=false;
    pendingAvailability=[];
    selectedAvailabilityDays.clear();
    renderAvailability();
    renderAvailabilityCalendar();
    setMessage(next.frozen?'Availability frozen for this month.':'Availability reopened for this month.');
  });

  $('availabilityGrid').addEventListener('input',()=>availabilityDirty=true);
  $('availabilityEnd').addEventListener('input',()=>availabilityDirty=true);
  $('refreshData').onclick=()=>{if((dirty||availabilityDirty)&&!confirm('Discard unsaved changes and refresh?'))return;operation(load);};
  $('availabilityStaff').onchange=()=>{
    if(availabilityDirty&&!confirm('Discard unsaved availability changes for this staff member?')){
      $('availabilityStaff').value=availabilitySelection.id;
      return;
    }
    pendingAvailability=[];availabilityDirty=false;selectedAvailabilityDays.clear();renderAvailability();renderAvailabilityCalendar();
  };
  $('availabilityDate').onchange=()=>{
    if(availabilityDirty&&!confirm('Change the date and discard edits to the current availability range?')){
      $('availabilityDate').value=availabilitySelection.effective;
      return;
    }
    availabilityDirty=Boolean(pendingAvailability.length);renderAvailability();
  };
  $('availabilityAddWeek').onclick=()=>{
    if(!$('availabilityForm').reportValidity())return;
    const entry=availabilityEntry();
    entry.effective_to ||= offset(entry.effective_from,6);
    if(pendingAvailability.some(saved=>saved.effective_from<=entry.effective_to&&saved.effective_to>=entry.effective_from)){
      setMessage('Choose a date range that does not overlap a pending range.',true);
      return;
    }
    pendingAvailability.push(entry);
    $('availabilityDate').value=offset(entry.effective_to,1);
    renderAvailability(entry.windows);
    if(!$('availabilityEnd').value)$('availabilityEnd').value=offset($('availabilityDate').value,6);
    availabilityDirty=true;
  };
  $('availabilityQueue').onclick=event=>{
    const button=event.target.closest('[data-remove-availability]');
    if(!button)return;
    pendingAvailability.splice(Number(button.dataset.removeAvailability),1);
    renderAvailabilityQueue();
  };
  $('availabilityForm').onsubmit=event=>{event.preventDefault();operation(async()=>{
    if($('availabilityActions').hidden)return;
    const result=await api('/availability',{
      staff_id:$('availabilityStaff').value,profiles:[...pendingAvailability,availabilityEntry()]
    });
    await load();
    setMessage(`Saved ${result.profiles_saved} availability ${result.profiles_saved===1?'range':'ranges'}.`);
  });};
  function fillExchange(){
    const sid=$('swapTarget').value;
    const opts=data.team_shifts.filter(s=>s.staff_id===sid);
    $('swapExchange').innerHTML=`<option value="">${opts.length?'Cover only — no return shift':'Cover only — no colleague shift in this week'}</option>`+opts.map(s=>`<option value="${safe(s.id)}">${safe(summary(s))}</option>`).join('');
  }
  $('swapOpen').onclick=()=>{const mine=data.team_shifts.filter(s=>s.staff_id===data.actor.staff_id);if(!mine.length){setMessage('You have no published shifts in the selected week.',true);return;}$('swapForm').reset();$('swapSource').innerHTML=mine.map(s=>`<option value="${safe(s.id)}">${safe(summary(s))}</option>`).join('');$('swapTarget').innerHTML=data.staff.filter(s=>s.id!==data.actor.staff_id).map(s=>`<option value="${safe(s.id)}">${safe(s.name)}</option>`).join('');fillExchange();$('swapDialog').showModal();};$('swapTarget').onchange=fillExchange;
  $('swapForm').onsubmit=event=>{event.preventDefault();operation(async()=>{await api('/swaps',{week_start:week,source_id:$('swapSource').value,target_staff_id:$('swapTarget').value,target_shift_id:$('swapExchange').value,reason:$('swapReason').value});await load();setMessage('Request sent to the colleague’s in-app inbox. Manager approval is still required.');},'swapDialog');};
  $('swapList').onclick=event=>{const button=event.target.closest('[data-swap-action]');if(!button)return;const request=data.swaps.find(r=>r.id===button.dataset.id),action=button.dataset.swapAction;const reason=['approve','reject'].includes(action)?prompt('Decision reason (required). Approval rechecks overlaps, leave and availability:'):'';if(reason===null)return;operation(async()=>{await api('/swaps/decide',{id:request.id,revision:request.revision,action,reason});await load();setMessage('Request updated; affected staff have in-app updates.');});};
  function changeMessagePage(page) {
    operation(async()=>{
      messageData=await api('/messages?page='+page);
      messagePage=page;
      renderInbox();
    });
  }
  $('messagePrevious').onclick=()=>changeMessagePage(messagePage-1);
  $('messageNext').onclick=()=>changeMessagePage(messagePage+1);
  $('messageCompose').onclick=()=>operation(async()=>{
    messageData=await api('/messages?page='+messagePage);
    if(!messageData.recipients.length)throw Error('No active recipients are available in this branch.');
    $('messageForm').reset();
    $('messageDialog').querySelector('.dialog-error')?.remove();
    messageSelection.clear();
    messageRequest=null;
    renderMessageRecipients();
    $('messageDialog').showModal();
  });
  $('messageRecipient').onchange=event=>{
    const recipient=event.target.value;
    if(!recipient)return;
    if(recipient==='all')messageSelection.clear();
    else messageSelection.delete('all');
    messageSelection.add(recipient);
    renderMessageRecipients();
  };
  $('messageRecipients').onclick=event=>{
    const button=event.target.closest('[data-remove-recipient]');
    if(!button)return;
    messageSelection.delete(button.dataset.removeRecipient);
    renderMessageRecipients();
    $('messageRecipient').focus();
  };
  $('messageForm').onsubmit=event=>{
    event.preventDefault();
    if(!messageSelection.size)return;
    operation(async()=>{
      const payload={
        recipients:messageSelection.has('all')?'all':[...messageSelection],
        title:$('messageSubject').value,
        body:$('messageBody').value
      };
      const draft=JSON.stringify(payload);
      if(messageRequest?.draft!==draft)messageRequest={draft,id:crypto.randomUUID()};
      const result=await api('/messages',{...payload,request_id:messageRequest.id});
      await load();
      setMessage(`Message sent to ${result.sent} ${result.sent===1?'colleague':'colleagues'}.`);
    },'messageDialog');
  };
  $('inboxList').onclick=event=>{const button=event.target.closest('[data-notification]');if(!button)return;operation(async()=>{await api('/inbox',{id:button.dataset.notification,action:button.dataset.action});await load();setMessage('Notification updated.');});};$('inboxRefresh').onclick=()=>operation(load);
  $('loginOpen').onclick=()=>$('loginDialog').showModal();$('loginForm').onsubmit=async event=>{event.preventDefault();await operation(async()=>{if(dirty&&!confirm('Discard unsaved edits and switch account?'))return;const response=await fetch('/api/staffbase/auth/password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(event.target)))});const result=await response.json();if(!response.ok||!result.token)throw Error(result.error||'Sign-in failed');localStorage.setItem('sb_jwt',result.token);switchedAccount=true;messagePage=0;messageData=null;$('availabilityStaff').value='';await load();setMessage('Signed in to the staff scheduling workspace.');},'loginDialog');};
  window.addEventListener('beforeunload',event=>{if(dirty||availabilityDirty){event.preventDefault();event.returnValue='';}});
  setInterval(async()=>{
    if(busy||document.hidden||!data)return;
    try {
      const version=loadVersion, token=sessionToken();
      const fresh=await api('?week_start='+encodeURIComponent(week));
      if(busy||version!==loadVersion||token!==sessionToken())return;
      if(!dirty&&!availabilityDirty&&!document.querySelector('dialog[open]')&&!document.activeElement?.closest('#availabilityForm')) {
        data=fresh;rows=structuredClone(data.shifts);
        if(viewMode==='month'){monthData=await api('/month?month='+encodeURIComponent(month));}
        if(tab==='availability')await fetchAvailabilityMonth();
        if(tab==='inbox'){
          const page=messagePage;
          const refreshed=await api('/messages?page='+page);
          if(busy||version!==loadVersion||token!==sessionToken()||page!==messagePage)return;
          messageData=refreshed;
        }
        if(availabilityCalendar?.frozen)selectedAvailabilityDays.clear();
        render();
      } else {
        data.inbox=fresh.inbox;renderInbox();
        if(fresh.revision!==data.revision&&data.actor.manager)setMessage('The server schedule changed. Refresh before saving.',true);
      }
    }catch(_){}
  },30000);
  const initialTab=new URLSearchParams(location.search).get('tab');
  if(['availability','swaps','inbox'].includes(initialTab)){
    tab=initialTab;document.querySelectorAll('.section,.tabs button').forEach(n=>n.classList.remove('active'));
    $(tab).classList.add('active');document.querySelector(`[data-tab="${tab}"]`).classList.add('active');
  }
  const initialView=new URLSearchParams(location.search).get('view');
  if(initialView==='month')viewMode='month';
  operation(load);
})();
