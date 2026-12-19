(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const zh = () => window.TriBodyI18n.getLang() === 'zh';
  const tr = (a,b) => zh() ? a : b;
  const drawer = $('superDrawer'), body = $('superBody'), form = $('newTaskForm');
  const esc = s => String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const english = {
    '一次独立盲审后在新会话对照一次':'Blind review, then comparison in a fresh session',
    '独立盲审，可另加对照':'Blind review, optional comparison','按需复核':'Optional review',
    '请体验样例，决定是否继续':'Try the sample and decide whether to continue',
    '请选择方向':'Choose a direction','请确认方向':'Confirm the direction',
    '需求发生变化，请核对方向':'Request changed, check direction',
    '确认初版可供修改':'Editable first draft','确认主功能可用':'Working core features',
    '确认交付质量':'Delivery quality','按计划验证正式交付':'Full delivery validation',
    '发布或安全风险要求完整验证':'Release or security risk','本次明确指定验收深度':'Explicit choice',
    '沿用项目明确保存的等级':'Project preference','沿用交付类型明确保存的等级':'Delivery preference',
    '当前只需初版供后续修改':'Draft requested','当前先验证可运行性':'Runnable version requested',
    '需要核对呈现效果和细节':'Presentation and detail checks','常规功能验证':'Routine functional check',
    '核对文件':'Files','排查明显错误':'Obvious errors','列明未验项':'Unchecked items',
    '实际运行主功能':'Run main features','核对关键输入和输出':'Check inputs and outputs',
    '核对交互和视觉':'Interaction and visuals','验证边界条件':'Edge cases','回归测试':'Regression',
    '安全检查':'Security','兼容性验证':'Compatibility','验证回滚方案':'Rollback',
    '核对交付清单':'Deliverables','浏览器实际操作验证':'Browser interaction','核对尺寸和装配干涉':'Dimensions and interference'
  };
  const translate = s => tr(s,english[s] || s);
  const status = key => ({
    PASS:tr('已通过','Passed'), FAIL:tr('未通过','Failed'),
    PENDING:tr('待补验','Pending'), WAIVED:tr('已豁免','Waived')
  })[key] || '—';
  const levelName = level => level+' '+({
    L0:tr('原型','Prototype'), L1:tr('基础','Basic'), L2:tr('精细','Detailed'), L3:tr('完整','Full')
  })[level];
  const describe = p => [
    levelName(p.level) + ' · ' + translate(p.goal), translate(p.reason),
    tr('必验 ','Required ') + p.required_checks.map(translate).join(' / '),
    tr('软预算 ','Soft budget ') + (p.budget_seconds ? p.budget_seconds/60 + tr(' 分钟',' min') : tr('按计划','as planned')),
    tr('自动返工上限 ','Auto retry limit ') + p.auto_rework_limit + (p.review_hint ? ' · '+translate(p.review_hint) : '')
  ].join('\n');
  const badge = p => p ? '<button type="button" class="superLevel" data-level="'+esc(p.level)+'" aria-label="'+esc(describe(p))+'">'+esc(levelName(p.level))+'</button>' : '';
  const receipt = id => '<button type="button" data-receipt="'+esc(id)+'">'+tr('验收回执','Receipt')+'</button>';
  const tip = document.createElement('div');
  tip.id = 'superTip';
  let anchor;
  function show(b) {
    anchor = b;
    tip.textContent = b.getAttribute('aria-label');
    (b.closest('dialog') || document.body).append(tip);
    const r = b.getBoundingClientRect();
    tip.style.left = Math.max(6,Math.min(innerWidth-tip.offsetWidth-8,r.left))+'px';
    tip.style.top = Math.max(6,r.bottom+tip.offsetHeight+8>innerHeight ? r.top-tip.offsetHeight-6 : r.bottom+5)+'px';
  }
  function hide() { tip.remove(); anchor = null; }
  for (const event of ['focusin','pointerover','click']) document.addEventListener(event,e=>{
    const b = e.target.closest('.superLevel');
    if (b) show(b);
    else if (event !== 'pointerover') hide();
  });
  for (const event of ['focusout','pointerout']) document.addEventListener(event,e=>{
    if (e.target === anchor && e.pointerType !== 'touch') hide();
  });
  document.addEventListener('keydown',e=>{
    if (anchor && e.key === 'Escape') { e.preventDefault(); hide(); }
  });
  document.addEventListener('scroll', hide, true);

  let live = false, signature, generation = 0, revision = 0, timer;
  const local = tr.bind(null,'仅本机实时模式可查看','Local live mode only');
  const unavailable = () => tr('暂时无法读取，请刷新重试','Unavailable. Please refresh.');
  async function query(view, params={}) {
    if (!live) throw Error();
    const res = await fetch('/api/cockpit',{method:'POST',headers:{
      'Content-Type':'application/json','X-TriBody-Local':'1'
    },body:JSON.stringify({...params,view,demo:false})});
    if (!res.ok) throw Object.assign(new Error(), {httpStatus:res.status});
    return res.json();
  }
  function fields() {
    const data = Object.fromEntries(new FormData(form));
    if (data.budget_minutes) data.budget_minutes = Number(data.budget_minutes);
    else delete data.budget_minutes;
    if (!data.delivery_type) delete data.delivery_type;
    return data;
  }
  function preview() {
    const n = ++revision, out = $('superPreview');
    clearTimeout(timer);
    out.textContent = !live && $('newTaskDialog').open ? local() : '';
    if (!live || !$('newTaskDialog').open || !form.elements.title.value.trim()) return;
    if (!form.elements.budget_minutes.validity.valid) {
      out.textContent = tr('请输入 1–60 的整数','Enter 1–60 whole minutes');
      return;
    }
    out.textContent = tr('判级中…','Estimating…');
    timer = setTimeout(async()=>{
      try {
        const data = await query('preview',fields());
        if (n === revision) out.textContent = describe(data.plan);
      } catch { if (n === revision) out.textContent = unavailable(); }
    },250);
  }
  form.addEventListener('input',preview);
  form.addEventListener('reset',()=>{ ++revision; clearTimeout(timer); queueMicrotask(preview); });
  let titles = new Map();
  new MutationObserver(preview).observe($('newTaskDialog'),{attributes:true,attributeFilter:['open']});
  const names = () => ({
    preferences:tr('个人偏好','Personal preferences'),
    memory:tr('项目记忆','Project memory'), permissions:tr('权限审批','Permissions'),
    center:tr('验收中心','Acceptance'), handover:tr('主控交接','Handover'), receipt:tr('验收回执','Receipt')
  });
  function sync(state) {
    live = !!state && !state.is_demo && !state.read_only_client && ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
    titles = new Map((state?.tasks || []).map(t=>[t.task_id,t.title]));
    const next = [live,zh(),state?.is_demo].join();
    if (signature === next) return;
    signature = next;
    drawer.close();
    hide();
    $('superClose').ariaLabel = tr('关闭','Close');
    $('superTools').replaceChildren();
    for (const k of ['memory','preferences','permissions','center','handover']) button($('superTools'),names()[k],()=>openView(k)).dataset.view=k;
    const old = fields();
    $('superFields').innerHTML = '<label>'+tr('验收等级','Level')+'<select name="acceptance_level"><option value="auto">'+tr('自动','Auto')+'</option>'+['L0','L1','L2','L3'].map(l=>'<option value="'+l+'">'+levelName(l)+'</option>').join('')+'</select></label>'+
      '<label>'+tr('软预算（分钟）','Soft budget (min)')+'<input name="budget_minutes" type="number" min="1" max="60" placeholder="1–60"></label>'+
      '<label>'+tr('交付类型','Delivery')+'<select name="delivery_type"><option value="">'+tr('自动','Auto')+'</option><option value="网站">'+tr('网站','Website')+'</option><option value="课件">'+tr('课件','Slides')+'</option><option value="机械">'+tr('机械','Mechanical')+'</option><option value="release">'+tr('发布','Release')+'</option></select></label>';
    for (const el of $('superFields').querySelectorAll('select,input')) if (old[el.name]) el.value = old[el.name];
    form.querySelector('[type=submit]').disabled = !!state?.is_demo || !!state?.read_only_client;
    preview();
  }
  function add(parent,text='',tag='div') {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function button(parent,text,fn) {
    const b = add(parent,text,'button');
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  function row(parent) {
    const r = add(parent);
    r.className = 'superRow';
    return r;
  }
  const secs = n => n == null ? '—' : Number(n).toFixed(1)+tr(' 秒',' s');
  function reviewLabel(review, inDrawer=false) {
    if (!review) return '';
    const parts = [tr('独立盲审 ','Blind reviews ')+review.blind+
      (review.required_blind ? ' / '+review.required_blind : tr('（按需）',' (optional)'))];
    if (review.compare) parts.push(tr('已对照','Compared'));
    else if (review.required_compare) parts.push(review.blind
      ? tr('待新会话对照','Fresh comparison required')
      : tr('盲审后须在新会话对照','Fresh comparison required after blind review'));
    if (review.attempts) parts.push(tr('尝试 ','Attempts ')+review.attempts);
    if (review.running) parts.push(tr('复核中','Review running'));
    if (review.failed) parts.push(tr('本次失败，待重试','Failed, retry pending'));
    if (review.stale) parts.push(inDrawer
      ? tr('原复核已失效，未结单任务需重新盲审','Prior review is stale. Open tasks require a new blind review.')
      : tr('已失效，需重新盲审','Stale, repeat blind review'));
    return parts.join(' · ');
  }
  function renderReceipt(id,data) {
    if (titles.get(id)) add(body,titles.get(id),'h3');
    if (data.review) add(body,reviewLabel(data.review,true),'strong');
    const count = data.rows.filter(r=>r.current).length;
    if (!count) {
      const top = row(body);
      if (data.plan) add(top,tr('当前等级','Current level'));
      top.insertAdjacentHTML('beforeend',badge(data.plan));
      if (!data.plan) add(top,tr('没有验收计划','No plan'));
    }
    if (!count && data.plan) {
      add(body,tr('本轮执行 ','Current executor ')+(data.execution || '—')+tr(' · 开发 ',' · Development ')+secs(data.dev)+tr(' · 返工 ',' · Rework ')+data.retries);
    }
    if (!data.rows.length) add(body,tr('暂无验收回执','No receipts'));
    else {
      const tabs = row(body), list = add(body);
      function display(current) {
        a.setAttribute('aria-pressed',String(current));
        b.setAttribute('aria-pressed',String(!current));
        list.replaceChildren();
        if (!current && data.rows.length>count) add(list,tr('历史回执只记录当时的结果。未结单任务仍须满足当前验收要求。','History records results at the time of review. Open tasks must still meet current requirements.'));
        for (const r of data.rows.filter(x=>x.current===current)) {
          const s = add(list,'','section');
          const head = row(s);

          let label = status(r.result);
          const updated = !current && r.stale && r.scoped===false;
          if (r.result==='PASS') {
            if (current) label = tr('当前有效','Currently valid');
            else if (r.scoped) label = tr('验收通过','Passed');
            else if (updated) label = tr('历史通过 · 成果已更新','Previously passed · Deliverables updated');
            else label = tr('历史通过','Previously passed');
          } else if (r.result==='FAIL') label = tr('验收未通过','Verification failed');
          const result = add(head,label,'strong');
          result.dataset.result = r.result;
          if (r.result==='PASS' && !current) {
            if (r.scoped) add(head,tr('任务范围内的文件未变','Task files are unchanged'));
            else result.className = updated ? 'receiptUpdated' : 'receiptHistory';
          }
          add(head,'v'+r.version);
          if (!current && r.plan) add(head,tr('历史等级','Historical level'));
          head.insertAdjacentHTML('beforeend',badge(r.plan));
          const metrics = add(s);
          metrics.className = 'superMetrics';
          for (const [label,value] of [[tr('开发','Development'),secs(r.dev)],
            [tr('验收','Verification'),secs(r.elapsed)],[tr('返工','Rework'),r.retries]]) {
            add(add(metrics,label),value,'strong');
          }
          if (r.over) add(s,tr('已达软预算','Budget reached')).dataset.result = 'PENDING';
          const passed = r.items.filter(x=>x.status==='PASS').length;
          const long = r.items.length>5;
          const checks = long ? add(s,'','details') : s;
          add(checks,tr('检查项通过 ','Checks passed ')+passed+' / '+r.items.length,long?'summary':'strong');
          r.items.forEach((item,i)=>{
            const line = add(checks);
            line.className = 'superCheck';
            add(line,item.name ? translate(item.name) : tr('附加项 ','Extra ')+(i+1));
            add(line,status(item.status),'b').dataset.result = item.status;
          });
          const d = add(s,'','details');
          add(d,tr('证据与技术详情','Evidence and technical details'),'summary');
          add(d,tr('自动返工 ','Automatic reworks ')+r.automatic+tr(' · 剩余 ',' · Remaining ')+r.remaining+tr(' · 重大问题 ',' · Major issues ')+r.major);
          add(d,tr('执行 ','Executor ')+(r.provider || '—')+tr(' · 独立复核报告 ',' · Review reports ')+r.reviews);
          if (r.reviews) add(d,[r.blind && tr('已记录盲审','Blind review recorded'),r.compare && tr('已记录对照复核','Comparison recorded')].filter(Boolean).join(' · '));
          add(d,tr('有证据的检查项 ','Items with evidence ')+r.items.filter(x=>x.evidence).length+' / '+r.items.length);
          add(d,tr('快照 ','Snapshot ')+r.snapshot+tr(' · 文件 ',' · Files ')+r.files+(r.delivery ? tr(' · 先行交付',' · Early delivery') : ''));
          if (Number.isInteger(r.snapshot_projects)) add(d,tr('主仓快照包含的独立项目数 ','Projects included in the system snapshot ')+r.snapshot_projects);
          add(d,current ? tr('当前版本回执','Current version receipt') : tr('历史回执不可用于当前结单','Historical receipts cannot be used to close the current version.'));
          if (r.stale) add(d,tr('回执已失效','Receipt is stale'));
          add(d,r.scoped ? tr('范围内文件匹配','Files in scope match') : tr('未确认范围内文件匹配','File match within scope unconfirmed'));
          add(d,tr('验收次数 ','Attempts ')+r.attempts+tr(' · 命令数 ',' · Commands ')+r.commands+tr(' · 失败 ',' · Failed ')+r.failed);
        }
        if (!list.childElementCount) add(list,current ? tr('当前版本暂无回执，历史通过不代表当前通过。','No current receipt. Past passes do not apply.') : tr('暂无历史回执','No history'));
      }
      const a = button(tabs,tr('当前 ','Current ')+count,()=>display(true));
      const b = button(tabs,tr('历史 ','History ')+(data.rows.length-count),()=>display(false));
      display(count>0);
    }
    if (!data.eligible) return;
    const actions = row(body), help = add(body);
    help.setAttribute('role','status');
    for (const action of [tr('请求先行交付','Request early delivery'),tr('请求补验','Request additional checks')]) {
      button(actions,action,()=>{
        const request = id+' · '+action+tr('。请核对任务版本、交付文件与依赖，按既有审批和验收规则办理。','. Check version, artifacts and dependencies under existing approval and verification rules.');
        help.textContent = tr('请发给当前主控，网页不会执行或批准操作。','Send to the active Hub. This page cannot execute or approve actions.');
        add(help,request);
        const copy = button(help,tr('复制请求','Copy request'),async()=>{
          try {
            await navigator.clipboard.writeText(request);
            copy.textContent = tr('已复制','Copied');
          } catch { copy.textContent = tr('请手动复制上方请求','Please copy the request manually'); }
        });
      });
    }
  }
  function memoryActions(section,project,r) {
    const controls = row(section), preview = add(section);
    function request(action,name) {
      button(controls,name,()=>{
        preview.replaceChildren();
        add(preview,tr('请求预览 · 未生效，请复制给主控核对办理。','Preview · Not applied. Copy to the Hub for review.'));
        const message = JSON.stringify({project,id:r.id,action});
        add(preview,message,'code').className = 'memoryRequest';
        const result = add(preview);
        button(preview,tr('复制请求','Copy request'),async()=>{
          try {
            await navigator.clipboard.writeText(message);
            result.textContent = tr('已复制，未发送、未生效。','Copied. Not sent or applied.');
          } catch {
            result.textContent = tr('请手动选择并复制上方请求。','Select and copy the request above.');
          }
        }).dataset.copyRequest = action;
      }).dataset.memoryAction = action;
    }
    if (r.state==='adopted') {
      if (r.pinned) request('unpin',tr('请求取消置顶','Request unpin'));
      else request('pin',tr('请求置顶','Request pin'));
    }
    request('retire',tr('请求废弃','Request retirement'));
  }
  function renderMemory(data,projectName) {
    const header = body.firstElementChild;
    header.prepend(add(header,projectName || data.project,'h3'));
    const info = add(body,'','details');
    add(info,tr('项目编号与加载说明','Project ID and loading rules'),'summary');
    add(info,tr('项目编号 ','Project ID ')+data.project,'small').className='memoryMeta';
    add(info,tr('本机只读，只有主控能写入。当前记录不一定自动加载。提议、否决、暂缓即使置顶也不会加载。',
      'Read only. Only the Hub can make changes. Current records may not load automatically. Proposed, rejected and deferred records never load, even when pinned.'));
    const tools = add(body), tabs = add(tools);
    tools.className = 'memoryTools';
    tabs.className = 'memoryTabs';
    const search = add(tools,'','input');
    search.id = 'memorySearch';
    search.type = 'search';
    search.autocomplete = 'off';
    search.spellcheck = false;
    search.placeholder = tr('搜索正文、记忆编号或来源','Search text, memory ID or source');
    search.setAttribute('aria-label',search.placeholder);
    const filter = add(tools,'','select');
    filter.id = 'memoryFilter';
    filter.setAttribute('aria-label',tr('筛选记忆','Filter memories'));
    const active = r=>r.status==='active';
    const pinned = r=>active(r) && r.pinned && r.state==='adopted';
    const timestamp = r=>Date.parse(r.date) || 0;
    const rows = [...data.rows].sort((a,b)=>Number(pinned(b))-Number(pinned(a)) || timestamp(b)-timestamp(a));
    const localDate = new Intl.DateTimeFormat(zh()?'zh-CN':'en',{dateStyle:'medium',timeStyle:'medium'});
    const lesson = r=>['lesson','experience','经验'].includes(r.type.toLowerCase());
    const groups = [
      ['active',tr('当前','Current'),active],
      ['pinned',tr('置顶','Pinned'),pinned],
      ['retired',tr('历史','History'),r=>!active(r)],
      ['all',tr('全部','All'),()=>true]
    ];
    const types = [
      ['all',tr('全部类型','All types'),()=>true],
      ['decision',tr('决策','Decisions'),r=>r.type==='decision'],
      ['lesson',tr('经验','Lessons'),lesson],
      ['superseded',tr('被替代','Superseded'),r=>r.status==='superseded']
    ];
    for (const [key,name] of types) add(filter,name,'option').value=key;
    let group = 'active';
    for (const [key,name,test] of groups) {
      const tab = button(tabs,name+' '+rows.filter(test).length,()=>{
        group = key;
        if (filter.value==='superseded') filter.value='all';
        render();
      });
      tab.dataset.group = key;
    }
    const list = add(body), count = add(body);
    list.className = 'memoryList';
    list.tabIndex = 0;
    count.className = 'memoryCount';
    const shortDate = new Intl.DateTimeFormat(zh()?'zh-CN':'en',{dateStyle:'medium'});
    function render() {
      for (const tab of tabs.children) tab.setAttribute('aria-pressed',String(tab.dataset.group===group));
      const match = groups.find(g=>g[0]===group)[2], type = types[filter.selectedIndex][2];
      const term = search.value.trim().toLowerCase();
      list.replaceChildren();
      list.scrollTop = 0;
      for (const r of rows) {
        if (!match(r) || !type(r) || ![r.text,r.id,r.source].some(v=>v.toLowerCase().includes(term))) continue;
        const section = add(list,'','section');
        section.dataset.memoryId = r.id;
        section.dataset.status = r.status;
        const status = active(r) ? tr('当前记录','Current record') : r.status==='retired' ? tr('历史 · 已废弃','History · Retired') : tr('历史 · 被替代','History · Superseded');
        const kind = lesson(r) ? tr('经验','Lesson') : r.type==='decision' ? tr('决策','Decision') : r.type;
        const top = add(section), tags = add(top,'','strong');
        top.className = 'memoryTop';
        function tag(text,tone) {
          add(tags,text,'span').className = tone;
        }
        tag((lesson(r)?'✦ ':'◆ ')+kind,lesson(r)?'lesson':'decision');
        if (active(r)) {
          const state = {adopted:'已采纳',proposed:'提议',rejected:'已否决',deferred:'暂缓'}[r.state];
          tag((r.state==='adopted'?'✓ ':'• ')+tr(state || r.state,r.state),r.state);
          if (r.pinned) tag(tr('★ 置顶','★ Pinned'),'pin');
          if (r.state!=='adopted') tag(tr('⊘ 不加载','⊘ Excluded from loading'),'excluded');
          else if (r.priority==='required') tag(tr('↑ 必加载优先级','↑ Required priority'),'required');
        } else {
          tag('◷ '+status,'history');
          if (r.pinned) tag(tr('☆ 曾置顶','☆ Previously pinned'),'history');
        }
        const date = Date.parse(r.date);
        const time = add(top,Number.isFinite(date) ? shortDate.format(date) : r.date,'time');
        time.title = time.dateTime = r.date;
        add(section,r.text).className = 'memoryText';
        const detail = add(section);
        detail.hidden = true;
        const toggle = button(top,'',()=>{
          detail.hidden = !detail.hidden;
          updateToggle();
        });
        function updateToggle() {
          toggle.textContent = detail.hidden ? tr('详情 ▾','Details ▾') : tr('收起 ▴','Collapse ▴');
          toggle.setAttribute('aria-expanded',String(!detail.hidden));
        }
        updateToggle();
        add(detail,status+' · '+(Number.isFinite(date) ? localDate.format(date) : r.date));
        add(detail,tr('来源 ','Source ')+r.source,'small').className='memoryMeta';
        add(detail,tr('记忆编号 ','Memory ID ')+r.id,'small').className='memoryMeta';
        if (active(r)) memoryActions(detail,data.project,r);
      }
      count.textContent = tr('匹配 ','Matches ')+list.childElementCount+' / '+data.rows.length+tr(' · 本机只读',' · Local read only');
      if (!list.childElementCount) add(list,rows.length ? tr('没有匹配的记忆，请调整筛选或搜索词。','No matches. Change the filter or search term.') : tr('暂无记忆','No memories yet.'));
    }
    search.oninput = render;
    filter.onchange = ()=>{
      if (filter.value==='superseded') group='retired';
      render();
    };
    render();
  }
  const filters = {};
  async function preferenceRequest(params) {
    if (!live || !drawer.open) throw Error();
    const res = await fetch('/api/preferences',{method:'POST',mode:'same-origin',redirect:'error',
      headers:{'Content-Type':'application/json','X-TriBody-Local':'1'},
      body:JSON.stringify({...params,demo:false})});
    if (!res.ok) throw Object.assign(new Error(),{httpStatus:res.status});
    return res.json();
  }
  function renderPreferences(data,current,nav) {
    const create = button(nav,tr('新增偏好','Add preference'),()=>edit(create,'add'));
    add(body,data.bytes+tr(' 字节 · 仅主控启动时预览前 1200 字节',' bytes · Hub startup previews the first 1200 bytes'));
    if (data.bytes>1200) add(body,tr('已超出预览范围。此处仍可查看和保存全部内容。',
      'Preview limit exceeded. You can still view and save everything here.'),'strong').className='prefWarning';
    if (!data.rows.length) add(body,tr('暂无可编辑条目','No editable entries yet'));
    for (const item of data.rows) {
      const card = add(body,'','section');
      add(card,item.name,'strong').className='prefName';
      add(card,item.text).className='memoryText';
      const actions = row(card);
      const change = button(actions,tr('修改','Edit'),()=>edit(change,'edit',item));
      const remove = button(actions,tr('删除','Delete'),()=>edit(remove,'delete',item));
    }
    const raw = add(body,'','details');
    add(raw,tr('完整原文（只读）','Full Markdown (read only)'),'summary');
    add(raw,data.source).className='memoryText';

    function edit(trigger,action,item) {
      const controls = body.querySelectorAll('button');
      controls.forEach(b=>b.disabled=true);
      const panel = document.createElement('form');
      panel.className='prefEditor';
      panel.autocomplete='off';
      trigger.parentElement.after(panel);
      const deleting = action==='delete';
      function field(label,value='') {
        const input = add(add(panel,label,'label'),'','input');
        input.required=true;
        input.spellcheck=false;
        input.value=value;
        return input;
      }
      if (deleting) add(panel,tr('确定删除这条偏好吗？','Delete this preference?'),'strong');
      const name = !deleting && field(tr('名称','Name'),item?.name);
      const content = !deleting && field(tr('内容（单行）','Content (one line)'),item?.text);
      const message = add(panel);
      message.setAttribute('role','alert');
      const buttons = row(panel);
      const cancel = button(buttons,tr('取消','Cancel'),()=>{
        panel.remove();
        controls.forEach(b=>b.disabled=false);
        trigger.focus();
      });
      const save = add(buttons,deleting ? tr('确认删除','Confirm deletion') : tr('保存','Save'),'button');
      save.type='submit';
      panel.onkeydown=e=>{
        if (e.key==='Escape') { e.preventDefault(); cancel.click(); }
      };
      panel.onsubmit=async e=>{
        e.preventDefault();
        if (!current() || save.disabled) return;
        const params = {action,version:data.version,line:item?.line};
        if (deleting) params.confirm=true;
        else Object.assign(params,{name:name.value,text:content.value});
        for (const el of panel.elements) el.disabled=true;
        message.textContent=tr('保存中…','Saving…');
        try {
          await preferenceRequest(params);
          if (current()) openView('preferences');
        } catch (error) {
          if (!current()) return;
          for (const el of panel.elements) el.disabled=false;
          if (error.httpStatus===409) {
            save.disabled=true;
            message.textContent=tr('文件已变更，未覆盖。请复制修改后取消并刷新。',
              'File changed. Copy your edits, cancel and refresh.');
          } else message.textContent=error.httpStatus===400 ?
            tr('请填写有效的单行名称和内容，名称不能含 ** 或以 * 结尾。','Enter nonblank single lines. Avoid ** or a trailing * in the name.') :
            tr('无法确认保存结果，请刷新核对。','Save unconfirmed. Refresh to check.');
        }
      };
      (name || cancel).focus();
    }
  }
  async function openView(view,id,project,projectName) {
    const n = ++generation;
    hide();
    drawer.classList.toggle('memoryModal',view==='memory');
    body.scrollTop = 0;
    $('superHeading').textContent = names()[view]+(id ? ' · '+id : '');
    body.textContent = live ? tr('读取中…','Loading…') : local();
    if (!drawer.open) {
      drawer.dataset.returnId = id || '';
      drawer.setAttribute('aria-labelledby','superHeading');
      drawer.showModal();
    }
    else $('superClose').focus();
    drawer.scrollTop = 0;
    if (!live) return;
    function overview(parent) {
      button(parent,tr('返回项目概览','Back to projects'),()=>openView('memory')).id='memoryBack';
    }
    if (project) overview(body);
    const current = () => drawer.open && n === generation && live;
    function failed(message) {
      if (!current()) return;
      body.textContent = message;
      if (project) overview(body);
      button(body,tr('重试','Retry'),()=>{ if (current()) openView(view,id,project,projectName); });
    }
    let data;
    try {
      if (view==='preferences') data = await preferenceRequest({action:'read'});
      else data = project ? await query('memory_detail',{project}) : await query(view,{id});
      if (project && data.project!==project) throw Error();
    } catch (error) {
      if (Number.isInteger(error?.httpStatus))
        return failed(tr('读取失败','Request failed')+' (HTTP '+error.httpStatus+')');
      return failed(error instanceof SyntaxError ? tr('响应格式错误','Invalid response') :
        tr('网络连接失败','Network error'));
    }
    if (!current()) return;
    try {
      body.replaceChildren();
      const nav = row(body);
      if (id) button(nav,names().center,()=>openView('center'));
      if (project) overview(nav);
      button(nav,tr('刷新','Refresh'),()=>openView(view,id,project,projectName));
      if (view==='preferences') return renderPreferences(data,current,nav);
      if (project) return renderMemory(data,projectName);
      if (id) return renderReceipt(id,data);
      if (view==='permissions') add(body,tr('只读 · 审批边界 ','Read only · Approval boundaries ')+data.boundaries+tr(' · 以下为决策状态，授权请联系主控。',' · Decisions below. Contact the Hub for approval.'));
      if (view==='permissions') {
        data.rows.sort((a,b)=>Number(b.pending)-Number(a.pending));
        add(body,tr('待决定 ','Pending ')+data.rows.filter(r=>r.pending).length+' / '+data.rows.length+
          tr(' · 顾问咨询 ',' · Consultations ')+data.consults.length,'strong');
        add(body,tr('向主控提供决策编号，核对选项与授权范围后明确确认。','Give the Hub the decision ID and confirm the option and scope after review.'));
        add(body,tr('顾问授权记录仅供核对，主控须复查有效性。','The Hub must recheck recorded advisor authorizations.'));
        for (const c of data.consults) add(body,c.id+' · '+(c.recorded ? tr('已记录授权','Authorization recorded') : tr('无授权记录','No authorization recorded')));
      }
      if (view==='handover') add(body,tr('默认主控 ','Default Hub ')+(data.hub || '—')+(data.pending ? tr(' · 待确认',' · Awaiting confirmation') : ''));
      if (view==='handover') add(body,tr('请由当前主控展示完整交接单，明确确认版本与目标后办理。','Ask the active Hub for the full sheet and confirm the version and target there.'));
      if (view==='center') add(body,tr('以下为台账记录，打开回执核对当前快照。','Recorded status. Open a receipt to check the current snapshot.'));
      if (view==='memory') add(body,tr('本机只读 · 选择项目查看正文和历史。','Local read only · Choose a project to view text and history.'));
      if (!data.rows.length) return add(body,tr('暂无记录','No records'));
      const searchable = view==='center' || view==='handover';
      const rank = r => r.done ? 2 : (view==='handover' ? r.pending : r.review && r.planned && !r.verified) ? 0 : 1;
      let search;
      if (searchable) {
        data.rows.sort((a,b)=>rank(a)-rank(b));
        search = add(body,'','input');
        search.type = 'search';
        search.placeholder = tr('按任务标题或编号筛选','Filter by task title or ID');
        search.setAttribute('aria-label',search.placeholder);
        search.value = filters[view] || '';
      }
      const total = add(body);
      const entries = [];
      for (const r of data.rows) {
        const s = add(body,'','section');
        if (searchable) {
          const title = titles.get(r.id) || '';
          entries.push([s,(r.id+' '+title).toLowerCase()]);
          if (title) add(s,title,'strong');
        }
        if (view==='memory') {
          const key = r.archive || r.name;
          const name = key==='global' ? tr('全局','Global') : r.name;
          s.className = 'memoryProject';
          add(s,name,'strong');
          const link = {linked:tr('已链接','Linked'),missing:tr('目录缺失','Missing'),
            replaced:tr('目录已替换','Replaced'),invalid:tr('链接无效','Invalid link')}[r.link];
          if (r.archive) add(s,r.archive+' · '+link);
          add(s,tr('当前记录 ','Current records ')+r.total+tr(' · 标记置顶 ',' · Marked pinned ')+r.pins+tr(' · 决策 ',' · Decisions ')+r.decisions+tr(' · 历史 ',' · History ')+(r.archived||0));
          button(s,tr('查看详情','View details'),()=>openView('memory',undefined,key,name)).dataset.memoryProject=key;
        }
        if (view==='permissions') add(s,r.id+' · '+(r.pending ? tr('待决定','Pending') : tr('已处理','Resolved'))+tr(' · 选项 ',' · Options ')+r.options);
        if (view==='handover') add(s,[r.id,r.hub || '—',r.done ? tr('已结单','Closed') : r.pending ? tr('待确认','Awaiting confirmation') : tr('无待确认交接','No pending transfer')].join(' · '));
        if (view==='center') button(s,[r.id,r.done ? tr('已结单','Closed') : !r.planned ? tr('无计划','No plan') : r.verified ? tr('曾验证','Verified on record') : r.review ? tr('待核验','To verify') : tr('未验收','Unchecked'),r.count+tr(' 份回执',' receipts')].join(' · '),()=>openView('receipt',r.id));
      }
      if (search) {
        search.oninput = ()=>{
          filters[view] = search.value;
          let count = 0;
          for (const [section,key] of entries) {
            section.hidden = !key.includes(search.value.trim().toLowerCase());
            if (!section.hidden) count++;
          }
          total.textContent = tr('匹配 ','Matches ')+count+' / '+entries.length;
        };
        search.oninput();
      }
    } catch { failed(tr('面板渲染失败','Panel rendering failed')); }
  }
  $('superClose').onclick = ()=>drawer.close();
  drawer.addEventListener('close',()=>{
    if (drawer.open) return;
    drawer.classList.remove('memoryModal');
    generation++;
    filters.center = filters.handover = '';
    hide();
    body.replaceChildren();
    const id = drawer.dataset.returnId;
    if (id) [...$('tasksList').querySelectorAll('[data-receipt]')].find(b=>b.dataset.receipt===id)?.focus({preventScroll:true});
  });
  $('tasksList').addEventListener('click',e=>{
    const b = e.target.closest('[data-receipt]');
    if (b) openView('receipt',b.dataset.receipt);
  });
  function workflow(w, open) {
    if (!w) return '';
    const line = (label, value, clamp=false) => value
      ? `<p${clamp ? ' class="task-description"' : ''}><b>${esc(label)}</b> ${esc(value)}</p>` : '';
    const status = {suggested:tr('建议','Suggested'), confirmed:tr('方向已确认','Direction confirmed'),
      delegated:tr('委托决定','Delegated')}[w.status] || '';
    const result = w.result;
    const issues = Object.entries(w.issues || {}).filter(([,n])=>n>0)
      .map(([key,n])=>[key === 'default' ? tr('一般问题','General issue') : key,n]);
    const paused = issues.filter(([,n])=>n>=3).map(([key])=>key).join(', ');
    const wrap = html => html ? `<div class="workflow-summary">${html}</div>` : '';
    const outcome = line(tr('成果','Result'), result?.entry, !open)
      + line(tr('体验','Try'), (open || result?.entry) && result?.how !== result?.entry && result?.how, !open);
    const alerts = line(tr('下一步','Next'), w.sample
      ? tr('只交小样，','Sample only, ') + (translate(w.pending) || tr('等你决定','then pause'))
      : translate(w.pending) || (w.paused ? tr('等你决定','Awaiting decision') : ''))
      + line(tr('三轮纠错，暂停复盘','Three corrections, pause for review'),paused);
    if (!open) return wrap(outcome + alerts);
    const proposals = Object.entries(w.proposals || {}).map(([side, p]) =>
      line(side+' · '+p.origin, p.original)+line(tr('理由','Reason'),p.reason)).join('');
    const records = `${outcome}${alerts}${line(tr('已验','Checked'),result?.verified)}
      ${line(tr('运行','Run'),result?.run)}${line(tr('原话','Request'),w.request)}
      ${line(status || tr('决定','Decision'),w.decision)}${line(tr('决定所据版本','Decision based on'),w.decided_on)}
      ${line(tr('依据','Basis'),w.basis)}${line(tr('来源','Source'),w.source)}
      ${line(tr('委托范围','Scope'),w.scope)}${proposals}
      ${line(tr('分歧','Trade-off'),w.difference)}${line(tr('建议','Recommendation'),w.recommend)}
      ${line(tr('连续纠错','Corrections'),issues.map(([k,n])=>k+' × '+n).join(' · '))}
    `.trim();
    if (!records && !status) return '';
    const title = [tr('协作记录','Stage notes'), status].filter(Boolean).join(' · ');
    return wrap(records ? `<details class="task-flow" open><summary>${title}</summary>${records}</details>` : title);
  }
  window.Supervision = {sync,fields,badge,receipt,reviewLabel,workflow};
})();
