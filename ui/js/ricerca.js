/* ════════════════════════════════════════════════════════════════════════════
   Area Ricerca — risposte testuali precise dai soli documenti del fascicolo.
   Ogni dato riporta «File …, pagina …» (cliccabile: apre il documento alla pagina).
   ════════════════════════════════════════════════════════════════════════════ */
'use strict';

const RC = {
  messages: [],
  running: null,

  init() {
    const input = $('#rc-input');
    input.addEventListener('input', () => { this.autosize(input); this.updateSend(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.send(); }
    });
    $('#rc-send').addEventListener('click', () => this.running ? this.stop() : this.send());
    $('#rc-clear').addEventListener('click', () => this.clear());
    try { this.mode = localStorage.getItem('ft-chat-mode') === 'fatti' ? 'fatti' : 'chat'; } catch (e) { this.mode = 'chat'; }
    const syncMode = () => $$('#rc-mode button').forEach(b => b.classList.toggle('active', b.dataset.mode === this.mode));
    syncMode();
    const pref = (k, ok, def) => { try { const v = localStorage.getItem(k); return ok.includes(v) ? v : def; } catch (e) { return def; } };
    this.length = pref('ft-chat-length', ['breve', 'media', 'lunga'], 'media');
    this.reasoning = pref('ft-chat-reasoning', ['nessuno', 'medio', 'alto'], 'nessuno');
    const bind = (sel, attr, key, store) => {
      const sync = () => $$(sel + ' button').forEach(b => b.classList.toggle('active', b.dataset[attr] === this[key]));
      sync();
      $$(sel + ' button').forEach(b => b.addEventListener('click', () => {
        this[key] = b.dataset[attr]; sync();
        try { localStorage.setItem(store, this[key]); } catch (e) {}
      }));
    };
    bind('#rc-length', 'length', 'length', 'ft-chat-length');
    bind('#rc-reasoning', 'reasoning', 'reasoning', 'ft-chat-reasoning');
    $$('#rc-mode button').forEach(b => b.addEventListener('click', () => {
      this.mode = b.dataset.mode; syncMode();
      try { localStorage.setItem('ft-chat-mode', this.mode); } catch (e) {}
    }));
    $('#rc-messages').addEventListener('click', (e) => this.onClick(e));
    FT.on('fascicolo', () => this.load());
    FT.on('docs', () => this.renderScope());
    FT.on('area', (a) => { if (a === 'ricerca') setTimeout(() => input.focus(), 50); });
  },

  autosize(t) { t.style.height = 'auto'; t.style.height = Math.min(200, t.scrollHeight) + 'px'; },
  updateSend() {
    const btn = $('#rc-send');
    btn.classList.toggle('stop', !!this.running);
    btn.querySelector('.ms').textContent = this.running ? 'stop' : 'arrow_upward';
    btn.disabled = !this.running && !$('#rc-input').value.trim();
  },

  ready() { return FT.docs.filter(d => d.indicizzato); },

  renderScope() {
    const docs = FT.docs, ready = this.ready();
    const working = docs.filter(d => ['in_coda', 'elaborazione', 'indicizzazione'].includes(d.stato)).length;
    let html = `${icon('folder_open', 'sm')}<span>Ricerca in <strong>${ready.length}</strong> ${ready.length === 1 ? 'documento' : 'documenti'} del fascicolo «${esc(FT.fascicolo?.nome || '')}»</span>`;
    if (working) html += `<span class="chip c-blue"><span class="spinner" style="width:11px;height:11px;border-width:1.5px"></span>${working} in preparazione</span>`;
    $('#rc-scope').innerHTML = html;
    if (!this.messages.length) this.render();
  },

  async load() {
    if (!FT.fid) return;
    try { this.messages = (await FT.api(`/api/ricerca/${FT.fid}`)).messaggi || []; } catch (e) { this.messages = []; }
    this.render();
    this.renderScope();
    this.loadAnalysis();
  },

  /** Analisi preliminare: dice subito cosa aspettarsi dalle risposte e quanto servirebbe per l'indice completo */
  async loadAnalysis() {
    const box = $('#rc-analysis');
    if (!box || !FT.fid) return;
    let a;
    try { a = await FT.api(`/api/ricerca/${FT.fid}/analisi`); } catch (e) { box.classList.add('hidden'); return; }
    if (!a || !a.caratteri) { box.classList.add('hidden'); return; }
    const cov = a.copertura * 100;
    const covTxt = cov >= 10 ? `${Math.round(cov)}%` : cov >= 1 ? `${cov.toFixed(1).replace('.', ',')}%` : `${cov.toFixed(2).replace('.', ',')}%`;
    const tok = a.token >= 1e6 ? `${(a.token / 1e6).toFixed(1).replace('.', ',')} milioni di token` : `${fmtInt(Math.round(a.token / 1000))} mila token`;
    const stime = Object.values(a.stime_indice).map(s => `${s.label}: ${s.testo}`).join(' · ');
    const msg = {
      piccolo: `Il modello legge circa il <b>${covTxt}</b> dei documenti a ogni risposta: le domande puntuali sono accurate. Per riassunti e cronologie complete l'indice è facoltativo e rapido.`,
      medio: `A ogni risposta il modello legge circa il <b>${covTxt}</b> dei documenti: ottimo per dati puntuali (nomi, date, importi), <b>non per riassunti o cronologie complete</b>. Per la massima accuratezza serve l'indice di riassunti.`,
      grande: `A ogni risposta il modello legge circa il <b>${covTxt}</b> dei documenti: ottimo per dati puntuali (nomi, date, importi), <b>non per riassunti o cronologie complete</b>. Per la massima accuratezza serve l'indice di riassunti, che richiede ore.`,
    }[a.fascia] || '';
    box.innerHTML = `${icon(a.fascia === 'piccolo' ? 'info' : 'schedule', 'sm')}<div>
      <div><b>${fmtInt(a.pagine)} pagine</b> · ${tok}. ${msg}</div>
      <div class="faint">Tempo stimato per costruire l'indice (stima dalla velocità del tuo Mac, si affina con l'uso) — ${esc(stime)}</div></div>`;
    box.classList.remove('hidden');
    this.loadEventi();
    this.loadRiassunti(a);
  },

  /** Indice di riassunti: lettura completa del fascicolo da parte del modello (lunga, interrompibile, riprende). */
  async loadRiassunti(a) {
    const box = $('#rc-analysis');
    let s;
    try { s = await FT.api(`/api/ricerca/${FT.fid}/riassunti`); } catch (e) { return; }
    box.lastElementChild.querySelector('[data-rs]')?.remove();
    const m = (FT.models || []).find(x => x.id === FT.model);
    const st = a && a.stime_indice && a.stime_indice[FT.model];
    const quanto = st ? `${st.testo} con ${esc(m ? m.label : FT.model)}` : '';
    const div = document.createElement('div');
    div.dataset.rs = '1';
    div.className = 'rc-ev';
    const lavora = (FT.jobs || []).some(j => j.kind === 'riassunti');
    if (lavora) {
      div.innerHTML = `${icon('hourglass_top', 'xs')}<span>Indice di riassunti in costruzione: l'avanzamento e il tempo rimanente sono nella barra laterale. Puoi interrompere e riprendere.</span>`;
      clearTimeout(this._rsT); this._rsT = setTimeout(() => this.loadAnalysis(), 8000);
    } else if (s.presente && s.completo) {
      div.innerHTML = `${icon('summarize', 'xs')}<span>Indice di riassunti pronto (${fmtInt(s.sezioni)} sezioni · ${esc(s.modello)}). Le richieste di riassunto lo usano.</span><button class="btn plain sm-btn" data-rs-build>${icon('refresh')}Ricostruisci</button>`;
    } else if (s.presente) {
      div.innerHTML = `${icon('pause_circle', 'xs')}<span>Indice di riassunti interrotto a ${fmtInt(s.sezioni)} sezioni: si riprende da lì.</span><button class="btn plain sm-btn" data-rs-build>${icon('play_arrow')}Riprendi</button>`;
    } else {
      div.innerHTML = `${icon('summarize', 'xs')}<span>Per riassunti accurati di tutto il fascicolo costruisci l'indice di riassunti${quanto ? `: tempo stimato <b>${quanto}</b>` : ''}. Puoi interrompere e riprendere.</span><button class="btn plain sm-btn" data-rs-build>${icon('play_arrow')}Costruisci</button>`;
    }
    box.lastElementChild.appendChild(div);
    const bt = div.querySelector('[data-rs-build]');
    if (bt) bt.onclick = async () => {
      bt.disabled = true;
      try { await FT.api(`/api/ricerca/${FT.fid}/riassunti`, { body: { model: FT.model } }); } catch (e) { FT.toast('Indice non avviato', 'error'); bt.disabled = false; return; }
      FT.toast('Indice di riassunti avviato: segui l\'avanzamento nella barra laterale', 'hourglass_top');
      setTimeout(() => this.loadAnalysis(), 3000);
    };
  },

  /** Indice degli eventi: per le cronologie. Costruzione rapida (nessun modello). */
  async loadEventi() {
    const box = $('#rc-analysis');
    let s;
    try { s = await FT.api(`/api/ricerca/${FT.fid}/eventi`); } catch (e) { return; }
    box.querySelector('[data-ev]')?.remove();
    const div = document.createElement('div');
    div.dataset.ev = '1';
    div.className = 'rc-ev';
    div.innerHTML = s.presente
      ? `${icon('timeline', 'xs')}<span>Indice degli eventi pronto: ${fmtInt(s.n)} eventi con data. Le richieste di cronologia li usano.</span><button class="btn plain sm-btn" data-ev-build>${icon('refresh')}Ricostruisci</button>`
      : `${icon('timeline', 'xs')}<span>Per le cronologie costruisci l'indice degli eventi: richiede pochi secondi.</span><button class="btn plain sm-btn" data-ev-build>${icon('play_arrow')}Costruisci</button>`;
    box.lastElementChild.appendChild(div);
    div.querySelector('[data-ev-build]').onclick = async () => {
      div.querySelector('[data-ev-build]').disabled = true;
      try { await FT.api(`/api/ricerca/${FT.fid}/eventi`, { body: {} }); } catch (e) { FT.toast('Indice non avviato', 'error'); return; }
      setTimeout(() => this.loadEventi(), 4000);
    };
  },

  // ── Rendering ─────────────────────────────────────────────────────────────
  welcome() {
    const ready = this.ready().length;
    const sugg = [
      ['summarize', 'Riassumi i documenti caricati e dimmi di che cosa trattano'],
      ['person_search', 'Chi sono gli amministratori delle società citate e da quando?'],
      ['compare_arrows', 'Confronta i dati dei documenti e segnala eventuali discrepanze'],
      ['event', 'Ricostruisci in ordine cronologico gli eventi principali'],
    ];
    return `<div class="welcome">
      <div class="w-ico c-blue">${icon('chat', 'xxl')}</div>
      <h2>Chat Offline</h2>
      <p>${ready ? `Conversa con il modello sui ${ready} documenti del fascicolo: cerca, riassumi, confronta, analizza. Risponde solo in base a ciò che è scritto nei documenti, con file e pagina per ogni dato.`
        : 'Aggiungi documenti al fascicolo trascinandoli nella barra laterale. Dopo l\'indicizzazione potrai conversare e fare analisi, sempre in base ai documenti, con file e pagina per ogni dato.'}</p>
      ${ready ? `<div class="suggestions">${sugg.map(([i, t]) => `<button class="suggestion" data-sugg="${esc(t)}">${icon(i)}<span>${esc(t)}</span></button>`).join('')}</div>` : ''}
    </div>`;
  },

  /** Testo della risposta → HTML con riferimenti cliccabili */
  formatAnswer(text, fonti) {
    fonti = fonti || [];
    const chip = (label, f) => {
      const attrs = f ? `data-doc="${esc(f.doc_id)}" data-page="${f.pagina}" data-chunk="${f.chunk_id}"` : '';
      return `<span class="ref" ${attrs}>${icon('description')}${esc(label)}</span>`;
    };
    // durante lo streaming il modello scrive [n]: li mostro già come «File …, pagina …»
    let t = text.replace(/(?:\[\s*\d+(?:\s*[,;]\s*\d+)*\s*\])+/g, (m) => {
      const nums = [...new Set((m.match(/\d+/g) || []).map(Number))];
      return ' ' + nums.map(n => fonti[n - 1] ? `@@REF${n}@@` : '').join(' ');
    });
    // risposta finale: (File X, pagina N; File Y, foglio «Z»)
    t = t.replace(/\((File [^()]+?)\)/g, (m, inner) => inner.split(/;\s*/).map(part => {
      const mm = part.match(/^File (.+), (pagina|foglio|sezione|testo)\s*(.*)$/i);
      if (!mm) return `@@TXT${encodeURIComponent(part)}@@`;
      const [, nome, kind, where] = mm;
      const f = fonti.find(x => x.documento === nome && (kind.toLowerCase() !== 'pagina' || String(x.pagina) === where.trim()))
        || fonti.find(x => x.documento === nome);
      return f ? `@@SRC${fonti.indexOf(f)}|${encodeURIComponent(part)}@@` : `@@TXT${encodeURIComponent(part)}@@`;
    }).join(' '));
    let html = FT.md(t);
    html = html.replace(/@@REF(\d+)@@/g, (m, n) => {
      const f = fonti[n - 1];
      return chip(`File ${f.documento}, ${this.where(f)}`, f);
    });
    html = html.replace(/@@SRC(\d+)\|([^@]+)@@/g, (m, i, lab) => chip(decodeURIComponent(lab), fonti[+i]));
    html = html.replace(/@@TXT([^@]+)@@/g, (m, lab) => chip(decodeURIComponent(lab), null));
    return html;
  },
  where(f) {
    const l = f.label || '';
    if (l.startsWith('Pag. ')) return `pagina ${l.slice(5)}`;
    if (l.startsWith('Foglio')) return 'foglio ' + l.slice(7);
    return l.charAt(0).toLowerCase() + l.slice(1);
  },

  /** «Da dove proviene»: le frasi esatte dei documenti, tra virgolette, per ogni fonte citata */
  citationsHtml(cit) {
    if (!cit || !cit.length) return '';
    return `<div class="citations">
      <div class="cit-title">${icon('format_quote', 'sm')}Da dove proviene la risposta</div>
      ${cit.map((c, i) => `<div class="cit">
        <button class="cit-ref" data-cit-doc="${esc(c.doc_id)}" data-page="${c.pagina}" data-q="${esc(c.citazioni[0] || '')}" title="Apri il documento a questa pagina">
          ${icon('description', 'xs')}<span>${esc(c.riferimento)}</span>${icon('open_in_new', 'xs')}</button>
        ${c.citazioni.map(q => `<blockquote class="cit-q">«${esc(q)}»</blockquote>`).join('')}
      </div>`).join('')}
    </div>`;
  },
  copyText(m) {
    let t = m.content || '';
    if (m.citazioni && m.citazioni.length) {
      t += '\n\nDa dove proviene la risposta:\n' + m.citazioni.map(c =>
        `\n${c.riferimento}\n` + c.citazioni.map(q => `«${q}»`).join('\n')).join('\n');
    }
    return t;
  },

  sourcesHtml(fonti, open = false) {
    if (!fonti || !fonti.length) return '';
    return `<div class="sources">
      <button class="sources-toggle" data-toggle-src>${icon(open ? 'expand_less' : 'expand_more', 'sm')}Fonti consultate (${fonti.length})</button>
      <div class="${open ? '' : 'hidden'}" data-src-list style="display:flex;flex-direction:column;gap:6px">
      ${fonti.map((f, i) => `<div class="source" data-doc="${esc(f.doc_id)}" data-page="${f.pagina}" data-chunk="${f.chunk_id}">
        <div class="src-n">${i + 1}</div>
        <div style="min-width:0"><div class="src-doc">${icon(FT.docType((FT.docs.find(d => d.id === f.doc_id) || {}).estensione || '.pdf')[1], 'xs')}
          File ${esc(f.documento)} · ${esc(this.where(f))}</div>
        <div class="src-text">${esc(f.testo)}</div></div></div>`).join('')}
      </div></div>`;
  },

  msgHtml(m, idx) {
    if (m.role === 'user') return `<div class="msg user"><button class="copy-btn" data-copy-q title="Copia domanda">${icon('content_copy', 'xs')}</button><div class="bubble">${esc(m.content)}</div></div>`;
    const copy = idx !== undefined && m.content ? `<button class="copy-btn" data-copy="${idx}" title="Copia risposta">${icon('content_copy', 'xs')}<span>Copia</span></button>` : '';
    const meta = (m.secondi || copy) ? `<div class="meta-line">${copy}${m.secondi ? `<span class="meta-info">${icon('memory', 'xs')}${esc(m.modello || '')} · ${String(m.secondi).replace('.', ',')} s</span>` : ''}</div>` : '';
    return `<div class="msg assistant"><div class="avatar">${icon('manage_search')}</div>
      <div class="answer"><div class="md">${this.formatAnswer(m.content, m.fonti)}</div>${m.avviso ? `<div class="rc-hint">${icon('spellcheck', 'sm')}<span>${esc(m.avviso)}</span></div>` : ''}${this.citationsHtml(m.citazioni)}${meta}${this.sourcesHtml(m.fonti)}</div></div>`;
  },

  render() {
    const box = $('#rc-messages');
    box.innerHTML = this.messages.length ? this.messages.map((m, i) => this.msgHtml(m, i)).join('') : this.welcome();
    this.scrollEnd();
  },
  scrollEnd() { const s = $('#rc-scroll'); s.scrollTop = s.scrollHeight; },

  onClick(e) {
    const sugg = e.target.closest('[data-sugg]');
    if (sugg) { $('#rc-input').value = sugg.dataset.sugg; this.send(); return; }
    const cit = e.target.closest('[data-cit-doc]');
    if (cit) { FT.openDoc(cit.dataset.citDoc, +cit.dataset.page || 1, cit.dataset.q || ''); return; }
    const ref = e.target.closest('.ref[data-doc], .source[data-doc]');
    if (ref) {
      const msgEl = ref.closest('.msg');
      const idx = $$('.msg', $('#rc-messages')).indexOf(msgEl);
      const m = this.messages[idx] || this.live;
      const f = (m?.fonti || []).find(x => String(x.chunk_id) === ref.dataset.chunk);
      FT.openDoc(ref.dataset.doc, +ref.dataset.page || 1, f ? f.testo : '');
      return;
    }
    const tog = e.target.closest('[data-toggle-src]');
    if (tog) {
      const list = tog.parentElement.querySelector('[data-src-list]');
      const hidden = list.classList.toggle('hidden');
      tog.querySelector('.ms').textContent = hidden ? 'expand_more' : 'expand_less';
      return;
    }
    const cp = e.target.closest('[data-copy]');
    if (cp) {
      const msg = this.messages[+cp.dataset.copy];
      FT.copy(msg ? this.copyText(msg) : '', 'Risposta');
      const ic = cp.querySelector('.ms'); if (ic) { ic.textContent = 'check'; setTimeout(() => ic.textContent = 'content_copy', 1400); }
    }
  },

  // ── Invio ─────────────────────────────────────────────────────────────────
  async send() {
    const input = $('#rc-input');
    const q = input.value.trim();
    if (!q || this.running) return;
    if (!this.ready().length) return FT.toast('Nessun documento indicizzato nel fascicolo', 'warning');
    input.value = ''; this.autosize(input);
    if (!this.messages.length) $('#rc-messages').innerHTML = '';
    this.messages.push({ role: 'user', content: q });
    $('#rc-messages').insertAdjacentHTML('beforeend', this.msgHtml(this.messages[this.messages.length - 1], this.messages.length - 1));
    const live = { role: 'assistant', content: '', fonti: [] };
    this.live = live;
    $('#rc-messages').insertAdjacentHTML('beforeend', `<div class="msg assistant" id="rc-live"><div class="avatar">${icon('manage_search')}</div>
      <div class="answer"><div class="rc-prog">${progressBlock('rc-prog', 'Ricerca nei documenti', 0.02, 'Cerco nei documenti…')}</div><div class="md hidden"></div><div data-srcs></div></div></div>`);
    this.scrollEnd();
    const el = $('#rc-live');
    const t0 = Date.now();
    const prog = () => $('#rc-prog', el);
    let ntok = 0;
    try {
      const r = await FT.api(`/api/ricerca/${FT.fid}/ask`, { body: { question: q, model: FT.model, mode: this.mode || 'chat', length: this.length || 'media', reasoning: this.reasoning || 'nessuno' } });
      this.running = FT.stream(r.job_id, {
        progress: (ev) => setProgress(prog(), Math.min(0.24, ev.fraction), ev.message),
        sources: (ev) => {
          live.fonti = ev.sources;
          setProgress(prog(), 0.25, ev.sources.length ? `Trovati ${ev.sources.length} passaggi pertinenti · il modello sta leggendo…` : 'Nessun passaggio pertinente');
        },
        token: (ev) => {
          live.content += ev.text;
          ntok++;
          setProgress(prog(), 0.3 + 0.68 * Math.min(1, ntok / 350), `Scrittura della risposta · ${ntok} token`);
          const md = $('.md', el); md.classList.remove('hidden');
          md.innerHTML = this.formatAnswer(live.content, live.fonti);
          this.scrollEnd();
        },
        done: (ev) => {
          setProgress(prog(), 1, 'Completata');
          if (ev.text) live.content = ev.text;
          live.citazioni = ev.citazioni || [];
          live.avviso = ev.avviso || '';
          live.secondi = ev.elapsed || Math.round((Date.now() - t0) / 100) / 10;
          live.modello = FT.model;
        },
        fatal_error: (ev) => { live.content = `Si è verificato un errore: ${ev.message}`; },
      }, () => {
        this.running = null; this.live = null;
        this.messages.push(live);
        el.outerHTML = this.msgHtml(live, this.messages.length - 1);
        this.updateSend(); this.scrollEnd();
      });
      this.updateSend();
    } catch (e) {
      el.remove(); this.messages.pop();
      FT.toast(e.message, 'error');
    }
  },

  stop() { if (this.running) this.running.cancel(); },

  async clear() {
    if (!this.messages.length) return;
    await FT.api(`/api/ricerca/${FT.fid}`, { method: 'DELETE' });
    this.messages = [];
    this.render();
  },
};

window.RC = RC;
document.addEventListener('DOMContentLoaded', () => RC.init());
