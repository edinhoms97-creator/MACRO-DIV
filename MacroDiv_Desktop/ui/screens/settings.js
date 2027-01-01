/* Settings, cookies/session and support screen. No publishing rules live here. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, formatDate, status, toast } = UI;
  const refresh = (...args) => UI.refresh(...args);
  const on = (id, event, fn) => { const element = $(id); if (element) element.addEventListener(event, fn); };
  // Pagamento 100% fora do app: o botao apenas abre o WhatsApp de atendimento.
  const WA_URL = 'https://wa.link/oreg15';

  async function saveSettings() {
    try {
      const delayMin = Number($('range-min-interval').value), delayMax = Number($('range-max-interval').value);
      if (delayMin > delayMax) throw new Error('O intervalo mínimo não pode ser maior que o máximo.');
      const result = unwrap(await invoke('save_settings', {
        delay_min: delayMin, delay_max: delayMax,
        include_media: $('pref-include-media').checked, background: $('pref-run-background').checked,
        cdp_url: $('conn-cdp-url').value, cdp_port: Number($('conn-cdp-port').value),
        profile_dir: $('conn-profile-dir').value, chrome_path: $('conn-chrome-exe').value,
      }));
      state.settings = result.settings;
      $('range-min-interval').value = result.settings.delay_min; $('range-max-interval').value = result.settings.delay_max;
      $('toggle-include-attachments').checked = result.settings.include_media !== false;
      $('pref-include-media').checked = $('toggle-include-attachments').checked;
      UI.screens.publish.syncIntervalLabels(); UI.screens.publish.updateCdpCommand();
      status('settingsStatus', 'Configurações salvas.', 'success');
    } catch (error) { status('settingsStatus', error.message, 'error'); }
  }

  async function resetData() {
    try {
      const uncertain = (state.queue?.items || []).some(item => item.status === 'incerto' || item.status === 'running');
      if (!window.confirm('Limpar somente dados temporários e a fila? Perfil, CDP/URL/porta, executável, cookies e preferências serão preservados.')) return;
      if (uncertain && !window.confirm('A fila contém resultados incertos. Confirme a remoção desses resultados?')) return;
      clearTimeout(UI.timers.save);
      const wasDirty = state.dirty;
      const result = unwrap(await invoke('reset_data', true, uncertain, uncertain));
      if (result.draft) {
        state.draft = result.draft;
        state.selected.clear();
      }
      $('textarea-manual-links').value = ''; state.dirty = wasDirty;
      await refresh(false); UI.screens.publish.updateSelectedSummary();
      if (wasDirty) UI.screens.publish.scheduleSave();
      status('settingsStatus', 'Dados temporários limpos; configuração, cookies, logs e texto editado foram preservados.', 'success');
      toast('Limpeza concluída sem alterar a conexão nem o texto editado.', 'success'); return result;
    } catch (error) { status('settingsStatus', error.message, 'error'); toast(error.message, 'error'); }
  }

  function readCookieFile(event) {
    const file = event.target.files[0]; if (!file) return;
    const reader = new FileReader();
    reader.onload = () => { $('textarea-cookies-json').value = String(reader.result || ''); status('cookieStatus', `Arquivo ${file.name} carregado. Revise e clique em Aplicar / Salvar.`); };
    reader.onerror = () => status('cookieStatus', 'Não foi possível ler o arquivo JSON.', 'error');
    reader.readAsText(file);
  }
  async function saveCookiePayload(apply) {
    try {
      const raw = $('textarea-cookies-json').value;
      if (!raw.trim()) throw new Error('Cole ou carregue um JSON de cookies. Use [] apenas se quiser limpar a lista salva.');
      const result = unwrap(await invoke(apply ? 'apply_cookies' : 'save_cookies', raw));
      const message = apply
        ? (result.applied ? `${result.count} cookie(s) aplicados ao Chromium. Recarregue o Facebook.` : 'Cookies salvos. Conecte o Chromium para aplicá-los.')
        : `${result.summary.count} cookie(s) salvos.`;
      status('cookieStatus', message, 'success'); toast(message, 'success'); await refreshCookies();
    } catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  async function refreshCookies() {
    try {
      const result = unwrap(await invoke('get_cookies'));
      state.cookieItems = result.cookies || []; state.cookies = result.summary || { count: 0, session: 0, domains: [] };
      renderCookieSummary(state.cookies, state.cookieItems);
    } catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  function cookieExpiration(cookie) {
    if (cookie.session) return 'Sessão';
    const value = cookie.expires ?? cookie.expirationDate ?? cookie.expiration_date;
    if (value == null || value === '') return 'Sessão';
    if (typeof value === 'number' || /^\d+(\.\d+)?$/.test(String(value))) {
      const number = Number(value); if (Number.isFinite(number) && number > 0) return formatDate(new Date(number < 100000000000 ? number * 1000 : number));
    }
    return formatDate(value);
  }
  function renderCookieSummary(summary, items = state.cookieItems || []) {
    summary = summary || { count: 0, session: 0, domains: [] };
    $('chip-cookies-count').textContent = `${summary.count || 0} cookies`;
    $('cookie-session-count').textContent = `${summary.session || 0} de sessão`;
    $('cookie-domains').textContent = (summary.domains || []).join(', ') || 'nenhum domínio';
    const tbody = $('tbody-cookies'); if (!tbody) return;
    tbody.replaceChildren();
    if (!items.length) { tbody.innerHTML = '<tr><td colspan="4" class="empty">Nenhum cookie salvo.</td></tr>'; return; }
    items.forEach(cookie => {
      const row = document.createElement('tr');
      row.innerHTML = `<td class="mono-cell">${escapeHtml(cookie.name || '—')}</td><td class="mono-cell text-secondary">${escapeHtml(cookie.domain || '—')}</td><td class="text-secondary">${escapeHtml(cookieExpiration(cookie))}</td><td><span class="status-inline status-inline--active"><span class="status-dot"></span>${cookie.session ? 'Sessão' : 'Salvo'}</span></td>`;
      tbody.append(row);
    });
  }

  async function copyCdp() { await UI.copyText($('cdp-command-block').textContent); }
  async function openSupport() {
    const link = document.createElement('a'); link.href = WA_URL; link.target = '_blank'; link.rel = 'noopener';
    document.body.append(link); link.click(); link.remove();
    const feedback = $('mp-popup-feedback');
    if (feedback) feedback.textContent = 'Abrindo o WhatsApp de atendimento.';
  }

  function showSupportPopup(info) {
    const popup = $('support-popup');
    if (popup) popup.hidden = false;
    renderLicenseStatus(info);
  }

  function licensePageOnly() {
    return document.body?.dataset?.licensePage === '1';
  }

  async function closeLicenseModal() {
    // No boot bloqueado (window.macrodiv_license_only) nao existe "entrar sem
    // ativar": Cancelar/Fechar encerra o aplicativo. Dentro do app, so fecha.
    let blocked = licensePageOnly();
    if (!blocked) {
      try { const status = unwrap(await invoke('get_license_status')); blocked = !status.valid && !!window.macrodivLicenseOnly; } catch (_) { blocked = false; }
    }
    if (blocked) {
      try { await invoke('quit_app'); } catch (_) {}
      return 'quit';
    }
    const popup = $('support-popup');
    if (popup) popup.hidden = true;
    return 'closed';
  }

  function renderLicenseStatus(info) {
    const line = $('license-status-text');
    const data = info || state.license || {};
    const status = data.valid
      ? 'Ativa'
      : (data.reason === 'license_expired' ? 'Expirada'
        : (data.reason === 'license_revoked' ? 'Revogada'
          : (data.reason === 'license_file_missing' || !data.reason ? 'Sem licença' : 'Inválida')));
    if (line) {
      line.textContent = data.valid
        ? `Licença ${data.plan_code || ''} ativa até ${String(data.expires_at || '').slice(0, 10) || '-'}.`
        : (status === 'Sem licença'
          ? 'Nenhuma licença encontrada neste computador.'
          : `Licença ${status.toLowerCase()} (${data.reason || data.status || 'desconhecida'}).`);
    }
    const set = (id, value) => { const el = $(id); if (el) el.textContent = value; };
    // Badge igual ao do Was a Sender: Online / WAS1 -> Online / MCR.
    const badge = $('license-mode-badge');
    if (badge) badge.textContent = data.validated_offline ? 'Offline / MCR' : 'Online / MCR';
    set('license-data-status', data.valid ? 'Ativa' : status);
    set('license-data-plan', data.plan_code ? `${data.plan_code} (MCR-${data.plan_code}-)` : '-');
    set('license-data-expires', data.expires_at ? String(data.expires_at).slice(0, 10) : '-');
  }

  async function activateLicense() {
    const input = $('license-key-input');
    const feedback = $('license-feedback');
    const key = String(input?.value || '').trim();
    if (!key) { if (feedback) feedback.textContent = 'Digite sua chave MCR-.'; return; }
    if (feedback) feedback.textContent = 'Validando chave…';
    try {
      const result = await invoke('activate_license', key);
      if (result && result.valid) {
        state.license = result;
        if (feedback) feedback.textContent = 'Licença ativada. Abrindo o MACRODIV…';
        renderLicenseStatus(result);
        const popup = $('support-popup');
        if (popup) popup.hidden = true;
        toast('Licença ativada com sucesso.', 'success');
        // Semanticas do pywebview: no ativador, a janela atual passa a ser o
        // app principal; dentro do app, apenas segue.
        if (licensePageOnly()) {
          try {
            const opened = await invoke('open_main_after_activation');
            if (opened && opened.ok === false) {
              const reason = opened.error || 'falha ao abrir o aplicativo';
              if (feedback) feedback.textContent = `Licença ativada, mas o aplicativo não abriu (${reason}). Feche e abra o MACRODIV.`;
            }
          } catch (error) {
            // Nunca esconder a falha: sem isso o ativador fica parado.
            if (feedback) feedback.textContent = `Licença ativada, mas o aplicativo não abriu (${error.message}). Feche e abra o MACRODIV.`;
          }
        }
        return result;
      }
      if (feedback) feedback.textContent = (result && (result.error || result.erro)) || 'Chave inválida.';
      return result;
    } catch (error) {
      if (feedback) feedback.textContent = error.message;
      return null;
    }
  }

  function closeSupportPopup() {
    const popup = $('support-popup');
    if (popup) popup.hidden = true;
  }

  async function copyPixKey() {
    // O app nao exibe nem copia dados de pagamento: tudo e feito fora dele.
    const feedback = $('license-feedback');
    if (feedback) feedback.textContent = 'Pagamento e atendimento são feitos pelo WhatsApp, fora do aplicativo.';
    return null;
  }

  function bind() {
    on('cookies-file-input', 'change', readCookieFile); on('btn-load-cookies-json', 'click', () => $('cookies-file-input').click());
    on('btn-save-cookies', 'click', () => saveCookiePayload(false)); on('btn-apply-cookies', 'click', () => saveCookiePayload(true));
    on('btn-refresh-cookies', 'click', refreshCookies); on('btn-save-prefs', 'click', saveSettings); on('btn-clear-temp', 'click', resetData);
    on('btn-copy-cdp', 'click', copyCdp); on('btn-open-mp', 'click', openSupport);
    on('btn-activate-license', 'click', activateLicense);
    on('license-key-input', 'keydown', event => { if (event.key === 'Enter') { event.preventDefault(); activateLicense(); } });
    on('btn-open-mp-popup', 'click', openSupport); on('btn-support-continue', 'click', closeSupportPopup);
    on('btn-license-cancel', 'click', closeLicenseModal);
    document.querySelectorAll('[data-pref-step]').forEach(button => button.addEventListener('click', () => {
      const input = document.getElementById(button.dataset.prefStep === 'min' ? 'range-min-interval' : 'range-max-interval'); if (!input) return;
      input.value = String(Math.max(Number(input.min || 5), Math.min(Number(input.max || 86400), Number(input.value) + Number(button.dataset.delta || 0))));
      UI.screens.publish.syncIntervalLabels(); UI.screens.publish.scheduleSettingsSave();
    }));
  }

  UI.screens.settings = {
    bind, saveSettings, resetData, readCookieFile, saveCookiePayload,
    refreshCookies, renderCookieSummary, cookieExpiration, copyCdp, openSupport,
    showSupportPopup, closeSupportPopup, closeLicenseModal, copyPixKey, openSupportFromPopup: openSupport,
    activateLicense, renderLicenseStatus,
  };
})();
