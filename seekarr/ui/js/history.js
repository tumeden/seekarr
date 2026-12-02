    function historyRowHtml(row, activeInst) {
      const appType = String(row.app_type || activeInst.app || '').trim().toLowerCase();
      const instanceId = Number(row.instance_id || activeInst.instance_id || 0);
      const kindMeta = actionKindMeta(row.action_kind, row.item_key);
      const itemUrl = String(row.item_url || '').trim();
      const coverUrl = String(row.cover_url || '').trim();
      const itemOpenArgs = `${JSON.stringify(appType)}, ${JSON.stringify(String(instanceId))}, ${JSON.stringify(String(row.item_key || ''))}, ${JSON.stringify(itemUrl)}`;
      const rowClass = row.item_key ? 'history-entry' : 'history-entry no-cover';
      const dateLabel = fmtTime(row.occurred_at, { includeTime: false }) || '-';
      const timeLabel = fmtTime(row.occurred_at, { includeSeconds: false, omitDate: true }) || '';
      const coverWrapClass = coverUrl ? "" : " is-empty";
      const initial = String(row.title || "?").trim().charAt(0).toUpperCase() || "?";
      const coverHtml = coverUrl
        ? `<img class="history-entry-cover" src="${safe(coverUrl)}" alt="" loading="eager" fetchpriority="high" decoding="async">`
        : "";
      const buttonAttrs = itemUrl ? ` data-item-url="${safe(itemUrl)}"` : "";
      const kindChip = kindMeta.label ? `<span class="history-poster-kind history-poster-kind-${safe(kindMeta.className)}">${safe(kindMeta.label)}</span>` : "";
      const typeLabel = kindMeta.typeLabel ? `<span>${safe(kindMeta.typeLabel)}</span>` : "";
      return `
        <article class="history-list-item history-poster">
          <div class="${rowClass}" data-app="${safe(appType)}" data-instance-id="${safe(String(instanceId))}" data-item-key="${safe(String(row.item_key || ""))}" data-cover-url="${safe(coverUrl)}">
            <div class="history-poster-art">
              <div class="history-entry-cover-wrap${coverWrapClass}" data-initial="${safe(initial)}">${coverHtml}</div>
              ${kindChip}
            </div>
            <div class="history-entry-main">
              <button class="history-entry-title history-entry-link" type="button"${buttonAttrs} onclick='openRecentActionItem(${itemOpenArgs}); return false;'>${safe(row.title || "Untitled search")}</button>
              <div class="history-poster-meta">${typeLabel}<span class="mono" title="${safe(fmtTime(row.occurred_at) || "")}">${safe(timeLabel)}</span></div>
              <div class="history-time-date">${safe(dateLabel)}</div>
            </div>
          </div>
        </article>`;
    }

    function historyDayLabel(row) {
      return fmtTime(row.occurred_at, { includeTime: false }) || 'Unknown date';
    }

    function historyRowsHtml(list, rows, activeInst, start, end) {
      let lastDay = list ? String(list.dataset.lastDay || '') : '';
      let html = '';
      rows.slice(start, end).forEach(row => {
        const day = historyDayLabel(row);
        if (day !== lastDay) {
          html += `<div class="history-day" role="heading" aria-level="3">${safe(day)}</div>`;
          lastDay = day;
        }
        html += historyRowHtml(row, activeInst);
      });
      if (list) list.dataset.lastDay = lastDay;
      return { html, lastDay };
    }

    function historyFilterState() {
      if (!window.historyFilter) window.historyFilter = { q: '', kind: '' };
      return window.historyFilter;
    }

    function filterHistoryRows(rows) {
      const f = historyFilterState();
      const q = String(f.q || '').trim().toLowerCase();
      const kind = String(f.kind || '');
      if (!q && !kind) return rows;
      return rows.filter(row => {
        if (kind && actionKindMeta(row.action_kind, row.item_key).label !== kind) return false;
        if (q && !String(row.title || '').toLowerCase().includes(q)) return false;
        return true;
      });
    }

    function appendHistoryRows(root, rows, activeInst, start, end) {
      const list = root.querySelector('.history-list');
      if (!list) return;
      const { html } = historyRowsHtml(list, rows, activeInst, start, end);
      if (html) list.insertAdjacentHTML('beforeend', html);
      settleActionCoverPaint(list);
      hydrateActionMediaRows(list);
    }

    function updateHistoryLoadMore(root, shown, total) {
      const status = root.querySelector('.history-load-status');
      if (status) status.textContent = total ? `Showing ${Math.min(shown, total)} of ${total} entries` : 'No searches recorded yet.';
    }

    function attachHistoryInfiniteLoader(root, key, rows, activeInst) {
      const sentinel = root.querySelector('.history-scroll-sentinel');
      const loadNext = () => {
        if (window.historyLoadingMore) return;
        window.historyLoadingMore = true;
        if (!window.historyVisibleRows) window.historyVisibleRows = {};
        try {
          let current = Number(window.historyVisibleRows[key] || 48);
          if (current >= rows.length) return;
          let loaded = 0;
          while (current < rows.length && loaded < 120) {
            const next = Math.min(rows.length, current + 48);
            appendHistoryRows(root, rows, activeInst, current, next);
            loaded += next - current;
            current = next;
            window.historyVisibleRows[key] = current;
            updateHistoryLoadMore(root, current, rows.length);
            const rect = sentinel?.getBoundingClientRect();
            if (!rect || rect.top > window.innerHeight + 2600) break;
          }
        } finally {
          window.historyLoadingMore = false;
        }
      };
      const ensureBuffer = () => {
        const rect = sentinel?.getBoundingClientRect();
        if (rect && rect.top < window.innerHeight + 2600) loadNext();
      };
      if (!sentinel || typeof IntersectionObserver === 'undefined') return;
      if (window.historyIntersectionObserver) {
        window.historyIntersectionObserver.disconnect();
      }
      if (window.historyScrollBufferHandler) {
        window.removeEventListener('scroll', window.historyScrollBufferHandler);
        window.removeEventListener('resize', window.historyScrollBufferHandler);
      }
      window.historyScrollBufferHandler = () => {
        if (window.historyScrollBufferFrame) return;
        window.historyScrollBufferFrame = requestAnimationFrame(() => {
          window.historyScrollBufferFrame = null;
          ensureBuffer();
        });
      };
      window.addEventListener('scroll', window.historyScrollBufferHandler, { passive: true });
      window.addEventListener('resize', window.historyScrollBufferHandler, { passive: true });
      window.historyIntersectionObserver = new IntersectionObserver((entries) => {
        if (entries.some(entry => entry.isIntersecting)) loadNext();
      }, { root: null, rootMargin: '2600px 0px', threshold: 0 });
      window.historyIntersectionObserver.observe(sentinel);
      ensureBuffer();
    }

    function renderHistorySection(data, instances, force=false) {
      const runsWrap = document.getElementById('runs-wrap');
      const sh = data.search_history || {};
      if (!window.historyVisibleRows) window.historyVisibleRows = {};
      const filter = historyFilterState();

      const BATCH_SIZE = 48;
      const historyInstances = instances.filter(inst => {
        const key = `${inst.app}:${inst.instance_id}`;
        return Array.isArray(sh[key]) && sh[key].length > 0;
      });

      if (!window.historyActiveTab && historyInstances.length > 0) {
        window.historyActiveTab = `${historyInstances[0].app}:${historyInstances[0].instance_id}`;
      }
      if (
        window.historyActiveTab &&
        !historyInstances.some(inst => `${inst.app}:${inst.instance_id}` === window.historyActiveTab)
      ) {
        window.historyActiveTab = historyInstances.length
          ? `${historyInstances[0].app}:${historyInstances[0].instance_id}`
          : '';
      }

      const activeInst = historyInstances.find(inst => `${inst.app}:${inst.instance_id}` === window.historyActiveTab);
      if (!activeInst) {
        const renderKey = JSON.stringify({ empty: true });
        if (!force && runsWrap.innerHTML && renderKey === lastHistoryRenderKey) return;
        lastHistoryRenderKey = renderKey;
        runsWrap.innerHTML = `
          <div class="card history-card history-empty-card">
            <div class="history-empty-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>
            </div>
            <div class="history-empty">No searches recorded yet.</div>
          </div>`;
        return;
      }

      const key = window.historyActiveTab;
      const allRows = sh[key] || [];
      const rows = filterHistoryRows(allRows);
      const visibleRows = Math.min(rows.length, Math.max(BATCH_SIZE, Number(window.historyVisibleRows[key] || BATCH_SIZE)));
      window.historyVisibleRows[key] = visibleRows;
      const renderKey = JSON.stringify({
        tabs: historyInstances.map(inst => `${inst.app}:${inst.instance_id}:${inst.instance_name || ''}:${(sh[`${inst.app}:${inst.instance_id}`] || []).length}`),
        active: key,
        filter,
        visibleRows,
        total: rows.length,
        rows: rows.slice(0, visibleRows).map(row => [
          row.id || '',
          row.item_key || '',
          row.item_url || '',
          row.cover_url || '',
          row.title || '',
          row.occurred_at || '',
        ]),
      });
      if (!force && runsWrap.innerHTML && renderKey === lastHistoryRenderKey) {
        attachHistoryInfiniteLoader(runsWrap, key, rows, activeInst);
        return;
      }
      lastHistoryRenderKey = renderKey;

      const sourcesHtml = historyInstances.map(inst => {
        const instKey = `${inst.app}:${inst.instance_id}`;
        const count = (sh[instKey] || []).length;
        const isActive = instKey === key;
        return `
          <button class="history-tab-item ${isActive ? 'active' : ''}" data-app="${safe(inst.app)}" onclick='window.setHistoryTab(${JSON.stringify(instKey)}); return false;' type="button" role="tab" aria-selected="${isActive ? 'true' : 'false'}">
            <span class="history-tab-app">${safe(inst.app).toUpperCase()}</span>
            <span class="history-tab-name">${safe(inst.instance_name)}</span>
            <span class="history-tab-count mono">${count}</span>
          </button>`;
      }).join('');

      const kinds = [];
      allRows.forEach(row => {
        const label = actionKindMeta(row.action_kind, row.item_key).label;
        if (label && !kinds.includes(label)) kinds.push(label);
      });
      const kindOptions = [`<option value="">All types</option>`]
        .concat(kinds.map(k => `<option value="${safe(k)}" ${filter.kind === k ? 'selected' : ''}>${safe(k)}</option>`))
        .join('');

      let bodyHtml;
      if (rows.length) {
        bodyHtml = historyRowsHtml(null, rows, activeInst, 0, visibleRows).html;
      } else if (allRows.length) {
        bodyHtml = '<div class="history-empty">No searches match this filter.</div>';
      } else {
        bodyHtml = '<div class="history-empty">No searches recorded yet.</div>';
      }

      runsWrap.innerHTML = `
        <div class="history-v3">
          <div class="history-tabs-bar" role="tablist" aria-label="Instances">${sourcesHtml}</div>
          <div class="history-filterbar">
            <div class="history-search">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
              <input class="cfg" id="history-search" type="search" placeholder="Search by title..." value="${safe(filter.q || '')}" autocomplete="off" aria-label="Filter history by title"/>
            </div>
            <select class="cfg history-kind-select" id="history-kind" aria-label="Filter by type">${kindOptions}</select>
            <div class="history-filter-note">Times in ${safe(getTimeZoneLabel())}</div>
          </div>
          <div class="history-list history-poster-grid">${bodyHtml}</div>
          <div class="history-load-panel">
            <div class="history-load-status">${rows.length ? `Showing ${Math.min(visibleRows, rows.length)} of ${rows.length} entries` : ''}</div>
          </div>
          <div class="history-scroll-sentinel" aria-hidden="true"></div>
        </div>`;

      const kindSelect = runsWrap.querySelector('#history-kind');
      if (kindSelect) kindSelect.addEventListener('change', () => window.setHistoryKind(kindSelect.value));

      const list = runsWrap.querySelector('.history-list');
      if (list && rows.length) list.dataset.lastDay = historyDayLabel(rows[Math.max(0, visibleRows - 1)]);
      const search = runsWrap.querySelector('#history-search');
      if (search) {
        search.addEventListener('input', () => {
          const pos = search.selectionStart;
          historyFilterState().q = search.value;
          if (!window.historyVisibleRows) window.historyVisibleRows = {};
          window.historyVisibleRows[key] = BATCH_SIZE;
          if (!statusData) return;
          const all = Array.isArray(statusData.config?.instances) ? statusData.config.instances : [];
          renderHistorySection(statusData, all, true);
          const next = document.getElementById('history-search');
          if (next) {
            next.focus();
            try { next.setSelectionRange(pos, pos); } catch (e) {}
          }
        });
      }
      settleActionCoverPaint(runsWrap);
      hydrateActionMediaRows(runsWrap);
      attachHistoryInfiniteLoader(runsWrap, key, rows, activeInst);
    }

    window.setHistoryKind = function setHistoryKind(kind) {
      historyFilterState().kind = String(kind || '');
      if (!window.historyVisibleRows) window.historyVisibleRows = {};
      if (window.historyActiveTab) window.historyVisibleRows[window.historyActiveTab] = 48;
      if (!statusData) return;
      const instances = Array.isArray(statusData.config?.instances) ? statusData.config.instances : [];
      renderHistorySection(statusData, instances, true);
    };

    window.setHistoryTab = function setHistoryTab(key) {
      if (window.historyIntersectionObserver) {
        window.historyIntersectionObserver.disconnect();
        window.historyIntersectionObserver = null;
      }
      if (window.historyScrollBufferHandler) {
        window.removeEventListener('scroll', window.historyScrollBufferHandler);
        window.removeEventListener('resize', window.historyScrollBufferHandler);
        window.historyScrollBufferHandler = null;
      }
      if (!window.historyVisibleRows) window.historyVisibleRows = {};
      window.historyActiveTab = key;
      historyFilterState().kind = "";
      window.historyVisibleRows[key] = 48;
      if (!statusData) return;
      const instances = Array.isArray(statusData.config?.instances) ? statusData.config.instances : [];
      renderHistorySection(statusData, instances, true);
    };
