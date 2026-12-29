    async function refresh() {
      const r = await apiFetch('/api/status');
      if (r.status === 401) {
        await ensureAuth();
        return;
      }
      const data = await r.json();
      statusData = data;
      activeTimeZone = String(data?.config?.app?.quiet_hours_timezone || '').trim();
      activeDateFormat = normalizeDateFormat(data?.config?.app?.date_format);
      activeClockFormat = normalizeTimeFormat(data?.config?.app?.time_format);
      const ver = data.version || {};
      const versionChip = document.getElementById('version-chip');
      if (versionChip) {
        versionChip.textContent = `Version ${safe(ver.current || '-')}`;
      }
      const updateChip = document.getElementById('update-chip');
      if (updateChip) {
        if (ver.update_available) {
          updateChip.style.display = 'inline';
          updateChip.href = String(ver.release_url || 'https://github.com/tumeden/seekarr/releases/latest');
          updateChip.title = ver.latest ? `Latest: ${ver.latest}` : 'Update available';
        } else {
          updateChip.style.display = 'none';
        }
      }
      
      const rs = data.run_state || {};
      updateRunStatusPill(rs);

      const hb = data.scheduler_heartbeat || null;
      const hbMs = hb ? Date.parse(hb) : NaN;
      const alive = Number.isFinite(hbMs) && (Date.now() - hbMs) < 120000;
      // We don't surface "scheduler online" as a top-level badge, but we still use it for notes.

      const syncMap = {};
      for (const s of data.sync_status || []) {
        syncMap[`${s.app_type}:${s.instance_id}`] = s;
      }



      const instances = Array.isArray(data.config?.instances) ? data.config.instances : [];
      if (Array.isArray(data.config?.instances) && !instances.length) window.openOnboarding?.();
      for (const app of ['radarr', 'sonarr']) {
        const badge = document.getElementById(`nav-count-${app}`);
        if (!badge) continue;
        const count = instances.filter(inst => String(inst.app || '').toLowerCase() === app).length;
        badge.textContent = String(count);
        badge.hidden = count === 0;
      }
      const dashboardInstances = instances.filter(inst =>
        !!inst.enabled &&
        !!String(inst.arr_url || '').trim() &&
        !!inst.api_key_set
      );
      const cards = document.getElementById('instance-cards');
      cards.setAttribute('data-count', String(dashboardInstances.length));
      const expandedInstances = new Set(Array.from(cards.querySelectorAll('details[data-instance-key][open]'), el => el.dataset.instanceKey));
      const focusedDetailsKey = document.activeElement?.matches('details[data-instance-key] > summary')
        ? document.activeElement.parentElement.dataset.instanceKey : '';
      cards.innerHTML = '';
      const addInstanceTile = (app, label, sub) => `
        <button class="settings-add-tile dashboard-add-instance-tile" data-dashboard-add-instance="${safe(app)}" type="button">
          <span class="settings-add-tile-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>
          </span>
          <span class="settings-add-tile-copy">
            <span class="settings-add-tile-title">Add ${safe(label)}</span>
            <span class="settings-add-tile-sub">${safe(sub)}</span>
          </span>
        </button>
      `;
      const addInstanceTiles = `
        <div class="dashboard-add-instance-grid">
          ${addInstanceTile('radarr', 'Radarr', 'Add a movie server')}
          ${addInstanceTile('sonarr', 'Sonarr', 'Add a series server')}
        </div>
      `;
      if (!instances.length) {
        cards.innerHTML = `<div class="card empty-state-card"><div class="section-head empty-state-head"><h3>Welcome to Seekarr</h3><div class="subline">Connect your first server to schedule searches for missing movies or episodes. Choose the service you want to set up first.</div></div>${addInstanceTiles}</div>`;
      } else if (!dashboardInstances.length) {
        cards.innerHTML = `<div class="card empty-state-card"><div class="section-head empty-state-head"><h3>Connect your first server</h3><div class="subline">Choose a service to finish its connection settings. Enable the instance when you’re ready for scheduled searches.</div></div>${addInstanceTiles}</div>`;
      }
      const appIcon = (app) => app === 'sonarr'
        ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="7" width="20" height="14" rx="2"></rect><polyline points="17 2 12 7 7 2"></polyline></svg>'
        : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="2" width="20" height="20" rx="2.18"></rect><line x1="7" y1="2" x2="7" y2="22"></line><line x1="17" y1="2" x2="17" y2="22"></line><line x1="2" y1="12" x2="22" y2="12"></line><line x1="2" y1="7" x2="7" y2="7"></line><line x1="2" y1="17" x2="7" y2="17"></line><line x1="17" y1="17" x2="22" y2="17"></line><line x1="17" y1="7" x2="22" y2="7"></line></svg>';
      let cardsHtml = '';
      for (const i of dashboardInstances) {
        const key = `${i.app}:${i.instance_id}`;
        const s = syncMap[key] || {};
        const used = Number((data.rate_status?.[key]?.used) ?? 0);
        const cap = Number(i.rate_cap ?? 0);
        const lr = (data.instance_last_run && data.instance_last_run[key]) ? data.instance_last_run[key] : null;
        const lrs = lr && lr.stats ? lr.stats : {};
        const cd = fmtCountdown(s.next_sync_time);
        const due = Date.parse(s.next_sync_time) <= Date.now();
        const runningThis =
          !!rs.running &&
          rs.active_app_type === i.app &&
          Number(rs.active_instance_id) === Number(i.instance_id);

        let statusText = 'Waiting';
        let statusClass = 'waiting';
        if (!i.enabled) {
          statusText = 'Off';
          statusClass = 'off';
        } else if (runningThis) {
          statusText = 'Running';
          statusClass = 'running';
        } else if (due) {
          statusText = 'Due';
          statusClass = 'due';
        }

        let note = '';
        if (due && !runningThis) {
          if (rs.running) note = 'Waiting for the active run to finish';
          else if (!alive) note = 'No recent scheduler heartbeat';
        }
        const pct = cap > 0 ? Math.min(100, Math.round((used / cap) * 100)) : 0;
        const barClass = (used >= cap && cap > 0) ? 'bar cap' : 'bar';
        const canForce = !!i.enabled;
        const disabledAttr = (!canForce || !!rs.running) ? 'disabled' : '';
        const runTitle = runningThis ? 'Run in progress' : (canForce ? 'Run now' : 'Run unavailable');
        const statusHtml = statusClass === 'waiting' ? '' : `<span class="status ${statusClass}">${statusText}</span>`;
        const browserUrl = i.arr_external_url || i.arr_url;
        const safeUrl = browserUrl ? safe(browserUrl) : 'URL not set';
        const normalizedUrl = normalizeExternalUrl(browserUrl);
        const dashboardUrlHtml = normalizedUrl
          ? `<a class="instance-link mono" href="${safe(normalizedUrl)}" target="_blank" rel="noopener noreferrer">${safeUrl}</a>`
          : `<span class="mono">${safeUrl}</span>`;
        cardsHtml += `
          <article class="instance-card ic" data-app="${safe(i.app)}">
            <header class="ic-head">
              <span class="ic-app-icon" aria-hidden="true">${appIcon(String(i.app || '').toLowerCase())}</span>
              <div class="ic-identity">
                <div class="ic-name-row">
                  <span class="instance-name">${safe(i.instance_name)}</span>
                  <span class="instance-id">#${safe(i.instance_id)}</span>
                  <span class="ic-app-label">${safe(i.app).toUpperCase()}</span>
                </div>

              </div>
              <div class="ic-actions">
                ${statusHtml}
                <button class="card-icon-btn" data-open-settings-app="${safe(i.app)}" data-open-settings-id="${safe(i.instance_id)}" type="button" title="Settings" aria-label="Settings">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"></path></svg>
                </button>
                <button class="ic-run-btn" data-force-app="${safe(i.app)}" data-force-id="${safe(i.instance_id)}" ${disabledAttr} type="button" title="${runTitle}" aria-label="${runTitle}">
                  <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 5.5v13a1 1 0 0 0 1.52.85l10.5-6.5a1 1 0 0 0 0-1.7L8.52 4.65A1 1 0 0 0 7 5.5z"></path></svg>
                  <span>Run now</span>
                </button>
              </div>
            </header>
            <div class="ic-body">
              <div class="ic-countdown">
                <div class="ic-label">${runningThis ? 'Current run' : 'Scheduled run'}</div>
                <div class="big-countdown ${due && !runningThis ? 'due' : ''}" ${!runningThis && cd ? `data-next-sync="${safe(s.next_sync_time)}"` : ''}>${runningThis ? 'Running' : cd || 'Pending'}</div>

                ${note ? `<div class="countdown-note warn">${note}</div>` : ''}
              </div>
              <div class="ic-rate">
                <div class="ic-label">Rate window (${safe(i.rate_window_minutes)}m)</div>
                <div class="ic-rate-value"><span class="mono rate-value">${used}</span><span class="ic-rate-cap mono">/ ${cap}</span></div>
                <div class="progress">
                  <div class="${barClass}" style="width:${pct}%;"></div>
                </div>

              </div>
            </div>
            <details class="ic-details" data-instance-key="${safe(key)}" ${expandedInstances.has(key) ? 'open' : ''}>
              <summary>Details</summary>
              <div class="ic-detail-content">
                <div class="instance-meta">${dashboardUrlHtml}</div>
                ${!runningThis && cd ? `<div class="subline mono">Scheduled for ${safe(fmtTime(s.next_sync_time))} (${safe(getTimeZoneLabel())})</div>` : ''}
                <div class="ic-rate-foot">${pct}% of searches used</div>
                <dl class="ic-stats">
              <div><dt>Wanted</dt><dd>${safe(lrs.wanted_count ?? '-')}</dd></div>
              <div><dt>Triggered</dt><dd class="text-success">${safe(lrs.actions_triggered ?? '-')}</dd></div>
              <div><dt>Interval</dt><dd>${safe(i.interval_minutes)}m</dd></div>
              <div><dt>Retry</dt><dd>${safe(i.item_retry_hours)}h</dd></div>
              <div><dt>Window</dt><dd>${safe(i.rate_window_minutes)}m</dd></div>
              <div class="ic-stat-wide"><dt>Last Sync</dt><dd class="mono metric-time">${fmtTime(s.last_sync_time) || '-'}</dd></div>
                </dl>
              </div>
            </details>
          </article>
        `;
      }
      if (cardsHtml) cards.innerHTML = cardsHtml;
      if (focusedDetailsKey) {
        const focused = Array.from(cards.querySelectorAll('details[data-instance-key]')).find(el => el.dataset.instanceKey === focusedDetailsKey);
        focused?.querySelector('summary')?.focus({ preventScroll: true });
      }

      renderHistorySection(data, instances);

      const actionsEl = document.getElementById('recent-actions');
      const instanceNameMap = new Map(
        instances.map(inst => [`${String(inst.app || '').toLowerCase()}:${Number(inst.instance_id || 0)}`, String(inst.instance_name || '').trim()])
      );
      const actions = Array.isArray(data.recent_actions)
        ? data.recent_actions.map(a => ({
            ts: a.occurred_at,
            app_type: a.app_type,
            instance_id: a.instance_id,
            instance_name: a.instance_name,
            item_key: a.item_key,
            action_kind: a.action_kind,
            item_url: a.item_url,
            cover_url: a.cover_url,
            title: a.title,
          }))
        : (Array.isArray(rs.recent_actions) ? rs.recent_actions : []);
      const recentActionsRenderKey = JSON.stringify(actions.slice(0, 12).map(a => [
        a.ts || '',
        a.app_type || '',
        a.instance_id || '',
        a.instance_name || '',
        a.item_key || '',
        a.action_kind || '',
        a.item_url || '',
        a.cover_url || '',
        a.title || '',
      ]));
      if (recentActionsRenderKey === lastRecentActionsRenderKey && actionsEl.innerHTML) {
        tickCountdowns();
        return;
      }
      lastRecentActionsRenderKey = recentActionsRenderKey;
      if (!actions.length) {
        actionsEl.innerHTML = '<div class="recent-actions-empty">No recent searches recorded yet.</div>';
      } else {
        actionsEl.innerHTML = actions.slice(0, 12).map(a => {
          const appType = String(a.app_type || '').trim().toLowerCase();
          const instanceId = Number(a.instance_id || 0);
          const currentInstanceName = instanceNameMap.get(`${appType}:${instanceId}`) || String(a.instance_name || '').trim();
          const sourceLabel = currentInstanceName ? `${appLabel(appType)} / ${currentInstanceName}` : appLabel(appType);
          const kindMeta = actionKindMeta(a.action_kind, a.item_key);
          const itemUrl = String(a.item_url || '').trim();
          const coverUrl = String(a.cover_url || '').trim();
          const itemOpenArgs = `${JSON.stringify(appType)}, ${JSON.stringify(String(instanceId))}, ${JSON.stringify(String(a.item_key || ''))}, ${JSON.stringify(itemUrl)}`;
          const rowClass = a.item_key ? 'recent-action-row' : 'recent-action-row no-cover';
          const coverWrapClass = (a.item_key && coverUrl) ? '' : ' is-empty';
          const coverHtml = coverUrl
            ? `<img class="recent-action-cover" src="${safe(coverUrl)}" alt="" loading="eager" fetchpriority="high" decoding="async">`
            : '';
          const buttonAttrs = itemUrl ? ` data-item-url="${safe(itemUrl)}"` : '';
          return `
            <div class="${rowClass}" data-app="${safe(appType)}" data-instance-id="${safe(String(instanceId))}" data-item-key="${safe(String(a.item_key || ''))}" data-cover-url="${safe(coverUrl)}">
              <div class="recent-action-cover-wrap${coverWrapClass}">${coverHtml}</div>
              <div class="recent-action-time mono" title="${safe(fmtTime(a.ts) || '')}">${safe(fmtRecentActionStamp(a.ts) || '--')}</div>
              <div class="recent-action-main">
                <button class="recent-action-title recent-action-link" type="button"${buttonAttrs} onclick='openRecentActionItem(${itemOpenArgs}); return false;'>${safe(a.title || 'Untitled search')}</button>
                <div class="recent-action-meta">${renderActionMetaBadges(kindMeta, sourceLabel)}</div>
              </div>
            </div>
          `;
        }).join('');
      }
      settleActionCoverPaint(actionsEl);
      hydrateActionMediaRows(actionsEl);
      tickCountdowns();
    }
