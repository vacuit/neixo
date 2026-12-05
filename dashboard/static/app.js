// ═══════════════════════════════════════════════════════════
// NEIXO DASHBOARD — CLIENT ENGINE (Starfield & Live Telemetry)
// ═══════════════════════════════════════════════════════════

(function () {
  'use strict';

  // ── Starfield Simulation ──────────────────────────────────
  const canvas = document.getElementById('starfield-canvas');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    let stars = [];
    let width = 0;
    let height = 0;
    let animId = null;

    function resize() {
      width = window.innerWidth;
      height = window.innerHeight;
      canvas.width = width;
      canvas.height = height;
      const count = Math.min(100, Math.floor((width * height) / 12000));
      stars = [];
      for (let i = 0; i < count; i++) {
        stars.push({
          x: Math.random() * width,
          y: Math.random() * height,
          size: Math.random() * 1.4 + 0.3,
          alpha: Math.random() * 0.7 + 0.2,
          speed: Math.random() * 0.2 + 0.05,
        });
      }
    }

    function render() {
      ctx.clearRect(0, 0, width, height);
      for (let i = 0; i < stars.length; i++) {
        const s = stars[i];
        ctx.fillStyle = `rgba(255, 255, 255, ${s.alpha})`;
        ctx.beginPath();
        ctx.arc(s.x, s.y, s.size, 0, Math.PI * 2);
        ctx.fill();
        s.y -= s.speed;
        if (s.y < 0) {
          s.y = height;
          s.x = Math.random() * width;
        }
      }
      animId = requestAnimationFrame(render);
    }

    window.addEventListener('resize', resize);
    resize();
    render();

    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        if (animId) cancelAnimationFrame(animId);
      } else {
        render();
      }
    });
  }

  // ── Mobile Menu Toggle ────────────────────────────────────
  const menuBtn = document.getElementById('mobile-menu-btn');
  const nav = document.querySelector('.nav');
  if (menuBtn && nav) {
    menuBtn.addEventListener('click', () => {
      nav.classList.toggle('open');
    });
    // Close nav on click outside
    document.addEventListener('click', (e) => {
      if (!nav.contains(e.target) && !menuBtn.contains(e.target)) {
        nav.classList.remove('open');
      }
    });
  }

  // ── Delegated Confirmation & Broken-Art Handlers (CSP-Safe) ─
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    const confirmMsg = form.dataset.confirm;
    if (confirmMsg && !window.confirm(confirmMsg)) {
      e.preventDefault();
    }
  });

  document.addEventListener(
    'error',
    (e) => {
      const target = e.target;
      if (target instanceof HTMLImageElement && target.classList.contains('music-art')) {
        target.classList.add('is-hidden');
      }
    },
    true
  );

  function safeArtUrl(raw) {
    if (typeof raw !== 'string' || !raw.trim()) return null;
    try {
      const u = new URL(raw.trim(), window.location.origin);
      if (u.protocol === 'https:' || u.protocol === 'http:') return u.href;
    } catch {
      return null;
    }
    return null;
  }

  // ── Toast System ──────────────────────────────────────────
  window.showToast = function (message, type = 'info') {
    let container = document.getElementById('toast-container');
    if (!container) {
      container = document.createElement('div');
      container.id = 'toast-container';
      document.body.appendChild(container);
    }
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.classList.add('toast-exit');
      setTimeout(() => toast.remove(), 250);
    }, 3500);
  };

  // ── Live Telemetry Poller (2s interval on Overview) ────────
  const isOverview = window.location.pathname === '/' || window.location.pathname === '';
  if (isOverview) {
    async function fetchTelemetry() {
      if (document.hidden) return;
      try {
        const res = await fetch('/api/telemetry', { cache: 'no-store' });
        if (!res.ok) return;
        const data = await res.json();

        // Update Stat Cards
        const updateElem = (id, val) => {
          const el = document.getElementById(id);
          if (el && el.textContent !== String(val)) {
            el.textContent = val;
          }
        };

        updateElem('stat-latency', data.latency_ms + 'ms');
        updateElem('stat-memory', data.rss_mb + 'MB');
        updateElem('stat-uptime', data.uptime_h + 'h');
        updateElem('stat-guilds', data.guild_count);
        updateElem('stat-members', (data.member_total ?? 0).toLocaleString());
        updateElem('stat-voice', data.voice_count);

        // Update Header Ping Badge
        const pingBadge = document.getElementById('header-ping');
        if (pingBadge) {
          pingBadge.textContent = data.latency_ms + 'ms';
        }

        // Update Active Music Section (safe DOM construction — zero innerHTML)
        const musicContainer = document.getElementById('active-music-section');
        if (musicContainer && Array.isArray(data.active_music)) {
          if (data.active_music.length === 0) {
            const empty = document.createElement('p');
            empty.className = 'sub music-empty';
            empty.textContent = 'No active voice playback at the moment.';
            musicContainer.replaceChildren(empty);
          } else {
            const grid = document.createElement('div');
            grid.className = 'music-grid';
            for (const p of data.active_music) {
              const card = document.createElement('div');
              card.className = 'music-card';

              const highlight = document.createElement('div');
              highlight.className = 'card-highlight';
              card.appendChild(highlight);

              const artUrl = safeArtUrl(p.artwork);
              if (artUrl) {
                const img = document.createElement('img');
                img.className = 'music-art';
                img.src = artUrl;
                img.alt = 'art';
                card.appendChild(img);
              } else {
                const placeholder = document.createElement('div');
                placeholder.className = 'music-art';
                card.appendChild(placeholder);
              }

              const info = document.createElement('div');
              info.className = 'music-info';

              const title = document.createElement('div');
              title.className = 'music-title';
              const titleText = String(p.title ?? 'Unknown Track');
              title.title = titleText;
              title.textContent = titleText;
              info.appendChild(title);

              const author = document.createElement('div');
              author.className = 'music-author';
              const authorText = String(p.author ?? 'Unknown Artist');
              author.title = authorText;
              author.textContent = authorText;
              info.appendChild(author);

              const meta = document.createElement('div');
              meta.className = 'music-meta';

              const guildSpan = document.createElement('span');
              guildSpan.className = 'music-guild';
              guildSpan.textContent = String(p.guild_name ?? '');
              meta.appendChild(guildSpan);

              const chanSpan = document.createElement('span');
              chanSpan.textContent = String(p.channel_name ?? 'Voice');
              meta.appendChild(chanSpan);

              const statusPill = document.createElement('span');
              statusPill.className = p.paused ? 'pill off' : 'pill ok';
              statusPill.textContent = p.paused ? 'paused' : 'playing';
              meta.appendChild(statusPill);

              info.appendChild(meta);
              card.appendChild(info);
              grid.appendChild(card);
            }
            musicContainer.replaceChildren(grid);
          }
        }
      } catch (err) {
        console.debug('telemetry update failed', err);
      }
    }

    setInterval(fetchTelemetry, 2000);
  }

  // ── Client-Side Table Search ──────────────────────────────
  const searchInput = document.getElementById('table-search');
  if (searchInput) {
    searchInput.addEventListener('input', function () {
      const q = this.value.toLowerCase().trim();
      const rows = document.querySelectorAll('table tbody tr, table tr:not(:first-child)');
      rows.forEach((row) => {
        const text = row.textContent.toLowerCase();
        row.classList.toggle('is-hidden', !text.includes(q));
      });
    });
  }

  // ── Targeted Cog Search ───────────────────────────────────
  const cogSearch = document.getElementById('cog-search');
  if (cogSearch) {
    cogSearch.addEventListener('input', function () {
      const q = this.value.toLowerCase().trim();
      const rows = document.querySelectorAll('#cogs-table tbody tr');
      rows.forEach((row) => {
        const text = row.textContent.toLowerCase();
        row.classList.toggle('is-hidden', !text.includes(q));
      });
    });
  }

  // ── Targeted Commands Search & Filter ─────────────────────
  const cmdSearch = document.getElementById('command-search');
  const cmdFilter = document.getElementById('command-status-filter');
  function filterCommands() {
    const q = cmdSearch ? cmdSearch.value.toLowerCase().trim() : '';
    const status = cmdFilter ? cmdFilter.value : 'all';
    const rows = document.querySelectorAll('#commands-table tbody tr');
    rows.forEach((row) => {
      const text = row.textContent.toLowerCase();
      const isEnabled = row.dataset.enabled === 'true';
      const hasAliases = row.dataset.aliases === 'true';

      let matchesStatus = true;
      if (status === 'enabled') matchesStatus = isEnabled;
      else if (status === 'disabled') matchesStatus = !isEnabled;
      else if (status === 'aliases') matchesStatus = hasAliases;

      const matchesText = !q || text.includes(q);
      row.classList.toggle('is-hidden', !(matchesStatus && matchesText));
    });
  }
  if (cmdSearch) cmdSearch.addEventListener('input', filterCommands);
  if (cmdFilter) cmdFilter.addEventListener('change', filterCommands);

  // ── Live Logs Stream on Admin Page ────────────────────────
  const logsBox = document.getElementById('logs');
  if (logsBox) {
    let autoscroll = true;
    logsBox.addEventListener('scroll', () => {
      const nearBottom = logsBox.scrollHeight - logsBox.scrollTop - logsBox.clientHeight < 40;
      autoscroll = nearBottom;
    });

    async function pollLogs() {
      if (document.hidden) return;
      try {
        const res = await fetch('/admin/logs/recent?n=200');
        if (res.ok) {
          const data = await res.json();
          logsBox.textContent = (data.lines || []).join('\n');
          if (autoscroll) {
            logsBox.scrollTop = logsBox.scrollHeight;
          }
        }
      } catch (e) {
        // ignore
      }
    }
    setInterval(pollLogs, 2000);
    pollLogs();
  }

  // ── URL Message Toasts ────────────────────────────────────
  const urlParams = new URLSearchParams(window.location.search);
  const msg = urlParams.get('msg');
  if (msg) {
    window.showToast(msg, msg.startsWith('FAIL') ? 'error' : 'ok');
    const cleanUrl = window.location.pathname;
    window.history.replaceState({}, document.title, cleanUrl);
  }

  // ── Model Test Lab & Bot AI Studio ─────────────────────────
  const modelsLab = document.getElementById('models-lab');
  if (modelsLab) {
    const csrf = modelsLab.dataset.csrf || '';
    const isCreator = modelsLab.dataset.isCreator === 'true';

    // Top summary bar
    const summarySrvModel = document.getElementById('summary-srv-model');
    const summarySrvStatus = document.getElementById('summary-srv-status');
    const summaryDmModel = document.getElementById('summary-dm-model');
    const summaryDmStatus = document.getElementById('summary-dm-status');
    const summaryRosterCount = document.getElementById('summary-roster-count');
    const summaryProviderCount = document.getElementById('summary-provider-count');

    // Subtabs
    const subtabButtons = Array.from(document.querySelectorAll('#models-subnav .subnav-tab'));
    const subtabPanels = Array.from(document.querySelectorAll('.subtab-panel'));

    // Test & Catalog elements
    const providerTabsWrap = document.getElementById('provider-tabs');
    const refreshBtn = document.getElementById('models-refresh-btn');
    const benchProvider = document.getElementById('bench-provider');
    const benchModel = document.getElementById('bench-model');
    const benchDatalist = document.getElementById('bench-models-datalist');
    const benchKeySlot = document.getElementById('bench-key-slot');
    const benchSystem = document.getElementById('bench-system');
    const benchMaxTokens = document.getElementById('bench-max-tokens');
    const benchTemp = document.getElementById('bench-temp');
    const benchPrompt = document.getElementById('bench-prompt');
    const benchTools = document.getElementById('bench-tools');
    const benchRunBtn = document.getElementById('bench-run-btn');
    const benchStatusPill = document.getElementById('bench-status-pill');
    const benchMetrics = document.getElementById('bench-metrics');
    const benchOutput = document.getElementById('bench-output');
    const benchExtras = document.getElementById('bench-extras');
    const benchHistory = document.getElementById('bench-history');
    const clearHistoryBtn = document.getElementById('bench-clear-history');
    const testForm = document.getElementById('model-test-form');

    const searchInputLab = document.getElementById('models-search');
    const filterSelectLab = document.getElementById('models-filter');
    const countPill = document.getElementById('catalog-count-pill');
    const errorBanner = document.getElementById('catalog-error-banner');
    const errorText = document.getElementById('catalog-error-text');
    const tbody = document.getElementById('models-tbody');
    const pingBatchBtn = document.getElementById('catalog-ping-batch-btn');
    const pingStopBtn = document.getElementById('catalog-ping-stop-btn');

    // Bot AI Studio (Server vs DM + Shared + Roster)
    const srvEnabled = document.getElementById('srv-enabled');
    const srvPrimaryModel = document.getElementById('srv-primary-model');
    const srvTemp = document.getElementById('srv-temp');
    const srvTopP = document.getElementById('srv-top-p');
    const srvMaxTokens = document.getElementById('srv-max-tokens');
    const srvTimeout = document.getElementById('srv-timeout');
    const srvVisionTimeout = document.getElementById('srv-vision-timeout');
    const srvHistoryCap = document.getElementById('srv-history-cap');
    const srvReactionEnabled = document.getElementById('srv-reaction-enabled');
    const srvReactionCooldown = document.getElementById('srv-reaction-cooldown');
    const srvFallbacksList = document.getElementById('srv-fallbacks-list');
    const srvFallbackAddSelect = document.getElementById('srv-fallback-add-select');
    const srvFallbackAddBtn = document.getElementById('srv-fallback-add-btn');
    const srvExtraInstructions = document.getElementById('srv-extra-instructions');
    const srvPersonaOverride = document.getElementById('srv-persona-override');
    const srvSaveBtn = document.getElementById('srv-save-btn');
    const srvResetBtn = document.getElementById('srv-reset-btn');

    const dmEnabled = document.getElementById('dm-enabled');
    const dmPrimaryModel = document.getElementById('dm-primary-model');
    const dmTemp = document.getElementById('dm-temp');
    const dmTopP = document.getElementById('dm-top-p');
    const dmMaxTokens = document.getElementById('dm-max-tokens');
    const dmTimeout = document.getElementById('dm-timeout');
    const dmVisionTimeout = document.getElementById('dm-vision-timeout');
    const dmHistoryCap = document.getElementById('dm-history-cap');
    const dmFallbacksList = document.getElementById('dm-fallbacks-list');
    const dmFallbackAddSelect = document.getElementById('dm-fallback-add-select');
    const dmFallbackAddBtn = document.getElementById('dm-fallback-add-btn');
    const dmExtraInstructions = document.getElementById('dm-extra-instructions');
    const dmPersonaOverride = document.getElementById('dm-persona-override');
    const dmSaveBtn = document.getElementById('dm-save-btn');
    const dmResetBtn = document.getElementById('dm-reset-btn');

    const visionModelsList = document.getElementById('vision-models-list');
    const visionAddSelect = document.getElementById('vision-add-select');
    const visionAddBtn = document.getElementById('vision-add-btn');
    const toolsToggleGrid = document.getElementById('tools-toggle-grid');
    const historyTokenBudget = document.getElementById('history-token-budget');
    const sharedSaveBtn = document.getElementById('shared-save-btn');

    const rosterCountPill = document.getElementById('roster-count-pill');
    const rosterAddForm = document.getElementById('roster-add-form');
    const rosterAddProvider = document.getElementById('roster-add-provider');
    const rosterAddId = document.getElementById('roster-add-id');
    const rosterAddName = document.getElementById('roster-add-name');
    const rosterAddVision = document.getElementById('roster-add-vision');
    const rosterAddTools = document.getElementById('roster-add-tools');
    const rosterTbody = document.getElementById('roster-tbody');

    // APIs & Keys Manager
    const providersManagerGrid = document.getElementById('providers-manager-grid');
    const customProviderForm = document.getElementById('custom-provider-form');
    const cpId = document.getElementById('cp-id');
    const cpName = document.getElementById('cp-name');
    const cpUrl = document.getElementById('cp-url');
    const cpKey = document.getElementById('cp-key');
    const cpNote = document.getElementById('cp-note');

    let providerList = [];
    let aiConfigState = null;
    let currentProvider = document.querySelector('.provider-tab')?.dataset.provider || 'nvidia';
    const catalogs = new Map();
    const probeResults = new Map();
    const runHistory = [];
    let batchStopRequested = false;

    function switchSubtab(targetName) {
      subtabButtons.forEach((btn) => {
        btn.classList.toggle('active', btn.dataset.subtab === targetName);
      });
      subtabPanels.forEach((panelEl) => {
        panelEl.classList.toggle('is-hidden', panelEl.id !== `subtab-${targetName}`);
      });
    }

    subtabButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.subtab) switchSubtab(btn.dataset.subtab);
      });
    });

    function createPill(text, variant = '') {
      const span = document.createElement('span');
      span.className = variant ? `pill pill-sm ${variant}` : 'pill pill-sm';
      span.textContent = text;
      return span;
    }

    function fmtCtx(num) {
      if (!num || num <= 0) return null;
      if (num >= 1000000) return `${(num / 1000000).toFixed(1).replace(/\.0$/, '')}M ctx`;
      if (num >= 1000) return `${Math.round(num / 1024)}k ctx`;
      return `${num} ctx`;
    }

    async function postJson(url, payload) {
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
        body: JSON.stringify({ csrf, ...payload }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
      }
      return data;
    }

    function syncKeySlots(providerId) {
      if (!benchKeySlot) return;
      const spec = providerList.find((p) => p.id === providerId);
      let labels = spec?.key_labels || [];
      if (labels.length === 0) {
        const tab = Array.from(document.querySelectorAll('.provider-tab')).find(
          (t) => t.dataset.provider === providerId
        );
        const raw = tab?.dataset.keyLabels || '';
        labels = raw ? raw.split(',').filter(Boolean) : [];
      }
      benchKeySlot.replaceChildren();
      if (labels.length === 0) {
        const opt = document.createElement('option');
        opt.value = '0';
        opt.textContent = 'no key';
        benchKeySlot.appendChild(opt);
        benchKeySlot.disabled = true;
        return;
      }
      benchKeySlot.disabled = false;
      labels.forEach((lbl, idx) => {
        const opt = document.createElement('option');
        opt.value = String(idx);
        opt.textContent = labels.length > 1 ? `#${idx + 1} (${lbl})` : lbl;
        benchKeySlot.appendChild(opt);
      });
    }

    function renderProviderSelectors() {
      if (providerTabsWrap && providerList.length > 0) {
        providerTabsWrap.replaceChildren();
        providerList.forEach((p) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = `provider-tab${p.id === currentProvider ? ' active' : ''}`;
          btn.dataset.provider = p.id;
          btn.dataset.configured = p.configured ? 'true' : 'false';
          btn.dataset.keyLabels = (p.key_labels || []).join(',');

          const top = document.createElement('div');
          top.className = 'provider-tab-top';

          const nameSpan = document.createElement('span');
          nameSpan.className = 'provider-tab-name';
          nameSpan.textContent = p.name;
          top.appendChild(nameSpan);

          const badge = createPill(
            p.configured ? `${p.key_count} ${p.key_count === 1 ? 'key' : 'keys'}` : 'no key',
            p.configured ? 'ok' : 'off'
          );
          top.appendChild(badge);
          btn.appendChild(top);

          const sub = document.createElement('div');
          sub.className = 'provider-tab-sub';
          sub.textContent = p.note || p.base_url;
          btn.appendChild(sub);

          btn.addEventListener('click', () => loadProviderCatalog(p.id, false));
          providerTabsWrap.appendChild(btn);
        });
      }

      [benchProvider, rosterAddProvider].forEach((sel) => {
        if (!sel || providerList.length === 0) return;
        const prev = sel.value;
        sel.replaceChildren();
        providerList.forEach((p) => {
          const opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          sel.appendChild(opt);
        });
        if (providerList.some((p) => p.id === prev)) {
          sel.value = prev;
        }
      });

      if (summaryProviderCount && providerList.length > 0) {
        const cfgCount = providerList.filter((p) => p.configured).length;
        summaryProviderCount.textContent = `${cfgCount}/${providerList.length}`;
      }
    }

    function setActiveProviderUI(providerId) {
      currentProvider = providerId;
      document.querySelectorAll('.provider-tab').forEach((tab) => {
        tab.classList.toggle('active', tab.dataset.provider === providerId);
      });
      if (benchProvider && benchProvider.value !== providerId) {
        benchProvider.value = providerId;
      }
      syncKeySlots(providerId);
    }

    function updateSummaryBanner() {
      if (!aiConfigState) return;
      if (summarySrvModel) summarySrvModel.textContent = aiConfigState.primary_model || '';
      if (summaryDmModel) summaryDmModel.textContent = aiConfigState.dm_primary_model || '';
      if (summarySrvStatus) {
        const on = Boolean(aiConfigState.server?.enabled);
        summarySrvStatus.className = `pill pill-sm ${on ? 'ok' : 'danger'}`;
        summarySrvStatus.textContent = on ? 'active' : 'paused';
      }
      if (summaryDmStatus) {
        const on = Boolean(aiConfigState.dm?.enabled);
        summaryDmStatus.className = `pill pill-sm ${on ? 'ok' : 'danger'}`;
        summaryDmStatus.textContent = on ? 'active' : 'paused';
      }
      const rosterLen = (aiConfigState.roster || []).length;
      if (summaryRosterCount) summaryRosterCount.textContent = String(rosterLen);
      if (rosterCountPill) rosterCountPill.textContent = `${rosterLen} models`;
    }

    function fillRosterSelect(selectEl, selectedVal) {
      if (!selectEl || !aiConfigState) return;
      const roster = aiConfigState.roster || [];
      selectEl.replaceChildren();
      roster.forEach((m) => {
        const opt = document.createElement('option');
        opt.value = m.id;
        opt.textContent = `${m.id} (${m.provider}${m.vision ? ', vision' : ''})`;
        selectEl.appendChild(opt);
      });
      if (selectedVal && roster.some((m) => m.id === selectedVal)) {
        selectEl.value = selectedVal;
      }
    }

    function renderOrderedChain(container, listKey, items) {
      if (!container || !aiConfigState) return;
      container.replaceChildren();
      if (!items || items.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'text-s3 fs-12';
        empty.textContent = 'No fallbacks configured.';
        container.appendChild(empty);
        return;
      }
      items.forEach((mid, idx) => {
        const row = document.createElement('div');
        row.className = 'chain-item';

        const lbl = document.createElement('span');
        lbl.className = 'chain-item-label';
        lbl.textContent = `${idx + 1}. ${mid}`;
        lbl.title = mid;
        row.appendChild(lbl);

        if (isCreator) {
          const btns = document.createElement('div');
          btns.className = 'row-sm';

          const upBtn = document.createElement('button');
          upBtn.type = 'button';
          upBtn.className = 'ghost btn-xs';
          upBtn.textContent = '↑';
          upBtn.disabled = idx === 0;
          upBtn.addEventListener('click', () => {
            const arr = [...(aiConfigState[listKey] || [])];
            if (idx <= 0) return;
            [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
            savePartialConfig({ [listKey]: arr });
          });

          const downBtn = document.createElement('button');
          downBtn.type = 'button';
          downBtn.className = 'ghost btn-xs';
          downBtn.textContent = '↓';
          downBtn.disabled = idx >= items.length - 1;
          downBtn.addEventListener('click', () => {
            const arr = [...(aiConfigState[listKey] || [])];
            if (idx >= arr.length - 1) return;
            [arr[idx], arr[idx + 1]] = [arr[idx + 1], arr[idx]];
            savePartialConfig({ [listKey]: arr });
          });

          const delBtn = document.createElement('button');
          delBtn.type = 'button';
          delBtn.className = 'ghost btn-xs text-danger';
          delBtn.textContent = '×';
          delBtn.addEventListener('click', () => {
            const arr = (aiConfigState[listKey] || []).filter((x) => x !== mid);
            savePartialConfig({ [listKey]: arr });
          });

          btns.appendChild(upBtn);
          btns.appendChild(downBtn);
          btns.appendChild(delBtn);
          row.appendChild(btns);
        }
        container.appendChild(row);
      });
    }

    function renderStudioAndRoster() {
      if (!aiConfigState) return;
      updateSummaryBanner();

      // Server inputs
      const srv = aiConfigState.server || {};
      if (srvEnabled) srvEnabled.checked = Boolean(srv.enabled);
      fillRosterSelect(srvPrimaryModel, aiConfigState.primary_model);
      fillRosterSelect(srvFallbackAddSelect);
      if (srvTemp) srvTemp.value = srv.temperature ?? 0.95;
      if (srvTopP) srvTopP.value = srv.top_p ?? 0.95;
      if (srvMaxTokens) srvMaxTokens.value = srv.max_tokens ?? 350;
      if (srvTimeout) srvTimeout.value = srv.timeout ?? 30;
      if (srvVisionTimeout) srvVisionTimeout.value = srv.vision_timeout ?? 45;
      if (srvHistoryCap) srvHistoryCap.value = srv.history_msg_cap ?? 120;
      if (srvReactionEnabled) srvReactionEnabled.checked = Boolean(srv.reaction_enabled);
      if (srvReactionCooldown) srvReactionCooldown.value = srv.reaction_cooldown ?? 60;
      if (srvExtraInstructions) srvExtraInstructions.value = srv.extra_instructions || '';
      if (srvPersonaOverride) srvPersonaOverride.value = srv.persona_override || '';
      renderOrderedChain(srvFallbacksList, 'server_fallbacks', aiConfigState.server_fallbacks || []);

      // DM inputs
      const dm = aiConfigState.dm || {};
      if (dmEnabled) dmEnabled.checked = Boolean(dm.enabled);
      fillRosterSelect(dmPrimaryModel, aiConfigState.dm_primary_model);
      fillRosterSelect(dmFallbackAddSelect);
      if (dmTemp) dmTemp.value = dm.temperature ?? 0.95;
      if (dmTopP) dmTopP.value = dm.top_p ?? 0.95;
      if (dmMaxTokens) dmMaxTokens.value = dm.max_tokens ?? 350;
      if (dmTimeout) dmTimeout.value = dm.timeout ?? 30;
      if (dmVisionTimeout) dmVisionTimeout.value = dm.vision_timeout ?? 45;
      if (dmHistoryCap) dmHistoryCap.value = dm.history_msg_cap ?? 120;
      if (dmExtraInstructions) dmExtraInstructions.value = dm.extra_instructions || '';
      if (dmPersonaOverride) dmPersonaOverride.value = dm.persona_override || '';
      renderOrderedChain(dmFallbacksList, 'dm_fallbacks', aiConfigState.dm_fallbacks || []);

      // Shared Vision Pool & Tools & Budget
      renderOrderedChain(visionModelsList, 'vision_models', aiConfigState.vision_models || []);
      fillRosterSelect(visionAddSelect);
      if (historyTokenBudget) historyTokenBudget.value = aiConfigState.history_token_budget ?? 150000;

      if (toolsToggleGrid) {
        toolsToggleGrid.replaceChildren();
        const tMap = aiConfigState.tools_enabled || {};
        Object.keys(tMap).forEach((tname) => {
          const lbl = document.createElement('label');
          lbl.className = 'checkbox-inline';
          const cb = document.createElement('input');
          cb.type = 'checkbox';
          cb.dataset.toolName = tname;
          cb.checked = Boolean(tMap[tname]);
          cb.disabled = !isCreator;
          const span = document.createElement('span');
          span.textContent = tname;
          lbl.appendChild(cb);
          lbl.appendChild(span);
          toolsToggleGrid.appendChild(lbl);
        });
      }

      // Roster table
      if (rosterTbody) {
        rosterTbody.replaceChildren();
        const roster = aiConfigState.roster || [];
        if (roster.length === 0) {
          const tr = document.createElement('tr');
          const td = document.createElement('td');
          td.colSpan = 5;
          td.className = 'empty-cell-lg';
          td.textContent = 'No models registered in bot roster.';
          tr.appendChild(td);
          rosterTbody.appendChild(tr);
        } else {
          roster.forEach((m) => {
            const tr = document.createElement('tr');

            const tdId = document.createElement('td');
            const code = document.createElement('code');
            code.className = 'fw-600 text-s0';
            code.textContent = m.id;
            tdId.appendChild(code);
            const sub = document.createElement('div');
            sub.className = 'model-cell-sub';
            sub.textContent = m.name || '';
            tdId.appendChild(sub);
            tr.appendChild(tdId);

            const tdProv = document.createElement('td');
            tdProv.appendChild(createPill(m.provider, m.source === 'custom' ? 'info' : 'off'));
            tr.appendChild(tdProv);

            const tdCaps = document.createElement('td');
            const caps = document.createElement('div');
            caps.className = 'cap-pills';
            if (m.vision) caps.appendChild(createPill('vision', 'ok'));
            if (m.tools) caps.appendChild(createPill('tools', 'off'));
            tdCaps.appendChild(caps);
            tr.appendChild(tdCaps);

            const tdRole = document.createElement('td');
            const roles = document.createElement('div');
            roles.className = 'cap-pills';
            if (m.id === aiConfigState.primary_model) roles.appendChild(createPill('srv active', 'ok'));
            if (m.id === aiConfigState.dm_primary_model) roles.appendChild(createPill('dm active', 'info'));
            if ((aiConfigState.server_fallbacks || []).includes(m.id)) roles.appendChild(createPill('srv fb', 'off'));
            if ((aiConfigState.dm_fallbacks || []).includes(m.id)) roles.appendChild(createPill('dm fb', 'off'));
            if ((aiConfigState.vision_models || []).includes(m.id)) roles.appendChild(createPill('vision pool', 'off'));
            tdRole.appendChild(roles);
            tr.appendChild(tdRole);

            const tdAct = document.createElement('td');
            tdAct.className = 'text-right';
            if (isCreator) {
              const wrap = document.createElement('div');
              wrap.className = 'actions-wrap';

              const srvBtn = document.createElement('button');
              srvBtn.type = 'button';
              srvBtn.className = 'ghost btn-xs';
              srvBtn.textContent = 'Set Srv';
              srvBtn.addEventListener('click', () => savePartialConfig({ primary_model: m.id }));

              const dmBtn = document.createElement('button');
              dmBtn.type = 'button';
              dmBtn.className = 'ghost btn-xs';
              dmBtn.textContent = 'Set DM';
              dmBtn.addEventListener('click', () => savePartialConfig({ dm_primary_model: m.id }));

              const remBtn = document.createElement('button');
              remBtn.type = 'button';
              remBtn.className = 'ghost btn-xs text-danger';
              remBtn.textContent = 'Remove';
              remBtn.addEventListener('click', async () => {
                try {
                  const res = await postJson('/api/models/roster', { action: 'remove', model_id: m.id });
                  aiConfigState = res.config;
                  renderStudioAndRoster();
                  renderCatalogTable();
                  window.showToast(`Removed ${m.id} from bot roster`, 'ok');
                } catch (err) {
                  window.showToast(err.message, 'error');
                }
              });

              wrap.appendChild(srvBtn);
              wrap.appendChild(dmBtn);
              wrap.appendChild(remBtn);
              tdAct.appendChild(wrap);
            }
            tr.appendChild(tdAct);
            rosterTbody.appendChild(tr);
          });
        }
      }
    }

    function renderProvidersManager() {
      if (!providersManagerGrid) return;
      providersManagerGrid.replaceChildren();
      providerList.forEach((p) => {
        const card = document.createElement('div');
        card.className = 'card';

        const hl = document.createElement('div');
        hl.className = 'card-highlight';
        card.appendChild(hl);

        const header = document.createElement('div');
        header.className = 'stat-label';
        const title = document.createElement('span');
        title.textContent = p.name;
        header.appendChild(title);
        header.appendChild(
          createPill(
            p.configured ? `${p.key_count} active` : 'no key',
            p.configured ? 'ok' : 'off'
          )
        );
        card.appendChild(header);

        const urlSub = document.createElement('div');
        urlSub.className = 'font-mono fs-115 text-s3 truncate-cell';
        urlSub.textContent = p.base_url;
        urlSub.title = p.base_url;
        card.appendChild(urlSub);

        const slotsWrap = document.createElement('div');
        slotsWrap.className = 'key-slot-list';
        if (!p.key_slots || p.key_slots.length === 0) {
          const none = document.createElement('div');
          none.className = 'text-s3 fs-12';
          none.textContent = 'No API keys configured yet.';
          slotsWrap.appendChild(none);
        } else {
          p.key_slots.forEach((slot) => {
            const row = document.createElement('div');
            row.className = 'key-slot-row';

            const left = document.createElement('div');
            left.className = 'col';
            const lbl = document.createElement('span');
            lbl.className = 'text-s1 fw-500';
            lbl.textContent = slot.label;
            const prev = document.createElement('code');
            prev.className = 'fs-11 text-s3';
            prev.textContent = slot.preview;
            left.appendChild(lbl);
            left.appendChild(prev);
            row.appendChild(left);

            const right = document.createElement('div');
            right.className = 'row-sm';
            if (isCreator && slot.source === 'env' && slot.env_name) {
              const tBtn = document.createElement('button');
              tBtn.type = 'button';
              tBtn.className = `ghost btn-xs ${slot.enabled ? 'text-warn' : 'text-ok'}`;
              tBtn.textContent = slot.enabled ? 'Disable' : 'Enable';
              tBtn.addEventListener('click', async () => {
                try {
                  const res = await postJson('/api/models/providers', {
                    action: 'toggle_env_key',
                    provider: p.id,
                    env_name: slot.env_name,
                    enabled: !slot.enabled,
                  });
                  providerList = res.providers;
                  aiConfigState = res.config;
                  renderProviderSelectors();
                  renderProvidersManager();
                  syncKeySlots(currentProvider);
                } catch (err) {
                  window.showToast(err.message, 'error');
                }
              });
              right.appendChild(tBtn);
            } else if (isCreator && slot.source === 'dashboard') {
              const dBtn = document.createElement('button');
              dBtn.type = 'button';
              dBtn.className = 'ghost btn-xs text-danger';
              dBtn.textContent = 'Remove';
              dBtn.addEventListener('click', async () => {
                try {
                  const res = await postJson('/api/models/providers', {
                    action: 'remove_key',
                    provider: p.id,
                    slot_id: slot.slot_id,
                  });
                  providerList = res.providers;
                  aiConfigState = res.config;
                  renderProviderSelectors();
                  renderProvidersManager();
                  syncKeySlots(currentProvider);
                  window.showToast('API key removed', 'ok');
                } catch (err) {
                  window.showToast(err.message, 'error');
                }
              });
              right.appendChild(dBtn);
            }
            row.appendChild(right);
            slotsWrap.appendChild(row);
          });
        }
        card.appendChild(slotsWrap);

        if (isCreator) {
          const addForm = document.createElement('form');
          addForm.className = 'row-sm mt-xs';
          const keyInput = document.createElement('input');
          keyInput.type = 'password';
          keyInput.className = 'search-input-box flex-1 font-mono';
          keyInput.placeholder = `Add ${p.name} API key...`;
          keyInput.autocomplete = 'off';
          keyInput.required = true;
          const addBtn = document.createElement('button');
          addBtn.type = 'submit';
          addBtn.className = 'btn btn-sm';
          addBtn.textContent = 'Add Key';
          addForm.appendChild(keyInput);
          addForm.appendChild(addBtn);

          addForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const val = keyInput.value.trim();
            if (!val) return;
            try {
              const res = await postJson('/api/models/providers', {
                action: 'add_key',
                provider: p.id,
                api_key: val,
              });
              keyInput.value = '';
              providerList = res.providers;
              aiConfigState = res.config;
              catalogs.delete(p.id);
              renderProviderSelectors();
              renderProvidersManager();
              syncKeySlots(currentProvider);
              window.showToast(`Key saved for ${p.name}`, 'ok');
            } catch (err) {
              window.showToast(err.message, 'error');
            }
          });
          card.appendChild(addForm);
        }

        const foot = document.createElement('div');
        foot.className = 'row-wrap-md mt-sm';
        const browseBtn = document.createElement('button');
        browseBtn.type = 'button';
        browseBtn.className = 'ghost btn-sm';
        browseBtn.textContent = 'Pull /models';
        browseBtn.addEventListener('click', () => {
          switchSubtab('catalog');
          loadProviderCatalog(p.id, true);
        });
        foot.appendChild(browseBtn);

        if (isCreator && !p.builtin) {
          const delProvBtn = document.createElement('button');
          delProvBtn.type = 'button';
          delProvBtn.className = 'ghost btn-sm text-danger';
          delProvBtn.textContent = 'Delete API';
          delProvBtn.addEventListener('click', async () => {
            try {
              const res = await postJson('/api/models/providers', {
                action: 'delete_custom',
                provider: p.id,
              });
              providerList = res.providers;
              aiConfigState = res.config;
              catalogs.delete(p.id);
              if (currentProvider === p.id && providerList[0]) {
                currentProvider = providerList[0].id;
              }
              renderProviderSelectors();
              renderProvidersManager();
              renderStudioAndRoster();
              window.showToast(`Deleted custom API ${p.name}`, 'ok');
            } catch (err) {
              window.showToast(err.message, 'error');
            }
          });
          foot.appendChild(delProvBtn);
        }
        card.appendChild(foot);
        providersManagerGrid.appendChild(card);
      });
    }

    async function savePartialConfig(payload, toastMsg = 'AI configuration saved & applied live') {
      try {
        const res = await postJson('/api/models/config', payload);
        aiConfigState = res.config;
        catalogs.clear();
        renderStudioAndRoster();
        loadProviderCatalog(currentProvider, false);
        window.showToast(toastMsg, 'ok');
      } catch (err) {
        window.showToast(err.message, 'error');
      }
    }

    async function loadRuntimeState() {
      try {
        const res = await fetch('/api/models/config', { cache: 'no-store' });
        if (!res.ok) return;
        const data = await res.json();
        providerList = data.providers || [];
        aiConfigState = data.config || null;
        renderProviderSelectors();
        renderStudioAndRoster();
        renderProvidersManager();
        syncKeySlots(currentProvider);
      } catch (err) {
        console.debug('failed loading ai config', err);
      }
    }

    function filteredModels() {
      const cat = catalogs.get(currentProvider);
      if (!cat || !Array.isArray(cat.models)) return [];
      const q = (searchInputLab?.value || '').toLowerCase().trim();
      const mode = filterSelectLab?.value || 'all';
      return cat.models.filter((m) => {
        if (q) {
          const hay = `${m.id} ${m.name || ''} ${m.owned_by || ''} ${m.type || ''}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        if (mode === 'chat' && m.type !== 'chat') return false;
        if (mode === 'free' && m.free !== true) return false;
        if (mode === 'vision' && !m.vision) return false;
        if (mode === 'in_bot' && !m.in_bot) return false;
        if (mode === 'ok') {
          const pr = probeResults.get(`${currentProvider}:${m.id}`);
          if (!pr || !pr.ok) return false;
        }
        return true;
      });
    }

    function renderDatalist(models) {
      if (!benchDatalist) return;
      benchDatalist.replaceChildren();
      models.forEach((m) => {
        const opt = document.createElement('option');
        opt.value = m.id;
        benchDatalist.appendChild(opt);
      });
    }

    function renderCatalogTable() {
      if (!tbody) return;
      const cat = catalogs.get(currentProvider);
      if (!cat) {
        tbody.replaceChildren();
        const tr = document.createElement('tr');
        const td = document.createElement('td');
        td.colSpan = 4;
        td.className = 'empty-cell-lg';
        td.textContent = 'Loading /models catalog...';
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      if (cat.error) {
        errorBanner?.classList.remove('is-hidden');
        if (errorText) errorText.textContent = cat.error;
      } else {
        errorBanner?.classList.add('is-hidden');
      }

      const items = filteredModels();
      if (countPill) {
        countPill.textContent = `${items.length} shown · ${cat.count} total${cat.cached ? ' (cached)' : ' (live)'}`;
      }
      renderDatalist(cat.models || []);

      tbody.replaceChildren();
      if (items.length === 0) {
        const tr = document.createElement('tr');
        const td = document.createElement('td');
        td.colSpan = 4;
        td.className = 'empty-cell-lg';
        td.textContent = cat.ok ? 'No models match the current filter.' : 'No models loaded for this provider.';
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      const activeSrv = aiConfigState?.primary_model;
      const activeDm = aiConfigState?.dm_primary_model;
      const rosterIds = new Set((aiConfigState?.roster || []).map((r) => r.id));

      items.forEach((m) => {
        const tr = document.createElement('tr');
        const inBot = rosterIds.size > 0 ? rosterIds.has(m.id) : m.in_bot;
        const isSrv = activeSrv ? activeSrv === m.id : m.is_server_primary;
        const isDm = activeDm ? activeDm === m.id : m.is_dm_primary;

        const tdId = document.createElement('td');
        const code = document.createElement('code');
        code.className = 'fw-600 text-s0';
        code.textContent = m.id;
        tdId.appendChild(code);

        const subParts = [];
        if (m.name && m.name !== m.id) subParts.push(m.name);
        if (m.owned_by) subParts.push(m.owned_by);
        if (subParts.length > 0) {
          const sub = document.createElement('div');
          sub.className = 'model-cell-sub';
          sub.textContent = subParts.join(' · ');
          tdId.appendChild(sub);
        }
        tr.appendChild(tdId);

        const tdCaps = document.createElement('td');
        const caps = document.createElement('div');
        caps.className = 'cap-pills';
        if (isSrv) caps.appendChild(createPill('srv active', 'ok'));
        if (isDm) caps.appendChild(createPill('dm active', 'info'));
        if (inBot) caps.appendChild(createPill('in bot', 'info'));
        if (m.free === true) caps.appendChild(createPill('free', 'ok'));
        if (m.vision) caps.appendChild(createPill('vision', 'ok'));
        if (m.tools === true) caps.appendChild(createPill('tools', 'off'));
        if (m.type && m.type !== 'chat') caps.appendChild(createPill(m.type, 'warn'));
        const ctxStr = fmtCtx(m.context_length);
        if (ctxStr) caps.appendChild(createPill(ctxStr, 'off'));
        if (m.active === false) caps.appendChild(createPill('inactive', 'danger'));
        if (m.running === false) caps.appendChild(createPill('cold', 'off'));
        tdCaps.appendChild(caps);
        tr.appendChild(tdCaps);

        const tdProbe = document.createElement('td');
        const pr = probeResults.get(`${currentProvider}:${m.id}`);
        if (!pr) {
          tdProbe.appendChild(createPill('untested', 'off'));
        } else if (pr.pending) {
          tdProbe.appendChild(createPill('testing...', 'warn'));
        } else if (pr.ok) {
          tdProbe.appendChild(createPill(`ok · ${pr.latency_ms}ms`, 'ok'));
        } else {
          const errTag = pr.status ? `err ${pr.status}` : 'failed';
          const pill = createPill(errTag, 'danger');
          if (pr.error) pill.title = pr.error;
          tdProbe.appendChild(pill);
          if (pr.error) {
            const esub = document.createElement('div');
            esub.className = 'model-cell-sub truncate-cell';
            esub.textContent = pr.error;
            esub.title = pr.error;
            tdProbe.appendChild(esub);
          }
        }
        tr.appendChild(tdProbe);

        const tdAct = document.createElement('td');
        tdAct.className = 'text-right';
        const actWrap = document.createElement('div');
        actWrap.className = 'actions-wrap';

        const loadBtn = document.createElement('button');
        loadBtn.type = 'button';
        loadBtn.className = 'ghost btn-sm';
        loadBtn.textContent = 'Select';
        loadBtn.addEventListener('click', () => {
          setActiveProviderUI(currentProvider);
          if (benchModel) {
            benchModel.value = m.id;
            benchModel.focus();
          }
          modelsLab.scrollIntoView({ behavior: 'smooth', block: 'start' });
        });

        const pingBtn = document.createElement('button');
        pingBtn.type = 'button';
        pingBtn.className = 'btn btn-sm';
        pingBtn.textContent = 'Ping';
        pingBtn.addEventListener('click', () => {
          runModelProbe(currentProvider, m.id, { quickPing: true });
        });

        actWrap.appendChild(loadBtn);
        actWrap.appendChild(pingBtn);

        if (isCreator) {
          const rosterBtn = document.createElement('button');
          rosterBtn.type = 'button';
          rosterBtn.className = `ghost btn-sm ${inBot ? 'text-danger' : 'text-ok'}`;
          rosterBtn.textContent = inBot ? '- Bot' : '+ Bot';
          rosterBtn.addEventListener('click', async () => {
            try {
              const res = await postJson('/api/models/roster', {
                action: inBot ? 'remove' : 'upsert',
                model_id: m.id,
                provider: currentProvider,
                name: m.name || m.id,
                vision: Boolean(m.vision),
                tools: m.tools !== false,
              });
              aiConfigState = res.config;
              renderStudioAndRoster();
              renderCatalogTable();
              window.showToast(inBot ? `Removed ${m.id}` : `Added ${m.id} to bot roster`, 'ok');
            } catch (err) {
              window.showToast(err.message, 'error');
            }
          });
          actWrap.appendChild(rosterBtn);

          const srvUseBtn = document.createElement('button');
          srvUseBtn.type = 'button';
          srvUseBtn.className = 'ghost btn-xs';
          srvUseBtn.textContent = 'Use Srv';
          srvUseBtn.addEventListener('click', async () => {
            try {
              const res = await postJson('/api/models/roster', {
                action: 'upsert',
                model_id: m.id,
                provider: currentProvider,
                name: m.name || m.id,
                vision: Boolean(m.vision),
                tools: m.tools !== false,
                assign: 'server_primary',
              });
              aiConfigState = res.config;
              renderStudioAndRoster();
              renderCatalogTable();
              window.showToast(`Server AI switched to ${m.id}`, 'ok');
            } catch (err) {
              window.showToast(err.message, 'error');
            }
          });
          actWrap.appendChild(srvUseBtn);

          const dmUseBtn = document.createElement('button');
          dmUseBtn.type = 'button';
          dmUseBtn.className = 'ghost btn-xs';
          dmUseBtn.textContent = 'Use DM';
          dmUseBtn.addEventListener('click', async () => {
            try {
              const res = await postJson('/api/models/roster', {
                action: 'upsert',
                model_id: m.id,
                provider: currentProvider,
                name: m.name || m.id,
                vision: Boolean(m.vision),
                tools: m.tools !== false,
                assign: 'dm_primary',
              });
              aiConfigState = res.config;
              renderStudioAndRoster();
              renderCatalogTable();
              window.showToast(`DM AI switched to ${m.id}`, 'ok');
            } catch (err) {
              window.showToast(err.message, 'error');
            }
          });
          actWrap.appendChild(dmUseBtn);
        }

        tdAct.appendChild(actWrap);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      });
    }

    async function loadProviderCatalog(providerId, forceRefresh = false) {
      setActiveProviderUI(providerId);
      if (countPill) countPill.textContent = 'pulling /models...';
      if (!forceRefresh && catalogs.has(providerId)) {
        renderCatalogTable();
        return;
      }
      renderCatalogTable();
      try {
        const res = await fetch(
          `/api/models?provider=${encodeURIComponent(providerId)}&refresh=${forceRefresh ? '1' : '0'}`,
          { cache: 'no-store' }
        );
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        catalogs.set(providerId, data);

        const firstChat = (data.models || []).find((m) => m.active && m.type === 'chat') || (data.models || [])[0];
        if (firstChat && benchModel && (!benchModel.value.trim() || benchProvider?.value === providerId)) {
          const existsInCurrent = (data.models || []).some((m) => m.id === benchModel.value.trim());
          if (!existsInCurrent) {
            benchModel.value = firstChat.id;
          }
        }
        renderCatalogTable();
      } catch (err) {
        catalogs.set(providerId, {
          ok: false,
          provider: providerId,
          count: 0,
          models: [],
          error: `Failed to fetch /models: ${err.message || err}`,
        });
        renderCatalogTable();
      }
    }

    function renderBenchResult(res) {
      if (benchStatusPill) {
        if (res.ok) {
          benchStatusPill.className = 'pill ok';
          benchStatusPill.textContent = `${res.status || 200} ok · ${res.latency_ms}ms`;
        } else {
          benchStatusPill.className = 'pill danger';
          benchStatusPill.textContent = `${res.status ? 'err ' + res.status : 'failed'} · ${res.latency_ms}ms`;
        }
      }
      if (benchMetrics) {
        const parts = [];
        if (res.provider && res.model) parts.push(`${res.provider}:${res.model}`);
        if (res.key_slot) parts.push(res.key_slot);
        if (res.finish_reason) parts.push(`finish=${res.finish_reason}`);
        if (res.usage && res.usage.total_tokens != null) {
          parts.push(`tokens=${res.usage.prompt_tokens ?? '?'}+${res.usage.completion_tokens ?? '?'}`);
        }
        benchMetrics.textContent = parts.join(' · ');
      }
      if (benchOutput) {
        if (res.ok) {
          benchOutput.textContent = res.content || '(empty text content — check tool calls or reasoning below)';
        } else {
          benchOutput.textContent = res.error || 'Unknown error';
        }
      }
      if (benchExtras) {
        benchExtras.replaceChildren();
        let hasExtra = false;
        if (Array.isArray(res.tool_calls) && res.tool_calls.length > 0) {
          hasExtra = true;
          const lbl = document.createElement('div');
          lbl.className = 'field-label';
          lbl.textContent = `Tool Calls (${res.tool_calls.length})`;
          const pre = document.createElement('div');
          pre.className = 'bench-extra-block';
          pre.textContent = res.tool_calls.map((t) => `${t.name}(${t.arguments})`).join('\n');
          benchExtras.appendChild(lbl);
          benchExtras.appendChild(pre);
        }
        if (res.reasoning) {
          hasExtra = true;
          const lbl = document.createElement('div');
          lbl.className = 'field-label';
          lbl.textContent = 'Reasoning / Thinking Trace';
          const pre = document.createElement('div');
          pre.className = 'bench-extra-block';
          pre.textContent = res.reasoning;
          benchExtras.appendChild(lbl);
          benchExtras.appendChild(pre);
        }
        benchExtras.classList.toggle('is-hidden', !hasExtra);
      }
    }

    function renderRunHistory() {
      if (!benchHistory) return;
      benchHistory.replaceChildren();
      if (runHistory.length === 0) {
        const p = document.createElement('p');
        p.className = 'sub text-s3 fs-125';
        p.textContent = 'No runs recorded in this tab yet.';
        benchHistory.appendChild(p);
        return;
      }
      runHistory.forEach((entry) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'history-item';

        const top = document.createElement('div');
        top.className = 'history-item-top';

        const title = document.createElement('code');
        title.className = 'fs-12 text-s0';
        title.textContent = `${entry.provider}:${entry.model}`;
        top.appendChild(title);

        const pill = createPill(
          entry.ok ? `${entry.latency_ms}ms` : `err ${entry.status || '!'}`,
          entry.ok ? 'ok' : 'danger'
        );
        top.appendChild(pill);
        btn.appendChild(top);

        const prev = document.createElement('div');
        prev.className = 'history-preview';
        prev.textContent = entry.ok ? (entry.content || '(tool/empty)') : (entry.error || 'failed');
        btn.appendChild(prev);

        btn.addEventListener('click', () => {
          setActiveProviderUI(entry.provider);
          if (benchModel) benchModel.value = entry.model;
          renderBenchResult(entry);
        });
        benchHistory.appendChild(btn);
      });
    }

    async function runModelProbe(providerId, modelId, opts = {}) {
      const quickPing = Boolean(opts.quickPing);
      const probeKey = `${providerId}:${modelId}`;
      probeResults.set(probeKey, { pending: true });
      renderCatalogTable();

      if (!quickPing && benchStatusPill) {
        benchStatusPill.className = 'pill warn';
        benchStatusPill.textContent = 'running...';
      }
      if (!quickPing && benchRunBtn) {
        benchRunBtn.disabled = true;
      }

      const payload = {
        csrf,
        provider: providerId,
        model: modelId,
        prompt: quickPing ? 'reply with only: ok' : (benchPrompt?.value || 'hi'),
        system_prompt: quickPing ? '' : (benchSystem?.value || ''),
        max_tokens: quickPing ? 32 : Number(benchMaxTokens?.value || 256),
        temperature: quickPing ? 0.2 : Number(benchTemp?.value || 0.7),
        test_tools: quickPing ? false : Boolean(benchTools?.checked),
        key_index: Number(benchKeySlot?.value || 0),
      };

      try {
        const resp = await fetch('/api/models/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (!resp.ok && !data.error) {
          throw new Error(data.detail || `HTTP ${resp.status}`);
        }
        probeResults.set(probeKey, data);
        runHistory.unshift(data);
        if (runHistory.length > 40) runHistory.pop();
        renderBenchResult(data);
        renderRunHistory();
        renderCatalogTable();
        return data;
      } catch (err) {
        const failObj = {
          ok: false,
          provider: providerId,
          model: modelId,
          status: 0,
          latency_ms: 0,
          error: String(err.message || err),
        };
        probeResults.set(probeKey, failObj);
        renderBenchResult(failObj);
        renderCatalogTable();
        return failObj;
      } finally {
        if (!quickPing && benchRunBtn) {
          benchRunBtn.disabled = false;
        }
      }
    }

    // Bind initial provider tabs rendered by Jinja before loadRuntimeState finishes
    document.querySelectorAll('.provider-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        const pid = tab.dataset.provider;
        if (pid) loadProviderCatalog(pid, false);
      });
    });

    if (benchProvider) {
      benchProvider.addEventListener('change', () => {
        loadProviderCatalog(benchProvider.value, false);
      });
    }

    if (refreshBtn) {
      refreshBtn.addEventListener('click', () => {
        loadProviderCatalog(currentProvider, true);
      });
    }

    if (searchInputLab) searchInputLab.addEventListener('input', renderCatalogTable);
    if (filterSelectLab) filterSelectLab.addEventListener('change', renderCatalogTable);

    document.querySelectorAll('.preset-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (benchPrompt && btn.dataset.prompt) benchPrompt.value = btn.dataset.prompt;
        if (benchTools) benchTools.checked = btn.dataset.tools === 'true';
      });
    });

    if (clearHistoryBtn) {
      clearHistoryBtn.addEventListener('click', () => {
        runHistory.length = 0;
        renderRunHistory();
      });
    }

    if (testForm) {
      testForm.addEventListener('submit', (e) => {
        e.preventDefault();
        const pid = benchProvider?.value || currentProvider;
        const mid = (benchModel?.value || '').trim();
        if (!mid) {
          window.showToast('Pick or type a model ID first', 'error');
          return;
        }
        runModelProbe(pid, mid, { quickPing: false });
      });
    }

    if (pingBatchBtn && pingStopBtn) {
      pingBatchBtn.addEventListener('click', async () => {
        const targets = filteredModels().slice(0, 10);
        if (targets.length === 0) return;
        batchStopRequested = false;
        pingBatchBtn.classList.add('is-hidden');
        pingStopBtn.classList.remove('is-hidden');
        for (let i = 0; i < targets.length; i += 1) {
          if (batchStopRequested) break;
          pingStopBtn.textContent = `Stop (${i + 1}/${targets.length})`;
          await runModelProbe(currentProvider, targets[i].id, { quickPing: true });
        }
        pingStopBtn.classList.add('is-hidden');
        pingStopBtn.textContent = 'Stop Ping';
        pingBatchBtn.classList.remove('is-hidden');
      });

      pingStopBtn.addEventListener('click', () => {
        batchStopRequested = true;
      });
    }

    // Studio save/reset & fallback list handlers
    if (srvSaveBtn) {
      srvSaveBtn.addEventListener('click', () => {
        savePartialConfig({
          primary_model: srvPrimaryModel?.value,
          server: {
            enabled: Boolean(srvEnabled?.checked),
            temperature: Number(srvTemp?.value ?? 0.95),
            top_p: Number(srvTopP?.value ?? 0.95),
            max_tokens: Number(srvMaxTokens?.value ?? 350),
            timeout: Number(srvTimeout?.value ?? 30),
            vision_timeout: Number(srvVisionTimeout?.value ?? 45),
            history_msg_cap: Number(srvHistoryCap?.value ?? 120),
            reaction_enabled: Boolean(srvReactionEnabled?.checked),
            reaction_cooldown: Number(srvReactionCooldown?.value ?? 60),
            extra_instructions: srvExtraInstructions?.value || '',
            persona_override: srvPersonaOverride?.value || '',
          },
        }, 'Server AI settings saved & applied live');
      });
    }

    if (srvResetBtn) {
      srvResetBtn.addEventListener('click', () => {
        savePartialConfig({ action: 'reset_server' }, 'Server AI reset to defaults');
      });
    }

    if (dmSaveBtn) {
      dmSaveBtn.addEventListener('click', () => {
        savePartialConfig({
          dm_primary_model: dmPrimaryModel?.value,
          dm: {
            enabled: Boolean(dmEnabled?.checked),
            temperature: Number(dmTemp?.value ?? 0.95),
            top_p: Number(dmTopP?.value ?? 0.95),
            max_tokens: Number(dmMaxTokens?.value ?? 350),
            timeout: Number(dmTimeout?.value ?? 30),
            vision_timeout: Number(dmVisionTimeout?.value ?? 45),
            history_msg_cap: Number(dmHistoryCap?.value ?? 120),
            extra_instructions: dmExtraInstructions?.value || '',
            persona_override: dmPersonaOverride?.value || '',
          },
        }, 'DM AI settings saved & applied live');
      });
    }

    if (dmResetBtn) {
      dmResetBtn.addEventListener('click', () => {
        savePartialConfig({ action: 'reset_dm' }, 'DM AI reset to defaults');
      });
    }

    if (srvFallbackAddBtn) {
      srvFallbackAddBtn.addEventListener('click', () => {
        const mid = srvFallbackAddSelect?.value;
        if (!mid || !aiConfigState) return;
        const arr = [...(aiConfigState.server_fallbacks || [])];
        if (!arr.includes(mid)) arr.push(mid);
        savePartialConfig({ server_fallbacks: arr });
      });
    }

    if (dmFallbackAddBtn) {
      dmFallbackAddBtn.addEventListener('click', () => {
        const mid = dmFallbackAddSelect?.value;
        if (!mid || !aiConfigState) return;
        const arr = [...(aiConfigState.dm_fallbacks || [])];
        if (!arr.includes(mid)) arr.push(mid);
        savePartialConfig({ dm_fallbacks: arr });
      });
    }

    if (visionAddBtn) {
      visionAddBtn.addEventListener('click', () => {
        const mid = visionAddSelect?.value;
        if (!mid || !aiConfigState) return;
        const arr = [...(aiConfigState.vision_models || [])];
        if (!arr.includes(mid)) arr.push(mid);
        savePartialConfig({ vision_models: arr });
      });
    }

    if (sharedSaveBtn) {
      sharedSaveBtn.addEventListener('click', () => {
        const toolsEnabled = {};
        document.querySelectorAll('#tools-toggle-grid input[data-tool-name]').forEach((cb) => {
          toolsEnabled[cb.dataset.toolName] = cb.checked;
        });
        savePartialConfig(
          {
            tools_enabled: toolsEnabled,
            history_token_budget: Number(historyTokenBudget?.value || 150000),
          },
          'Shared tools & budget saved live'
        );
      });
    }

    if (rosterAddForm) {
      rosterAddForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const mid = (rosterAddId?.value || '').trim();
        if (!mid) return;
        try {
          const res = await postJson('/api/models/roster', {
            action: 'upsert',
            provider: rosterAddProvider?.value || 'nvidia',
            model_id: mid,
            name: (rosterAddName?.value || '').trim(),
            vision: Boolean(rosterAddVision?.checked),
            tools: Boolean(rosterAddTools?.checked),
          });
          if (rosterAddId) rosterAddId.value = '';
          if (rosterAddName) rosterAddName.value = '';
          aiConfigState = res.config;
          renderStudioAndRoster();
          renderCatalogTable();
          window.showToast(`Added ${mid} to bot roster`, 'ok');
        } catch (err) {
          window.showToast(err.message, 'error');
        }
      });
    }

    if (customProviderForm) {
      customProviderForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const pid = (cpId?.value || '').trim().toLowerCase();
        try {
          const res = await postJson('/api/models/providers', {
            action: 'upsert_custom',
            provider_id: pid,
            name: (cpName?.value || '').trim(),
            base_url: (cpUrl?.value || '').trim(),
            api_key: (cpKey?.value || '').trim(),
            note: (cpNote?.value || '').trim(),
          });
          if (cpId) cpId.value = '';
          if (cpName) cpName.value = '';
          if (cpUrl) cpUrl.value = '';
          if (cpKey) cpKey.value = '';
          if (cpNote) cpNote.value = '';
          providerList = res.providers;
          aiConfigState = res.config;
          catalogs.delete(pid);
          renderProviderSelectors();
          renderProvidersManager();
          renderStudioAndRoster();
          window.showToast(`Added API ${pid}, pulling /models...`, 'ok');
          switchSubtab('catalog');
          loadProviderCatalog(pid, true);
        } catch (err) {
          window.showToast(err.message, 'error');
        }
      });
    }

    loadRuntimeState().then(() => loadProviderCatalog(currentProvider, false));
  }
})();
