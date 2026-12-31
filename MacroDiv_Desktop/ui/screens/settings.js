/* Settings, cookies/session and support screen. No publishing rules live here. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, status, toast } = UI;
  const refresh = (...args) => UI.refresh(...args);

  async function saveSettings() {
    try {
      const result = unwrap(await invoke('save_settings', {
        delay_min: Number($('delayMin').value), delay_max: Number($('delayMax').value),
        include_media: $('includeMedia').checked, background: $('settingsBackground').checked,
        cdp_url: $('cdpUrl').value, cdp_port: Number($('cdpPort').value),
        profile_dir: $('profileDir').value, chrome_path: $('chromePath').value,
      }));
      state.settings = result.settings;
      $('settingsDelayMin').value = result.settings.delay_min;
      $('settingsDelayMax').value = result.settings.delay_max;
      status('settingsStatus', 'Configurações salvas.', 'success');
    } catch (error) { status('settingsStatus', error.message, 'error'); }
  }

  async function resetData() {
    try {
      const uncertain = (state.queue?.items || []).some(item => item.status === 'incerto' || item.status === 'running');
      if (!window.confirm('Limpar somente dados temporários e a fila? Perfil, CDP/URL/porta, executável, cookies e preferências serão preservados.')) return;
      if (uncertain && !window.confirm('A fila contém resultados incertos. Confirme a remoção desses resultados?')) return;
      const result = unwrap(await invoke('reset_data', true, uncertain, uncertain));
      state.dirty = false;
      await refresh(true);
      status('settingsStatus', 'Dados temporários limpos; configurações, cookies e logs foram preservados.', 'success');
      toast('Limpeza concluída sem alterar a conexão.', 'success');
      return result;
    } catch (error) { status('settingsStatus', error.message, 'error'); toast(error.message, 'error'); }
  }


  function readCookieFile(event) {
    const file = event.target.files[0]; if (!file) return;
    const reader = new FileReader();
    reader.onload = () => { $('cookieJson').value = String(reader.result || ''); status('cookieStatus', `Arquivo ${file.name} carregado. Revise e clique em Aplicar / Salvar.`); };
    reader.onerror = () => status('cookieStatus', 'Não foi possível ler o arquivo JSON.', 'error');
    reader.readAsText(file);
  }
  async function saveCookiePayload(apply) {
    try {
      const result = unwrap(await invoke(apply ? 'apply_cookies' : 'save_cookies', $('cookieJson').value));
      const message = apply ? (result.applied ? `${result.count} cookie(s) aplicados ao Chromium. Recarregue o Facebook.` : 'Cookies salvos. Conecte o Chromium para aplicá-los.') : `${result.summary.count} cookie(s) salvos.`;
      status('cookieStatus', message, 'success'); toast(message, 'success'); await refreshCookies();
    } catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  async function refreshCookies() {
    try { const result = unwrap(await invoke('get_cookies')); state.cookies = result.summary; renderCookieSummary(result.summary); }
    catch (error) { status('cookieStatus', error.message, 'error'); }
  }
  function renderCookieSummary(summary) {
    $('cookieSummary').innerHTML = `<span>${summary.count || 0} cookies</span><span>${summary.session || 0} de sessão</span><span>${escapeHtml((summary.domains || []).join(', ') || 'nenhum domínio')}</span>`;
  }


  async function copyPix() {
    const value = '11913028882';
    try { await navigator.clipboard.writeText(value); toast('Chave PIX copiada.', 'success'); }
    catch (_) { const area = document.createElement('textarea'); area.value = value; document.body.append(area); area.select(); document.execCommand('copy'); area.remove(); toast('Chave PIX copiada.', 'success'); }
  }

  function bind() {
    $('cookieFile').addEventListener('change', readCookieFile);
    $('saveCookies').addEventListener('click', () => saveCookiePayload(false));
    $('applyCookies').addEventListener('click', () => saveCookiePayload(true));
    $('refreshCookies').addEventListener('click', refreshCookies);
    $('saveSettings').addEventListener('click', saveSettings);
    $('resetData').addEventListener('click', resetData);
    $('copyPix').addEventListener('click', copyPix);
  }

  UI.screens.settings = {
    bind, saveSettings, resetData, readCookieFile, saveCookiePayload,
    refreshCookies, renderCookieSummary, copyPix,
  };
})();
