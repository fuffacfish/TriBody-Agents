/* Shared quota-window presentation for the Cockpit, Orbit and Mini Widget. */
(() => {
  'use strict';
  const i18n = window.TriBodyI18n;
  const t = key => i18n.t(key);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));

  function beijingTime(iso) {
    const ms = Date.parse(iso);
    if (!Number.isFinite(ms)) return '';
    return new Intl.DateTimeFormat(i18n.getLang() === 'zh' ? 'zh-CN' : 'en-GB', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: 'short', day: 'numeric',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    }).format(ms);
  }

  function countdown(iso) {
    const ms = Date.parse(iso);
    if (!Number.isFinite(ms)) return '';
    if (ms <= Date.now()) return t('resetDue');
    const minutes = Math.ceil((ms - Date.now()) / 60000);
    const hours = Math.floor(minutes / 60);
    return hours >= 24
      ? `${Math.floor(hours / 24)}d ${hours % 24}h`
      : hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
  }

  const windowLabels = [['300', '5h'], ['10080', '7d']];
  const hasWindows = node => windowLabels.some(([key]) => node.quota_windows?.[key]);

  function windows(node) {
    return windowLabels
      .filter(([key]) => node.quota_windows?.[key])
      .map(([key, label]) => {
        const row = node.quota_windows[key];
        const pct = Number.isFinite(row.remaining_pct) ? row.remaining_pct : null;
        const codex = node.source === 'codex_app_server';
        const pressure = pct === null ? 'unknown' :
          (codex ? pct < 20 : pct <= 15) ? 'critical' :
          pct <= (codex ? 50 : 30) ? 'warning' : 'normal';
        const time = beijingTime(row.resets_at);
        const remaining = countdown(row.resets_at);
        const title = time ? `${t('quotaResetAt')} · ${t('codexBeijing')} ${time}` : t('resetUnknown');
        const percent = pct === null ? '—' : `${pct}%`;
        return {label, pct, percent, remaining, pressure, title};
      });
  }

  function rows(node) {
    const limits = windows(node);
    if (!limits.length) return '';
    return `<div class="codex-windows">${limits.map(row => {
      const cycle = t(row.label === '5h' ? 'quotaCycle5h' : 'quotaCycle7d');
      const reset = row.remaining && row.remaining !== t('resetDue')
        ? t('quotaResetCountdown').replace('{time}', row.remaining)
        : row.remaining || t('resetUnknown');
      const accessible = row.pct === null ? '' :
        `role="progressbar" aria-label="${esc(cycle)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${row.pct}"`;
      return `<div class="codex-window" data-pressure="${row.pressure}" title="${esc(row.title)}">
        <div class="codex-window-head"><span>${esc(cycle)}</span><span>${esc(reset)}</span></div>
        <div class="codex-window-meter">
          <div class="codex-window-track" ${accessible}>
            <span style="width:${row.pct ?? 0}%"></span>
          </div>
          <strong>${esc(row.percent)}</strong>
        </div>
      </div>`;
    }).join('')}</div>`;
  }

  function compact(node) {
    return windows(node).map(row => `<small title="${esc(row.title)}">${esc(row.label)} · ${esc(row.percent)}</small>`).join('')
      || `<small>${t('unknown')}</small>`;
  }

  window.TriBodyCodexQuota = {beijingTime, countdown, hasWindows, rows, compact};
})();
