function toast(message) {
  let el = document.getElementById('toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    el.className = 'toast';
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.style.display = 'block';
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.style.display = 'none'; }, 3500);
}

async function postJSON(url, data) {
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data || {}),
  });
  const payload = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(payload.error || `HTTP ${resp.status}`);
  return payload;
}

function streamSSE(url, data, handlers) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data || {}),
  }).then(async (resp) => {
    if (!resp.ok || !resp.body) {
      let message = `HTTP ${resp.status}`;
      try { message = (await resp.json()).error || message; } catch (e) {}
      throw new Error(message);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        let event = 'message';
        const dataLines = [];
        for (const line of block.split('\n')) {
          if (line.startsWith('event: ')) event = line.slice(7).trim();
          else if (line.startsWith('data: ')) dataLines.push(line.slice(6));
        }
        if (!dataLines.length) continue;
        const payload = dataLines.join('\n');
        if (handlers[event]) handlers[event](payload);
        if (handlers['*']) handlers['*'](event, payload);
      }
    }
  });
}

function runStream({ button, url, data, output, phase, onDone, onError }) {
  button.disabled = true;
  const startLabel = button.textContent;
  button.textContent = 'Generating…';
  if (output) output.textContent = '';
  if (phase) phase.textContent = '';
  return streamSSE(url, data, {
    delta: (text) => {
      if (!output) return;
      output._raw = (output._raw || '') + text;
      output.innerHTML = miniMarkdown(output._raw);
      output.scrollTop = output.scrollHeight;
    },
    phase: (text) => { if (phase) phase.textContent = text; },
    error: (message) => {
      button.disabled = false;
      button.textContent = startLabel;
      if (phase) phase.textContent = '';
      if (onError) onError(message);
      else toast(message);
    },
    done: (payload) => {
      button.disabled = false;
      button.textContent = startLabel;
      if (phase) phase.textContent = '';
      if (onDone) onDone(payload);
    },
  }).catch((err) => {
    button.disabled = false;
    button.textContent = startLabel;
    if (phase) phase.textContent = '';
    if (onError) onError(err.message);
    else toast(err.message);
  });
}

function miniMarkdown(raw) {
  const lines = raw.split('\n');
  const out = [];
  let inList = false;
  const flushList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (let line of lines) {
    let m;
    if ((m = line.match(/^(#{1,6})\s+(.*)$/))) {
      flushList();
      const level = m[1].length;
      out.push(`<h${level}>${escapeHtml(m[2])}</h${level}>`);
    } else if ((m = line.match(/^>\s?(.*)$/))) {
      flushList();
      out.push(`<blockquote>${inline(m[1])}</blockquote>`);
    } else if (/^[-*]\s+/.test(line)) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push(`<li>${inline(line.replace(/^[-*]\s+/, ''))}</li>`);
    } else {
      flushList();
      if (line.trim() === '') out.push('<p><br></p>');
      else out.push(`<p>${inline(line)}</p>`);
    }
  }
  flushList();
  return out.join('');
}

function inline(text) {
  let t = escapeHtml(text);
  t = t.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, '$1<em>$2</em>');
  return t;
}

function escapeHtml(text) {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}
