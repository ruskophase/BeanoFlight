(() => {
  const panel = document.querySelector('[data-job-cutoff]');
  if (!panel) return;
  const find = name => panel.querySelector('[data-cutoff-' + name + ']');
  const form = panel.form, recipe = form.elements.recipe_id, source = form.elements.portion_id;
  const value = form.elements.cutoff_value, profile = form.elements.cutoff_profile_id;
  const chart = find('chart'), photos = find('photos'), summary = find('summary'), link = find('evidence');
  const count = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  let timer, revision = 0, controller, previewSource;

  function refresh() {
    clearTimeout(timer);
    controller?.abort();
    const current = ++revision, option = recipe.selectedOptions[0];
    const rule = option?.dataset.cutoffRule;
    panel.hidden = panel.disabled = !rule;
    if (!rule || source.value !== previewSource) profile.value = '';
    previewSource = source.value;
    chart.replaceChildren(); chart.hidden = true;
    photos.replaceChildren(); link.hidden = true; find('axis').textContent = '';
    if (!rule) return;
    const lightness = option.dataset.feature === 'lab_l', below = option.dataset.relation === 'below';
    const unit = option.dataset.unit;
    if (lightness) value.max = '100'; else value.removeAttribute('max');
    find('label').textContent = (lightness ? 'Lightness' : 'Two-view projected area') + ' · select ' +
      (below ? 'below' : 'above') + ' (' + unit + ')';
    find('mode').textContent = 'Live sorting fires the wired valves for eligible matches. Select separate Selected and Pass-through containers. Equality passes through.';
    if (!source.value) { summary.textContent = 'Choose a source to see its recorded distribution.'; return; }
    if (value.value && !value.validity.valid) { summary.textContent = 'Check the cutoff range.'; return; }
    summary.textContent = 'Loading source evidence…';
    timer = setTimeout(async () => {
      controller = new AbortController();
      const params = new URLSearchParams({rule, value:value.value});
      try {
        const response = await fetch('/portions/' + encodeURIComponent(source.value) + '/cutoff-preview?' + params,
                                     {signal:controller.signal, cache:'no-store'});
        if (!response.ok) throw new Error();
        const d = await response.json();
        if (revision !== current) return;
        if (!d.available) {
          profile.value = '';
          summary.textContent = 'No applicable profile for this portion. You can enter a cutoff manually.';
          return;
        }
        profile.value = d.profile_id;
        link.href = d.url; link.hidden = false;
        summary.textContent = (value.value ? count.format(d.matched) + ' of ' : '') + count.format(d.known) +
          ' with a known value' + (value.value ? ' match the cutoff' : '') + ' · ' + count.format(d.unknown) +
          ' unknown. Basis: ' + d.basis + '. ' + d.warnings.join(' ');
        const peak = Math.max(1, ...d.bins.map(b => b.count));
        for (const bin of d.bins) {
          const button = document.createElement('button');
          button.type = 'button';
          const edge = Math.min(lightness ? 100 : Infinity, below ? bin.hi : bin.lo);
          button.title = bin.lo + '–' + bin.hi + ' ' + unit + ': ' + count.format(bin.count) + '. Set cutoff to ' + edge;
          button.setAttribute('aria-label', button.title);
          button.style.setProperty('--bar-height', (100 * bin.count / peak) + '%');
          if (value.value && (below ? bin.hi <= Number(value.value) : bin.lo > Number(value.value))) button.classList.add('matched');
          button.addEventListener('click', () => { value.value = edge; value.focus(); refresh(); });
          chart.append(button);
        }
        chart.hidden = !d.bins.length;
        if (d.bins.length) find('axis').textContent = d.bins[0].lo + ' – ' + d.bins.at(-1).hi + ' ' + unit +
          ' · Choose an interval to set its ' + (below ? 'upper' : 'lower') + ' edge as the cutoff.';
        for (const url of d.photos) {
          const img = document.createElement('img'); img.src = url; img.alt = 'Matching source bean'; photos.append(img);
        }
      } catch (e) {
        if (revision === current && e.name !== 'AbortError') summary.textContent = 'Source preview unavailable. You can enter a cutoff manually.';
      }
    }, 300);
  }
  let previousRule = recipe.selectedOptions[0]?.dataset.cutoffRule;
  recipe.addEventListener('change', () => {
    const rule = recipe.selectedOptions[0]?.dataset.cutoffRule;
    if (rule !== previousRule) value.value = '';
    previousRule = rule; refresh();
  });
  source.addEventListener('change', refresh);
  value.addEventListener('input', refresh);
  refresh();
})();
