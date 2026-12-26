(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };

  var TEXT_FIELDS = [
    'input_dir', 'output_dir', 'date_format', 'from_date', 'to_date',
    'regex', 'date_field', 'no_date_dir', 'output_prefix', 'output_suffix',
    'max_concurrency', 'maxdepth', 'log'
  ];
  var CHECK_FIELDS = [
    'original_names', 'timestamp', 'dry_run', 'skip_unknown',
    'movedel', 'rmdirs', 'maxdepth_enabled'
  ];

  var state = {};
  var defaults = {};
  var presets = [];
  var regexExample = '';

  var running = false;
  var installing = false;
  var offset = 0;
  var pollTimer = null;
  var validateTimer = null;
  var validateSeq = 0;
  var canRun = false;
  var lastErrors = [];
  var lastDeps = null;
  var hasSavedDefaults = false;
  var settingsPath = '';

  var browserTarget = null;
  var browserData = null;
  var browserCurrentPath = '';

  function updateThemeButton(theme) {
    $('theme-toggle').textContent = theme === 'dark' ? '☀' : '☾';
  }

  function toggleTheme() {
    var current = document.documentElement.getAttribute('data-theme') || 'dark';
    var next = current === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try {
      localStorage.setItem('phockup-theme', next);
    } catch (error) {
      // Ignore storage errors (e.g. private mode).
    }
    updateThemeButton(next);
  }

  function updateDependencies(deps) {
    deps = deps || {};
    lastDeps = deps;
    ['exiftool', 'tqdm'].forEach(function (name) {
      var el = $('dep-' + name);
      if (!el) {
        return;
      }
      var ok = !!deps[name];
      el.classList.toggle('ok', ok);
      el.classList.toggle('missing', !ok && name === 'exiftool');
      el.classList.toggle('warn', !ok && name === 'tqdm');
      if (ok) {
        el.textContent = name + ' ✓';
      } else if (name === 'tqdm') {
        el.textContent = 'tqdm ✗ (tylko --progress)';
      } else {
        el.textContent = 'exiftool ✗ brak';
      }
    });

    var exiftoolOk = !!deps.exiftool;
    var detail = $('dep-exiftool-detail');
    if (detail) {
      detail.textContent = exiftoolOk ? 'exiftool ✓' : 'exiftool ✗ brak';
      detail.className = 'dep-name ' + (exiftoolOk ? 'ok' : 'missing');
    }
    var pathEl = $('exiftool-path');
    if (pathEl) {
      pathEl.textContent = deps.exiftool_path || 'Nie znaleziono w PATH';
    }
    var toolsDir = deps.tools_dir || '';
    var hint = $('exiftool-hint');
    if (hint) {
      if (exiftoolOk) {
        hint.textContent = 'Folder narzędzi: ' + (toolsDir || '—');
      } else {
        hint.textContent =
          'Pobierze oficjalny exiftool z exiftool.org i rozpakuje do folderu: ' +
          (toolsDir || '—') + '. Na macOS/Linux wymagany jest Perl.';
      }
    }
    var tqdmOk = !!deps.tqdm;
    var tqdmDetail = $('dep-tqdm-detail');
    if (tqdmDetail) {
      tqdmDetail.textContent = tqdmOk
        ? 'tqdm ✓'
        : 'tqdm ✗ brak (tylko --progress)';
      tqdmDetail.className = 'dep-name ' + (tqdmOk ? 'ok' : 'warn');
    }
    var tqdmPath = $('tqdm-path');
    if (tqdmPath) {
      tqdmPath.textContent = deps.tqdm_path || 'Nie zainstalowano';
    }

    if (!installing) {
      var exiftoolButton = $('install-exiftool');
      if (exiftoolButton) {
        exiftoolButton.textContent = exiftoolOk
          ? 'Zainstaluj ponownie'
          : 'Pobierz exiftool';
        exiftoolButton.classList.toggle('primary', !exiftoolOk);
        exiftoolButton.classList.toggle('secondary', exiftoolOk);
        exiftoolButton.disabled = false;
      }
      var tqdmButton = $('install-tqdm');
      if (tqdmButton) {
        tqdmButton.textContent = tqdmOk
          ? 'Zainstaluj ponownie'
          : 'Zainstaluj tqdm';
        tqdmButton.classList.toggle('primary', !tqdmOk);
        tqdmButton.classList.toggle('secondary', tqdmOk);
        tqdmButton.disabled = false;
      }
    }
  }

  async function refreshDependencies() {
    var statusEl = $('status');
    try {
      var response = await fetch('/api/state', { cache: 'no-store' });
      var data = await response.json();
      updateDependencies(data.dependencies);
      await validateNow();
      statusEl.className = '';
      statusEl.textContent = 'Sprawdzono zależności.';
    } catch (error) {
      statusEl.className = 'error-text';
      statusEl.textContent = 'Błąd połączenia z serwerem.';
    }
  }

  async function installDependency(kind) {
    if (installing) {
      return;
    }
    var isExiftool = kind === 'exiftool';
    var endpoint = isExiftool
      ? '/api/install-exiftool'
      : '/api/install-tqdm';
    var button = $(isExiftool ? 'install-exiftool' : 'install-tqdm');
    var otherButton = $(isExiftool ? 'install-tqdm' : 'install-exiftool');
    var label = isExiftool ? 'exiftool' : 'tqdm';
    installing = true;
    button.disabled = true;
    if (otherButton) {
      otherButton.disabled = true;
    }
    button.textContent = isExiftool ? 'Pobieranie…' : 'Instalowanie…';
    var box = $('install-status');
    box.hidden = false;
    box.className = 'install-status info';
    box.textContent = isExiftool
      ? 'Pobieranie i instalacja exiftool… To może chwilę potrwać.'
      : 'Instalowanie modułu tqdm… To może chwilę potrwać.';
    var statusEl = $('status');
    statusEl.className = '';
    statusEl.textContent = isExiftool
      ? 'Pobieranie exiftool…'
      : 'Instalowanie tqdm…';

    try {
      var response = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      var data = await response.json().catch(function () { return {}; });
      if (!response.ok) {
        throw new Error(data.error || ('Nie udało się zainstalować ' + label + '.'));
      }
      (data.details || []).forEach(function (text) {
        appendLogLines([{ kind: 'muted', text: text }]);
      });
      if (data.dependencies) {
        updateDependencies(data.dependencies);
      }
      var location = data.tools_dir || data.path || '';
      box.className = 'install-status ok';
      box.textContent =
        'Zainstalowano ' + label + ' ' + data.version +
        (location ? ' w folderze: ' + location : '.');
      statusEl.className = 'ok-text';
      statusEl.textContent = 'Zainstalowano ' + label + ' ' + data.version + '.';
      await validateNow();
    } catch (error) {
      box.className = 'install-status error';
      box.textContent = error.message;
      statusEl.className = 'error-text';
      statusEl.textContent = error.message;
    } finally {
      installing = false;
      if (lastDeps) {
        updateDependencies(lastDeps);
      } else {
        button.disabled = false;
        if (otherButton) {
          otherButton.disabled = false;
        }
      }
    }
  }

  function buildPresets() {
    var datalist = $('date-format-presets');
    var chips = $('date-chips');
    datalist.innerHTML = '';
    chips.innerHTML = '';
    presets.forEach(function (preset) {
      var option = document.createElement('option');
      option.value = preset;
      datalist.appendChild(option);

      var chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'chip';
      chip.dataset.preset = preset;
      chip.textContent = preset;
      chip.addEventListener('click', function () {
        state.date_format = preset;
        $('date_format').value = preset;
        updateActiveChip();
        onStateChanged();
      });
      chips.appendChild(chip);
    });
  }

  function updateActiveChip() {
    document.querySelectorAll('.chip[data-preset]').forEach(function (chip) {
      chip.classList.toggle('active', chip.dataset.preset === state.date_format);
    });
  }

  function syncFormFromState() {
    TEXT_FIELDS.forEach(function (key) {
      var el = $(key);
      if (el) {
        el.value = state[key] === undefined || state[key] === null ? '' : String(state[key]);
      }
    });
    CHECK_FIELDS.forEach(function (key) {
      var el = $(key);
      if (el) {
        el.checked = !!state[key];
      }
    });
    document.querySelectorAll('input[type="radio"]').forEach(function (radio) {
      radio.checked = state[radio.name] === radio.value;
    });
  }

  function setCheckDisabled(labelId, input, disabled) {
    input.disabled = disabled;
    var label = $(labelId);
    if (label) {
      label.classList.toggle('is-disabled', disabled);
    }
  }

  function syncDependent() {
    var isMove = state.mode === 'move';

    var movedelAllowed = isMove && !!state.skip_unknown;
    if (!movedelAllowed) {
      state.movedel = false;
    }
    var movedelInput = $('movedel');
    movedelInput.checked = !!state.movedel;
    setCheckDisabled('movedel-label', movedelInput, !movedelAllowed);
    if (!isMove) {
      $('movedel-note').textContent = 'Wymaga trybu „Przenieś (--move)”.';
    } else if (!state.skip_unknown) {
      $('movedel-note').textContent =
        'Wymaga zaznaczenia „Pomiń pliki bez daty (--skip-unknown)”.';
    } else {
      $('movedel-note').textContent =
        'Usuwa duplikaty z folderu źródłowego zamiast je pomijać.';
    }

    var rmdirsAllowed = isMove;
    if (!rmdirsAllowed) {
      state.rmdirs = false;
    }
    var rmdirsInput = $('rmdirs');
    rmdirsInput.checked = !!state.rmdirs;
    setCheckDisabled('rmdirs-label', rmdirsInput, !rmdirsAllowed);
    $('rmdirs-note').textContent = rmdirsAllowed
      ? 'Puste foldery źródłowe zostaną usunięte po przeniesieniu.'
      : 'Wymaga trybu „Przenieś (--move)”.';

    $('maxdepth').disabled = !state.maxdepth_enabled;
  }

  function collectOptions() {
    return {
      input_dir: String(state.input_dir || '').trim(),
      output_dir: String(state.output_dir || '').trim(),
      date_format: String(state.date_format || '').trim(),
      mode: state.mode,
      original_names: !!state.original_names,
      timestamp: !!state.timestamp,
      dry_run: !!state.dry_run,
      file_type: state.file_type,
      from_date: String(state.from_date || '').trim(),
      to_date: String(state.to_date || '').trim(),
      regex: String(state.regex || '').trim(),
      date_field: String(state.date_field || '').trim(),
      no_date_dir: String(state.no_date_dir || '').trim(),
      skip_unknown: !!state.skip_unknown,
      movedel: state.mode === 'move' && !!state.skip_unknown && !!state.movedel,
      rmdirs: state.mode === 'move' && !!state.rmdirs,
      output_prefix: String(state.output_prefix || '').trim(),
      output_suffix: String(state.output_suffix || '').trim(),
      max_concurrency: String(state.max_concurrency || '').trim(),
      maxdepth: state.maxdepth_enabled ? String(state.maxdepth || '').trim() : '',
      verbosity: state.verbosity,
      log: String(state.log || '').trim()
    };
  }

  function onStateChanged() {
    syncDependent();
    scheduleValidate(120);
  }

  function scheduleValidate(delay) {
    if (validateTimer !== null) {
      clearTimeout(validateTimer);
    }
    validateTimer = setTimeout(validateNow, delay === undefined ? 120 : delay);
  }

  function renderValidation(errors) {
    lastErrors = errors || [];
    var box = $('validation');
    box.innerHTML = '';
    if (!lastErrors.length) {
      box.className = 'validation ok';
      box.textContent = '✓ Ustawienia są poprawne — możesz uruchomić sortowanie.';
      return;
    }
    box.className = 'validation error';
    lastErrors.forEach(function (error) {
      var line = document.createElement('span');
      line.className = 'error-line';
      line.textContent = '⚠ ' + error;
      box.appendChild(line);
    });
  }

  function updateRunButton() {
    $('run').disabled = running;
  }

  function updateRunningControls() {
    updateRunButton();
    $('stop').disabled = !running;
    $('spinner').hidden = !running;
    if (!running) {
      hideProgress();
    }
  }

  function setRunning(value) {
    running = value;
    updateRunningControls();
  }

  async function validateNow() {
    var seq = ++validateSeq;
    var options = collectOptions();
    var response;
    var data;
    try {
      response = await fetch('/api/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ options: options })
      });
      data = await response.json();
    } catch (error) {
      if (seq !== validateSeq) {
        return null;
      }
      renderValidation(['Brak połączenia z serwerem Phockup GUI.']);
      canRun = false;
      updateRunButton();
      return null;
    }
    if (seq !== validateSeq) {
      return null;
    }

    $('command-preview').textContent = data.command || 'phockup';
    $('date_example').textContent = 'Przykład: ' + (data.date_example || '—');
    renderValidation(data.errors || []);
    updateDependencies(data.dependencies);
    canRun = !!data.can_run;
    updateRunButton();
    return data;
  }

  function clearLog() {
    $('log-output').innerHTML = '';
  }

  function appendLogLines(lines) {
    var log = $('log-output');
    var fragment = document.createDocumentFragment();
    (lines || []).forEach(function (item) {
      var line = document.createElement('div');
      line.className = 'log-line' +
        (item.kind && item.kind !== 'line' ? ' ' + item.kind : '');
      line.textContent = item.text === '' ? ' ' : item.text;
      fragment.appendChild(line);
    });
    log.appendChild(fragment);
    log.scrollTop = log.scrollHeight;
  }

  function formatRate(rate) {
    if (!rate) {
      return '';
    }
    var text = String(rate)
      .replace(/file\/s/gi, 'plik/s')
      .replace(/it\/s/gi, 'poz./s');
    return text.replace(/(\d+)\.(\d+)/g, '$1,$2');
  }

  function pluralFiles(count) {
    if (count === 1) {
      return 'plik';
    }
    var mod10 = count % 10;
    var mod100 = count % 100;
    if (mod10 >= 2 && mod10 <= 4 && !(mod100 >= 12 && mod100 <= 14)) {
      return 'pliki';
    }
    return 'plików';
  }

  function hideProgress() {
    var panel = $('progress-panel');
    if (!panel) {
      return;
    }
    panel.hidden = true;
    panel.classList.remove('is-indeterminate');
  }

  function showPreparingProgress() {
    var panel = $('progress-panel');
    if (!panel) {
      return;
    }
    panel.hidden = false;
    panel.classList.add('is-indeterminate');
    $('progress-title').textContent = 'Przygotowywanie…';
    $('progress-percent').textContent = '';
    $('progress-fill').style.width = '';
    $('progress-count').textContent = 'Zliczanie plików do przetworzenia';
    $('progress-rate').textContent = '';
    $('progress-eta').textContent = '';
    var pathEl = $('progress-path');
    pathEl.hidden = true;
    pathEl.textContent = '';
    $('progress-bar').removeAttribute('aria-valuenow');
  }

  function updateProgress(info) {
    var panel = $('progress-panel');
    if (!panel) {
      return;
    }
    panel.hidden = false;
    panel.classList.remove('is-indeterminate');
    var percent = Math.max(0, Math.min(100, Number(info.percent) || 0));
    $('progress-title').textContent = info.description || 'Postęp sortowania';
    $('progress-percent').textContent = Math.round(percent) + '%';
    $('progress-fill').style.width = percent + '%';
    $('progress-bar').setAttribute('aria-valuenow', String(Math.round(percent)));

    var countText = '';
    if (info.current !== null && info.current !== undefined &&
        info.total !== null && info.total !== undefined) {
      countText = info.current + ' / ' + info.total + ' ' + pluralFiles(info.total);
    }
    $('progress-count').textContent = countText;
    $('progress-rate').textContent = formatRate(info.rate || '');
    var remaining = info.remaining || info.eta || '';
    $('progress-eta').textContent = remaining ? 'Pozostało ' + remaining : '';

    var folder = info.folder || '';
    var pathEl = $('progress-path');
    if (folder) {
      pathEl.textContent = folder;
      pathEl.title = folder;
      pathEl.hidden = false;
    } else {
      pathEl.textContent = '';
      pathEl.title = '';
      pathEl.hidden = true;
    }
  }

  async function pollOnce() {
    if (!running) {
      return;
    }
    var response;
    var data;
    try {
      response = await fetch('/api/poll?offset=' + offset, { cache: 'no-store' });
      if (!response.ok) {
        throw new Error('HTTP ' + response.status);
      }
      data = await response.json();
    } catch (error) {
      appendLogLines([{
        kind: 'error',
        text: '✗ Utracono połączenie z serwerem: ' + error.message
      }]);
      setRunning(false);
      hideProgress();
      var lost = $('status');
      lost.textContent = 'Błąd połączenia z serwerem.';
      lost.className = 'error-text';
      return;
    }

    appendLogLines(data.lines || []);
    offset = data.next_offset;
    var statusEl = $('status');

    if (data.running) {
      statusEl.className = '';
      if (data.progress_info) {
        updateProgress(data.progress_info);
        statusEl.textContent =
          data.progress && data.progress !== data.progress_info.raw
            ? data.progress
            : 'Sortowanie trwa…';
        statusEl.title = data.progress || '';
      } else if (state.verbosity === 'progress') {
        if ($('progress-panel').hidden) {
          showPreparingProgress();
        }
        statusEl.textContent = data.progress || 'Sortowanie trwa…';
        statusEl.title = data.progress || '';
      } else if (data.progress) {
        statusEl.textContent = data.progress;
        statusEl.title = data.progress;
        hideProgress();
      } else {
        statusEl.textContent = 'Sortowanie trwa…';
        statusEl.title = '';
        hideProgress();
      }
      pollTimer = setTimeout(pollOnce, 120);
      return;
    }

    hideProgress();
    statusEl.title = '';
    setRunning(false);
    if (data.returncode === 0) {
      statusEl.textContent = 'Zakończono pomyślnie.';
      statusEl.className = 'ok-text';
    } else {
      statusEl.textContent = 'Zakończono z błędem (kod ' + data.returncode + ').';
      statusEl.className = 'error-text';
    }
    validateNow();
  }

  function showValidationAlert() {
    var errors = lastErrors.length
      ? lastErrors
      : ['Popraw ustawienia przed uruchomieniem.'];
    window.alert('Nie można uruchomić phockup:\n\n• ' + errors.join('\n• '));
    var box = $('validation');
    box.classList.remove('flash');
    void box.offsetWidth;
    box.classList.add('flash');
  }

  async function runPhockup(confirmed) {
    if (running) {
      return;
    }
    if (!confirmed) {
      await validateNow();
      if (!canRun) {
        var statusBefore = $('status');
        statusBefore.className = 'error-text';
        statusBefore.textContent = 'Popraw błędy konfiguracji i spróbuj ponownie.';
        showValidationAlert();
        return;
      }
    }
    var statusEl = $('status');
    statusEl.className = '';
    statusEl.textContent = 'Uruchamianie…';
    hideProgress();

    var response;
    var data;
    try {
      response = await fetch('/api/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ options: collectOptions(), confirmed: !!confirmed })
      });
      data = await response.json();
    } catch (error) {
      hideProgress();
      statusEl.textContent = 'Błąd połączenia z serwerem.';
      statusEl.className = 'error-text';
      return;
    }

    if (response.status === 409 && data.needs_confirmation) {
      var text = (data.warnings || []).join('\n');
      if (window.confirm(text + '\n\nKontynuować?')) {
        return runPhockup(true);
      }
      statusEl.textContent = 'Anulowano.';
      return;
    }

    if (!response.ok) {
      hideProgress();
      if (data.errors) {
        renderValidation(data.errors);
        canRun = false;
        updateRunButton();
        showValidationAlert();
      }
      statusEl.textContent = data.error || 'Nie udało się uruchomić.';
      statusEl.className = 'error-text';
      return;
    }

    clearLog();
    offset = 0;
    if (state.verbosity === 'progress') {
      showPreparingProgress();
    } else {
      hideProgress();
    }
    setRunning(true);
    var logCard = $('log-output').closest('.log-card');
    if (logCard && logCard.scrollIntoView) {
      logCard.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
    pollOnce();
  }

  async function stopPhockup() {
    if (!running) {
      return;
    }
    $('stop').disabled = true;
    var statusEl = $('status');
    statusEl.className = '';
    statusEl.textContent = 'Zatrzymywanie procesu…';
    try {
      await fetch('/api/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
    } catch (error) {
      // The polling loop reports connection errors.
    }
  }

  async function copyCommand() {
    var text = $('command-preview').textContent;
    var copied = false;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (error) {
        copied = false;
      }
    }
    if (!copied) {
      var textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      try {
        copied = document.execCommand('copy');
      } catch (error) {
        copied = false;
      }
      document.body.removeChild(textarea);
    }
    var statusEl = $('status');
    if (!running) {
      statusEl.className = copied ? 'ok-text' : '';
      statusEl.textContent = copied
        ? 'Polecenie skopiowane do schowka.'
        : 'Nie udało się skopiować polecenia.';
    }
  }

  function updateDefaultsInfo() {
    var info = $('defaults-info');
    if (!info) {
      return;
    }
    info.hidden = !hasSavedDefaults;
    var pathEl = $('defaults-path');
    if (pathEl) {
      pathEl.textContent = hasSavedDefaults
        ? 'Zapisane: ' + (settingsPath || 'settings.json')
        : '';
      pathEl.title = settingsPath || '';
    }
  }

  function setStatusMessage(text, className) {
    if (running) {
      return;
    }
    var statusEl = $('status');
    statusEl.className = className || '';
    statusEl.textContent = text;
    statusEl.title = '';
  }

  async function saveDefaults() {
    var statusEl = $('status');
    try {
      var response = await fetch('/api/save-defaults', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ settings: Object.assign({}, state) })
      });
      var data = await response.json().catch(function () { return {}; });
      if (!response.ok) {
        throw new Error(data.error || 'Nie udało się zapisać ustawień.');
      }
      defaults = data.defaults || {};
      hasSavedDefaults = !!data.has_saved_settings;
      settingsPath = data.settings_path || settingsPath;
      updateDefaultsInfo();
      if (statusEl) {
        setStatusMessage('Zapisano jako domyślne ustawienia.', 'ok-text');
        statusEl.title = settingsPath || '';
      }
    } catch (error) {
      if (statusEl) {
        setStatusMessage(error.message, 'error-text');
      }
    }
  }

  async function clearDefaults() {
    if (!hasSavedDefaults || running) {
      return;
    }
    if (!window.confirm(
      'Usunąć zapisane ustawienia domyślne? Bieżące ustawienia formularza zostaną bez zmian.'
    )) {
      return;
    }
    var statusEl = $('status');
    try {
      var response = await fetch('/api/clear-defaults', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      var data = await response.json().catch(function () { return {}; });
      if (!response.ok) {
        throw new Error(data.error || 'Nie udało się usunąć zapisanych ustawień.');
      }
      defaults = data.defaults || {};
      hasSavedDefaults = false;
      settingsPath = data.settings_path || settingsPath;
      updateDefaultsInfo();
      setStatusMessage('Usunięto zapisane ustawienia domyślne.', '');
    } catch (error) {
      setStatusMessage(error.message, 'error-text');
    }
  }

  function resetDefaults() {
    if (hasSavedDefaults) {
      state = Object.assign({}, defaults);
    } else {
      var keptInput = state.input_dir;
      var keptOutput = state.output_dir;
      state = Object.assign({}, defaults, {
        input_dir: keptInput,
        output_dir: keptOutput
      });
    }
    syncFormFromState();
    syncDependent();
    updateActiveChip();
    validateNow();
    setStatusMessage(
      hasSavedDefaults
        ? 'Przywrócono zapisane ustawienia domyślne.'
        : 'Przywrócono wbudowane ustawienia domyślne (foldery bez zmian).',
      ''
    );
  }

  function openBrowser(target) {
    browserTarget = target;
    var start = '';
    if (target === 'log') {
      start = state.log || state.input_dir || '';
    } else if (target === 'output_dir') {
      start = state.output_dir || state.input_dir || '';
    } else {
      start = state[target] || '';
    }
    $('browser-modal').hidden = false;
    document.body.classList.add('modal-open');
    loadBrowser(start);
    setTimeout(function () { $('browser-path').focus(); }, 40);
  }

  function closeBrowser() {
    $('browser-modal').hidden = true;
    document.body.classList.remove('modal-open');
    browserTarget = null;
    browserData = null;
  }

  function renderBrowserDrives(drives, currentDrive) {
    var select = $('browser-drive');
    if (!select) {
      return;
    }
    select.innerHTML = '';
    if (!drives || !drives.length) {
      var none = document.createElement('option');
      none.value = '';
      none.textContent = 'Brak dostępnych dysków';
      select.appendChild(none);
      select.disabled = true;
      return;
    }
    select.disabled = false;
    var placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent = currentDrive ? 'Wybierz dysk…' : 'Bieżąca lokalizacja';
    select.appendChild(placeholder);
    drives.forEach(function (drive) {
      var option = document.createElement('option');
      option.value = drive.path;
      option.textContent = drive.name || drive.path;
      option.title = drive.path;
      select.appendChild(option);
    });
    select.value = currentDrive || '';
  }

  function renderBrowserList(entries) {
    var list = $('browser-list');
    list.innerHTML = '';
    if (!entries || !entries.length) {
      var empty = document.createElement('div');
      empty.className = 'browser-empty';
      empty.textContent = 'Brak podfolderów.';
      list.appendChild(empty);
      return;
    }
    entries.forEach(function (entry) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'browser-item' + (entry.hidden ? ' hidden-dir' : '');
      button.title = entry.path;
      var arrow = document.createElement('span');
      arrow.className = 'arrow';
      arrow.textContent = '▸';
      var name = document.createElement('span');
      name.textContent = entry.name;
      button.appendChild(arrow);
      button.appendChild(name);
      button.addEventListener('click', function () {
        loadBrowser(entry.path);
      });
      list.appendChild(button);
    });
  }

  async function loadBrowser(path) {
    var errorEl = $('browser-error');
    errorEl.hidden = true;
    errorEl.textContent = '';
    var response;
    var data;
    try {
      response = await fetch('/api/browse?path=' + encodeURIComponent(path || ''), {
        cache: 'no-store'
      });
      data = await response.json();
    } catch (error) {
      errorEl.textContent = 'Błąd połączenia z serwerem.';
      errorEl.hidden = false;
      return;
    }
    browserData = data;
    browserCurrentPath = data.path || path || '';
    $('browser-path').value = browserCurrentPath;
    renderBrowserDrives(data.drives || [], data.drive || '');
    $('browser-up').disabled = !data.parent;
    if (!data.ok) {
      errorEl.textContent = data.error || 'Nie można otworzyć folderu.';
      errorEl.hidden = false;
    }
    renderBrowserList(data.ok ? data.entries : []);
  }

  function browserGo() {
    loadBrowser($('browser-path').value.trim());
  }

  function browserSelect() {
    if (!browserData || !browserData.ok || !browserCurrentPath) {
      return;
    }
    var target = browserTarget;
    var selectedPath = browserCurrentPath;
    if (target === 'log') {
      var separator = selectedPath.indexOf('\\') !== -1 ? '\\' : '/';
      var clean = selectedPath.replace(/[\\/]+$/, '');
      state.log = clean + separator + 'phockup.log';
      $('log').value = state.log;
    } else if (target) {
      state[target] = selectedPath;
      $(target).value = selectedPath;
    }
    closeBrowser();
    onStateChanged();
  }

  async function browserNewFolder() {
    if (!browserCurrentPath) {
      return;
    }
    var name = window.prompt('Nazwa nowego folderu:');
    if (name === null) {
      return;
    }
    try {
      var response = await fetch('/api/mkdir', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ parent: browserCurrentPath, name: name })
      });
      var data = await response.json();
      if (!response.ok) {
        window.alert(data.error || 'Nie udało się utworzyć folderu.');
        return;
      }
      await loadBrowser(data.path);
    } catch (error) {
      window.alert('Błąd połączenia z serwerem.');
    }
  }

  function bindEvents() {
    TEXT_FIELDS.forEach(function (key) {
      var el = $(key);
      if (!el) {
        return;
      }
      el.addEventListener('input', function () {
        state[key] = el.value;
        if (key === 'date_format') {
          updateActiveChip();
        }
        onStateChanged();
      });
    });

    CHECK_FIELDS.forEach(function (key) {
      var el = $(key);
      if (!el) {
        return;
      }
      el.addEventListener('change', function () {
        state[key] = el.checked;
        onStateChanged();
      });
    });

    document.querySelectorAll('input[type="radio"]').forEach(function (radio) {
      radio.addEventListener('change', function () {
        if (radio.checked) {
          state[radio.name] = radio.value;
          onStateChanged();
        }
      });
    });

    document.querySelectorAll('[data-browse]').forEach(function (button) {
      button.addEventListener('click', function () {
        openBrowser(button.dataset.browse);
      });
    });

    $('regex-example').addEventListener('click', function () {
      state.regex = regexExample;
      $('regex').value = regexExample;
      onStateChanged();
      $('regex').focus();
    });
    $('theme-toggle').addEventListener('click', toggleTheme);
    $('copy-command').addEventListener('click', copyCommand);
    $('run').addEventListener('click', function () { runPhockup(false); });
    $('stop').addEventListener('click', stopPhockup);
    $('reset').addEventListener('click', resetDefaults);
    $('save-defaults').addEventListener('click', saveDefaults);
    $('clear-defaults').addEventListener('click', clearDefaults);
    $('clear-log').addEventListener('click', clearLog);
    $('refresh-deps').addEventListener('click', refreshDependencies);
    $('install-exiftool').addEventListener('click', function () {
      installDependency('exiftool');
    });
    $('install-tqdm').addEventListener('click', function () {
      installDependency('tqdm');
    });

    $('browser-drive').addEventListener('change', function () {
      var select = $('browser-drive');
      if (select.value) {
        loadBrowser(select.value);
      } else if (browserData && browserData.drive) {
        select.value = browserData.drive;
      }
    });
    $('browser-up').addEventListener('click', function () {
      if (browserData && browserData.parent) {
        loadBrowser(browserData.parent);
      }
    });
    $('browser-go').addEventListener('click', browserGo);
    $('browser-select').addEventListener('click', browserSelect);
    $('browser-new-folder').addEventListener('click', browserNewFolder);
    $('browser-path').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        browserGo();
      }
    });
    document.querySelectorAll('[data-close-browser]').forEach(function (element) {
      element.addEventListener('click', closeBrowser);
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !$('browser-modal').hidden) {
        closeBrowser();
      }
    });
  }

  async function init() {
    var theme = document.documentElement.getAttribute('data-theme') || 'dark';
    updateThemeButton(theme);

    var response;
    var data;
    try {
      response = await fetch('/api/state', { cache: 'no-store' });
      data = await response.json();
    } catch (error) {
      $('validation').textContent = 'Brak połączenia z serwerem Phockup GUI.';
      $('validation').className = 'validation error';
      return;
    }

    defaults = data.defaults || {};
    hasSavedDefaults = !!data.has_saved_settings;
    settingsPath = data.settings_path || '';
    state = Object.assign({}, defaults);
    presets = data.date_presets || [];
    regexExample = data.regex_example || '';
    if (data.version) {
      $('version').textContent = 'v' + data.version;
    }
    buildPresets();
    syncFormFromState();
    bindEvents();
    updateDefaultsInfo();
    syncDependent();
    updateActiveChip();
    updateDependencies(data.dependencies);
    validateNow();
  }

  init();
})();
