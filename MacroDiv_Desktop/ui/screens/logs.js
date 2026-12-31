/* Logs/diagnostics screen. Filtering is a read-only projection of log events. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, formatDate, toast } = UI;
  const on = (id, event, fn) => { const element = $(id); if (element) element.addEventListener(event, fn); };

  function renderReport() {
    const queue = state.queue || { counts: {} }, counts = queue.counts || {};
    const total = Number(counts.total || 0), processed = Number(counts.sucesso || 0) + Number(counts.falha || 0) + Number(counts.incerto || 0);
    const percent = total ? Math.round(processed * 100 / total) : 0;
    const summary = $('report-summary'), progress = $('report-progress');
    if (summary) summary.textContent = `Fila ativa: ${Number(counts.queued || 0) + Number(counts.running || 0)} pendente(s) | ${processed} processado(s)`;
    if (progress) progress.textContent = `${percent}% concluído`;
  }
  async function refreshLogs() {
    try {
      const result = unwrap(await invoke('get_log_entries', 100, state.logFilters)); state.logs = result.items || [];
      $('logs-event-count').textContent = `${state.logs.length} eventos`;
      $('logPaths').textContent = `TXT: ${result.txt || '—'} · JSONL: ${result.jsonl || '—'}`;
      const tbody = $('tbody-logs'); tbody.replaceChildren();
      if (!state.logs.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">Nenhum envio registrado ainda.</td></tr>'; renderReport(); return; }
      state.logs.map((entry, index) => ({ entry, index })).reverse().forEach(({ entry, index }) => {
        const row = document.createElement('tr'), modal = entry.modal || {};
        const statusValue = entry.status || '—', badge = statusValue === 'sucesso' ? 'success' : statusValue === 'falha' ? 'danger' : 'warning';
        row.innerHTML = `<td class="mono-cell text-secondary">${escapeHtml(formatDate(entry.ts))}</td><td>${escapeHtml(entry.event || '')}</td><td class="mono-cell">${escapeHtml(entry.grupo_url || entry.url || '—')}</td><td class="text-secondary">${escapeHtml(entry.strategy || '—')}</td><td><span class="badge badge--${badge}">${escapeHtml(entry.reason || entry.error || statusValue)}</span></td><td><button type="button" class="link-btn btn-log-detail" data-log-index="${index}" aria-label="Ver detalhes do evento">Detalhes</button><small class="modal-summary">open=${escapeHtml(modal.open)} · count=${escapeHtml(modal.count)}</small></td>`;
        tbody.append(row);
      });
      renderReport();
    } catch (error) { toast(logError(error), 'error'); }
  }
  function logError(error) {
    return error?.message || String(error || 'Não foi possível concluir a operação local.');
  }
  function saveFeedback(result, successMessage, cancelMessage) {
    // Cancellation is not a backend exception and should not look like a
    // failed save. Every other false/missing result still goes through unwrap.
    if (result?.cancelled) { toast(result.error || cancelMessage); return result; }
    const saved = unwrap(result);
    if (!saved.path) throw new Error('O Desktop não confirmou o caminho do arquivo salvo.');
    toast(`${successMessage} ${saved.path}`, 'success');
    return saved;
  }
  async function downloadLog(format) {
    try { return saveFeedback(await invoke('download_log', format), 'Log salvo em', 'Download cancelado.'); }
    catch (error) { toast(logError(error), 'error'); return null; }
  }
  async function openLogs() {
    try { const result = unwrap(await invoke('open_log_folder')); toast(`Pasta aberta: ${result.path}`, 'success'); return result; }
    catch (error) { toast(logError(error), 'error'); return null; }
  }
  async function exportReport() {
    try { return saveFeedback(await invoke('export_report'), 'Relatório salvo em', 'Exportação cancelada.'); }
    catch (error) { toast(logError(error), 'error'); return null; }
  }
  function showLogDetail(event) {
    const button = event.target.closest?.('.btn-log-detail'); if (!button) return;
    const entry = state.logs[Number(button.dataset.logIndex)];
    if (entry) UI.openLogDetail(entry);
  }

  function bind() {
    on('btn-download-txt', 'click', () => downloadLog('txt')); on('btn-download-jsonl', 'click', () => downloadLog('jsonl'));
    on('btn-open-logs-folder', 'click', openLogs); on('btn-refresh-logs', 'click', refreshLogs); on('btn-download-report', 'click', exportReport);
    on('select-log-status', 'change', event => { state.logFilters.status = event.target.value; refreshLogs(); });
    on('input-search-logs', 'input', event => { state.logFilters.query = event.target.value; refreshLogs(); });
    on('tbody-logs', 'click', showLogDetail);
    on('btn-close-modal', 'click', UI.closeLogDetail); on('btn-modal-ok', 'click', UI.closeLogDetail);
    const modal = $('log-detail-modal');
    if (modal) modal.addEventListener('click', event => { if (event.target === modal) UI.closeLogDetail(); });
  }

  UI.screens.logs = { bind, refresh: refreshLogs, downloadLog, openLogs, exportReport, renderReport, showLogDetail };
})();
