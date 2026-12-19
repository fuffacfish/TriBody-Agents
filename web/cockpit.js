/* TriBody Web App Cockpit controller:
 * Full-page Three-Body supervision + Web-App Menu-Bar Dropdown + iPad LAN modal + ⌘K palette.
 * Deliberately excludes per-agent direct-chat steering so supervision stays crisp and uncluttered.
 */
(() => {
  'use strict';

  const i18n = window.TriBodyI18n;
  const codexQuota = window.TriBodyCodexQuota;
  const t = k => i18n.t(k);
  const $ = id => document.getElementById(id);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const compact = n => Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 2 }).format(n || 0);
  function formatModelName(raw) {
    if (raw === 'gpt-6.2-sol') return 'Sol 6.2';
    if (raw === 'gpt-6.3-astra') return 'Astra 6.3';
    if (raw === 'deepseek-chat' || raw === 'deepseek-flash' || raw === 'DeepSeek-V4.1-Flash') return 'DeepSeek-V4.1-Flash';
    if (raw === 'deepseek-reasoner' || raw === 'DeepSeek-V4-Pro') return 'DeepSeek-V4-Pro';
    return raw || '';
  }

  let state = null;
  let tokenDays = 7;
  let usageRequest = 0;
  let filterStatus = 'all';
  let filterQuery = '';
  let activeTab = 'overview';
  let pollTimer = 0;
  let stateRequest;
  let hubPending;
  let hubError;
  let hubOnline = null;
  let toastTimer = 0;
  let inspectedTask = null;
  let cmdItems = [];
  let changingCodexSync = false;
  let lanePending = false;
  const hubChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('tribody-hub') : null;

  const savedTheme = localStorage.getItem('tribody-theme');
  if (savedTheme === 'light' || savedTheme === 'dark') {
    document.documentElement.dataset.theme = savedTheme;
  }

  const orbitScene = window.TriBodyOrbit.mount($('orbitMount'), { standalone: false });

  function showToast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      cache: 'no-store',
      headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function formatCountdown(iso) {
    if (!iso) return t('resetUnknown');
    const sec = Math.floor((Date.parse(iso) - Date.now()) / 1000);
    if (!Number.isFinite(sec)) return t('resetUnknown');
    if (sec <= 0) return t('resetDue');
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    if (h >= 24) return `${Math.floor(h / 24)}d ${h % 24}h`;
    return `${h}h ${String(m).padStart(2, '0')}m`;
  }

  function formatAgo(iso) {
    if (!iso) return '—';
    const sec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
    if (!Number.isFinite(sec)) return '—';
    if (sec < 60) return `${sec}s`;
    if (sec < 3600) return `${Math.floor(sec / 60)}m`;
    return `${Math.floor(sec / 3600)}h`;
  }

  function shortBalance(n) {
    if (!n.balance_display) return 'DS';
    const value = n.balance_display.replace(/\.00$/, '').replace(/(\.\d)0$/, '$1');
    return value.length <= 7 ? value : 'DS';
  }

  function svgRing(pct, color, pressure, node) {
    const ds = node?.source === 'deepseek_api';
    const balance = ds && (node.shared_with ? 'API' : !node.key_configured ? (i18n.getLang() === 'zh' ? '未配' : 'Key')
      : node.balance_display ? shortBalance(node) : 'API');
    const hasPct = typeof pct === 'number' && Number.isFinite(pct);
    const val = hasPct ? Math.max(0, Math.min(100, pct)) : 0;
    const offset = 100 - val;
    const label = hasPct ? `${val.toFixed(0)}%` : '—';
    return `
      <div class="ring-box" style="--card-accent:${esc(color)}">
        <svg viewBox="0 0 72 72" aria-hidden="true">
          <circle class="ring-track" cx="36" cy="36" r="30"/>
          <circle class="ring-arc" data-pressure="${esc(pressure)}" cx="36" cy="36" r="30" pathLength="100"
            style="stroke-dashoffset:${offset.toFixed(1)};opacity:${hasPct ? 1 : 0.15}"/>
        </svg>
        <span class="ring-center${ds ? ' ds-value' : ''}">${esc(balance || label)}</span>
      </div>
    `;
  }

  function applyI18nStatic() {
    const lang = i18n.getLang();
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    document.querySelectorAll('[data-i18n]').forEach(el => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll('[data-i18n-ph]').forEach(el => {
      el.placeholder = t(el.dataset.i18nPh);
    });
    document.querySelectorAll('[data-i18n-title]').forEach(el => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll('[data-set-lang]').forEach(b => {
      b.setAttribute('aria-pressed', String(b.dataset.setLang === lang));
    });
    $('moreBtn').setAttribute('aria-label', t('moreTitle'));
    $('cmdDialog').setAttribute('aria-label', t('commandTitle'));
    $('menuBarPopover').setAttribute('aria-label', t('btnMenuBar'));
    if (state) renderAll();
    else {
      renderHub();
      renderStatusBar();
    }
  }

  function renderRouting() {
    const lang = i18n.getLang();
    const routing = state?.routing || {};
    const summary = lang === 'zh' ? (routing.summary_zh || '') : (routing.summary_en || '');
    const tier = routing.tier || 'standard_3track';
    const preview = routing.executor_preview;
    const tierKey = {
      standard_3track: 'routingStandard', adaptive: 'routingAdaptive',
      executor_recovery: 'routingRecovery', advisor_thin_hub: 'routingLean',
      hub_thin: 'routingLean', unknown_conservative: 'routingConservative',
      quota_confirmation: 'routingConfirm',
    }[tier];
    $('controlStrip').dataset.warning = String(
      ['executor_recovery', 'advisor_thin_hub', 'hub_thin', 'quota_confirmation'].includes(tier) ||
      preview?.allowed === false || ['low', 'critical'].includes(preview?.warning));
    $('routingText').textContent = t('routingLine')
      .replace('{tier}', tierKey ? t(tierKey) : tier.replace(/_/g, ' '));
    $('routingDetails').title = summary;
    $('routingPolicy').hidden = false;
    $('routingSummary').textContent = summary;
    const recent = Array.isArray(state?.scheduler_recent) ? state.scheduler_recent : [];
    const latest = recent[0];
    const displayModel = model => formatModelName(model) || (lang === 'zh' ? '未知' : 'unknown');
    const estimate = recent.filter(r => r.run_id === latest.run_id && r.at === latest.at && r.phase === latest.phase && r.model === latest.model)
      .map(r => {
        const label = r.window === '300' ? '5h' : r.window === '10080' ? '7d' : '5h';
        const value = Number.isFinite(r.estimate_pct) ? r.estimate_pct.toFixed(2) + '%' : (lang === 'zh' ? '未知' : 'unknown');
        return [label, value].filter(Boolean).join(' ');
      }).join(' / ');
    $('routingRecent').textContent = latest
      ? t('routingRecent').replace('{complexity}', latest.complexity || '—')
        .replace('{model}', displayModel(latest.model)).replace('{effort}', latest.effort || '—')
        .replace('{estimate}', estimate || '—')
      : t('routingNoHistory');
  }

  function renderSyncSettings() {
    const ag = !state.is_demo && state.antigravity;
    const codex = state.codex_quota;
    const row = $('agySync');
    const toggle = $('agyToggle');
    const codexToggle = $('codexToggle');
    toggle.hidden = !ag || !state.can_configure_antigravity || !!state.read_only_client;
    codexToggle.hidden = !codex?.can_configure || !!state.read_only_client || !!state.is_demo;
    codexToggle.disabled = changingCodexSync;
    codexToggle.textContent = t(codex?.enabled ? 'codexDisable' : 'codexEnable');
    codexToggle.setAttribute('aria-pressed', String(!!codex?.enabled));
    $('agyLabel').hidden = $('agyStatus').hidden = !ag;
    row.hidden = !ag && codexToggle.hidden;
    if (!ag) return;
    toggle.textContent = t(ag.enabled ? 'agyDisable' : 'agyEnable');
    toggle.setAttribute('aria-pressed', String(ag.enabled));
    const message = $('agyStatus');
    message.title = ag.enabled ? '' : t(toggle.hidden ? 'agyLocal' : 'agyIntro');
    if (!ag.enabled) {
      message.textContent = t('syncOff');
      return;
    }
    const quotaKey = {
      ok: 'agyQuotaOk', pending: 'agyQuotaPending', partial: 'agyQuotaPartial',
      missing_cli: 'agyMissing', timeout: 'agyTimeout', cli_error: 'agyCliError',
      invalid_response: 'agyInvalid', unmapped: 'agyUnmapped',
    }[ag.quota_status] || 'agyQuotaUnavailable';
    const activityKey = {
      ok: 'agyActivityOk', pending: 'agyActivityPending', partial: 'agyActivityPartial', unmapped: 'agyUnmapped',
    }[ag.activity_status] || 'agyActivityUnavailable';
    const parts = [ag.quota_status === 'cached' ? (i18n.getLang() === 'zh' ? '查询失败，沿用缓存' : 'Cached after refresh failure') : t(quotaKey)];
    if (activityKey !== quotaKey) parts.push(t(activityKey));
    if (ag.unattributed > 0) parts.push(t('agyUnattributed').replace('{n}', ag.unattributed));
    message.textContent = parts.join(' · ');
  }

  const hubErrors = {
    hub_local_only: 'hubLocalOnly',
    read_only_lan_supervision: 'hubLocalOnly',
    hub_invalid_host: 'hubInvalidHost',
    hub_invalid_origin: 'hubInvalidOrigin',
    hub_demo_mode: 'hubDemoMode',
    hub_not_configured: 'hubNotConfigured',
    hub_invalid_provider: 'hubInvalidProvider',
    hub_request_header: 'hubRequestHeader',
    hub_save_failed: 'hubSaveFailed',
  };

  let executorPending = false, executorError = false;
  function renderExecutor() {
    const group = $('execButtons');
    if (!group) return;
    const zh = i18n.getLang() === 'zh';
    const mode = state?.executor_mode;
    const pick = state?.routing?.executor_preview;
    $('execTitle').textContent = zh ? '执行星' : 'Executor';
    for (const button of group.querySelectorAll('[data-exec]')) {
      button.disabled = executorPending || !hubOnline || !state?.can_switch_hub || !mode;
      button.setAttribute('aria-pressed', String(button.dataset.exec === mode));
      if (button.dataset.exec === 'Auto') button.textContent = zh ? '自动选择' : 'Auto';
    }
    const provider = pick?.provider || '—';
    const shared = provider === state?.hub_provider;
    const note = $('execNote');
    note.title = mode ? t('execHelp') : '';
    note.textContent = executorError ? t('hubSwitchFailed') : !mode ? t('execWaiting') :
      mode === 'DeepSeek' ? (!state.deepseek_balance?.dsh_found ? t('dsMissing') :
        !state.deepseek_balance.key_configured ? t('dsKey') : !pick?.allowed ? t('dsEmpty') : t('dsMetered')) :
      [t('execNormal').replace('{provider}', provider), shared && t('execShared'),
       !pick?.allowed && t('execConfirm'), pick?.allowed && pick.warning === 'low' && t('execLow')]
        .filter(Boolean).join(' · ');
  }
  $('execButtons')?.addEventListener('click', async event => {
    const provider = event.target.closest('[data-exec]')?.dataset.exec;
    if (!provider || executorPending || !state?.can_switch_hub || provider === state.executor_mode) return;
    executorPending = true;
    executorError = false;
    renderExecutor();
    try {
      await api('/api/executor', {method:'POST', headers:{'Content-Type':'application/json','X-TriBody-Local':'1'},
        body:JSON.stringify({provider}), mode:'same-origin', referrerPolicy:'same-origin', redirect:'error', signal:AbortSignal.timeout(8000)});
      hubChannel?.postMessage('changed');
    } catch { executorError = true; }
    finally { executorPending = false; await refresh(); renderExecutor(); }
  });

  const laneLabels = {auto: 'laneAuto', quick: 'laneQuick', task: 'laneTask', release: 'laneRelease'};
  function syncSummary() {
    if (hubOnline === false) return t('statusOffline');
    if (state.is_demo) return t('orbitDemo');
    const ag = state.antigravity;
    const codex = state.codex_quota;
    const checks = [];
    if (ag?.enabled) checks.push(ag.quota_status, ag.activity_status);
    if (codex?.enabled) checks.push(codex.status);
    if (!checks.length) return t('syncDisabled');
    const mark = checks.some(status => !['ok', 'pending'].includes(status)) ? '!'
      : checks.includes('pending') ? '…' : '✓';
    return `${t('syncLabel')} ${mark}`;
  }

  function renderLane() {
    const picker = $('lanePicker');
    const current = state?.lane || 'auto';
    const stats = state?.lane_stats;
    const lane = t('laneLabel').replace('{lane}', t(laneLabels[current] || laneLabels.auto));
    $('routingLane').textContent = current === 'auto' ? `${lane} · ${t('laneAutoHelp')}` : lane;
    if (state) {
      const roles = state.config?.roles || {};
      const hub = state.hub_provider || roles.hub?.provider || '—';
      const provider = state.executor_provider || state.routing?.executor_preview?.provider || roles.executor?.provider || '—';
      const executor = state.executor_mode === 'Auto' ? `${t('laneAuto')}(→${provider})` : state.executor_mode || provider;
      $('controlSummary').textContent = [`${t('hubLabel')} ${hub}`, `${t('execShort')} ${executor}`, lane, syncSummary()].join(' · ');
    }
    const warning = $('laneWarning');
    warning.hidden = !(stats?.quick_ratio_pct > 60);
    if (!warning.hidden) {
      warning.textContent = t('laneWarning').replace('{pct}', stats.quick_ratio_pct);
      warning.title = t('laneWarningHelp');
    }
    picker.setAttribute('aria-busy', String(lanePending));
    for (const button of picker.querySelectorAll('[data-lane]')) {
      const key = laneLabels[button.dataset.lane];
      button.textContent = t(key);
      button.title = t(key + 'Help');
      button.disabled = lanePending || !hubOnline || !state?.can_switch_lane;
      button.setAttribute('aria-pressed', String(button.dataset.lane === current));
    }
  }

  async function switchLane(lane) {
    if (lanePending || !hubOnline || !state?.can_switch_lane) return;
    if (lane === state.lane) return;
    lanePending = true;
    renderLane();
    try {
      const result = await api('/api/lane', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-TriBody-Local': '1'},
        body: JSON.stringify({lane}),
        mode: 'same-origin',
        referrerPolicy: 'same-origin',
        redirect: 'error',
        signal: AbortSignal.timeout(8000),
      });
      state = {...state, lane: result.lane};
      hubChannel?.postMessage('changed');
    } catch {
      showToast(t('laneSwitchFailed'));
    } finally {
      lanePending = false;
      renderLane();
      void refresh();
    }
  }

  function supportsHub(provider) {
    return provider !== 'DeepSeek' || state?.hub_providers?.includes(provider) === true;
  }

  function renderHub() {
    renderExecutor();
    renderLane();
    const group = $('hubButtons');
    const provider = state?.hub_provider || state?.config?.roles?.hub?.provider;
    const allowed = hubOnline === true && state?.can_switch_hub === true;
    const reason = hubOnline === false ? 'hubOffline' : !state ? 'hubConnecting'
      : !allowed ? hubErrors[state.hub_switch_reason] || 'hubOldBackend' : null;
    group.setAttribute('aria-busy', String(!!hubPending));
    for (const button of group.querySelectorAll('[data-hub-provider]')) {
      const supported = supportsHub(button.dataset.hubProvider);
      button.disabled = !!hubPending || !allowed || !supported;
      if (button.dataset.hubProvider === 'DeepSeek') {
        button.title = t(allowed && !supported ? 'hubOldBackend' : 'hubDeepSeekHelp');
      }
      button.setAttribute('aria-pressed', String(button.dataset.hubProvider === provider));
    }
    const note = $('hubNote');
    const entryKey = provider === 'DeepSeek' ? 'hubDeepSeek' : provider === 'Codex' ? 'hubCodex' : 'hubGemini';
    const key = hubPending ? 'hubSwitching' : reason || hubError || entryKey;
    note.title = key === entryKey ? t(entryKey + 'Help') : '';
    const message = t(key).replace('{provider}', hubPending || '');
    if (note.textContent !== message) note.textContent = message;
    note.dataset.error = String(!hubPending && !!(hubError || (reason && reason !== 'hubConnecting')));
    const localLink = $('hubLocalLink');
    const needsLocalPage = key === 'hubInvalidOrigin' || key === 'hubInvalidHost';
    localLink.hidden = !needsLocalPage || !state?.hub_local_url;
    if (!localLink.hidden) localLink.href = state.hub_local_url;
  }

  async function switchHub(provider) {
    if (!supportsHub(provider) || hubPending || !hubOnline || state?.can_switch_hub !== true || state.hub_provider === provider) return;
    clearTimeout(pollTimer);
    stateRequest?.abort();
    stateRequest = null;
    hubPending = provider;
    hubError = null;
    renderHub();
    try {
      const result = await api('/api/hub', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-TriBody-Local': '1'},
        body: JSON.stringify({provider}),
        mode: 'same-origin',
        referrerPolicy: 'same-origin',
        redirect: 'error',
        signal: AbortSignal.timeout(8000),
      });
      state = {...state, hub_provider: result.provider};
      hubChannel?.postMessage('changed');
    } catch (error) {
      hubError = error.name === 'TimeoutError' ? 'hubTimeout' : hubErrors[error.message] || 'hubSwitchFailed';
    } finally {
      hubPending = null;
      renderHub();
      void refresh();
    }
  }
  let balancePending = false;
  function renderQuotas() {
    const nodes = state?.orbit?.nodes || [];
    const lang = i18n.getLang();
    const ro = !!state?.read_only_client;
    const auto = state.antigravity?.enabled && !state.is_demo ? { ...state.antigravity.roles } : {};
    if (state.codex_quota?.enabled || ['Gemini', 'DeepSeek'].includes(state.executor_provider)) auto.executor = 'managed';
    if (['Codex', 'DeepSeek'].includes(state.hub_provider)) auto.hub = 'managed';
    const roleSelect = $('quotaForm').elements.namedItem('role');
    for (const option of roleSelect.options) option.disabled = !!auto[option.value];
    if (!roleSelect.value || auto[roleSelect.value]) {
      roleSelect.value = Array.from(roleSelect.options).find(o => !o.disabled)?.value || '';
    }
    $('popoverCalibrate').hidden = ro || !roleSelect.value;
    $('quotaForm').querySelector('button[type=submit]').disabled = $('popoverCalibrate').hidden;
    const focusedAction = document.activeElement?.dataset.codexAction;
    $('quotaGrid').innerHTML = nodes.map(n => {
      const codex = n.provider === 'Codex' && !n.shared_with ? state.codex_quota : null;
      const agy = n.source === 'agy_usage';
      const activity = i18n.activityLabel(n);
      const count = n.active_session_count ?? i18n.sessionCount(n);
      const sessions = t('quotaSessions').replace('{n}', count);
      const shared = n.shared_with === 'hub' ? 'quotaSharedHub' : 'quotaSharedExecutor';
      const ds = n.source === 'deepseek_api';
      const amount = ds && (n.shared_with ? t('dsShared') : !n.key_configured ? t('dsKey') : n.balance_display ||
        t(n.balance_status === 'auth_required' ? 'dsAuth' : n.balance_status === 'pending' ? 'dsPending' : 'dsFailed'));
      const footer = ds ? [n.shared_with ? t('dsShared') : n.id === 'hub' ? 'Harness' : 'DSH'] : n.shared_with ? [t('quotaShared'), t(shared)] :
        [agy ? 'agy' : n.provider, activity, n.activity === 'running' ? count : activity ? '' : sessions];
      const syncAt = n.synced_at || codex?.last_success_at;
      const synced = codexQuota.beijingTime(syncAt);
      const syncLabel = synced ? t('quotaAgo').replace('{time}', formatAgo(syncAt)) : t('quotaSyncUnknown');
      const syncTitle = synced ? `${t('codexSyncAt')} · ${t('codexBeijing')} ${synced}` : '';
      const busy = changingCodexSync || codex?.refreshing;
      const statusKey = {
        pending: 'codexChecking', stale: 'codexStale', partial: 'codexPartial',
        missing_cli: 'codexMissing', timeout: 'codexTimeout', auth_required: 'codexAuth',
        network_error: 'codexNetwork', invalid_response: 'codexInvalid',
        cached: 'quotaCached', unavailable: 'codexUnavailable',
      }[codex?.status];
      const syncStatus = busy ? t('codexChecking') : statusKey ? t(statusKey) : '';
      const refreshTitle = [syncTitle, syncStatus].filter(Boolean).join(' · ');
      let action = '';
      if (ds) {
        if (!n.shared_with && state.deepseek_balance?.can_configure && !ro) {
          action = `<button type="button" class="ghost" data-ds-refresh ${balancePending ? 'disabled' : ''}>${t('codexRefresh')}</button>`;
        }
      } else if (codex?.enabled && codex.can_configure && !ro) {
        action = `<button type="button" class="ghost" data-codex-action="refresh" title="${esc(refreshTitle)}" ${busy ? 'disabled' : ''}>${t('codexRefresh')}</button>`;
      } else if (!auto[n.id] && !n.shared_with && !ro) {
        action = `<button type="button" class="ghost" data-edit-quota="${esc(n.id)}">${t('calibrateBtn')}</button>`;
      }

      const burn = typeof n.burn_rate_pct_per_h === 'number' ? `−${n.burn_rate_pct_per_h.toFixed(1)}%/h` : '—';
      const reset = codexQuota.beijingTime(n.resets_at);
      const resetTitle = reset ? `${t('codexBeijing')} ${reset}` : t('resetUnknown');
      const pKey = { normal: 'pressureNormal', warning: 'pressureWarning', critical: 'pressureCritical' }[n.pressure] || 'pressureUnknown';
      return `
        <article class="quota-card" style="--card-accent:${esc(n.color)}">
          <div class="quota-head">
            <div class="quota-name">
              <span class="role-orb"></span>
              <strong>${esc(n.name)}</strong>
              <small>${esc(n.provider || (lang === 'zh' ? n.role_zh : n.role_en))}</small>
            </div>
            <span class="pressure-tag" data-pressure="${esc(n.pressure)}">${ds ? 'API' : t(pKey)}</span>
          </div>
          <div class="quota-ring-layout">
            ${svgRing(n.remaining_pct, n.color, n.pressure, n)}
            <div class="quota-details">
              ${ds ? `<div class="quota-stats ds-details">
                <div>${t('dsBalance')}<b title="${esc(amount)}">${esc(amount)}</b></div>
                <div>${t('dsBilling')}<b>${t('dsMetered')}</b></div>
              </div>` : codexQuota.rows(n) || `<div class="quota-stats">
                <div>${t(agy ? 'agyWindow' : 'burnRate')}<b>${agy ? esc(i18n.quotaWindow(n)) : burn}</b></div>
                <div title="${esc(resetTitle)}">${t('quotaResetAt')}<b>${esc(codexQuota.countdown(n.resets_at) || '—')}</b></div>
              </div>`}
            </div>
          </div>
          <div class="quota-foot">
            <span title="${esc(refreshTitle || syncTitle)}">${esc(footer.filter(Boolean).join(' · '))}</span>
            <div class="quota-foot-actions">
              <small class="quota-sync" title="${esc(syncTitle || syncStatus)}">${esc(syncLabel)}</small>
              ${action}
            </div>
          </div>
        </article>
      `;
    }).join('');
    if (focusedAction === 'refresh') {
      $('quotaGrid').querySelector(`[data-codex-action="${focusedAction}"]:not(:disabled)`)?.focus({preventScroll: true});
    }
  }

  function renderMenuBarPopover() {
    const nodes = state?.orbit?.nodes || [];
    const pending = (state?.decisions || []).filter(d => d.status === 'pending');
    const running = (state?.tasks || []).filter(tk => tk.status === 'in_progress' || tk.status === 'review');
    const ro = !!state?.read_only_client;
    const badge = $('pendingDecisionBadge');
    badge.hidden = pending.length === 0;
    badge.textContent = t('decisionCount').replace('{n}', pending.length);
    badge.title = t('popoverPending').replace('{n}', pending.length);

    // Compact 3-dot pill in the topbar
    $('menuBarSummary').innerHTML = nodes.map(n => {
      const pct = n.source === 'deepseek_api' ? esc(n.shared_with ? 'API' : shortBalance(n)) : typeof n.remaining_pct === 'number' ? `${Math.round(n.remaining_pct)}%` : '—';
      return `<span class="menubar-mini-dot"><i style="background:${esc(n.color)}"></i>${pct}</span>`;
    }).join('');

    // Popover header
    $('popoverStatus').textContent = pending.length
      ? t('popoverPending').replace('{n}', pending.length)
      : running.length
        ? t('popoverRunning').replace('{n}', running.length)
        : t('popoverReady');
    $('popoverUpdated').textContent = state?.server_time
      ? new Date(state.server_time).toLocaleTimeString(i18n.getLang() === 'zh' ? 'zh-CN' : 'en-GB', { hour: '2-digit', minute: '2-digit' })
      : '';

    // 3 mini SVG rings
    $('popoverRings').innerHTML = nodes.map(n => {
      const burn = typeof n.burn_rate_pct_per_h === 'number' ? `−${n.burn_rate_pct_per_h.toFixed(1)}%/h` : formatCountdown(n.resets_at);
      return `
        <div class="popover-ring-item">
          ${svgRing(n.remaining_pct, n.color, n.pressure, n)}
          <strong>${esc(n.name)}</strong>
          ${n.source === 'deepseek_api' ? `<small>DeepSeek · ${t(n.shared_with ? 'dsShared' : 'dsBalance')}</small>` : codexQuota.hasWindows(n) ? codexQuota.compact(n) : `
            <small>${esc(i18n.activityLabel(n) || burn)}</small>
            ${i18n.quotaPool(n) ? `<small>${esc(i18n.quotaPool(n))}</small>` : ''}
          `}
        </div>
      `;
    }).join('');

    // Top pending decision inside popover
    const decEl = $('popoverDecision');
    if (pending.length) {
      const top = pending[0];
      decEl.hidden = false;
      decEl.innerHTML = `
        <p style="margin:0 0 8px;font-size:12px;font-weight:600">${esc(top.question)}</p>
        <div class="decision-options">
          ${(top.options || []).slice(0, 3).map(opt => `
            <button type="button" ${ro || state.is_demo ? 'disabled' : ''} data-resolve-decision="${esc(top.decision_id)}" data-choice="${esc(opt)}" style="font-size:11px;padding:4px 8px">${esc(opt)}</button>
          `).join('')}
        </div>
      `;
    } else {
      decEl.hidden = true;
    }

    $('popoverTasks').innerHTML = running.length
      ? running.slice(0, 5).map(tk => `
          <button type="button" class="popover-task-row" data-inspect-task="${esc(tk.task_id)}">
            <span class="popover-task-title">${esc(tk.title)}</span>
            ${taskBadge(tk)}
          </button>`).join('')
      : `<p class="empty-note" style="margin:0">${t('popoverNoTasks')}</p>`;
  }

  function renderDecisions() {
    const list = (state?.decisions || []).filter(d => d.status === 'pending');
    const ro = !!state?.read_only_client;
    $('decisionsPanel').dataset.pending = String(list.length > 0);
    $('decisionsHeader').hidden = !list.length;
    if (!list.length) {
      $('decisionsList').innerHTML = `<span class="decision-empty">${t('decisionsEmpty')}</span>`;
      return;
    }
    $('decisionsList').innerHTML = list.map(d => `
      <div class="decision-card">
        <p>${esc(d.question)}</p>
        <div class="decision-options">
          ${(d.options || []).map(opt => {
            const isRec = opt === d.recommended;
            return `<button type="button" ${ro || state.is_demo ? 'disabled' : ''} class="${isRec ? 'rec' : ''}" data-resolve-decision="${esc(d.decision_id)}" data-choice="${esc(opt)}">${esc(opt)}${isRec ? ` · ${t('recommended')}` : ''}</button>`;
          }).join('')}
        </div>
      </div>
    `).join('');
  }

  const isHistory = task => ['done', 'archived'].includes(task.status);

  function archiveInfo(task) {
    const record = task.archive;
    if (task.status !== 'archived' || !record) return '';
    return `<p class="task-description"><strong>${t('archiveReason')}</strong> · ${esc(record.reason)}</p>
      <button type="button" data-inspect-task="${esc(record.successor)}">${t('successor')} ${esc(record.successor)}</button>`;
  }

  function renderFilters() {
    const tasks = state?.tasks || [];
    const counts = {
      all: tasks.filter(task => !isHistory(task)).length,
      in_progress: tasks.filter(x => x.status === 'in_progress').length,
      review: tasks.filter(x => x.status === 'review').length,
      done: tasks.filter(x => x.status === 'done').length,
    };
    const statusSpecs = [
      ['all', `${t('filterAll')} ${counts.all}`],
      ['in_progress', `${t('filterRunning')} ${counts.in_progress}`],
      ['review', `${t('filterReview')} ${counts.review}`],
      ['blocked', `${t('statusBlocked')} ${tasks.filter(x => x.status === 'blocked').length}`],
      ['done', `${t('filterDone')} ${counts.done}`],
      ['archived', `${t('statusArchived')} ${tasks.filter(x => x.status === 'archived').length}`],
    ];
    const filters = $('statusFilters');
    statusSpecs.forEach(([value, label], i) => {
      const button = filters.children[i] || filters.appendChild(document.createElement('button'));
      button.type = 'button';
      button.dataset.statusChip = value;
      button.setAttribute('aria-pressed', String(filterStatus === value));
      button.textContent = label;
    });
  }

  function elapsedSeconds(start, end) {
    const seconds = Math.floor((end - Date.parse(start)) / 1000);
    return Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
  }

  function duration(seconds) {
    if (seconds === null) return '—';
    const hours = Math.floor(seconds / 3600);
    return `${hours ? hours + 'h ' : ''}${Math.floor(seconds / 60) % 60}m ${seconds % 60}s`;
  }

  function taskBadge(task) {
    if (stoppedReview(task)) return `<span class="badge" data-status="blocked">${t('statusBlocked')}</span>`;
    const running = task.status === 'in_progress';
    const key = { in_progress: 'taskRunning', review: 'statusReview', done: 'statusDone', blocked: 'statusBlocked', archived: 'statusArchived' }[task.status];
    const label = key ? t(key) : task.status;
    const prefix = t(running ? 'taskElapsed' : task.status === 'done' ? 'taskTotal' : 'taskDuration');
    const seconds = elapsedSeconds(task.created_at, running ? Date.now() : Date.parse(task.updated_at));
    const timer = running ? `data-start="${esc(task.created_at)}"` : '';
    return `<span class="badge" data-status="${esc(task.status)}" data-slow="${running && seconds > 300}">
      ${esc(label)} · ${prefix} <time ${timer}>${duration(seconds)}</time></span>`;
  }

  setInterval(() => {
    if (document.hidden) return;
    const now = Date.now();
    document.querySelectorAll('time[data-start]').forEach(el => {
      const seconds = elapsedSeconds(el.dataset.start, now);
      el.textContent = duration(seconds);
      el.parentElement.dataset.slow = String(seconds > 300);
    });
  }, 1000);

  let taskPage = 1;
  const pageSize = 10;

  function stoppedReview(task) {
    return task.review_failure && !task.active_run_id && ['in_progress', 'blocked'].includes(task.status)
      && ['failed', 'timeout', 'interrupted'].includes(task.run_result);
  }

  function taskDescription(task) {
    if (stoppedReview(task)) return t('reviewStopped');
    if (state?.task_details_hidden) {
      return i18n.getLang() === 'zh' ? '摘要模式下已隐藏任务名称和说明' : 'Task title and description hidden in summary mode';
    }
    for (const source of [task.local_description, task.notes]) {
      const first = String(source || '').trim().split(/(?<=[。！？])|(?<=[.!?])\s+|[\r\n]/, 1)[0];
      if (!first || first === task.title?.trim()) continue;
      if (/^(?:任务)?(?:已完成|已结单|已关闭|执行中|进行中|待验收|已阻塞|done|completed|closed|in progress)[。.!！]?$/i.test(first)) continue;
      if (['noteDone','noteReview','noteBlocked','notePlan','noteIntake','noteRunning','noteUnknown'].some(key => first === t(key))) continue;
      return first;
    }
    return '';
  }

  function renderTasks() {
    const roles = state?.config?.roles || {};
    const q = filterQuery.trim().toLowerCase();
    const ro = !!state?.read_only_client;
    const tasks = (state?.tasks || []).filter(task => {
      if (filterStatus === 'history' && !isHistory(task)) return false;
      if (!['all', 'history'].includes(filterStatus) && task.status !== filterStatus) return false;
      if (['@hub', '@executor', '@advisor'].includes(q)) return q === `@${task.owner}`;
      if (q && ![task.title, task.project, task.notes, task.local_description, task.task_id,
        task.archive?.reason, task.archive?.successor].join(' ').toLowerCase().includes(q)) return false;
      return true;
    });
    const home = !q && filterStatus === 'all';
    const history = filterStatus === 'history';
    const all = state?.tasks || [];
    const done = all.filter(task => task.status === 'done');
    const historical = all.filter(isHistory).length;
    const current = all.length - historical;
    const newest = (a, b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0);
    const recent = home ? done.sort(newest).slice(0, 3) : [];
    const results = home ? tasks.filter(task => !isHistory(task)) : tasks.sort(newest);
    const pages = home ? 1 : Math.max(1, Math.ceil(results.length / pageSize));
    taskPage = Math.max(1, Math.min(taskPage, pages));
    const start = (taskPage - 1) * pageSize;
    $('taskCount').textContent = String(results.length);
    $('taskCurrent').textContent = `${t('taskCurrent')} ${current}`;
    $('taskHistory').textContent = `${t('taskHistory')} ${historical}`;
    $('taskCurrent').setAttribute('aria-pressed', String(home));
    $('taskHistory').setAttribute('aria-pressed', String(history));
    $('taskPager').hidden = pages <= 1;
    $('taskPage').textContent = `${taskPage} / ${pages}`;
    $('taskPrev').disabled = taskPage === 1;
    $('taskNext').disabled = taskPage === pages;
    $('recentDone').hidden = !recent.length;
    $('recentDone').querySelector('summary').textContent = `${t('taskRecent')} ${recent.length}`;

    const list = $('tasksList');
    const focused = list.contains(document.activeElement) ? document.activeElement : null;
    const scroll = list.scrollTop;
    const row = focused?.closest('article');
    const action =
      ['receipt', 'inspect-task', 'task-rework', 'next'].map(key => `[data-${key}]`)
        .find(selector => focused?.matches(selector));
    const cards = items => items.map(task => {
      const rInfo = roles[task.owner] || {};
      const color = rInfo.color || '#22d3ee';
      const handedOver = !ro && !state.is_demo && task.handover_confirmed === true;
      const reviewed = Boolean(task.review_progress?.attempts);
      const canMutate = !ro && !state.is_demo && !handedOver && !reviewed && !isHistory(task) && !stoppedReview(task);
      const flow = state.task_details_hidden ? null : task.workflow;
      const summary = flow?.result?.entry ? '' : taskDescription(task);
      const canClose = task.status === 'review' && task.receipt_verified === true && !task.active_run_id;
      return `
        <article class="task-row" data-task-id="${esc(task.task_id)}" style="--task-color:${esc(color)}">
          <div class="task-top">
            <div class="task-title-wrap">
              <span class="task-dot"></span>
              <span class="task-title">${esc(task.title)}</span>
            </div>
            ${taskBadge(task)}
          </div>
          ${summary ? `<p class="task-notes task-description">${esc(summary)}</p>` : ''}
          ${window.Supervision.workflow(flow)}
          ${!summary && stoppedReview(task) ? `<p class="task-notes">${t('reviewStopped')}</p>` : ''}
          ${handedOver ? `<p class="task-notes">${t('handedOver')}</p>` : ''}
          ${canMutate && task.status === 'review' && !canClose ? `<p class="task-notes">${t('needsReceipt')}</p>` : ''}
          <div class="task-actions">
            ${verifiedLabel(task)}
            <button type="button" data-inspect-task="${esc(task.task_id)}">${t('inspectBtn')}</button>
            ${task.status === 'archived' ? '' : window.Supervision.receipt(task.task_id)}
            ${canMutate && task.status !== 'review' ? `<button type="button" data-task-status="${esc(task.task_id)}" data-next="review">${t('markReview')}</button>` : ''}
            ${canMutate ? `<button type="button" data-task-rework="${esc(task.task_id)}">${t('markRework')}</button>` : ''}
            ${canMutate && canClose ? `<button type="button" data-task-status="${esc(task.task_id)}" data-next="done">${t('markDone')}</button>` : ''}
          </div>
        </article>
      `;
    }).join('');
    const empty = home ? 'currentEmpty' : history && !q ? 'historyEmpty' : 'tasksEmpty';
    $('taskRows').innerHTML = cards(home ? results : results.slice(start, start + pageSize))
      || `<p class="empty-note">${t(empty)}</p>`;
    $('recentRows').innerHTML = cards(recent);
    if (row && action) {
      const target = [...list.querySelectorAll('article')].find(el => el.dataset.taskId === row.dataset.taskId);
      const selector = focused.dataset.inspectTask ? `[data-inspect-task="${CSS.escape(focused.dataset.inspectTask)}"]`
        : focused.dataset.next ? `[data-next="${focused.dataset.next}"]` : action;
      target?.querySelector(selector)?.focus({preventScroll: true});
    }
    list.scrollTop = scroll;
  }

  function verifiedLabel(task) {
    return task.receipt_verified === true
      ? `<span class="badge" data-status="done">${i18n.getLang() === 'zh' ? '验收通过' : 'Acceptance passed'}</span>` : '';
  }

  function openTaskDetail(taskId) {
    const stageLabel = s => ({
      intake: t('stageIntake'),
      plan: t('stagePlan'),
      execute: t('stageExecute'),
      review: t('stageReview'),
      done: t('stageDone'),
    }[s] || s || '');
    const task = (state?.tasks || []).find(x => x.task_id === taskId);
    if (!task) return;
    inspectedTask = task;
    const roles = state?.config?.roles || {};
    $('detailHeading').textContent = `${task.task_id} · ${task.title}`;
    const evHtml = (task.events || []).length
      ? `<ul class="feed-list">${task.events.slice().reverse().map(ev => `<li><div class="feed-meta"><span>${esc((ev.at || '').slice(11, 19))}</span></div><p>${esc(ev.detail)}</p></li>`).join('')}</ul>`
      : '<p class="empty-note">—</p>';
    const notes = String(task.notes || '').trim();
    const extra = task.local_description || '';
    const description = extra || notes || taskDescription(task);
    $('taskDetailBody').innerHTML = `
      <div class="task-meta" style="margin-bottom:10px">
        <span>${esc(roles[task.owner]?.name || task.owner)}</span>
        <span>${esc(task.project)}</span>
        ${task.track ? `<span>${esc(task.track)}</span>` : ''}
        ${window.Supervision.badge(task.acceptance_plan)}
        ${task.review_progress ? `<span>${esc(window.Supervision.reviewLabel(task.review_progress))}</span>` : ''}
        <span>${esc(stoppedReview(task) ? t('stageReview') : stageLabel(task.stage))}</span>
        <span>${formatAgo(task.updated_at)}</span>
        ${task.rework_count ? `<span>R${task.rework_count}</span>` : ''}
        ${verifiedLabel(task)}
        ${taskBadge(task)}
      </div>
      ${description ? `<p class="task-description">${esc(description)}</p>` : ''}
      ${task.review_progress?.attempts && !task.handover_confirmed && !isHistory(task) ? `<p class="task-notes">${t('reviewControl')}</p>` : ''}
      ${state.task_details_hidden ? '' : window.Supervision.workflow(task.workflow, true)}
      ${archiveInfo(task)}
      ${extra && notes && extra !== notes ? `<p class="task-description">${esc(notes)}</p>` : ''}
      <h3 style="font-size:12px;color:var(--ink-3);margin:0 0 8px">${t('detailEvents')}</h3>
      ${evHtml}
    `;
    $('taskDetailDialog').showModal();
  }

  function dispatchSummary(ev, roles) {
    const raw = (ev.summary || '').replace(/\s+/g, ' ').trim();
    const run = raw.match(/^\[(RUN-[a-z0-9]+)\]\s*/i);
    let brief = run ? raw.slice(run[0].length) : raw;
    const provider = ev.kind === 'dispatch' && brief.match(/^(codex|gemini|deepseek)\s*·\s*/i);
    if (provider) brief = brief.slice(provider[0].length);
    const boilerplate = '你是独立执行会话。直接完成下方任务并报告结果，禁止再次派单或启动子代理。';
    brief = brief.replace(/\[TriBody\s+Executor\]\s*(.*)/ig, (_, body) => {
      if (boilerplate.startsWith(body)) return '';
      return body.startsWith(boilerplate) ? body.slice(boilerplate.length) : body;
    }).trim();
    if (!brief && ev.task_id) {
      const task = state?.tasks?.find(task => task.task_id === ev.task_id);
      brief = task?.title?.startsWith('[TriBody Executor]') ? '' : (task?.title || '');
    }
    const target = provider ? {codex: 'Codex', gemini: 'Gemini', deepseek: 'DeepSeek'}[provider[1].toLowerCase()]
      : roles[ev.target]?.name || ev.target;
    const kindKey = { dispatch: 'routeDispatch', receipt: 'routeReceipt', consult: 'routeConsult' }[ev.kind];
    return [run?.[1], [kindKey ? t(kindKey) : ev.kind, target].filter(Boolean).join(' → '), brief]
      .filter(Boolean).join(' · ');
  }

  let dispatchMarkup;
  function renderFeeds() {
    const roles = state?.config?.roles || {};
    const dispatches = state?.dispatches || [];
    const html = dispatches.length
      ? dispatches.slice(0, 10).map(ev => `
          <li>
            <details data-event-id="${esc(ev.event_id)}">
              <summary><span>${esc(dispatchSummary(ev, roles))}</span></summary>
              <div class="feed-meta">
                <span>${esc(roles[ev.source]?.name || ev.source)} → ${esc(roles[ev.target]?.name || ev.target)} · ${esc(ev.kind)}</span>
                <span>${esc((ev.at || '').slice(11, 19))}</span>
              </div>
              <p class="dispatch-original">${esc(ev.summary)}</p>
            </details>
          </li>
        `).join('')
      : `<li class="empty-note">${t('dispatchesEmpty')}</li>`;
    if (html !== dispatchMarkup) {
      const feed = $('dispatchesFeed');
      const expanded = new Set(Array.from(feed.querySelectorAll('details[open]'), el => el.dataset.eventId));
      const focused = feed.contains(document.activeElement) ? document.activeElement.closest('details')?.dataset.eventId : undefined;
      feed.innerHTML = dispatchMarkup = html;
      for (const detail of feed.querySelectorAll('details')) {
        detail.open = expanded.has(detail.dataset.eventId);
        if (detail.dataset.eventId === focused) detail.querySelector('summary').focus({ preventScroll: true });
      }
    }

    const gates = state?.gates || [];
    $('gatesBudget').textContent = t('gatesBudget').replace('{used}', state.gate_count ?? gates.length);
    $('gatesFeed').innerHTML = gates.length
      ? gates.map(g => `
          <li>
            <div class="feed-meta">
              <span>${esc(g.gate)}</span>
              <span>${esc((g.at || '').slice(11, 19))}</span>
            </div>
            <p>${esc(g.reason || g.event_id)}</p>
          </li>
        `).join('')
      : `<li class="empty-note">${t('gatesEmpty')}</li>`;
  }

  let roleSignature;
  function renderRoleCustomizer() {
    const roles = state?.config?.roles || {};
    const form = $('rolesForm');
    const locked = !!state.config?.hub_switch;
    const disabled = state.read_only_client || state.is_demo;
    $('saveRolesBtn').disabled = !!disabled;
    // Keep unsaved edits through polling and language changes.
    const signature = JSON.stringify([roles, locked, disabled, i18n.getLang()]);
    if (roleSignature === signature) return;
    const draft = form.dataset.dirty ? new FormData(form) : null;
    roleSignature = signature;
    form.innerHTML = ['hub', 'executor', 'advisor'].map(id => {
      const r = roles[id] || {};
      const field = (key, label, type = 'text') => {
        const name = `${id}_${key}`;
        const value = draft?.get(name) ?? r[key] ?? '';
        return `<label>${t(label)}<input type="${type}" name="${name}" value="${esc(value)}" ${disabled ? 'disabled' : ''}></label>`;
      };
      return `
        <div class="role-edit-card">
          <div class="quota-name">
            <span class="role-orb" style="background:${esc(r.color || '#3B82F6')}"></span>
            <strong>${id.toUpperCase()}</strong>
          </div>
          ${field('name', 'fieldName')}
          ${field('role_zh', 'roleZh')}
          ${field('role_en', 'roleEn')}
          ${field('color', 'roleColor', 'color')}
          ${locked && id !== 'advisor' ? '' : field('provider', 'fieldProvider') + field('model', 'fieldModel')}
        </div>
      `;
    }).join('');
  }

  function renderStatusBar() {
    const pill = $('menuBarBtn');
    const demoBtn = $('demoToggle');
    const isDemo = !!state?.is_demo;
    const ro = !!state?.read_only_client;
    const mode = hubOnline === false ? 'offline' : !state ? 'connecting' : isDemo ? 'demo' : 'live';
    const status = t({offline: 'statusOffline', connecting: 'statusConnecting', demo: 'statusDemo', live: 'statusLive'}[mode]);
    pill.dataset.mode = mode;
    pill.title = `${status} · ${t('btnMenuBar')} (M)`;
    pill.setAttribute('aria-label', pill.title);
    $('readOnlyPill').hidden = !ro;
    $('newTaskBtn').hidden = ro;
    demoBtn.disabled = ro;
    demoBtn.setAttribute('aria-pressed', String(isDemo));
    demoBtn.textContent = isDemo ? t('btnDemoOn') : t('btnDemoOff');
  }

  function renderAll() {
    renderHub();
    renderStatusBar();
    renderRouting();
    renderSyncSettings();
    renderQuotas();
    renderMenuBarPopover();
    renderDecisions();
    renderFilters();
    window.Supervision.sync(state);
    renderTasks();
    renderFeeds();
    renderRoleCustomizer();
    orbitScene.update(state?.orbit, state);
    positionOpenPopovers();
  }

  function renderUsageActivity(data) {
    const activity = data.activity;
    const number = new Intl.NumberFormat(i18n.getLang());
    for (const [id, value] of Object.entries({
      usageTotal: data.totals?.total,
      usageDispatches: activity?.dispatches,
      usageQuickFixes: activity?.quick_fixes,
      usageConsults: activity?.consults,
    })) {
      $(id).textContent = Number.isFinite(value) ? number.format(value) : '—';
    }

    const runs = activity?.recent_runs || [];
    $('usageRecent').hidden = !activity;
    $('usageRunsEmpty').hidden = runs.length > 0;
    $('usageTableWrap').hidden = runs.length === 0;
    const results = {
      done_unverified: 'statusReview', done: 'statusDone', verified: 'statusDone',
      failed: 'usageFailed', timeout: 'usageTimeout', verification_failed: 'usageVerificationFailed',
    };
    $('usageRuns').innerHTML = runs.map(run => {
      const isDeepSeek = run.provider === 'DeepSeek' || /^deepseek/i.test(run.model || '');
      let quota = '';
      if (isDeepSeek) {
        const cost = Number(run.cost_amount);
        if (run.cost_amount != null && run.cost_amount !== '' && Number.isFinite(cost) && cost >= 0) {
          const sym = run.currency === 'CNY' ? '¥' : run.currency === 'USD' ? '$' : `${run.currency || ''} `;
          quota = cost > 0 ? `-${sym}${cost.toFixed(2)}` : `<${sym}0.01`;
        }
      } else {
        const windows = [['300', '5h'], ['10080', '7d']].filter(([key]) => Number.isFinite(run.windows?.[key]));
        quota = windows.map(([key, label]) => `${label} ${number.format(run.windows[key])}%`).join(' · ');
      }
      const tokens = Number.isFinite(run.tokens) && run.tokens > 0 ? `${compact(run.tokens)} tok` : '';
      const model = [formatModelName(run.model || run.provider), run.effort].filter(Boolean).join(' · ');
      return `<tr>
        <td>${esc(run.run_id || '—')}</td>
        <td>${esc(model || '—')}</td>
        <td>${esc(quota)}</td>
        <td>${esc(tokens)}</td>
        <td>${esc(results[run.result] ? t(results[run.result]) : run.result || '—')}</td>
      </tr>`;
    }).join('');
  }

  async function loadTokens() {
    const request = ++usageRequest;
    try {
      const data = await api(`/api/tokens?days=${tokenDays}`);
      if (request !== usageRequest) return;
      renderUsageActivity(data);
      const hasData = (data.series || []).length > 0 && (data.totals?.total || 0) > 0;
      const unmetered = !data.is_demo && !data.totals?.hub;
      $('hubMeterNote').hidden = !unmetered;
      $('usageEmpty').hidden = hasData;
      $('usageCharts').hidden = !hasData;
      if (!hasData) return;

      const companyIds = ['gemini', 'deepseek', 'gpt', 'claude'];
      const companyColors = {
        gemini: '#3B82F6',
        deepseek: '#8B5CF6',
        gpt: '#10A37F',
        claude: '#D97757',
        unknown: '#9CA3AF',
      };
      const companyNames = {
        gemini: t('companyGemini'),
        deepseek: t('companyDeepseek'),
        gpt: t('companyGpt'),
        claude: t('companyClaude'),
        unknown: t('companyUnknown'),
      };
      const rawCompanies = data.companies || {};
      const companies = {};
      for (const id of [...companyIds, 'unknown']) {
        const value = rawCompanies[id];
        companies[id] = Number.isFinite(value) && value > 0 ? value : 0;
      }
      const total = Number.isFinite(data.totals?.total)
        ? data.totals.total
        : Object.values(companies).reduce((sum, value) => sum + value, 0);
      const share = id => total ? (companies[id] || 0) / total : 0;
      const legendIds = companies.unknown > 0 ? [...companyIds, 'unknown'] : companyIds;
      const drawn = [...companyIds, 'unknown'].filter(id => companies[id] > 0);
      let offset = 0;
      const arcs = drawn.map(id => {
        const pct = share(id) * 100;
        const arc = `<circle cx="100" cy="100" r="80" pathLength="100" fill="none" stroke="${esc(companyColors[id])}"
          stroke-width="18" stroke-dasharray="${pct} ${100 - pct}" stroke-dashoffset="${-offset}" transform="rotate(-90 100 100)"/>`;
        offset += pct;
        return arc;
      }).join('');

      $('donutWrap').innerHTML = `
        <h3>${t('usageShare')}</h3>
        <svg viewBox="0 0 200 200" width="200" height="200">
          ${arcs}
          <text x="100" y="96" class="sum">${compact(total)}</text>
          <text x="100" y="118" class="sub">${data.days}d ${t('totalLabel')}</text>
        </svg>
        <div class="legend-list">
          ${legendIds.map(id => `
            <div class="legend-row">
              <span><i style="background:${esc(companyColors[id])}"></i>${esc(companyNames[id])}</span>
              <b>${compact(companies[id])} (${(share(id) * 100).toFixed(1)}%)</b>
            </div>
          `).join('')}
        </div>
      `;

      const series = data.series || [];
      const w = Math.max(480, series.length * 36 + 60);
      const left = 48;
      const step = (w - left - 12) / Math.max(1, series.length);
      const maxVal = Math.max(1, ...series.map(r => r.total || 0));
      const grid = [0, 0.5, 1].map(f => `<path d="M ${left} ${190 - f * 170} H ${w - 10}"/><text x="4" y="${194 - f * 170}">${compact(maxVal * f)}</text>`).join('');
      const stackIds = [...companyIds, 'unknown'];
      const bars = series.map((r, idx) => {
        const x = left + (idx + 0.5) * step;
        const bw = Math.min(26, step * 0.58);
        const rowCompanies = r.companies || {};
        let y = 190;
        const segs = stackIds.map(id => {
          const value = Number.isFinite(rowCompanies[id]) && rowCompanies[id] > 0 ? rowCompanies[id] : 0;
          const h = 170 * value / maxVal;
          y -= h;
          return h > 0.5 ? `<rect x="${(x - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, h - 1).toFixed(1)}" rx="2" fill="${esc(companyColors[id])}"/>` : '';
        }).join('');
        return `<g>${segs}<text x="${x.toFixed(1)}" y="208" text-anchor="middle">${esc(r.label)}</text></g>`;
      }).join('');

      $('barsWrap').innerHTML = `
        <h3>${t('usageDaily')}</h3>
        <svg viewBox="0 0 ${w} 220" width="100%" height="220">
          <g class="grid">${grid}</g>
          ${bars}
        </svg>
      `;
    } catch {}
  }

  async function openLanModal() {
    $('lanBody').innerHTML = `<p class="empty-note">${t('statusConnecting')}</p>`;
    $('lanDialog').showModal();
    try {
      const info = await api('/api/remote-info');
      if (!info.lan_enabled) {
        $('lanBody').innerHTML = `
          <p style="font-size:13px;margin:8px 0">${t('lanLocalOnly')}</p>
          <code class="code-snippet">bash scripts/start.sh --lan --read-only-lan</code>
          <p class="empty-note">${t('lanFirewall')}</p>
          <code class="code-snippet">scripts\\start.cmd -Lan -ReadOnlyLan -Open</code>
        `;
        return;
      }
      const rows = [
        ...info.urls.map(u => ({ label: 'Cockpit', url: u })),
        ...info.orbit_urls.map(u => ({ label: '3D Orbit', url: u })),
      ];
      $('lanBody').innerHTML = `
        <p style="font-size:13px;margin:8px 0">${t('lanActiveNote')}</p>
        <p class="empty-note">${t('lanFirewall')}</p>
        ${rows.map(r => `
          <div class="lan-url-row">
            <span><strong>${r.label}</strong> · ${esc(r.url)}</span>
            <button type="button" data-copy-text="${esc(r.url)}">${t('lanCopy')}</button>
          </div>
        `).join('')}
        <p class="empty-note" style="margin-top:10px">${info.read_only_lan ? t('lanReadOnlyOn') : t('lanReadOnlyOff')}</p>
      `;
    } catch (e) {
      $('lanBody').innerHTML = `<p class="empty-note">${esc(e.message)}</p>`;
    }
  }

  function renderCmdResults() {
    const raw = $('cmdQuery').value.trim().toLowerCase();
    const isAction = raw.startsWith('>');
    const needle = (isAction ? raw.slice(1) : raw).trim();
    const actions = [
      [`> ${t('btnMenuBar')} (M)`, () => toggleMenuBar()],
      ...($('demoToggle').disabled ? [] : [[`> ${t('toggleMode')} (D)`, () => $('demoToggle').click()]]),
      [`> ${t('btnTheme')} (T)`, () => $('themeBtn').click()],
      [`> ${t('btnLan')}`, () => openLanModal()],
      [`> ${t('popoverOpenFull')}`, () => window.open('/orbit', '_blank')],
      ...($('popoverCalibrate').hidden ? [] : [[`> ${t('modalQuota')}`, () => $('quotaDialog').showModal()]]),
      ...($('newTaskBtn').hidden ? [] : [[`> ${t('btnNewTask')} (N)`, () => $('newTaskDialog').showModal()]]),
    ];
    const tasks = (state?.tasks || []).map(tk => [`${tk.task_id} · ${tk.title}`, () => openTaskDetail(tk.task_id)]);
    const pool = isAction ? actions : [...tasks, ...actions];
    cmdItems = pool.filter(([label]) => !needle || label.toLowerCase().includes(needle)).slice(0, 12);
    $('cmdResults').innerHTML = cmdItems.length
      ? cmdItems.map(([label], idx) => `<button type="button" data-cmd-idx="${idx}">${esc(label)}</button>`).join('')
      : `<p class="empty-note">${t('cmdNoMatch')}</p>`;
  }

  function positionPopover(triggerEl, popoverEl) {
    const triggerRect = triggerEl.getBoundingClientRect();
    const width = Math.min(408, window.innerWidth - 24);
    const left = Math.max(12, Math.min(triggerRect.right - width, window.innerWidth - width - 12));
    const top = Math.max(0, Math.min(triggerRect.bottom + 8, window.innerHeight - 120));
    Object.assign(popoverEl.style, {
      position: 'fixed', width: `${width}px`, left: `${left}px`, top: `${top}px`,
      maxHeight: `min(calc(100vh - 80px), ${window.innerHeight - top - 12}px)`,
    });
  }

  const popovers = [[$('menuBarBtn'), $('menuBarPopover')], [$('moreBtn'), $('moreMenu')]];
  function positionOpenPopovers() {
    for (const [trigger, popover] of popovers) {
      if (!popover.hidden) positionPopover(trigger, popover);
    }
  }

  function setPopover(active) {
    for (const [trigger, popover] of popovers) {
      popover.hidden = trigger !== active;
      trigger.setAttribute('aria-expanded', String(!popover.hidden));
    }
    positionOpenPopovers();
  }

  function toggleMenuBar(force = $('menuBarPopover').hidden) {
    setPopover(force ? $('menuBarBtn') : null);
  }

  async function refresh() {
    clearTimeout(pollTimer);
    if (document.hidden || hubPending) return;
    stateRequest?.abort();
    const request = new AbortController();
    stateRequest = request;
    const deadline = setTimeout(() => request.abort(), 8000);
    let receivedState = false;
    try {
      const next = await api(`/api/state?lang=${encodeURIComponent(i18n.getLang())}`, {signal: request.signal});
      if (stateRequest !== request) return;
      state = {...next, tasks: (next.tasks || []).map(task =>
        stoppedReview(task) ? {...task, status: 'blocked'} : task)};
      hubOnline = true;
      receivedState = true;
      renderAll();
      if (activeTab === 'usage') loadTokens();
    } catch {
      if (stateRequest !== request) return;
      if (!receivedState) {
        hubOnline = false;
        renderHub();
      }
      renderStatusBar();
      orbitScene.offline();
    } finally {
      clearTimeout(deadline);
      if (stateRequest === request) {
        stateRequest = null;
        if (!document.hidden) pollTimer = setTimeout(refresh, state?.antigravity?.enabled ? 2000 : 5000);
      }
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearTimeout(pollTimer);
    } else {
      refresh();
    }
  });

  // Event bindings
  $('hubButtons').addEventListener('click', event => {
    const button = event.target.closest('[data-hub-provider]');
    if (button) void switchHub(button.dataset.hubProvider);
  });
  $('lanePicker').addEventListener('click', event => {
    const button = event.target.closest('[data-lane]');
    if (button) void switchLane(button.dataset.lane);
  });
  hubChannel?.addEventListener('message', () => void refresh());
  window.addEventListener('resize', positionOpenPopovers);
  for (const [trigger, popover] of popovers) {
    trigger.onclick = () => setPopover(popover.hidden ? trigger : null);
  }
  document.addEventListener('click', e => {
    if (!e.target.closest('.menubar-wrap, .more-menu') || e.target.closest('#moreMenu button')) setPopover(null);
  });
  $('pendingDecisionBadge').onclick = () => {
    document.querySelector('[data-tab="overview"]').click();
    $('decisionsPanel').scrollIntoView({behavior: 'smooth', block: 'center'});
  };
  $('popoverRefresh').onclick = () => refresh();
  $('popoverCalibrate').onclick = () => { toggleMenuBar(false); $('quotaDialog').showModal(); };

  $('lanBtn').onclick = openLanModal;
  $('cmdBtn').onclick = () => { $('cmdQuery').value = ''; renderCmdResults(); $('cmdDialog').showModal(); $('cmdQuery').focus(); };
  $('cmdQuery').oninput = renderCmdResults;
  $('cmdResults').onclick = e => {
    const b = e.target.closest('[data-cmd-idx]');
    if (!b) return;
    $('cmdDialog').close();
    cmdItems[Number(b.dataset.cmdIdx)]?.[1]?.();
  };

  document.querySelectorAll('[data-set-lang]').forEach(btn => { btn.onclick = () => { i18n.setLang(btn.dataset.setLang); refresh(); }; });
  window.addEventListener('tribody-lang', applyI18nStatic);

  $('themeBtn').onclick = () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    localStorage.setItem('tribody-theme', next);
  };
  $('agyToggle').onclick = async () => {
    const toggle = $('agyToggle');
    if (!state?.can_configure_antigravity || state.is_demo || state.read_only_client || toggle.disabled) return;
    toggle.disabled = true;
    try {
      await api('/api/antigravity', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-TriBody-Local': '1' },
        body: JSON.stringify({ enabled: !state.antigravity.enabled }),
      });
      await refresh();
    } catch {
      showToast(t('agyError'));
    } finally {
      toggle.disabled = false;
    }
  };

  async function updateCodexSync(toggle) {
    if (changingCodexSync || !state?.codex_quota?.can_configure) return;
    changingCodexSync = true;
    renderQuotas();
    renderSyncSettings();
    try {
      await api(toggle ? '/api/codex-quota' : '/api/codex-quota/refresh', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-TriBody-Local': '1'},
        body: JSON.stringify(toggle ? {enabled: !state.codex_quota.enabled} : {}),
      });
    } catch {
      showToast(t('codexActionError'));
    } finally {
      changingCodexSync = false;
      renderSyncSettings();
      await refresh();
    }
  }
  $('codexToggle').onclick = () => updateCodexSync(true);
  $('quotaGrid').addEventListener('click', async event => {
    if (event.target.closest('[data-ds-refresh]') && !balancePending) {
      balancePending = true;
      renderQuotas();
      try {
        await api('/api/deepseek-balance/refresh', {
          method: 'POST', headers: {'Content-Type': 'application/json', 'X-TriBody-Local': '1'},
          body: '{}', redirect: 'error', mode: 'same-origin',
        });
      } catch { showToast(t('dsFailed')); }
      finally { balancePending = false; await refresh(); }
      return;
    }
    const button = event.target.closest('[data-codex-action="refresh"]');
    if (button && !button.disabled) void updateCodexSync(false);
  });
  $('demoToggle').onclick = async () => {
    try {
      await api('/api/demo/toggle', { method: 'POST', body: JSON.stringify({ enabled: !state?.is_demo }) });
      await refresh();
    } catch (e) { showToast(e.message); }
  };

  document.querySelectorAll('[data-tab]').forEach(btn => {
    btn.onclick = () => {
      activeTab = btn.dataset.tab;
      document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tab === activeTab)));
      ['overview', 'usage', 'setup'].forEach(name => { $(`tab-${name}`).hidden = name !== activeTab; });
      if (activeTab === 'usage') loadTokens();
    };
  });
  $('routingDetails').onclick = () => {
    document.querySelector('[data-tab="setup"]').click();
    if (!$('routingPolicy').hidden) $('routingHeading').focus();
  };

  $('usageRangeGroup').onclick = e => {
    const b = e.target.closest('[data-days]');
    if (!b) return;
    tokenDays = Number(b.dataset.days);
    $('usageRangeGroup').querySelectorAll('[data-days]').forEach(el => el.setAttribute('aria-pressed', String(el === b)));
    loadTokens();
  };

  function showTasks(status, query, page = 1) {
    filterStatus = status;
    filterQuery = query;
    if ($('taskSearch').value !== query) $('taskSearch').value = query;
    taskPage = page;
    $('tasksList').scrollTop = 0;
    renderFilters();
    renderTasks();
  }

  $('taskCurrent').onclick = () => showTasks('all', '');
  $('taskHistory').onclick = () => showTasks('history', '');
  $('taskPrev').onclick = () => showTasks(filterStatus, filterQuery, taskPage - 1);
  $('taskNext').onclick = () => showTasks(filterStatus, filterQuery, taskPage + 1);
  $('statusFilters').onclick = e => {
    const b = e.target.closest('[data-status-chip]');
    if (b) showTasks(b.dataset.statusChip, filterQuery);
  };
  window.addEventListener('tribody-filter-role', e => {
    showTasks('all', e.detail ? `@${e.detail}` : '');
    $('taskSearch').focus();
  });
  $('taskSearch').oninput = e => showTasks(filterStatus, e.target.value);

  document.addEventListener('click', async e => {
    const copyBtn = e.target.closest('[data-copy-text]');
    if (copyBtn) {
      try { await navigator.clipboard.writeText(copyBtn.dataset.copyText); showToast(t('copied')); } catch {}
      return;
    }
    const inspectBtn = e.target.closest('[data-inspect-task]');
    if (inspectBtn) {
      toggleMenuBar(false);
      openTaskDetail(inspectBtn.dataset.inspectTask);
      return;
    }
    const decBtn = e.target.closest('[data-resolve-decision]');
    if (decBtn && !state?.is_demo && !state?.read_only_client) {
      await api('/api/decisions/resolve', { method: 'POST', body: JSON.stringify({ decision_id: decBtn.dataset.resolveDecision, chosen: decBtn.dataset.choice }) });
      await refresh();
      return;
    }
    const stBtn = e.target.closest('[data-task-status]');
    const rwBtn = e.target.closest('[data-task-rework]');
    if ((stBtn || rwBtn) && !state?.is_demo && !state?.read_only_client) {
      const id = stBtn ? stBtn.dataset.taskStatus : rwBtn.dataset.taskRework;
      const task = state.tasks.find(item => item.task_id === id);
      if (task?.review_progress?.attempts) {
        showToast(t('reviewControl'));
        return;
      }
      if (!task || task.handover_confirmed) {
        showToast(t(task ? 'handedOver' : 'taskUpdateFailed'));
        return;
      }
      const change = stBtn ? { status: stBtn.dataset.next }
        : { status: 'in_progress' };
      try {
        await api('/api/tasks/update', { method: 'POST',
          body: JSON.stringify({ task_id: id, expected_version: task.version, ...change }) });
      } catch (error) {
        showToast(t(error.message === 'handover_requires_client_and_version' ? 'handedOver' : 'taskUpdateFailed'));
      }
      await refresh();
      return;
    }
    const editQ = e.target.closest('[data-edit-quota]');
    if (editQ) {
      $('quotaForm').elements.namedItem('role').value = editQ.dataset.editQuota;
      $('quotaDialog').showModal();
    }
  });

  $('copyBriefBtn').onclick = async () => {
    if (!inspectedTask) return;
    const text = `[${inspectedTask.task_id}] ${inspectedTask.title}\nProject: ${inspectedTask.project} | Owner: ${inspectedTask.owner} | Stage: ${inspectedTask.stage}\n${inspectedTask.notes || ''}`;
    try { await navigator.clipboard.writeText(text); showToast(t('copied')); } catch {}
  };

  $('newTaskBtn').onclick = () => $('newTaskDialog').showModal();
  document.querySelectorAll('[data-close-modal]').forEach(btn => { btn.onclick = () => btn.closest('dialog').close(); });

  $('newTaskForm').onsubmit = async e => {
    e.preventDefault();
    if (state?.is_demo || state?.read_only_client) return;
    await api('/api/tasks', { method: 'POST', body: JSON.stringify(window.Supervision.fields()) });
    e.target.reset();
    $('newTaskDialog').close();
    await refresh();
  };

  $('quotaForm').onsubmit = async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const resetLocal = fd.get('resets_at');
    const payload = {
      role: fd.get('role'),
      remaining_pct: Number(fd.get('remaining_pct')),
      burn_rate_pct_per_h: fd.get('burn_rate_pct_per_h') ? Number(fd.get('burn_rate_pct_per_h')) : null,
      window_label: fd.get('window_label') || '5h window',
      resets_at: resetLocal ? new Date(String(resetLocal)).toISOString() : null,
      source: 'manual',
    };
    if (state?.is_demo) await api('/api/demo/toggle', { method: 'POST', body: JSON.stringify({ enabled: false }) });
    await api('/api/quotas', { method: 'POST', body: JSON.stringify(payload) });
    $('quotaDialog').close();
    await refresh();
  };

  $('rolesForm').oninput = e => {
    e.currentTarget.dataset.dirty = '1';
    if (e.target.type === 'color') {
      e.target.closest('.role-edit-card').querySelector('.role-orb').style.background = e.target.value;
    }
  };
  $('rolesForm').onsubmit = async e => {
    e.preventDefault();
    if (!state || state.read_only_client || state.is_demo) return;
    const form = $('rolesForm');
    const fd = new FormData(form);
    const roles = {};
    for (const id of ['hub', 'executor', 'advisor']) {
      roles[id] = {};
      for (const field of ['name', 'role_zh', 'role_en', 'color', 'provider', 'model']) {
        const key = `${id}_${field}`;
        if (fd.has(key)) roles[id][field] = fd.get(key).trim() || (field === 'name' ? id : '');
      }
    }
    try {
      await api('/api/config', { method: 'POST', body: JSON.stringify({ roles }) });
      delete form.dataset.dirty;
      roleSignature = null;
      showToast(t('saved'));
      await refresh();
    } catch (error) { showToast(error.message); }
  };

  // Keyboard shortcuts
  document.addEventListener('keydown', e => {
    if (e.isComposing) return;
    const key = e.key.toLowerCase();
    if ((e.metaKey || e.ctrlKey) && key === 'k') {
      e.preventDefault();
      if (e.repeat) return;
      if ($('cmdDialog').open) $('cmdDialog').close();
      else $('cmdBtn').click();
      return;
    }
    if (key === 'escape') {
      const open = popovers.find(([, popover]) => !popover.hidden);
      setPopover(null);
      open?.[0].focus();
      return;
    }
    if (document.querySelector('dialog[open]') || e.target.closest('input,textarea,select')) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (key === 'm') { e.preventDefault(); toggleMenuBar(); }
    else if (key === '1') document.querySelector('[data-tab="overview"]').click();
    else if (key === '2') document.querySelector('[data-tab="usage"]').click();
    else if (key === '3') document.querySelector('[data-tab="setup"]').click();
    else if (key === 'r') refresh();
    else if (key === 't') $('themeBtn').click();
    else if (key === 'd' && !$('demoToggle').disabled) $('demoToggle').click();
    else if (key === 'n' && !$('newTaskBtn').hidden) $('newTaskBtn').click();
    else if (key === '/') { e.preventDefault(); document.querySelector('[data-tab="overview"]').click(); $('taskSearch').focus(); }
    else if (e.key === '?') $('helpDialog').showModal();
  });

  applyI18nStatic();
  refresh();
})();
