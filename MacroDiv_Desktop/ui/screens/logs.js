/* Logs/diagnostics screen. Filtering is a read-only projection of log events. */
(() => {
  'use strict';
  const UI = window.MacroDivUI;
  const { state, $, invoke, unwrap, escapeHtml, formatDate, toast } = UI;

  async function refreshLogs() {
    try {
      const result = unwrap(await invoke('get_log_entries', 100, state.logFilters)); state.logs = result.items || [];
      $('logCount').textContent = `${state.logs.length} eventos`;
      $('logPaths').textContent = `TXT: ${result.txt} · JSONL: ${result.jsonl}`;
      const tbody = $('logEntries'); tbody.replaceChildren();
      if (!state.logs.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">Nenhum envio registrado ainda.</td></tr>'; return; }
      state.logs.slice().reverse().forEach(entry => {
        const row = document.createElement('tr');
        const modal = entry.modal || {};
        row.innerHTML = `<td>${escapeHtml(formatDate(entry.ts))}</td><td>${escapeHtml(entry.event || '')}</td><td>${escapeHtml(entry.grupo_url || entry.url || '—')}</td><td>${escapeHtml(entry.strategy || '—')}</td><td>${escapeHtml(entry.reason || entry.error || entry.status || '—')}</td><td>${escapeHtml(`open=${modal.open} · count=${modal.count}`)}</td>`;
        tbody.append(row);
      });
    } catch (error) { toast(error.message, 'error'); }
  }
  async function downloadLog(format) {
    try { const result = unwrap(await invoke('download_log', format)); toast(`Log salvo em ${result.path}`, 'success'); }
    catch (error) { toast(error.message, 'error'); }
  }
  async function openLogs() { try { unwrap(await invoke('open_log_folder')); } catch (error) { toast(error.message, 'error'); } }
  async function exportReport() { try { const result = unwrap(await invoke('export_report')); toast(`Relatório salvo em ${result.path}`, 'success'); } catch (error) { toast(error.message, 'error'); } }

  function bind() {
    $('downloadTxt').addEventListener('click', () => downloadLog('txt'));
    $('downloadJsonl').addEventListener('click', () => downloadLog('jsonl'));
    $('openLogs').addEventListener('click', openLogs);
    $('refreshLogs').addEventListener('click', refreshLogs);
    $('exportReportLogs').addEventListener('click', exportReport);
    const statusFilter = $('logStatusFilter');
    if (statusFilter) statusFilter.addEventListener('change', () => {
      state.logFilters.status = statusFilter.value;
      refreshLogs();
    });
    const query = $('logQuery');
    if (query) query.addEventListener('input', () => {
      state.logFilters.query = query.value;
      refreshLogs();
    });
  }

  UI.screens.logs = { bind, refresh: refreshLogs, downloadLog, openLogs, exportReport };
})();
