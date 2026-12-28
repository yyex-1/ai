'use strict';
window.Account = (() => {
  let user = null, csrf = '', mailConfigured = false, emailEnabled = false, authScreen = false, registrationOpen = true;
  const passwordNotice = '当前不支持自助找回密码，请妥善保管用户名和密码。登录后可在账号设置中修改密码。';
  const query = s => document.querySelector(s);
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let emailToken = null;
  let generation = 0;
  function announceChange() {
    try { localStorage.setItem('xuexu-session-change', String(Date.now()) + Math.random()); } catch {}
  }
  window.addEventListener('storage', event => {
    if (event.key !== 'xuexu-session-change' || location.protocol === 'file:') return;
    clear(); show('login');
    feedback('其他页面已切换登录状态，请重新登录或刷新。');
  });

  async function request(path, data, method) {
    const startedGeneration = generation;
    const headers = {};
    const fileBody=data instanceof Blob;
    if (data !== undefined) Object.assign(headers, {'Content-Type':fileBody?'application/octet-stream':'application/json','X-Xuexu-Request':'1','X-CSRF-Token':csrf});
    if(fileBody)headers['X-File-Name']=encodeURIComponent(data.name || 'upload');
    let response;
    try {
      response = await fetch(path, {method:method || (data===undefined?'GET':'POST'), headers, credentials:'same-origin',
        cache:'no-store', body:data===undefined?undefined:fileBody?data:JSON.stringify(data), signal:AbortSignal.timeout(path==='/api/agent/chat'?90000:fileBody?65000:45000)});
    } catch(cause) {
      const error=new Error(data===undefined?'读取超时或网络中断，请重试。':'请求结果尚未确认，请刷新核对，勿直接重复提交。');
      error.uncertainWrite=data!==undefined;
      throw error;
    }
    let result;
    try { result=await response.json(); } catch { throw new Error('服务响应异常，请稍后重试'); }
    if (generation !== startedGeneration) {
      const error = new Error('账号状态已经变化，此次响应已忽略');
      error.staleAccount = true;
      throw error;
    }
    if (!response.ok) {
      const error=new Error(result.error || '请求失败，请稍后重试');
      error.status=response.status;
      error.uncertainWrite=data!==undefined && response.status>=500;
      if (response.status===401 && (path==='/api/state' || path==='/api/auth/me' || path.startsWith('/api/reminders'))) {clear();show('login');}
      throw error;
    }
    return result;
  }

  function clear() {
    generation++; user=null; csrf=''; authScreen=true;
    window.clearStudyState?.();
    const dialog=query('#dialog');
    if (dialog.open) dialog.close();
    document.body.classList.add('auth-screen');
    query('#storage-status').textContent='请登录你的学习空间';
    query('#account-settings').hidden=true;
    query('#account-logout').hidden=true;
  }

  function setSession(result) {
    generation++; user=result.user; csrf=result.csrf_token; setConfig(result); authScreen=false;
    document.body.classList.remove('auth-screen');
    query('#account-settings').hidden=false;
    query('#account-logout').hidden=false;
  }

  function setConfig(result) {
    emailEnabled=result.email_auth_enabled===true;
    mailConfigured=emailEnabled && result.mail_configured===true;
    registrationOpen=result.registration_open!==false;
  }

  function tokenFromHash() {
    const match=location.hash.match(/^#(reset|verify)-token=([A-Za-z0-9_-]+)$/);
    if (!match) return false;
    if (!emailEnabled) {
      emailToken=null;
      history.replaceState(null,'',location.pathname+location.search+'#login');
      return false;
    }
    emailToken={purpose:match[1],value:match[2]};
    history.replaceState(null,'',location.pathname+location.search+'#'+match[1]);
    return true;
  }

  async function ensure() {
    if (location.protocol==='file:') return true;
    try { setConfig(await request('/api/auth/config')); } catch { setConfig({}); }
    tokenFromHash();
    if(emailToken){clear(); show(emailToken.purpose); return false;}
    try { setSession(await request('/api/auth/me')); return true; }
    catch (error) {
      clear();
      show(['register','forgot'].includes(location.hash.slice(1))?location.hash.slice(1):'login');
      if(error.status!==401) feedback('服务暂时无法连接，请启动后端后刷新页面');
      return false;
    }
  }

  function feedback(message, success=false) {
    const el=query('#auth-feedback');
    if(el){el.textContent=message;el.classList.toggle('success',success);}
  }

  function input(label, name, type='text', extra='') {
    return `<label class="field">${label}<input name="${name}" type="${type}" ${extra} required></label>`;
  }

  function show(mode='login') {
    if(!emailEnabled && ['forgot','reset','verify'].includes(mode)) {
      mode='login'; emailToken=null;
      history.replaceState(null,'',location.pathname+location.search+'#login');
    }
    authScreen=true;
    document.body.classList.add('auth-screen');
    const titles={login:'欢迎回来',register:'创建你的学习空间',forgot:'找回密码',reset:'设置新密码',verify:'验证邮箱'};
    const subtitles={login:'登录后继续查看你的课表、日程与学习记录。',register:'每个账号都有独立的资料、课表和对话。',forgot:mailConfigured?'填写已验证的邮箱，我们会发送重置链接。':'邮件服务尚未配置，暂时无法发送重置邮件。',reset:'重置后，所有设备需要重新登录。',verify:'确认后，将此邮箱用于登录与密码找回。'};
    let fields='';
    if(mode==='login') fields=input(emailEnabled?'用户名或邮箱':'用户名','identifier','text','autocomplete="username" maxlength="254"')+input('密码','password','password','autocomplete="current-password" maxlength="128"');
    if(mode==='register') fields=input('用户名','username','text','autocomplete="username" pattern="[A-Za-z0-9_]{3,30}" minlength="3" maxlength="30" placeholder="3–30 位字母、数字或下划线"')+(emailEnabled?input('邮箱','email','email','autocomplete="email" maxlength="254"'):'')+`<label class="field">身份<select name="role"><option value="student">学生</option><option value="teacher">老师</option></select><span class="hint">老师账号也只管理自己的资料和日程。</span></label>`+input('密码','password','password','autocomplete="new-password" minlength="15" maxlength="128" placeholder="至少 15 个字符，支持长句"')+input('确认密码','confirm','password','autocomplete="new-password" minlength="15" maxlength="128"');
    if(mode==='forgot') fields=input('已验证的邮箱','email','email','autocomplete="email" maxlength="254"');
    if(mode==='reset') fields=input('新密码','new_password','password','autocomplete="new-password" minlength="15" maxlength="128"')+input('确认新密码','confirm','password','autocomplete="new-password" minlength="15" maxlength="128"');
    const buttons={login:'登录',register:'注册并进入',forgot:'发送重置邮件',reset:'保存新密码',verify:'确认验证邮箱'};
    query('#main').innerHTML=`<div class="auth-layout"><section class="auth-intro"><span class="auth-mark">✳</span><h1>把每一天，<br>安排成喜欢的样子。</h1><p>课程、作业和生活，都有自己的位置。<br>学序陪你找到适合自己的学习节奏。</p></section><section class="auth-card"><h2>${titles[mode]}</h2><p class="auth-subtitle">${subtitles[mode]}</p><form id="auth-form">${fields}${emailEnabled?'':`<p class="hint">${passwordNotice}</p>`}<p class="auth-feedback" id="auth-feedback" role="status" aria-live="polite"></p><button class="button primary" type="submit" ${mode==='forgot'&&!mailConfigured?'disabled':''}>${buttons[mode]}</button></form><div class="auth-links"><a href="#login">登录</a><a href="#register">注册账号</a>${emailEnabled?'<a href="#forgot">忘记密码</a>':''}</div></section></div>`;
    if(mode==='register'&&!registrationOpen){feedback('当前为封闭测试，暂未开放注册');query('#auth-form button[type=submit]').disabled=true;}
    query('#auth-form').onsubmit=async event=>{
      event.preventDefault();
      const form=event.currentTarget, data=Object.fromEntries(new FormData(form));
      if(mode==='register'&&!registrationOpen)return;
      if(data.confirm!==undefined && data.confirm!==(data.password ?? data.new_password)){feedback('两次输入的密码不一致');return;}
      const button=form.querySelector('button[type=submit]');button.disabled=true; feedback('正在处理…');
      try{
        if(mode==='login'||mode==='register') {
          const result=await request('/api/auth/'+mode,data);
          emailToken=null;
          window.clearStudyState?.(); setSession(result); announceChange(); history.replaceState(null,'','#assistant');
          await window.initializeStudyApp();
          if(mode==='register') window.toast?.(emailEnabled?'注册成功。请在账号设置中验证邮箱，以便找回密码。':'注册成功，请妥善保管用户名和密码。');
        } else if(mode==='forgot') {
          const result=await request('/api/auth/forgot-password',data);feedback(result.message,true);
        } else {
          if(!emailToken || emailToken.purpose!==mode) throw new Error('链接缺少验证信息，请从邮件中重新打开');
          const result=await request(mode==='reset'?'/api/auth/reset-password':'/api/auth/verify-email',{...data,token:emailToken.value});
          emailToken=null;clear();announceChange();history.replaceState(null,'','#login');show('login');feedback(result.message,true);
        }
      }catch(error){feedback(error.name==='TimeoutError'?'请求超时，请检查连接后重试':error.message);}
      finally{button.disabled=false;}
    };
  }

  async function logout() {
    window.StudyReminders?.stop();
    try {
      await request('/api/auth/logout',{});
      clear(); announceChange(); history.replaceState(null,'','#login');show('login');
    } catch(error){ window.toast?.('退出失败：'+error.message+'，请重试');window.StudyReminders?.ensure(); }
  }

  function settings() {
    if(!user)return;
    const dialog=query('#dialog'),form=query('#dialog-form');
    query('#dialog-title').textContent='账号设置';
    const mailFields=emailEnabled?`<br>邮箱：${escape(user.email || '尚未绑定')} · ${user.email_verified?'已验证':'未验证'}<br>${mailConfigured?'验证邮箱后，可用邮件找回密码。':'邮件服务尚未配置，暂时不能验证邮箱或找回密码。'}</p><label class="field">绑定或更换邮箱<input name="email" type="email" value="${escape(user.email || '')}" maxlength="254" autocomplete="email"></label>`:`</p><p class="hint">${passwordNotice}</p>`;
    const mailButton=emailEnabled?`<button type="button" class="button secondary" id="verify-address" ${mailConfigured?'':'disabled'}>发送验证邮件</button><hr class="account-divider">`:'';
    query('#dialog-body').innerHTML=`<div class="account-form"><p class="account-info">用户名：${escape(user.username)}${mailFields}<label class="field">当前密码<input name="current_password" type="password" autocomplete="current-password" maxlength="128" required></label>${mailButton}<label class="field">新密码<input name="new_password" type="password" minlength="15" maxlength="128" autocomplete="new-password" required></label><label class="field">确认新密码<input name="confirm" type="password" minlength="15" maxlength="128" autocomplete="new-password" required></label><p id="account-feedback" class="auth-feedback" role="status"></p></div>`;
    form.querySelector('button[type=submit]').textContent='修改密码';
    const report=(message)=>{query('#account-feedback').textContent=message;};
    if(emailEnabled) query('#verify-address').onclick=async event=>{
      const button=event.currentTarget;button.disabled=true;
      try{const data=Object.fromEntries(new FormData(form));const result=await request('/api/auth/verify-email/request',data);report(result.message);}
      catch(error){report(error.message);}finally{button.disabled=false;}
    };
    form.onsubmit=async event=>{
      event.preventDefault();const data=Object.fromEntries(new FormData(form));
      if(!data.new_password || data.new_password!==data.confirm){report('请填写新密码，并确认两次输入一致');return;}
      const button=form.querySelector('button[type=submit]');button.disabled=true;
      try{await request('/api/auth/change-password',data);dialog.close();clear();announceChange();history.replaceState(null,'','#login');show('login');feedback('密码已修改，请重新登录',true);}
      catch(error){report(error.message);}finally{button.disabled=false;}
    };
    dialog.showModal();
  }

  window.addEventListener('hashchange',()=>{
    if(location.protocol==='file:')return;
    if(tokenFromHash()){clear();show(emailToken.purpose);return;}
    if(['login','register','forgot'].includes(location.hash.slice(1)))emailToken=null;
    if(!user)show(['register','forgot'].includes(location.hash.slice(1))?location.hash.slice(1):'login');
  });
  window.addEventListener('pageshow',event=>{if(event.persisted)location.reload();});
  query('#account-settings').onclick=settings;
  query('#account-logout').onclick=logout;
  function invalidate(){clear();show('login');feedback('账号状态已变化，请重新登录。');}
  return {request, ensure, show, invalidate, get isAuthScreen(){return authScreen;}, get currentUser(){return user;}};
})();
