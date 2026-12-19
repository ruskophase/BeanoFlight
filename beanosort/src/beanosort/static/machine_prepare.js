(() => {
  const recipe = document.querySelector('[name="recipe_id"]');
  const group = document.querySelector('#machine-prepare');
  if (!recipe || !group) return;
  function update() {
    const choice = recipe.selectedOptions[0];
    const machine = choice?.dataset.machineRecipe === 'true';
    const usesValves = Boolean(choice?.dataset.cutoffRule) || choice?.dataset.selectAll === 'true';
    group.hidden = group.disabled = !machine;
    document.querySelectorAll('[data-synthetic-settings]').forEach(el => { el.hidden = machine; });
    const source = recipe.form.elements.machine_source;
    if (source) {
      for (const option of source.options) {
        option.hidden = option.disabled = usesValves && option.value !== 'live';
      }
      if (usesValves) source.value = 'live';
    }
    const settings = recipe.form.elements.machine_settings;
    if (settings?.dataset.liveFeeder === 'speaker-v1') {
      for (const option of settings.options) {
        option.hidden = option.disabled = source?.value === 'live' && option.dataset.speaker !== 'yes';
      }
      if (settings.selectedOptions[0]?.disabled) {
        const first = Array.from(settings.options).find(option => !option.disabled);
        if (first) settings.value = first.value;
      }
    }
    const station = recipe.form.elements.station_id;
    const profile = group.querySelector('[name="measurement_profile"]');
    if (profile) {
      const available = machine && !usesValves && recipe.form.elements.image_mode.value === 'none' &&
        !group.querySelector('[name="fastcam_enabled"]:checked');
      profile.disabled = !available;
      if (!available) profile.checked = false;
      group.querySelectorAll('[data-stereo-profile]').forEach(el => { el.hidden = !available; });
    }
    if (machine || (choice?.dataset.cutoffRule && station.selectedOptions[0]?.dataset.machineStation === 'true')) {
      const option = station.querySelector('[data-machine-station="' + machine + '"]');
      if (option) station.value = option.value;
    }
  }
  recipe.addEventListener('change', update);
  group.addEventListener('change', event => {
    if (['image_mode', 'fastcam_enabled', 'machine_source'].includes(event.target.name)) update();
  });
  update();
})();
