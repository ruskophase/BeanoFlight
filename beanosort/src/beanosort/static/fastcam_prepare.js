(() => {
  const section = document.querySelector('[data-fastcam-options]');
  if (!section) return;
  const form = section.closest('form');
  const field = name => form.elements['fastcam_' + name];
  const source = form.elements.machine_source, duration = form.elements.duration_seconds;
  const bundles = form.elements.machine_settings, enable = field('enabled');
  const fields = section.querySelector('[data-fastcam-fields]');
  const trigger = section.querySelector('[data-fastcam-trigger]');
  const message = section.querySelector('[data-fastcam-message]');
  const summary = section.querySelector('[data-fastcam-window]');
  const presetButton = section.querySelector('[data-fastcam-preset]');
  const reload = section.querySelector('[data-fastcam-reload]');
  const spacing = field('trigger_flash_spacing_us');
  let loaded = false, busy = false, preset = null;

  function update() {
    const live = source.value === 'live';
    const bundle = bundles.selectedOptions[0];
    section.hidden = !live;
    enable.disabled = !loaded || !live;
    fields.disabled = !enable.checked || enable.disabled;
    trigger.disabled = !field('external_trigger').checked;
    presetButton.hidden = !(preset && bundle?.dataset.recordingBundle);
    presetButton.disabled = reload.disabled = busy;
    const start = field('start_seconds'), end = field('end_seconds');
    start.max = end.max = duration.value;
    const seconds = end.valueAsNumber - start.valueAsNumber;
    const validWindow = start.valueAsNumber >= 0 && seconds > 0 && end.valueAsNumber <= duration.valueAsNumber;
    end.setCustomValidity(validWindow ? '' : 'End must be after start and within the job duration.');
    const parts = [validWindow ? `Recording window: ${+seconds.toFixed(3)} s (+${start.valueAsNumber} to +${end.valueAsNumber} s).`
      : 'Choose a recording window within the job duration.'];
    const singleFlash = !trigger.disabled && !spacing.disabled && field('trigger_illumination').checked
      && field('trigger_mode').value === 'multiple' && field('trigger_multiplier').valueAsNumber === 2;
    if (singleFlash && !spacing.readOnly) {
      spacing.dataset.editableValue = spacing.value;
      spacing.value = '0';
    } else if (!singleFlash && spacing.readOnly) {
      spacing.value = spacing.dataset.editableValue;
    }
    spacing.readOnly = singleFlash;
    if (singleFlash) parts.push('One illumination flash per FastCam frame at 2×.');
    if (!trigger.disabled) {
      const rate = field('trigger_mode').value === 'multiple'
        ? Number(bundle?.dataset.stereoHz) * field('trigger_multiplier').valueAsNumber
        : field('trigger_fixed_frequency_hz').valueAsNumber;
      if (rate > 0) {
        parts.push(`External trigger: ${+rate.toFixed(3)} Hz.`);
        if (Math.abs(rate - field('fps').valueAsNumber) > 0.01)
          parts.push(`AVI playback is set to ${field('fps').valueAsNumber} fps.`);
      }
    }
    summary.textContent = parts.join(' ');
  }

  function fill(settings, timing) {
    spacing.readOnly = false;
    for (const [name, value] of Object.entries(settings)) {
      const input = field(name === 'exposure_ms' ? 'exposure_us' : name);
      if (!input) continue;
      if (input.type === 'checkbox') input.checked = value;
      else input.value = name === 'exposure_ms' ? Math.round(value * 1000) : value ?? '';
    }
    for (const [key, value] of Object.entries(timing)) {
      const input = field('trigger_' + key);
      if (!input) continue;
      if (input.type === 'checkbox') input.checked = value;
      else input.value = value;
    }
  }

  async function load() {
    if (busy) return;
    busy = true;
    update();
    message.textContent = 'Loading current Waveform Generator camera settings…';
    try {
      const response = await fetch('/machine-fastcam/defaults', {cache: 'no-store'});
      if (!response.ok || !response.headers.get('content-type')?.includes('application/json'))
        throw Error('Camera settings unavailable. Check the listener and retry.');
      const data = await response.json();
      for (const key of ['flash_delay_us', 'flash_spacing_us']) {
        const input = field('trigger_' + key);
        input.disabled = data.trigger[key] == null;
        input.closest('label').hidden = input.disabled;
      }
      field('trigger_alternate_offset_us').disabled = true;
      fill(data.settings, data.trigger);
      preset = data.preset_180;
      loaded = true;
      message.textContent = 'Loaded ' + data.source + '.';
    } catch (error) {
      message.textContent = error.message;
    } finally {
      busy = false;
      update();
    }
  }

  presetButton.addEventListener('click', () => {
    const target = bundles.selectedOptions[0]?.dataset.recordingBundle;
    if (!preset || !target || !Array.from(bundles.options).some(option => option.value === target)) return;
    bundles.value = target;
    duration.value = preset.job_seconds;
    field('start_seconds').value = preset.start_seconds;
    field('end_seconds').value = preset.end_seconds;
    field('trigger_alternate_offset_us').disabled = false;
    fill(preset.settings, preset.trigger);
    enable.checked = true;
    enable.dispatchEvent(new Event('change', {bubbles: true}));
    update();
    message.textContent = '60 s sort with regular E-TRG and shared illumination. Camera exposure intervals alternate at 180 fps. You can edit the recording window.';
  });
  section.addEventListener('toggle', () => { if (section.open && !loaded) load(); });
  reload.addEventListener('click', load);
  form.addEventListener('input', update);
  form.addEventListener('change', update);
  update();
})();
