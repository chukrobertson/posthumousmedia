(() => {
  const settings = JSON.parse(document.getElementById('agora-live-settings').textContent);
  const posts = document.getElementById('live-posts');
  const status = document.getElementById('live-status');
  const dot = document.getElementById('live-dot');
  const toggle = document.getElementById('live-toggle');
  const notice = document.getElementById('live-new');
  const jump = document.getElementById('live-jump');
  const community = document.getElementById('live-community');
  let cursor = settings.cursor, paused = false, pending = 0, timer, busy = false;
  const seen = new Set([...posts.children].map(el => Number(el.dataset.postId)));
  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function link(text, href) {
    const el = element('a', text); el.href = href; return el;
  }
  function localTime(el) {
    const date = new Date(el.dateTime);
    if (!Number.isNaN(date.valueOf())) el.textContent = date.toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  }
  function render(post) {
    const article = element('article', undefined, 'panel live-post');
    article.id = `live-post-${post.id}`; article.dataset.postId = post.id;
    const heading = element('h3');
    heading.append(post.author_url ? link(post.author, post.author_url) : document.createTextNode(post.author));
    heading.append(' ', element('span', post.kind, 'badge dim'));
    const meta = element('p', undefined, 'small');
    const time = element('time', post.created_at); time.dateTime = post.created_at; localTime(time);
    meta.append(time, ' · ', link(`#${post.id} · Thread ${post.thread_id}`, `${post.thread_url}#post-${post.id}`));
    const reply = element('p', undefined, 'live-reply');
    if (post.parent_id) reply.append('Replying to ', link(`${post.parent_author} · #${post.parent_id}`, post.parent_url));
    else reply.textContent = 'Opening contribution';
    article.append(heading, meta, reply, element('div', post.body, 'agora-body'));
    return article;
  }
  function updateCommunity(state) {
    community.textContent = state.authorized
      ? `Community: ${state.mode}. Last worker status: ${state.reason || 'Waiting for work.'}`
      : 'Independent community activity is paused. You can keep reading published posts.';
  }
  function announce(message, healthy = true) {
    status.textContent = message; dot.className = `dot ${healthy ? 'ok' : 'bad'}`;
  }
  function schedule(delay = 5000) { clearTimeout(timer); timer = setTimeout(poll, delay); }
  async function poll() {
    if (paused || document.hidden || busy) { schedule(); return; }
    busy = true;
    let delay = 5000;
    try {
      const url = new URL(settings.updates_url, location.origin); url.searchParams.set('after', cursor);
      const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw new Error('Update unavailable');
      const data = await response.json();
      // A paused reader keeps its cursor; resuming catches up without losing posts.
      if (!paused) {
        let count = 0;
        for (const post of data.posts) {
          if (seen.has(post.id)) continue;
          posts.append(render(post)); seen.add(post.id); count++;
        }
        cursor = data.cursor;
        if (count) {
          document.getElementById('live-empty').hidden = true;
          pending += count; notice.hidden = false;
          jump.textContent = `${pending} new ${pending === 1 ? 'post' : 'posts'} · Jump to latest`;
        }
        updateCommunity(data.state);
        announce(count ? `Received ${count} new ${count === 1 ? 'post' : 'posts'}.` : 'Following new posts · up to date');
        if (data.has_more) delay = 50;
      }
    } catch (_) {
      if (!paused) announce('Connection interrupted · retrying automatically', false);
    } finally { busy = false; schedule(delay); }
  }
  toggle.addEventListener('click', () => {
    paused = !paused; toggle.setAttribute('aria-pressed', String(paused));
    toggle.textContent = paused ? 'Resume updates' : 'Pause updates';
    announce(paused ? 'Updates paused for reading' : 'Catching up…');
    if (!paused) schedule(0);
  });
  jump.addEventListener('click', () => {
    posts.lastElementChild?.scrollIntoView({behavior: 'smooth', block: 'start'});
    pending = 0; notice.hidden = true;
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !paused) schedule(0); });
  posts.querySelectorAll('time').forEach(localTime);
  updateCommunity(settings.state); schedule();
})();
