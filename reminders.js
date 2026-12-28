'use strict';
window.StudyReminders=(()=>{
  let epoch=0,userId=null,timer=null,pokeTimer=null,pendingRead=null,snapshot=null,error='',notice=0,audio=null,dismissed=false;
  const notifications=new Set();
  const q=s=>document.querySelector(s);
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const status={pending:'等待提醒',shown:'已补入提醒中心',snoozed:'稍后提醒',ignored:'已忽略本次',off:'不提醒'};
  function usable(){return userId!==null&&Account.currentUser?.id===userId&&!Account.isAuthScreen;}
  function owned(data){
    if(data?.user_id===userId)return true;
    stop();Account.invalidate();return false;
  }
  function ensure(){
    if(location.protocol==='file:'||!Account.currentUser||Account.isAuthScreen){stop();return;}
    if(userId!==Account.currentUser.id){
      stop();userId=Account.currentUser.id;q('#notification').disabled=false;
      timer=setInterval(()=>poll(),15000);poll();
    }else{clearTimeout(pokeTimer);pokeTimer=setTimeout(()=>poll(false),100);}
  }
  function stop(){
    epoch++;userId=null;snapshot=null;notice=0;error='';pendingRead=null;dismissed=false;
    clearInterval(timer);clearTimeout(pokeTimer);timer=null;
    for(const n of notifications){try{n.close();}catch{}}notifications.clear();
    if(audio){audio.close().catch(()=>{});audio=null;}
    q('#reminder-center')?.close();if(q('#reminder-center'))q('#reminder-center').innerHTML='';
    if(q('#reminder-banner')){q('#reminder-banner').hidden=true;q('#reminder-banner').replaceChildren();}
    q('#notification').disabled=true;q('#notification').removeAttribute('data-count');
  }
  async function poll(claim=true){
    if(!usable()||document.hidden)return;
    const turn=epoch;
    // A manual recheck must not be silently dropped while the initial GET is
    // in flight. Wait, then perform the requested check with the current owner.
    if(pendingRead){await pendingRead;if(turn===epoch)return poll(claim);return;}
    let release;pendingRead=new Promise(resolve=>{release=resolve;});
    try{
      const data=await Account.request(claim?'/api/reminders/poll':'/api/reminders',claim?{}:undefined);
      if(turn!==epoch||!usable()||!owned(data))return;
      snapshot=data;error='';
      if(data.delivered?.length){notice=data.delivered.length;dismissed=false;enhance(data.delivered.length);}
      paint();
    }catch(e){
      if(turn!==epoch||e.staleAccount)return;
      error='提醒暂时无法读取：'+e.message+'；恢复后会补入提醒中心。';paint();
    }finally{if(turn===epoch)pendingRead=null;release();}
  }
  function enhance(count){
    if(!usable())return;
    if(snapshot.desktop_enabled&&'Notification'in window&&Notification.permission==='granted'){
      try{
        const n=new Notification('学序日程提醒',{body:`有 ${count} 项日程待查看，请回到学序查看。`,tag:'xuexu-reminders-'+userId});
        notifications.add(n);n.onclose=()=>notifications.delete(n);
        n.onclick=()=>{window.focus();open();n.close();};
      }catch{error='浏览器通知未能显示；站内提醒仍可使用。';}
    }
    if(snapshot.sound_enabled&&audio?.state==='running')beep();
  }
  function beep(){
    if(!audio||audio.state!=='running')return;
    const oscillator=audio.createOscillator(),gain=audio.createGain();
    oscillator.frequency.value=660;gain.gain.value=0.04;
    oscillator.connect(gain);gain.connect(audio.destination);oscillator.start();oscillator.stop(audio.currentTime+0.16);
  }
  function itemHTML(item){
    const token=esc(item.occurrence||'off'),off=!item.occurrence,ignored=item.status==='ignored';
    return `<article class="reminder-item"><strong>${esc(item.name)}</strong><p>${esc(item.date)} ${esc(item.start)}—${esc(item.end)}</p><p class="hint">${esc(status[item.status]||'')} ${item.status==='snoozed'?'· '+esc(item.due_local?.replace('T',' ')):''}</p><div class="reminder-actions"><button type="button" class="button secondary" data-reminder-details="${esc(item.id)}">查看详情</button><button type="button" class="button secondary" data-reminder-action="done" data-event-id="${esc(item.id)}" data-occurrence="${token}" data-version="${item.version??0}">标记完成</button>${!off&&!ignored?`<button type="button" class="button secondary" data-reminder-action="snooze" data-event-id="${esc(item.id)}" data-occurrence="${token}" data-version="${item.version}">10 分钟后提醒</button><button type="button" class="text-button" data-reminder-action="ignore" data-event-id="${esc(item.id)}" data-occurrence="${token}" data-version="${item.version}">忽略本次</button>`:''}</div></article>`;
  }
  function section(title,items){return `<section class="reminder-group"><h3>${title} <span class="pill">${items.length}</span></h3>${items.map(itemHTML).join('')||'<p class="empty-note">没有这类日程。</p>'}</section>`;}
  function paint(){
    if(!usable())return;
    const banner=q('#reminder-banner'),center=q('#reminder-center'),missed=snapshot?.missed.length||0;
    q('#notification').dataset.count=String(missed);
    banner.hidden=dismissed&&!notice&&!error;
    const summary=snapshot?`今天 ${snapshot.today.length} 项待完成 · 即将开始 ${snapshot.upcoming.length} 项 · 已到提醒时间 ${missed} 项${snapshot.enabled?'':'（提醒开关关闭）'}`:'正在读取今天的日程提醒…';
    banner.innerHTML=`<span>${esc(error||(notice?`有 ${notice} 项日程到达提醒时间，已集中显示。`+' '+summary:summary))}</span><button type="button" class="text-button" data-open-reminders>查看提醒</button><button type="button" class="text-button" data-hide-reminder-banner>收起</button>`;
    if(!center.open)return;
    const permission='Notification'in window?Notification.permission:'unsupported';
    const permissionText={default:'尚未授权',denied:'已拒绝；继续使用站内提醒',granted:'浏览器已授权',unsupported:'浏览器不支持；继续使用站内提醒'}[permission];
    center.innerHTML=`<div class="reminder-heading"><h2>我的日程提醒</h2><button type="button" class="icon-button" data-close-reminders aria-label="关闭提醒">×</button></div><p class="inline-info">主要保障页面打开时检查提醒，重新打开后集中补提醒；网页关闭、电脑关机或休眠时不能保证提醒，不是手机系统闹钟。后台标签可能延迟，不承诺精确到秒。</p><p class="hint">${esc(snapshot?.timezone||'正在读取本机时区')} · ${esc(snapshot?.now?.replace('T',' ')||'')}<br>日期时间使用运行服务的这台电脑的时区，请保持系统时钟正确。</p>${error?`<p class="file-conflict" role="status">${esc(error)}</p>`:''}<div class="reminder-settings"><p>${snapshot?.enabled?'站内提醒已开启':'提醒开关关闭；仍可查看今天的日程'} · 浏览器通知：${permissionText}</p><button type="button" class="button secondary" data-reminder-preferences>打开提醒设置</button><button type="button" class="button secondary" data-enable-desktop ${permission==='unsupported'||permission==='denied'?'disabled':''}>${snapshot?.desktop_enabled?'关闭浏览器通知':'主动开启浏览器通知'}</button><button type="button" class="button secondary" data-enable-sound>${snapshot?.sound_enabled&&audio?.state==='running'?'关闭声音':'启用声音并试听'}</button><p class="hint">系统通知仅显示数量，不显示标题和备注。声音：${snapshot?.sound_enabled?(audio?.state==='running'?'当前页面已允许播放':'偏好已保存，需在当前页面点击启用'):'关闭'}。拒绝通知或不能播放声音都不影响站内提醒。</p><button type="button" class="text-button" data-refresh-reminders>重新检查</button></div>${snapshot?section('今天待完成',snapshot.today)+section('未来一小时即将开始',snapshot.upcoming)+section('已到或错过提醒时间',snapshot.missed):'<p>正在读取提醒…</p>'}`;
  }
  async function open(){if(!usable())return;q('#reminder-center').showModal();notice=0;paint();await poll(false);}
  async function apply(result,turn){
    if(turn!==epoch||!usable()||!owned(result.inbox))return;
    if(result.state)window.applyReminderState?.(result.state);
    snapshot=result.inbox;error='';notice=0;paint();
  }
  async function handle(event){
    const button=event.target.closest('button');if(!button||!usable())return;
    const turn=epoch;
    if(button.hasAttribute('data-close-reminders')){q('#reminder-center').close();return;}
    if(button.hasAttribute('data-reminder-preferences')){q('#reminder-center').close();window.openReminderPreferences?.();return;}
    if(button.hasAttribute('data-refresh-reminders')){await poll();return;}
    button.disabled=true;
    try{
      if(button.dataset.reminderDetails){q('#reminder-center').close();await window.openReminderEvent?.(button.dataset.reminderDetails);return;}
      if(button.dataset.reminderAction){
        const result=await Account.request('/api/reminders/action',{event_id:button.dataset.eventId,
          occurrence:button.dataset.occurrence,version:Number(button.dataset.version),action:button.dataset.reminderAction,minutes:10});
        await apply(result,turn);return;
      }
      if(button.hasAttribute('data-enable-desktop')){
        let enabled=!snapshot?.desktop_enabled;
        if(enabled&&'Notification'in window&&Notification.permission==='default')await Notification.requestPermission();
        if(turn!==epoch||!usable())return;
        if(enabled&&(!('Notification'in window)||Notification.permission!=='granted')){
          error='浏览器通知未获授权，站内提醒仍正常。可在浏览器网站设置中自行调整权限。';paint();return;
        }
        await apply(await Account.request('/api/reminders/settings',{desktop_enabled:enabled}),turn);return;
      }
      if(button.hasAttribute('data-enable-sound')){
        let enabled=!(snapshot?.sound_enabled&&audio?.state==='running');
        if(enabled){
          const Audio=window.AudioContext||window.webkitAudioContext;
          if(!Audio)throw new Error('浏览器不支持声音，站内提醒仍可用');
          audio=audio||new Audio();await audio.resume();
          if(turn!==epoch||!usable())return;
          if(audio.state!=='running')throw new Error('浏览器暂未允许播放声音，站内提醒仍可用');
          beep();
        }else if(audio){await audio.close();audio=null;}
        await apply(await Account.request('/api/reminders/settings',{sound_enabled:enabled}),turn);
      }
    }catch(e){
      if(turn!==epoch||e.staleAccount)return;
      error='未完成：'+e.message+'；请重新读取核对结果，勿反复提交。';
      // Never assume a timed out write rolled back; refresh persisted status.
      try{const latest=await Account.request('/api/reminders');if(turn===epoch&&usable()&&owned(latest))snapshot=latest;}catch{}
      if(turn===epoch&&usable())paint();
    }finally{if(button.isConnected)button.disabled=false;}
  }
  const banner=document.createElement('section');banner.id='reminder-banner';banner.hidden=true;banner.setAttribute('role','status');
  q('.topbar').after(banner);
  const center=document.createElement('dialog');center.id='reminder-center';center.setAttribute('aria-label','我的日程提醒');document.body.append(center);
  center.addEventListener('click',handle);
  banner.addEventListener('click',e=>{if(e.target.closest('[data-open-reminders]'))open();if(e.target.closest('[data-hide-reminder-banner]')){notice=0;error='';dismissed=true;paint();}});
  q('#notification').onclick=open;q('#notification').disabled=true;
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});
  window.addEventListener('focus',()=>poll());
  window.addEventListener('storage',e=>{if(e.key==='xuexu-session-change')stop();});
  return {ensure,stop,open,poll};
})();
