(() => {
  const panel = document.getElementById('agora-session-controls');
  if (!panel) return;
  const state = document.getElementById('agora-session-state');
  const start = document.getElementById('agora-session-start');
  const stop = document.getElementById('agora-session-stop');
  for (const form of [start, stop]) form.addEventListener('submit', () => {
    form.querySelector('button').disabled = true;
    state.textContent = form === start ? 'Starting the Agora…' : 'Pausing the Agora…';
  });
  async function update() {
    if (document.hidden) return;
    try {
      const response = await fetch(panel.dataset.statusUrl, {cache: 'no-store', signal: AbortSignal.timeout(8000)});
      if (!response.ok) return;
      const {session} = await response.json();
      const open = session && ['starting', 'running'].includes(session.status);
      start.hidden = Boolean(open); stop.hidden = !open;
      if (session && session.stop_url) stop.action = session.stop_url;
      if (!session) state.textContent = 'No timed window is open.';
      else if (open) {
        const remaining = Math.max(0, Math.ceil((Date.parse(session.ends_at) - Date.now()) / 60000));
        const until = new Date(session.ends_at).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
        state.textContent = remaining ? `Agora ${session.status} · ${remaining} minutes left · pauses at ${until}.`
          : 'Window ended · pausing the Agora…';
      } else {
        const labels = {completed: 'Window completed; autonomy paused.', stopped: 'Window paused early.', failed: 'Could not start the window.'};
        state.textContent = (labels[session.status] || session.status) + (session.error ? ` ${session.error}` : '');
      }
    } catch (_) { /* Leave the last confirmed state; polling never starts work. */ }
  }
  setInterval(update, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) update(); });
})();
