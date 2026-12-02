    function populateTimezoneOptions() {
      if (timezoneOptionsLoaded) return;
      timezoneOptionsLoaded = true;
      const dl = document.getElementById('timezone-options');
      if (!dl) return;
      let zones = [];
      try {
        if (Intl && typeof Intl.supportedValuesOf === 'function') {
          zones = Intl.supportedValuesOf('timeZone') || [];
        }
      } catch (e) {}
      if (!zones.length) zones = timezoneFallback.slice();
      zones = Array.from(new Set([...zones, ...timezoneFallback])).sort((a, b) => a.localeCompare(b));
      const frag = document.createDocumentFragment();
      for (const z of zones) {
        const o = document.createElement('option');
        o.value = z;
        frag.appendChild(o);
      }
      dl.appendChild(frag);
    }
    function startTimers() {
      if (timersStarted) return;
      timersStarted = true;
      refreshTimer = setInterval(refresh, 5000);
      countdownTimer = setInterval(tickCountdowns, 1000);
    }

    function loadAuthHeader() {
      try {
        const v = localStorage.getItem(authStorageKey);
        authHeader = (v && typeof v === 'string') ? v : '';
      } catch (e) {
        authHeader = '';
      }
    }

    function saveAuthHeader() {
      try {
        if (authHeader) localStorage.setItem(authStorageKey, authHeader);
      } catch (e) {}
    }

    function clearAuthHeader() {
      authHeader = '';
      try {
        localStorage.removeItem(authStorageKey);
      } catch (e) {}
    }

    function apiFetch(url, opts) {
      const o = opts ? Object.assign({}, opts) : {};
      o.headers = o.headers ? Object.assign({}, o.headers) : {};
      if (authHeader) o.headers['Authorization'] = authHeader;
      if (!('cache' in o)) o.cache = 'no-store';
      return fetch(url, o);
    }

    async function manageApiKey(generate) {
      const output = document.getElementById('generated-api-key');
      const message = document.getElementById('api-key-message');
      const buttons = [document.getElementById('generate-api-key'), document.getElementById('revoke-api-key')];
      if (!window.confirm(generate ? 'Generate a key and replace any existing key?' : 'Revoke the current API key?')) return;
      buttons.forEach(button => button.disabled = true);
      output.value = '';
      output.hidden = true;
      try {
        const response = await apiFetch('/api/auth/key', {
          method: generate ? 'POST' : 'DELETE',
          headers: {'Content-Type': 'application/json'},
          body: '{}'
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'API key update failed.');
        message.textContent = generate ? 'Copy your key now. It is shown only once.' : 'API key revoked.';
        if (generate) {
          output.value = data.api_key;
          output.hidden = false;
          output.select();
        }
      } catch (error) {
        message.textContent = error.message;
      } finally {
        buttons.forEach(button => button.disabled = false);
      }
    }

    document.getElementById('generate-api-key').addEventListener('click', () => manageApiKey(true));
    document.getElementById('revoke-api-key').addEventListener('click', () => manageApiKey(false));

    function showAuthModal(mode) {
      const modal = document.getElementById('auth-modal');
      const sub = document.getElementById('auth-sub');
      const label = document.getElementById('auth-label');
      const hint = document.getElementById('auth-hint');
      const err = document.getElementById('auth-error');
      const pw = document.getElementById('auth-password');
      const btn = document.getElementById('auth-submit');
      const choice = document.getElementById('auth-choice');
      const form = document.getElementById('auth-password-form');

      err.textContent = '';
      btn.disabled = false;

      const isShown = modal.classList.contains('show');
      const modeChanged = (authMode !== mode);
      authMode = mode;
      if (!isShown || modeChanged) {
        pw.value = '';
      }

      if (mode === 'set') {
        sub.textContent = 'Welcome to Seekarr.';
        choice.hidden = false;
        form.hidden = true;
        hint.textContent = 'Minimum 8 characters.';
      } else if (mode === 'set-password') {
        sub.textContent = 'Create a password to secure access to the Seekarr Web UI.';
        choice.hidden = true;
        form.hidden = false;
        label.textContent = 'New Password';
        pw.setAttribute('autocomplete', 'new-password');
        hint.textContent = '';
        btn.textContent = 'Save Password';
      } else {
        sub.textContent = 'Enter your Web UI password to continue.';
        choice.hidden = true;
        form.hidden = false;
        label.textContent = 'Password';
        pw.setAttribute('autocomplete', 'current-password');
        hint.textContent = '';
        btn.textContent = 'Unlock';
      }

      document.body.classList.add('auth-locked');
      modal.classList.add('show');
      setTimeout(() => pw.focus(), 50);
    }

    function showPasswordSetup() {
      showAuthModal('set-password');
    }

    function hideAuthModal() {
      document.getElementById('auth-modal').classList.remove('show');
      document.body.classList.remove('auth-locked');
    }

    function showDeleteInstanceModal(target) {
      deleteInstanceTarget = target || null;
      const modal = document.getElementById('delete-instance-modal');
      const sub = document.getElementById('delete-instance-sub');
      const warning = document.getElementById('delete-instance-warning');
      const err = document.getElementById('delete-instance-error');
      const pw = document.getElementById('delete-instance-password');
      const passwordField = document.getElementById('delete-instance-password-field');
      const btn = document.getElementById('delete-instance-submit');
      const appLabel = String(target?.app || '').toUpperCase();
      const instanceLabel = String(target?.instanceName || `#${target?.instanceId || ''}`).trim();

      if (passwordIsSet) {
        sub.textContent = `Enter your Web UI password to remove ${appLabel} instance "${instanceLabel}".`;
        passwordField.hidden = false;
      } else {
        sub.textContent = `Remove ${appLabel} instance "${instanceLabel}"? This cannot be undone.`;
        passwordField.hidden = true;
      }
      if (target?.discardUnsaved) {
        warning.style.display = 'block';
        warning.textContent = 'You have unsaved configuration changes. Removing this instance will discard them.';
      } else {
        warning.style.display = 'none';
        warning.textContent = '';
      }
      err.textContent = '';
      pw.value = '';
      btn.disabled = false;
      modal.classList.add('show');
      if (passwordIsSet) setTimeout(() => pw.focus(), 50);
    }

    function hideDeleteInstanceModal() {
      document.getElementById('delete-instance-modal').classList.remove('show');
      document.getElementById('delete-instance-error').textContent = '';
      document.getElementById('delete-instance-password').value = '';
      document.getElementById('delete-instance-password-field').hidden = false;
      document.getElementById('delete-instance-submit').disabled = false;
      deleteInstanceTarget = null;
    }

    async function submitDeleteInstance() {
      if (!deleteInstanceTarget) return;
      const msg = document.getElementById('settings-msg');
      const err = document.getElementById('delete-instance-error');
      const pw = document.getElementById('delete-instance-password');
      const btn = document.getElementById('delete-instance-submit');
      const confirmPassword = String(pw.value || '');
      err.textContent = '';
      btn.disabled = true;

      try {
        const r = await apiFetch('/api/instances/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            app: deleteInstanceTarget.app,
            instance_id: deleteInstanceTarget.instanceId,
            confirm_password: confirmPassword,
          }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          err.textContent = data.error || 'Remove failed';
          btn.disabled = false;
          return;
        }
        const deletedKey = `${String(deleteInstanceTarget.app || '').trim().toLowerCase()}:${Number(deleteInstanceTarget.instanceId || 0)}`;
        hideDeleteInstanceModal();
        if (window.settingsOpenSettingsKey === deletedKey) {
          window.settingsOpenSettingsKey = '';
        }
        msg.textContent = 'Instance removed';
        settingsStatusMessage = 'Instance removed';
        syncSettingsSaveFab();
        await loadSettings();
        await refresh();
        showToast('Instance Removed', 'Instance was removed.');
      } catch (e) {
        err.textContent = 'Remove failed';
        btn.disabled = false;
      }
    }

    async function ensureAuth() {
      const modal = document.getElementById('auth-modal');
      if (modal.classList.contains('show')) return;
      if (authInFlight) return;
      authInFlight = true;
      if (!authHeader) loadAuthHeader();
      if (authHeader) {
        const ok = await apiFetch('/api/status').then(r => r.ok).catch(() => false);
        if (ok) {
          hideAuthModal();
          await refresh();
          startTimers();
          authInFlight = false;
          return;
        }
        clearAuthHeader();
      }
      const st = await fetch('/api/auth/status', { cache: 'no-store' }).then(r => r.json()).catch(() => ({}));
      passwordIsSet = !!st.password_set;
      if (st.auth_configured && !passwordIsSet) {
        hideAuthModal();
        await refresh();
        startTimers();
      } else {
        showAuthModal(passwordIsSet ? 'login' : 'set');
      }
      authInFlight = false;
    }

    async function continueWithoutPassword() {
      const err = document.getElementById('auth-error');
      const btn = document.getElementById('auth-no-password');
      err.textContent = '';
      btn.disabled = true;
      try {
        const r = await fetch('/api/auth/bootstrap', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password_enabled: false }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          err.textContent = data.error || 'Failed to save password preference';
          btn.disabled = false;
          return;
        }
        passwordIsSet = false;
        clearAuthHeader();
        hideAuthModal();
        await refresh();
        startTimers();
      } catch (e) {
        err.textContent = 'Failed to save password preference';
        btn.disabled = false;
      }
    }

    let authSettingsRequest = 0;
    async function loadAuthSettings() {
      const statusEl = document.getElementById('settings-auth-status');
      const controls = document.getElementById('settings-auth-controls');
      if (!statusEl || !controls) return;
      const request = ++authSettingsRequest;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 10000);
      let st;
      try {
        const response = await fetch('/api/auth/status', { cache: 'no-store', signal: controller.signal });
        if (!response.ok) throw new Error('Password settings request failed');
        st = await response.json();
      } catch (err) {
        if (request === authSettingsRequest) {
          statusEl.textContent = 'Could not load password settings. Reopen settings to retry.';
          controls.innerHTML = '';
        }
        return;
      } finally {
        clearTimeout(timer);
      }
      if (request !== authSettingsRequest) return;
      const enabled = !!st.password_enabled;
      statusEl.textContent = enabled ? 'Password protection is enabled.' : 'Password protection is disabled. Anyone who can reach this Web UI can use it.';
      controls.innerHTML = `
        ${enabled ? `<div class="field settings-global-field"><div class="label">Current Password</div><input id="settings-auth-current" class="cfg mono" type="password" autocomplete="current-password"/></div>` : ''}
        <div class="field settings-global-field"><div class="label">${enabled ? 'New Password' : 'Password'}</div><input id="settings-auth-new" class="cfg mono" type="password" autocomplete="new-password"/></div>
        <div class="field settings-global-field"><div class="label">Confirm Password</div><input id="settings-auth-confirm" class="cfg mono" type="password" autocomplete="new-password"/></div>
        <div class="field settings-global-field"><div class="label">Actions</div><div class="settings-cache-actions"><button class="btn-mini" id="settings-auth-save" type="button">${enabled ? 'Change Password' : 'Enable Password'}</button>${enabled ? '<button class="btn-mini" id="settings-auth-disable" type="button">Remove Password</button>' : ''}</div></div>
        <div class="subline auth-error" id="settings-auth-error"></div>`;
      document.getElementById('settings-auth-save')?.addEventListener('click', updatePassword);
      document.getElementById('settings-auth-disable')?.addEventListener('click', () => updatePassword(false));
    }

    async function updatePassword(enabled = true) {
      const error = document.getElementById('settings-auth-error');
      const current = String(document.getElementById('settings-auth-current')?.value || '');
      const next = String(document.getElementById('settings-auth-new')?.value || '');
      const confirm = String(document.getElementById('settings-auth-confirm')?.value || '');
      error.textContent = '';
      if (enabled && next !== confirm) {
        error.textContent = 'Passwords do not match';
        return;
      }
      const r = await apiFetch('/api/auth/password', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ enabled, current_password: current, new_password: next }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        error.textContent = data.error || 'Password update failed';
        return;
      }
      if (enabled) {
        authHeader = 'Basic ' + btoa('seekarr:' + next);
        saveAuthHeader();
      } else {
        clearAuthHeader();
      }
      passwordIsSet = enabled;
      await loadAuthSettings();
    }

    async function authSubmit() {
      const btn = document.getElementById('auth-submit');
      const err = document.getElementById('auth-error');
      const pw = String(document.getElementById('auth-password').value || '');
      err.textContent = '';
      btn.disabled = true;

      if (!passwordIsSet && authMode === 'set-password') {
        const r = await fetch('/api/auth/bootstrap', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: pw }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          err.textContent = data.error || 'Failed to set password';
          btn.disabled = false;
          return;
        }
        passwordIsSet = true;
      }

      authHeader = 'Basic ' + btoa('seekarr:' + pw);
      const testOk = await apiFetch('/api/status').then(r => r.ok).catch(() => false);
      if (!testOk) {
        err.textContent = 'Invalid password';
        clearAuthHeader();
        btn.disabled = false;
        return;
      }
      saveAuthHeader();

      hideAuthModal();
      await refresh();
      startTimers();
    }
