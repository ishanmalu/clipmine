/* Hooks tab (formerly Hookmine) + tab switching. */
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const fmtN = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'k' : n;
  let mined = [];

  /* ---------- tabs ---------- */
  function showTab(name) {
    $('tab-transcribe').hidden = name !== 'transcribe';
    $('tab-hooks').hidden = name !== 'hooks';
    const r = document.querySelector(`input[name=tab][value=${name}]`);
    if (r) r.checked = true;
  }
  document.querySelectorAll('input[name=tab]').forEach((r) =>
    r.addEventListener('change', () => {
      showTab(r.value);
      history.replaceState(null, '', r.value === 'hooks' ? '#hooks' : location.pathname);
    }));
  if (location.hash === '#hooks') showTab('hooks');

  /* ---------- hooks ---------- */
  const say = (t) => { $('h-status').textContent = t || ''; };
  const fail = (t) => { $('h-error').textContent = t || ''; $('h-error').hidden = !t; };

  async function post(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `Request failed (${r.status})`);
    return j;
  }

  function renderVids(rows) {
    $('h-vidpanel').hidden = !rows.length;
    $('h-vids').innerHTML = rows.map((r) => `
      <div class="vid">
        <a href="${esc(r.url)}" target="_blank" rel="noreferrer">${esc(r.title || '(untitled)')}
          <div class="n">${esc(r.platform)} · ${esc(r.channel || '')}</div></a>
        <div class="n">${fmtN(r.views)} views<br>${fmtN(r.views_per_day)}/day</div>
      </div>`).join('');
  }

  function renderHooks(hs) {
    $('h-hookpanel').hidden = !hs.length;
    $('h-hooks').innerHTML = hs.map((h) => `
      <div class="hook" data-h="${esc(h.hook)}">
        <div class="h">${esc(h.hook)}</div>
        <div class="m">${h.angle ? `<span class="tag">${esc(h.angle)}</span>` : ''}${esc(h.why || '')}</div>
      </div>`).join('');
  }
  $('h-hooks').addEventListener('click', (e) => {
    const el = e.target.closest('.hook');
    if (!el) return;
    navigator.clipboard.writeText(el.dataset.h);
    say('Copied.'); setTimeout(() => say(''), 900);
  });

  async function doMine() {
    fail(''); say('Mining videos…');
    const j = await post('/api/mine', {
      topic: $('h-topic').value, urls: $('h-urls').value,
      cookies_from_browser: $('h-cookies').value,
      shorts_only: $('h-shorts').checked, limit: +$('h-limit').value || 25,
    });
    mined = j.mined; renderVids(mined);
    if (j.errors?.length) fail(j.errors.map((e) => `${e.url}: ${e.error}`).join('\n'));
    say(`${mined.length} videos mined.`);
  }

  async function doGen() {
    say('Writing hooks…');
    const j = await post('/api/generate', {
      topic: $('h-topic').value, mined, count: +$('h-count').value || 30, tone: $('h-tone').value,
    });
    renderHooks(j.hooks); say(`${j.hooks.length} hooks.`);
  }

  const buttons = [$('h-go'), $('h-mine')];
  const guard = (fn) => async () => {
    buttons.forEach((b) => { b.disabled = true; });
    try { await fn(); } catch (e) { fail(e.message); say(''); }
    finally { buttons.forEach((b) => { b.disabled = false; }); }
  };
  $('h-mine').onclick = guard(doMine);
  $('h-go').onclick = guard(async () => { await doMine(); await doGen(); });
})();
