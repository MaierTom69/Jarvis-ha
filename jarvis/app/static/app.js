// Jarvis HUD – Etappe 1
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = (v, d = 1) => (v === null || v === undefined) ? '–' : Number(v).toLocaleString('de-DE', {maximumFractionDigits: d, minimumFractionDigits: d});
  let dash = null, level = 0, rec = null;

  // ---------- API ----------
  async function post(path, body) {
    const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (r.status === 401 || r.status === 403) { sessionLost(); throw new Error('Sitzung abgelaufen'); }
    if (!r.ok) throw new Error(await r.text() || r.statusText);
    return r.json();
  }

  // ---------- Live-Verbindung ----------
  // Der Server schickt mindestens alle 10 s Systemwerte. Kommt 35 s nichts, gilt die Verbindung als tot
  // (z. B. nach dem Schlafen eines Tablets) und wird neu aufgebaut.
  let ws, retry = 1000, lastMsg = Date.now(), reconnectTimer = null, failures = 0;
  function connect() {
    clearTimeout(reconnectTimer); reconnectTimer = null;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    const url = new URL('api/ws', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const sock = new WebSocket(url);
    ws = sock;
    sock.onmessage = e => {
      lastMsg = Date.now(); failures = 0;
      try { const m = JSON.parse(e.data); if (m.type === 'dashboard') render(m.data); else if (m.type === 'activity') activity(m); }
      catch (err) { report('render', err); }
    };
    sock.onopen = () => { retry = 1000; lastMsg = Date.now(); };
    sock.onclose = () => {
      if (ws !== sock) return;  // ersetzte Verbindung
      setHA(false); failures++;
      if (failures >= 3) checkSession();
      reconnectTimer = setTimeout(connect, retry); retry = Math.min(retry * 2, 15000);
    };
  }
  function revive() { if (!ws || ws.readyState !== WebSocket.OPEN || Date.now() - lastMsg > 35000) { try { ws && ws.close(); } catch (e) {} ws = null; connect(); } }
  setInterval(revive, 10000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) revive(); });
  window.addEventListener('online', revive);
  async function checkSession() {
    try { const r = await fetch('api/dashboard', {cache: 'no-store'}); if (r.status === 401 || r.status === 403) sessionLost(); } catch (e) {}
  }
  function sessionLost() {
    if (document.getElementById('lost')) return;
    const d = document.createElement('div'); d.id = 'lost'; d.className = 'lost';
    d.textContent = 'Die Verbindung zu Home Assistant ist abgelaufen. Bitte Jarvis über Home Assistant neu öffnen oder die Seite neu laden.';
    document.body.prepend(d);
  }
  // Browser-Fehler ins Add-on-Log melden, damit Probleme sichtbar werden
  let reported = 0;
  function report(where, err) {
    if (reported++ > 20) return;
    try { fetch('api/clientlog', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({where, message: String(err && (err.stack || err.message) || err).slice(0, 800), ua: navigator.userAgent.slice(0, 120)})}); } catch (e) {}
  }
  window.addEventListener('error', e => report('error', e.error || e.message));
  window.addEventListener('unhandledrejection', e => report('promise', e.reason));

  function setHA(ok) {
    $('hachip').innerHTML = `<span class="dot${ok ? '' : ' off'}"></span>${ok ? 'Home Assistant verbunden' : 'Keine Verbindung'}`;
  }

  // ---------- Darstellung ----------
  function render(d) {
    dash = d;
    setHA(d.status.ha);
    $('aname').textContent = d.status.name || 'Jarvis';
    const q = d.status.quota;
    $('gemchip').innerHTML = !d.status.gemini ? 'Gemini <b>kein Schlüssel</b>'
      : q && q.exhausted ? 'Gemini <b>erschöpft · lokal</b>'
      : `Gemini <b>${esc(d.status.model)}</b>${q ? ` · ${q.calls}/${q.limit}` : ''}`;
    $('gemchip').className = 'chip' + (q && q.exhausted ? ' bad' : q && q.warn ? ' warn' : '');
    $('gemchip').title = q ? `Gemini-Aufrufe heute (Tag nach Pazifikzeit): ${q.calls} von ${q.limit}. Lokal beantwortet: ${q.local}. Web-Suchen: ${q.web}.` : '';
    if (d.weather) { $('weather').hidden = false; $('weather').innerHTML = `Außen <b>${num(d.weather.temperature)} ${esc(d.weather.unit)}</b> · ${esc(d.weather.condition)}`; }
    else $('weather').hidden = true;

    $('rooms').innerHTML = d.rooms.length ? d.rooms.map(r => `<div class="room"><div class="n">${esc(r.name)}</div><div class="t">${num(r.temp)} ${esc(r.unit)}</div>${r.humidity != null ? `<div class="h">${num(r.humidity, 0)} % Luftfeuchte</div>` : ''}</div>`).join('')
      : '<p class="empty">Keine Temperatursensoren mit Raumzuordnung gefunden.</p>';

    const favs = d.favorites;
    $('devcount').textContent = favs.length ? `${favs.filter(f => f.on).length} von ${favs.length} aktiv` : '';
    $('devs').innerHTML = favs.length ? favs.map(f => `<div class="dev${f.available ? '' : ' na'}"><div><div>${esc(f.name)}</div><div class="s">${esc(f.detail)}</div></div><input type="checkbox" class="sw${f.needs_approval ? ' lock' : ''}" data-id="${esc(f.entity_id)}" ${f.on ? 'checked' : ''} ${f.available ? '' : 'disabled'} aria-label="${esc(f.name)}"></div>`).join('')
      : '<p class="empty">Keine Geräte freigegeben. Gib Geräte unter Einstellungen → Sprachassistenten → Entitäten frei.</p>';

    const s = d.system, rows = [['CPU', s.cpu, '%', 100], ['RAM', s.ram, '%', 100], ['Temperatur', s.temp, '°C', 85], ['Speicher', s.disk, '%', 100]];
    $('sys').innerHTML = rows.map(([n, v, u, max]) => `<div class="bar"><span>${n}</span><span class="tr"><i class="${v != null && v / max > .8 ? 'hot' : ''}" style="width:${v == null ? 0 : Math.min(100, v / max * 100)}%"></i></span><span class="v">${v == null ? '–' : v + ' ' + u}</span></div>`).join('')
      + (s.uptime ? `<div class="bar"><span>Laufzeit</span><span></span><span class="v">${esc(s.uptime)}</span></div>` : '');

    const sats = d.satellites || [];
    $('satcard').hidden = !sats.length;
    const satDe = {idle: 'bereit', listening: 'hört zu', processing: 'denkt nach', responding: 'antwortet', unavailable: 'nicht erreichbar'};
    $('sats').innerHTML = sats.map(x => `<div class="sat"><span>${esc(x.name)}${x.area ? ' · ' + esc(x.area) : ''}</span><span class="st${['listening', 'processing', 'responding'].includes(x.state) ? ' on' : ''}">${esc(satDe[x.state] || x.state)}</span></div>`).join('');
    mirrorSatellites(sats);

    renderWidgets(d.widgets || []);
    renderAdvisor(d.advisor);
    renderMemory(d.memory || [], d.person);
    renderReminders(d.reminders || []);
    renderButler(d.butler);
    renderWishes(d.wishes || []);
    renderLearning(d.learning);

    $('calcard').hidden = !d.calendar.length;
    $('cal').innerHTML = d.calendar.map(c => `<div class="ev"><b>${esc(c.time)}</b><span>${esc(c.title)}</span></div>`).join('');

    $('energycard').hidden = !d.energy;
    if (d.energy) { $('ename').textContent = d.energy.name; $('kwh').textContent = `${num(d.energy.value, 2)} ${d.energy.unit}`; drawSpark(); }
  }

  const sp = $('spark');
  function drawSpark() {
    if (!dash || !dash.energy) return;
    const raw = dash.energy.hours || [];
    const end = raw.reduce((k, v, i) => (v == null ? k : i), -1);
    let last = null; const vals = raw.map((v, i) => (i > end ? null : v == null ? last : (last = v)));
    const pts = vals.map((v, i) => [i, v]).filter(p => p[1] != null);
    const W = sp.clientWidth || 300, H = sp.clientHeight || 90;
    sp.setAttribute('viewBox', `0 0 ${W} ${H}`);
    if (pts.length < 2) { sp.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="#8aa0b2" font-size="13" text-anchor="middle">Noch kein Verlauf für heute</text>`; return; }
    const max = Math.max(...pts.map(p => p[1])) || 1, min = Math.min(0, ...pts.map(p => p[1])), st = W / 23;
    const xy = pts.map(([i, v]) => [i * st, H - 6 - (v - min) / (max - min) * (H - 20)]);
    const line = xy.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const now = new Date().getHours() * st;
    sp.innerHTML = `<path d="${line} L${xy.at(-1)[0]} ${H} L${xy[0][0]} ${H}Z" fill="#5fe1ff" fill-opacity=".12"/><path d="${line}" fill="none" stroke="#5fe1ff" stroke-width="2"/><line x1="${now}" x2="${now}" y1="0" y2="${H}" stroke="#ffb547" stroke-dasharray="3 3"/>`;
  }
  const spro = new ResizeObserver(drawSpark); spro.observe(sp);

  // ---------- Eigene Widgets ----------
  const COLORS = ['#5fe1ff', '#ffb547', '#4fe0a0'];
  function renderWidgets(list) {
    $('widgets').innerHTML = list.length ? list.map(w => {
      let body = '';
      if (w.kind === 'values') body = w.items.map(i => `<div class="row"><span>${esc(i.name)}</span><b>${esc(i.value != null ? num(i.value, i.value % 1 ? 1 : 0) : i.text)} ${esc(i.unit || '')}</b></div>`).join('');
      if (w.kind === 'bars') {
        const vals = w.items.map(i => i.value).filter(v => v != null);
        const max = w.items.every(i => i.unit === '%') ? 100 : Math.max(1, ...vals);
        body = w.items.map(i => `<div class="bar"><span>${esc(i.name)}</span><span class="tr"><i style="width:${i.value == null ? 0 : Math.max(0, Math.min(100, i.value / max * 100))}%"></i></span><span class="v">${i.value == null ? '–' : num(i.value, i.value % 1 ? 1 : 0) + ' ' + esc(i.unit || '')}</span></div>`).join('');
      }
      if (w.kind === 'toggles') body = w.items.map(i => `<div class="dev${i.available ? '' : ' na'}"><div><div>${esc(i.name)}</div><div class="s">${esc(i.text)}</div></div><input type="checkbox" class="sw${i.needs_approval ? ' lock' : ''}" data-id="${esc(i.entity_id)}" ${i.on ? 'checked' : ''} ${i.available ? '' : 'disabled'} aria-label="${esc(i.name)}"></div>`).join('');
      if (w.kind === 'history') body = `<svg data-hist="${esc(w.id)}" preserveAspectRatio="none"></svg><div class="legend">${w.series.map((x, k) => `<span><i style="background:${COLORS[k]}"></i>${esc(x.name)}</span>`).join('')}</div>`;
      return `<div class="w"><h3>${esc(w.title)}</h3><button class="x" data-del="${esc(w.id)}" aria-label="Widget entfernen" title="Entfernen">×</button>${body}</div>`;
    }).join('') : '<p class="empty">Noch keine. Sag zum Beispiel: „Zeig mir die Temperaturen aller Räume als Balken.“</p>';
    list.filter(w => w.kind === 'history').forEach(drawHistory);
  }
  function drawHistory(w) {
    const svg = document.querySelector(`svg[data-hist="${CSS.escape(w.id)}"]`); if (!svg) return;
    const W = svg.clientWidth || 260, H = svg.clientHeight || 110, pad = 18;
    const all = w.series.flatMap(x => x.points);
    if (all.length < 2) { svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="#8aa0b2" font-size="12" text-anchor="middle">Noch kein Verlauf</text>`; return; }
    const t0 = Date.now() / 1000 - w.hours * 3600, t1 = Date.now() / 1000;
    let lo = Math.min(...all.map(p => p[1])), hi = Math.max(...all.map(p => p[1])); if (hi === lo) { hi += 1; lo -= 1; }
    const x = t => (Math.max(t, t0) - t0) / (t1 - t0) * W, y = v => H - pad - (v - lo) / (hi - lo) * (H - 2 * pad);
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.innerHTML = w.series.map((s, k) => {
      if (!s.points.length) return '';
      const pts = s.points.map(p => [x(p[0]), y(p[1])]); pts.push([W, pts.at(-1)[1]]);
      return `<path d="${pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ')}" fill="none" stroke="${COLORS[k]}" stroke-width="2"/>`;
    }).join('') + `<text x="2" y="12" fill="#8aa0b2" font-size="11">${num(hi)}</text><text x="2" y="${H - 4}" fill="#8aa0b2" font-size="11">${num(lo)}</text><text x="${W - 2}" y="${H - 4}" fill="#8aa0b2" font-size="11" text-anchor="end">${w.hours} h</text>`;
  }
  const wro = new ResizeObserver(() => dash && (dash.widgets || []).filter(w => w.kind === 'history').forEach(drawHistory));
  wro.observe($('widgets'));
  $('widgets').addEventListener('click', async e => {
    const b = e.target.closest('[data-del]'); if (!b) return;
    try { await fetch('api/widgets/' + encodeURIComponent(b.dataset.del), {method: 'DELETE'}); } catch (err) { addMsg('j', 'Entfernen fehlgeschlagen.', true); }
  });


  // ---------- Automations-Berater ----------
  const KIND = {broken: 'Fehler', missing_entity: 'Fehler', trace_error: 'Fehler', duplicate: 'Doppelung', mode: 'Verbesserung', device_id: 'Hinweis', never: 'Hinweis', stale: 'Hinweis', pattern: 'Gewohnheit erkannt', ai: 'KI-Hinweis'};
  function yamlish(o, ind = '') {
    if (Array.isArray(o)) return o.map(x => typeof x === 'object' ? `${ind}- ${yamlish(x, ind + '  ').trimStart()}` : `${ind}- ${x}`).join('\n');
    if (o && typeof o === 'object') return Object.entries(o).map(([k, v]) => typeof v === 'object' ? `${ind}${k}:\n${yamlish(v, ind + '  ')}` : `${ind}${k}: ${v}`).join('\n');
    return String(o);
  }
  function renderAdvisor(a) {
    if (!a) { $('advcard').hidden = true; return; }
    $('advcard').hidden = false;
    $('advinfo').textContent = a.last_run ? `${a.open} offen · zuletzt ${new Date(a.last_run * 1000).toLocaleString('de-DE', {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'})}` : 'noch nicht gelaufen';
    $('advstate').textContent = a.running ? 'Analysiere … das kann eine Minute dauern.' : 'Läuft automatisch jeden Sonntag gegen 3 Uhr.';
    $('advrun').disabled = !!a.running;
    $('adv').innerHTML = a.findings.length ? a.findings.map(f => {
      const edit = f.automation_id ? `<a class="btn" href="/config/automation/edit/${encodeURIComponent(f.automation_id)}" target="_top">In HA öffnen</a>` : '';
      const btns = f.status === 'applied' ? `<span class="hint">Übernommen</span>`
        : (f.proposal ? `<button class="btn p" data-a="apply" data-f="${esc(f.id)}">Übernehmen</button>` : edit + `<button class="btn" data-a="done" data-f="${esc(f.id)}">Erledigt</button>`)
          + `<button class="btn" data-a="later" data-f="${esc(f.id)}">Später</button><button class="btn" data-a="dismissed" data-f="${esc(f.id)}">Ablehnen</button>`;
      const prop = f.proposal && f.status !== 'applied' ? `<details><summary>Vorgeschlagene Automation ansehen</summary><pre>${esc(yamlish(f.proposal))}</pre></details>` : '';
      return `<div class="sug sv-${esc(f.severity)}${f.status === 'applied' ? ' applied' : ''}"><div class="k">${esc(KIND[f.kind] || f.kind)}${f.new && f.status === 'open' ? '<span class="newb">neu</span>' : ''}</div><div class="tt">${esc(f.title)}</div><div class="d">${esc(f.detail)}</div>${prop}<div class="row">${btns}</div></div>`;
    }).join('') : `<p class="empty">${a.last_run ? 'Alles in Ordnung, keine offenen Vorschläge.' : 'Die erste Analyse startet automatisch kurz nach dem Start, oder tippe auf „Jetzt analysieren“.'}</p>`;
  }
  $('advrun').addEventListener('click', async () => { try { await post('api/advisor/run', {}); } catch (err) { addMsg('j', 'Analyse konnte nicht starten.', true); } });
  $('adv').addEventListener('click', async e => {
    const b = e.target.closest('button[data-a]'); if (!b || !dash) return;
    const f = dash.advisor.findings.find(x => x.id === b.dataset.f); if (!f) return;
    if (b.dataset.a === 'apply') {
      const ok = await confirmBox(`Neue Automation „${f.proposal.alias}“ in Home Assistant anlegen? Bestehende Automationen bleiben unverändert.`, 60);
      if (!ok) return;
      try { const r = await post(`api/advisor/${encodeURIComponent(f.id)}/apply`, {}); addMsg('j', r.message, !r.ok); }
      catch (err) { addMsg('j', 'Übernehmen fehlgeschlagen: ' + err.message, true); }
    } else {
      try { await post(`api/advisor/${encodeURIComponent(f.id)}/status`, {status: b.dataset.a}); } catch (err) { addMsg('j', 'Speichern fehlgeschlagen.', true); }
    }
  });

  // ---------- Gedächtnis ----------
  let memTab = 'me', memItems = [], memPerson = null;
  function renderMemory(items, person) {
    memItems = items; memPerson = person && person.id ? person : null;
    const mine = items.filter(m => (m.person || 'haushalt') !== 'haushalt'), home = items.filter(m => (m.person || 'haushalt') === 'haushalt');
    const meBtn = document.querySelector('#memtabs [data-tab="me"]');
    meBtn.textContent = memPerson ? `${memPerson.name} (${mine.length})` : 'Meins';
    meBtn.hidden = !memPerson;
    if (!memPerson) memTab = 'haushalt';
    document.querySelector('#memtabs [data-tab="haushalt"]').textContent = `Haushalt (${home.length})`;
    document.querySelectorAll('#memtabs .tab').forEach(b => b.classList.toggle('on', b.dataset.tab === memTab));
    const list = memTab === 'me' ? mine : home;
    const src = {hud: 'von Hand', gelernt: 'gelernt', 'gespräch': 'im Gespräch'};
    $('memcount').textContent = memPerson ? `nur ${memPerson.name} und Haushalt sehen das` : 'was Jarvis über euch weiß';
    $('mem').innerHTML = list.length ? list.slice().reverse().map(m => `<li${m.source === 'gelernt' ? ' class="learned"' : ''}>${esc(m.text)}<small>${new Date(m.created * 1000).toLocaleDateString('de-DE')} · ${esc(src[m.source] || 'im Gespräch')}</small><button data-id="${esc(m.id)}" aria-label="Vergessen" title="Vergessen">×</button></li>`).join('')
      : '<li class="empty">Noch leer. Sag „Merk dir: …“ oder trag unten etwas ein.</li>';
  }
  $('memtabs').addEventListener('click', e => {
    const b = e.target.closest('.tab'); if (!b) return; memTab = b.dataset.tab; renderMemory(memItems, memPerson);
  });

  // ---------- Butler ----------
  function renderButler(b) {
    $('butlercard').hidden = !b;
    if (!b) return;
    const on = b.rules.filter(r => r.enabled).length;
    $('butlerinfo').textContent = `${on} von ${b.rules.length} an${b.quiet ? ' · Ruhezeit' : ''}`;
    $('butlerrules').innerHTML = b.rules.map(r => `<div class="dev"><div><div>${esc(r.name)}</div><div class="s">${esc(r.hint)}</div></div><input type="checkbox" class="sw" data-rule="${esc(r.id)}" ${r.enabled ? 'checked' : ''} aria-label="${esc(r.name)}"></div>`).join('');
    $('butlerlog').innerHTML = (b.recent || []).slice(0, 5).map(m => `<li>${esc(m.text)}<small>${new Date(m.t * 1000).toLocaleString('de-DE', {weekday: 'short', hour: '2-digit', minute: '2-digit'})} · ${esc(m.via)}</small></li>`).join('');
  }
  $('butlerrules').addEventListener('change', async e => {
    const c = e.target.closest('input[data-rule]'); if (!c) return;
    try { await post(`api/butler/${encodeURIComponent(c.dataset.rule)}`, {enabled: c.checked}); } catch (err) { c.checked = !c.checked; addMsg('j', 'Speichern fehlgeschlagen.', true); }
  });

  // ---------- Timer, Wunschliste, Lernen ----------
  function renderReminders(list) {
    $('remcard').hidden = !list.length;
    $('remcount').textContent = list.length ? `${list.length} offen` : '';
    const now = Date.now() / 1000;
    $('rem').innerHTML = list.map(r => `<li>${r.kind === 'timer' ? '⏱ ' : '🔔 '}${esc(r.text)}<small>${r.kind === 'timer' ? 'noch ' + esc(r.left) : new Date(r.due_ts * 1000).toLocaleString('de-DE', {weekday: 'short', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'})} · ${r.via === 'push' ? 'Push' : r.via === 'both' ? 'Durchsage + Push' : 'Durchsage'}</small><button data-rid="${esc(r.id)}" aria-label="Löschen" title="Löschen">×</button></li>`).join('');
  }
  $('rem').addEventListener('click', async e => {
    const b = e.target.closest('button[data-rid]'); if (!b) return;
    try { await fetch('api/reminders/' + encodeURIComponent(b.dataset.rid), {method: 'DELETE'}); } catch (err) { addMsg('j', 'Löschen fehlgeschlagen.', true); }
  });
  function renderWishes(list) {
    $('wishcard').hidden = !list.length;
    $('wishcount').textContent = list.length ? `${list.length} Wünsche` : '';
    $('wishes').innerHTML = list.slice().reverse().map(w => `<li>${esc(w.text)}${w.count > 1 ? ` <b>×${w.count}</b>` : ''}<small>${new Date(w.t * 1000).toLocaleDateString('de-DE')}${w.idea ? ' · Idee: ' + esc(w.idea) : ''}</small><button data-wid="${esc(w.id)}" aria-label="Erledigt" title="Erledigt oder verwerfen">✓</button></li>`).join('');
  }
  $('wishes').addEventListener('click', async e => {
    const b = e.target.closest('button[data-wid]'); if (!b) return;
    try { await post(`api/wishes/${encodeURIComponent(b.dataset.wid)}/done`, {}); } catch (err) { addMsg('j', 'Speichern fehlgeschlagen.', true); }
  });
  function renderLearning(l) {
    if (!l) { $('learninfo').textContent = ''; return; }
    const parts = [];
    if (l.aliases) parts.push(`${l.aliases} eigene Begriffe`);
    if (l.habits && l.habits.length) parts.push(`${l.habits.length} Gewohnheiten erkannt`);
    parts.push(l.last_run ? 'zuletzt gelernt ' + new Date(l.last_run * 1000).toLocaleString('de-DE', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : 'lernt jede Nacht aus den Gesprächen');
    $('learninfo').textContent = parts.join(' · ');
    $('learninfo').title = (l.habits || []).join('\n');
  }
  $('learnrun').addEventListener('click', async () => {
    $('learnrun').disabled = true;
    try { const r = await post('api/learning/run', {}); const n = Object.values(r || {}).reduce((a, x) => a + ((x && x.neu) ? x.neu.length : 0), 0); addMsg('j', r && r.error ? r.error : (n ? `${n} neue Einträge gelernt.` : 'Nichts Neues zu lernen.'), !!(r && r.error)); }
    catch (err) { addMsg('j', 'Lernen fehlgeschlagen.', true); }
    $('learnrun').disabled = false;
  });
  $('mem').addEventListener('click', async e => {
    const b = e.target.closest('button[data-id]'); if (!b) return;
    try { await fetch('api/memory/' + encodeURIComponent(b.dataset.id), {method: 'DELETE'}); } catch (err) { addMsg('j', 'Löschen fehlgeschlagen.', true); }
  });
  $('memadd').addEventListener('submit', async e => {
    e.preventDefault(); const t = $('memtext').value.trim(); if (!t) return;
    try { await post('api/memory', {text: t, household: memTab === 'haushalt'}); $('memtext').value = ''; } catch (err) { addMsg('j', 'Merken fehlgeschlagen: ' + err.message, true); }
  });

  // ---------- Geräte schalten ----------
  async function onSwitch(e) {
    const el = e.target; if (!el.dataset.id || !dash) return;
    const all = dash.favorites.concat(...(dash.widgets || []).map(w => w.items.map(i => ({...i, detail: i.text}))));
    const f = all.find(x => x.entity_id === el.dataset.id); if (!f) return;
    el.checked = f.on; // Zustand kommt live aus Home Assistant zurück
    if (f.needs_approval) {
      const verb = f.state === 'locked' ? 'aufschließen' : 'abschließen';
      const ok = await confirmBox(`${f.name} ${verb}? Schlösser schaltet Jarvis nur mit deiner Bestätigung.`);
      if (!ok) return;
    }
    try { await post('api/toggle', {entity_id: f.entity_id, confirm: f.needs_approval}); }
    catch (err) { addMsg('j', 'Das konnte ich nicht schalten: ' + err.message, true); }
  }
  $('devs').addEventListener('change', onSwitch);
  $('widgets').addEventListener('change', onSwitch);

  // ---------- Freigabe-Dialog ----------
  const queue = []; let busy = false;
  function confirmBox(text, seconds = 30) {
    return new Promise(res => { queue.push({text, seconds, res}); nextBox(); });
  }
  function nextBox() {
    if (busy || !queue.length) return;
    busy = true;
    const {text, seconds, res} = queue.shift();
    let t = seconds; $('mp').textContent = text; $('mtm').textContent = t + ' s'; $('modal').hidden = false; $('mno').focus();
    const timer = setInterval(() => { t--; $('mtm').textContent = t + ' s'; if (t <= 0) done(false); }, 1000);
    function done(ok) { clearInterval(timer); $('modal').hidden = true; $('myes').onclick = $('mno').onclick = null; busy = false; res(ok); nextBox(); }
    $('myes').onclick = () => done(true); $('mno').onclick = () => done(false);
  }

  // ---------- Kern-Animation ----------
  let tk = '';
  for (let i = 0; i < 72; i++) { const a = i * 5 * Math.PI / 180, r1 = 172, r2 = i % 6 ? 178 : 186; tk += `<line x1="${200 + r1 * Math.cos(a)}" y1="${200 + r1 * Math.sin(a)}" x2="${200 + r2 * Math.cos(a)}" y2="${200 + r2 * Math.sin(a)}" stroke="#5fe1ff" stroke-opacity="${i % 6 ? .3 : .8}" stroke-width="2"/>`; }
  $('ticks').innerHTML = tk;
  const states = {idle: ['Bereit', 'Kern antippen und sprechen, oder unten schreiben', '#5fe1ff'], listen: ['Hört zu …', 'Sprich jetzt. Nochmal antippen zum Beenden', '#4fe0a0'], think: ['Denkt nach …', 'Gemini verarbeitet die Anfrage', '#ffb547'], speak: ['Antwortet', '', '#5fe1ff']};
  let mode = 'idle', ph = 0;
  function setMode(m) { mode = m; $('state').textContent = states[m][0]; $('hint').textContent = states[m][1]; $('ring').setAttribute('stroke', states[m][2]); }
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  function anim() {
    ph += .06; const amp = mode === 'listen' ? 6 + level * 60 : mode === 'speak' ? 20 : mode === 'think' ? 7 : 3; let d = '';
    for (let i = 0; i <= 60; i++) { const a = i / 60 * Math.PI * 2, r = 70 + Math.sin(a * 6 + ph * (mode === 'think' ? 3 : 1.5)) * amp * Math.sin(ph + i * .3) * .6; d += (i ? 'L' : 'M') + (200 + r * Math.cos(a)).toFixed(1) + ' ' + (200 + r * Math.sin(a)).toFixed(1); }
    $('wave').innerHTML = `<path d="${d}Z" fill="none" stroke="${states[mode][2]}" stroke-opacity=".7" stroke-width="2"/>`;
    $('glow').setAttribute('r', 110 + (mode === 'idle' ? 0 : Math.sin(ph * 2) * 8));
    if (!reduce) requestAnimationFrame(anim);
  }
  anim();


  // ---------- Sprache im HUD ----------
  const player = $('player');
  const SILENT = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=';

  function micProblem(msg) {
    addMsg('j', msg, true);
    setMode('idle');
  }

  let starting = false;
  async function startRec() {
    if (starting || rec) return;
    starting = true;
    try { await doStartRec(); } finally { starting = false; }
  }
  async function doStartRec() {
    // Alte Handler der letzten Antwort lösen, sonst setzt das Ende des stummen Tons den Zustand zurück
    player.onended = player.onerror = null;
    try { player.pause(); } catch (e) {}
    // Wiedergabe auf iPhone/iPad freischalten, solange der Tipp noch 'frisch' ist
    try { player.src = SILENT; player.play().catch(() => {}); } catch (e) {}
    setMode('listen'); $('hint').textContent = 'Mikrofon wird geöffnet …';
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      return micProblem('Das Mikrofon im Browser braucht eine HTTPS-Verbindung zu Home Assistant. Alternative: Assist in der Home-Assistant-App, dort antwortet ebenfalls Jarvis.');
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
    } catch (err) {
      return micProblem(err.name === 'NotAllowedError'
        ? 'Kein Zugriff aufs Mikrofon. Erlaube es im Browser oder öffne Jarvis in einem eigenen Tab (Link unten in der Einrichtung).'
        : 'Mikrofon nicht verfügbar: ' + err.message);
    }
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const src = ctx.createMediaStreamSource(stream);
    const node = ctx.createScriptProcessor(4096, 1, 1);
    const ratio = ctx.sampleRate / 16000, chunks = [];
    let heard = false, quietSince = performance.now();
    const started = performance.now();
    node.onaudioprocess = e => {
      const inp = e.inputBuffer.getChannelData(0);
      let sum = 0; for (let i = 0; i < inp.length; i++) sum += inp[i] * inp[i];
      const rms = Math.sqrt(sum / inp.length); level = Math.min(1, rms * 6);
      const out = new Int16Array(Math.floor(inp.length / ratio));
      for (let i = 0; i < out.length; i++) { const v = inp[Math.floor(i * ratio)]; out[i] = Math.max(-1, Math.min(1, v)) * 0x7fff; }
      chunks.push(out);
      const now = performance.now();
      if (rms > 0.02) { heard = true; quietSince = now; }
      // automatisch beenden: 1,5 s Stille nach Sprache, sonst spätestens nach 12 s
      if ((heard && now - quietSince > 1500) || now - started > 12000 || (!heard && now - started > 6000)) stopRec();
    };
    src.connect(node); node.connect(ctx.destination);
    rec = {stream, ctx, node, chunks, heardRef: () => heard};
    setMode('listen');
    if (ctx.state === 'suspended') ctx.resume().catch(() => {});
  }

  async function stopRec() {
    if (!rec) return;
    const {stream, ctx, node, chunks, heardRef} = rec; rec = null; level = 0;
    node.disconnect(); stream.getTracks().forEach(t => t.stop()); ctx.close().catch(() => {});
    if (!heardRef()) { setMode('idle'); addMsg('j', 'Ich habe nichts gehört.', true); return; }
    const len = chunks.reduce((n, c) => n + c.length, 0), pcm = new Int16Array(len);
    let o = 0; for (const c of chunks) { pcm.set(c, o); o += c.length; }
    setMode('think');
    try {
      const r = await fetch('api/voice', {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: pcm.buffer});
      const d = await r.json();
      if (d.error) { addMsg('j', d.error, true); setMode('idle'); return; }
      addMsg('u', d.text, false, 'gesprochen');
      addMsg('j', d.reply, d.error);
      if (d.audio) {
        setMode('speak');
        const done = () => { player.onended = player.onerror = null; if (mode === 'speak') setMode('idle'); };
        player.onended = player.onerror = done;
        player.src = d.audio;
        player.play().catch(done);
        setTimeout(done, 30000);  // Sicherheitsnetz, falls 'ended' nie kommt
      } else setTimeout(() => setMode('idle'), 2500);
      await handleApprovals(d.approvals);
    } catch (err) { addMsg('j', 'Sprachanfrage fehlgeschlagen: ' + err.message, true); report('voice', err); setMode('idle'); }
  }

  // ---------- Sprachgeräte (Voice PE, iPhone-Assist …) ----------
  let remote = null;
  function activity(m) {
    if (m.phase === 'thinking') { addMsg('u', m.text, false, m.source); if (mode === 'idle') { remote = 'think'; setMode('think'); } }
    else if (m.phase === 'reply') {
      addMsg('j', m.reply, false, m.source);
      if (remote) { remote = null; setMode('speak'); setTimeout(() => mode === 'speak' && setMode('idle'), 3000); }
      handleApprovals(m.approvals);
    }
  }
  function mirrorSatellites(sats) {
    if (rec || (mode !== 'idle' && !remote)) return;
    const active = sats.find(x => ['listening', 'processing', 'responding'].includes(x.state));
    const map = {listening: 'listen', processing: 'think', responding: 'speak'};
    if (active) { remote = map[active.state]; setMode(remote); $('hint').textContent = active.name + (active.area ? ' · ' + active.area : ''); }
    else if (remote) { remote = null; setMode('idle'); }
  }

  // ---------- Einrichtung ----------
  async function loadSetup() {
    try {
      const r = await fetch('api/setup'); const d = await r.json();
      const st = {installed: ['installiert, Home Assistant bitte einmal neu starten', 'warn'], current: ['installiert', 'ok'], no_config: ['nicht gefunden: Konfigurationsordner fehlt', 'warn'], failed: ['Kopieren fehlgeschlagen, siehe Add-on-Log', 'warn'], disabled: ['automatische Installation ausgeschaltet', 'warn']}[d.integration] || [d.integration, 'warn'];
      $('setupbody').innerHTML = `<ol>
        <li>Integration „Jarvis“<span class="badge ${st[1]}">${esc(st[0])}</span></li>
        <li>Nach dem Neustart erscheint unter <b>Einstellungen → Geräte &amp; Dienste</b> „Jarvis gefunden“. Auf <b>Hinzufügen</b> tippen. Erscheint nichts: <b>Integration hinzufügen → Jarvis</b>, Adresse <code>${esc(d.url_hint)}</code> und diesen Schlüssel eintragen:
          <div class="tok"><code id="tok">••••••••••••</code><button class="btn" type="button" id="showtok">Anzeigen</button></div></li>
        <li><b>Einstellungen → Sprachassistenten</b>: Assistent hinzufügen, Name „Jarvis“, Gesprächsagent <b>Jarvis</b>, Spracherkennung und Sprachausgabe wählen (z. B. Whisper und Piper oder Home Assistant Cloud). Als bevorzugt markieren.</li>
        <li>Voice-Satellit (z. B. Home Assistant Voice): Wake-Word <b>„Hey Jarvis“</b> und den Assistenten „Jarvis“ wählen.</li>
        <li>iPhone/iPad: In der Home-Assistant-App Assist öffnen und oben „Jarvis“ wählen. Mit Siri: Kurzbefehl „Assist“ der Home-Assistant-App anlegen und „Jarvis“ nennen.</li>
        <li>Mikrofon hier im HUD: braucht HTTPS. <a href="${esc(location.href)}" target="_blank" rel="noopener">Jarvis in eigenem Tab öffnen</a></li>
      </ol>`;
      $('showtok').onclick = () => { $('tok').textContent = d.token; $('showtok').hidden = true; };
    } catch (err) { $('setupbody').innerHTML = '<p class="empty">Einrichtungsdaten nicht verfügbar.</p>'; }
  }

  // ---------- Chat ----------
  function addMsg(cls, text, err, source) {
    const d = document.createElement('div'); d.className = 'msg ' + cls + (err ? ' err' : '');
    if (source) { const s = document.createElement('span'); s.className = 'src'; s.textContent = source; d.appendChild(s); }
    d.appendChild(document.createTextNode(text)); $('log').appendChild(d); $('log').scrollTop = 1e6;
  }
  async function handleApprovals(list) {
    for (const a of list || []) {
      const ok = await confirmBox(a.description + '?', a.timeout || 30);
      try { const res = await post('api/approve', {id: a.id, ok}); addMsg('j', res.message, !res.ok); }
      catch (err) { addMsg('j', 'Freigabe fehlgeschlagen: ' + err.message, true); }
    }
  }
  async function send(text) {
    text = text.trim(); if (!text) return;
    addMsg('u', text); setMode('think'); $('send').disabled = true;
    try {
      const r = await post('api/chat', {text});
      setMode('speak'); addMsg('j', r.reply, r.error);
      await handleApprovals(r.approvals);
    } catch (err) { addMsg('j', 'Ich erreiche den Jarvis-Dienst nicht: ' + err.message, true); }
    finally { $('send').disabled = false; setTimeout(() => setMode('idle'), 2500); }
  }
  $('ask').addEventListener('submit', e => { e.preventDefault(); const v = $('q').value; $('q').value = ''; send(v); });
  const sugs = ['Welche Lichter sind gerade an?', 'Zeig mir die Temperaturen aller Räume als Balken', 'Merk dir: Ich mag abends warmweißes Licht', 'Was schlägt der Automations-Berater vor?'];
  $('sugs').innerHTML = sugs.map(s => `<button type="button">${esc(s)}</button>`).join('');
  $('sugs').addEventListener('click', e => { const b = e.target.closest('button'); if (b) send(b.textContent); });
  $('corebtn').onclick = () => {
    if (rec) return stopRec();
    if (mode === 'idle' || (mode === 'speak' && !rec)) { player.pause(); return startRec(); }
  };
  $('reset').onclick = async () => { await post('api/chat/reset', {}); $('log').innerHTML = ''; addMsg('j', 'Neues Gespräch. Womit kann ich helfen?'); };

  const tick = () => { const d = new Date(); $('clock').textContent = d.toLocaleDateString('de-DE', {weekday: 'short', day: 'numeric', month: 'short'}) + ' · ' + d.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'}); };
  tick(); setInterval(tick, 15000);
  addMsg('j', 'Guten Tag. Ich bin bereit.');
  loadSetup();
  connect();
})();
