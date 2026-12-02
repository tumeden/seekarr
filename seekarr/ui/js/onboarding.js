(() => {
  const dialog = document.querySelector('#onboarding');
  const form = dialog.querySelector('form');
  const next = form.querySelector('[type=submit]');
  const back = form.querySelector('#ob-back');
  const message = form.querySelector('.ob-message');
  const address = form.elements.address;
  const key = form.elements.key;
  const names = { radarr: 'Radarr', sonarr: 'Sonarr' };
  let services = [];
  const drafts = {};
  let step = 0;
  let shown = false;
  let busy = false;
  const skip = form.querySelector('#ob-skip');
  const skipKey = 'seekarr.onboarding.skipped';
  skip.onclick = () => {
    if (busy) return;
    localStorage.setItem(skipKey, '1');
    dialog.close();
  };
  dialog.addEventListener('close', () => {
    for (const service of Object.keys(drafts)) delete drafts[service];
    key.value = '';
  });

  function clearFieldError() {
    for (const input of [address, key]) {
      input.removeAttribute('aria-invalid');
      input.removeAttribute('aria-describedby');
    }
    message.textContent = '';
  }
  form.addEventListener('input', clearFieldError);

  function render() {
    clearFieldError();
    const app = services[step - 1];
    form.querySelector('#ob-choice').hidden = step !== 0;
    form.querySelector('#ob-connect').hidden = !app;
    dialog.querySelector('.ob-step').textContent = app ? 'Connect your services (' + step + ' of ' + services.length + ')' : 'Welcome to Seekarr';
    dialog.querySelector('h2').textContent = app ? 'Connect ' + names[app] : 'What do you use?';
    address.required = key.required = Boolean(app);
    address.value = drafts[app]?.arr_url || '';
    key.value = drafts[app]?.arr_api_key || '';
    address.placeholder = app === 'radarr' ? 'http://radarr:7878' : 'http://sonarr:8989';
    back.hidden = !step;
    next.textContent = app ? (step === services.length ? 'Test and enable searches' : 'Test and continue') : 'Continue';
    message.textContent = '';
    if (dialog.open) (app ? address : form.querySelector('input')).focus();
  }

  window.openOnboarding = () => {
    if (shown || localStorage.getItem(skipKey)) return;
    shown = true;
    render();
    dialog.showModal();
  };
  dialog.addEventListener('cancel', event => {
    if (busy) event.preventDefault();
  });
  back.onclick = () => {
    if (busy) return;
    if (services[step - 1]) drafts[services[step - 1]] = {arr_url: address.value, arr_api_key: key.value};
    step--;
    render();
  };

  async function post(path, payload) {
    const response = await apiFetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    const result = await response.json();
    if (!response.ok || result.ok === false) {
      const error = new Error(result.error || 'Request failed. Try again.');
      error.field = result.field;
      throw error;
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    if (step === 0) {
      services = Array.from(form.querySelectorAll('input:checked'), input => input.value);
      if (!services.length) {
        message.textContent = 'Select Radarr, Sonarr, or both to continue.';
        return;
      }
    } else if (step <= services.length) {
      busy = skip.disabled = next.disabled = back.disabled = address.readOnly = key.readOnly = true;
      try {
        const app = services[step - 1];
        drafts[app] = {...newSettingsInstance(app), enabled: true, arr_url: address.value.trim(), arr_api_key: key.value.trim()};
        message.textContent = 'Testing connection…';
        await post('/api/instances/test_connection', drafts[app]);
        if (step === services.length) {
          await post('/api/settings', {app: statusData.config.app, instances: services.map(service => drafts[service])});
          dialog.close();
          await refresh();
          startSpotlightTour();
          return;
        }
      } catch (error) {
        const input = {address, key}[error.field];
        if (input) {
          input.setAttribute('aria-invalid', 'true');
          input.setAttribute('aria-describedby', message.id);
          input.focus();
        }
        message.textContent = error.message;
        return;
      } finally {
        busy = skip.disabled = next.disabled = back.disabled = address.readOnly = key.readOnly = false;
      }
    }
    step++;
    render();
  };
})();

function startSpotlightTour() {
  const mask = document.querySelector('#ob-spotlight');
  const coach = document.querySelector('#ob-coach');
  const leader = document.querySelector('#ob-leader');
  const skip = coach.querySelector('button');
  const next = coach.querySelector('#ob-continue');
  setSection('dashboard');
  const instanceSteps = [];
  for (const button of document.querySelectorAll('#instance-cards [data-open-settings-app]')) {
    const {openSettingsApp: app, openSettingsId: id} = button.dataset;
    const instance = statusData.config.instances.find(item => item.app === app && String(item.instance_id) === id);
    const name = instance?.instance_name || app;
    if (instanceSteps.length) {
      instanceSteps.push(['.nav-control[data-section="dashboard"]', 'Return to Dashboard to find the next instance.']);
    }
    instanceSteps.push(
      [`[data-open-settings-app="${app}"][data-open-settings-id="${id}"]`, `Open the gear on the ${name} card to see its settings.`],
      [`.settings-instance-card[data-key="${app}:${id}"] [data-close-instance-settings]`, `These settings control the search schedule and search types for ${name}. Close this panel to continue.`]
    );
  }
  const steps = [
    ...instanceSteps,
    ['.nav-control[data-section="runs"]', 'Open History to review the movies and episodes Seekarr has searched for.'],
    ['.nav-control[data-section="dashboard"]', 'Return to Dashboard to see when your instances will search again.'],
    ['[data-theme-toggle]', 'Try the light or dark theme here. When you’re ready, continue to Settings.', true],
    ['#settings-quiet-timezone', 'Which time zone should your sleep schedule use? Choose a city or leave the field empty to use server local time.', true],
    ['label:has(#settings-cache-images)', 'Enable Image Cache to keep poster images locally for History and recent actions, or continue with it off.', true],
    ['.nav-control[data-section="tips"]', 'Open Tips for more ways to use Seekarr.']
  ];
  let index = 0;
  let target;
  let openingInstance = false;
  const listeners = new AbortController();
  const options = { signal: listeners.signal };

  function finish() {
    listeners.abort();
    coach.hidden = mask.hidden = true;
    target?.removeAttribute('aria-describedby');
    target?.focus();
  }

  function position() {
    if (openingInstance) return;
    const candidates = document.querySelectorAll(steps[index][0]);
    const visible = [...candidates].filter(el => el.getClientRects().length);
    const current = visible[0];
    if (!current) { finish(); return; }
    if (current !== target) {
      target?.removeAttribute('aria-describedby');
      target = current;
      target.setAttribute('aria-describedby', 'ob-instruction');
      (target.control || target).focus({preventScroll: true});
      target.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
    }
    const rect = target.getBoundingClientRect();
    const l = rect.left - 3 + 'px', r = rect.right + 3 + 'px';
    const t = rect.top - 3 + 'px', b = rect.bottom + 3 + 'px';
    mask.style.clipPath = 'polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0,' +
      l + ' ' + t + ',' + l + ' ' + b + ',' + r + ' ' + b + ',' + r + ' ' + t + ',' + l + ' ' + t + ')';
    const width = coach.offsetWidth, height = coach.offsetHeight;
    const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
    const gap = 48;
    const clamp = (value, max) => Math.max(8, Math.min(value, max - 8));
    const right = rect.right + gap + width <= innerWidth - 8;
    const left = rect.left - gap - width >= 8;
    let x, y, tipX, tipY, cardX, cardY;
    if (right || left) {
      x = right ? rect.right + gap : rect.left - gap - width;
      y = clamp(cy - height / 3, innerHeight - height);
      tipX = right ? rect.right + 3 : rect.left - 3;
      tipY = cy;
      cardX = right ? x : x + width;
      cardY = y + height / 2;
    } else {
      const below = innerHeight - rect.bottom >= rect.top;
      x = clamp(cx - width / 3, innerWidth - width);
      y = clamp(below ? rect.bottom + gap : rect.top - gap - height, innerHeight - height);
      tipX = cx;
      tipY = below ? rect.bottom + 3 : rect.top - 3;
      cardX = Math.max(x + 16, Math.min(x + width - 16, cx + 32));
      cardY = below ? y : y + height;
    }
    coach.style.left = x + 'px';
    coach.style.top = y + 'px';
    const line = leader.querySelector('line'), dot = leader.querySelector('circle');
    line.setAttribute('x1', cardX);
    line.setAttribute('y1', cardY);
    line.setAttribute('x2', tipX);
    line.setAttribute('y2', tipY);
    dot.setAttribute('cx', tipX);
    dot.setAttribute('cy', tipY);
  }

  function show() {
    coach.querySelector('small').textContent = 'Quick tour · Step ' + (index + 1);
    next.hidden = !steps[index][2];
    coach.querySelector('p').textContent = steps[index][1];
    position();
  }

  document.addEventListener('click', async event => {
    const control = event.target.closest(steps[index][0]);
    if (!control || steps[index][2] || openingInstance) return;
    if (control.dataset.openSettingsApp) {
      event.stopPropagation();
      openingInstance = true;
      try {
        await window.openSettingsInstance(control.dataset.openSettingsApp, control.dataset.openSettingsId);
      } finally {
        openingInstance = false;
      }
      if (listeners.signal.aborted) return;
    } else {
      // Let the clicked control finish navigation or dismiss its panel first.
      await new Promise(resolve => setTimeout(resolve, 0));
      if (listeners.signal.aborted) return;
    }
    index++;
    if (index === steps.length) finish();
    else show();
  }, {...options, capture: true});
  next.addEventListener('click', async () => {
    if (next.disabled) return;
    next.disabled = true;
    try {
      if (target.matches('[data-theme-toggle]')) {
        window.settingsActiveTab = 'global';
        setSection('settings');
        await loadSettings();
        if (!settingsLoaded) { finish(); return; }
        window.updateSettingsTabs(window.settingsInstances);
        if (document.querySelector('#settings-cache-images').checked) steps.splice(index + 2, 1);
      } else if (settingsDirty) {
        await saveSettings();
        if (settingsDirty) {
          coach.querySelector('p').textContent = document.querySelector('#settings-msg').textContent || 'Could not save. Review your choice and try again.';
          return;
        }
      }
      if (!listeners.signal.aborted) { index++; show(); }
    } finally {
      next.disabled = false;
    }
  }, options);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') finish();
    if (event.key === 'Tab') {
      event.preventDefault();
      const controls = [target.control || target, skip, next].filter(el => !el.hidden && !el.disabled);
      const offset = event.shiftKey ? controls.length - 1 : 1;
      controls[(controls.indexOf(document.activeElement) + offset) % controls.length].focus();
    }
  }, options);
  skip.addEventListener('click', finish, options);
  window.addEventListener('resize', position, options);
  window.addEventListener('scroll', position, {...options, capture: true});
  coach.hidden = mask.hidden = false;
  show();
}
