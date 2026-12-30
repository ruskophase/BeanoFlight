"use strict";
(() => {
  const el = id => document.getElementById(id);
  const site = document.body.dataset;
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, "0")).join("");
  const client = newId();
  const headers = {"Content-Type":"application/json", "X-Sorter-Client":client};
  if (site.connection) {
    headers["X-Sorter-Connection"] = site.connection;
    headers["X-CSRF-Token"] = site.csrf;
  }
  let state, own = false, busy = false, polling = false, beating = false;
  let lastPoll = 0, dirty = false, initialized = false, pendingRun = null, historyVersion = "";
  let draftRun = null;
  const fields = el("settings").elements;
  const keys = ["frequency_hz","duty_percent","interval_s"];
  function settings() {
    const result = {method:"speaker-peak-v2"};
    for (const key of keys) result[key] = fields[key].valueAsNumber;
    return result;
  }
  function showDefaults(value) {
    for (const key of keys) fields[key].value = value[key];
  }
  async function api(path, body, keepalive = false) {
    const response = await fetch(site.api + "/" + path, {method:body ? "POST":"GET",
      headers, cache:"no-store", keepalive, signal:AbortSignal.timeout(4500),
      body:body ? JSON.stringify({...body,client_id:client}):undefined});
    const answer = await response.json();
    if (!response.ok) throw new Error(typeof answer.detail === "string" ? answer.detail :
      (answer.detail || []).map(e => e.msg).join(", ") || "Station request failed");
    return answer;
  }
  function displayButtons() {
    const fresh = Date.now() - lastPoll < 3500;
    const ready = fresh && state?.available && state.defaults.method === "speaker-peak-v2";
    const running = state?.live?.enabled;
    el("acquire").disabled = busy || !ready || state.lease.active;
    el("release").disabled = !own;
    el("fields").disabled = busy || !own || !ready || (running && !state.live_apply);
    el("duration").disabled = Boolean(running);
    el("start").disabled = busy || !own || !ready || running || dirty;
    el("stop").disabled = !own;
    el("save-note").disabled = busy || !own || !el("history").value;
  }
  async function history() {
    const id = el("history").value;
    const view = ++historyRequest;
    el("details").hidden = true;
    el("summary").textContent = "";
    if (!id) return;
    try {
      const item = await api("trials/" + id);
      if (view !== historyRequest) return;
      const s = item.summary, last = item.observations.at(-1);
      if (item.settings.method === "speaker-peak-v2") {
        const peak = s.peak_rms_g == null ? "No measured peak" : "Peak " + s.peak_rms_g.toFixed(3) + " g RMS at " + s.peak_frequency_hz + " Hz";
        el("summary").textContent = item.operator + " · " + item.settings.duty_percent + "% initial drive · " + peak +
          " · " + s.valid_windows + " valid windows · " + s.invalid_windows + " invalid · last report " + (last?.reason || "awaiting evidence") +
          (s.missing_sequences ? " · missing reports " + s.missing_sequences : "");
      } else {
        const reach = s.first_in_band_s == null ? "" : " · first reached band at " + s.first_in_band_s.toFixed(2) + " s";
        el("summary").textContent = item.operator + " · " + item.settings.frequency_hz + " Hz / " +
          item.settings.duty_percent + "% start · " + (item.settings.targeting ? "targeting " : "manual, reference ") +
          item.settings.target_g + " g · last report " + (last?.reason || "awaiting evidence") +
          " · " + s.windows_in_band + "/" + s.valid_windows + " valid windows within ±0.035 g" + reach +
          " · " + s.seconds_between_in_band_samples.toFixed(1) + " s bracketed by consecutive in-band samples" +
          (s.settled_after_s == null ? "" : " · third consecutive in-band sample at " + s.settled_after_s.toFixed(1) + " s") +
          " · " + s.commanded_at_limit_s.toFixed(1) + " s commanded at a drive limit · " + s.invalid_windows + " invalid" +
          (s.missing_sequences ? " · missing reports " + s.missing_sequences : "");
      }
      const rows = document.createDocumentFragment();
      for (const obs of item.observations) {
        const tr = document.createElement("tr");
        for (const v of [(obs.event_uptime_us/1e6).toFixed(3),obs.reason === "settings_applied" ?
          "Applied " + obs.start_frequency_hz + " Hz / " + obs.duty_percent + "% / " + obs.interval_s + " s" : obs.reason,
          obs.sample_uptime_us ? obs.measured_hz + " / " + obs.measured_duty : "—",
          obs.rms_g == null ? "—":obs.rms_g.toFixed(3)]) tr.insertCell().textContent = v;
        rows.append(tr);
      }
      el("samples").replaceChildren(rows);
      el("notes").replaceChildren(...item.notes.map(n => {
        const li = document.createElement("li");
        li.textContent = new Date(n.recorded).toLocaleString() + " · " + n.operator + " · " + n.text;
        return li;
      }));
      el("details").hidden = false;
    } catch (e) { if (view === historyRequest) el("summary").textContent = e.message; }
  }
  let historyRequest = 0;
  function render(next) {
    state = next;
    own = next.lease.scope === "speaker" && next.lease.client_id === client && next.lease.active;
    const d = next.defaults, live = next.live;
    if (!initialized || !dirty) showDefaults(d);
    initialized = true;
    el("saved").textContent = d.method === "speaker-peak-v2" ?
      "Saved start " + d.frequency_hz + " Hz · " + d.duty_percent + "% fixed drive · update every " + d.interval_s + " s" :
      "Waiting for the peak-tracking controller update.";
    if (live?.enabled && !next.live_apply) el("saved").textContent += " · Install the live Apply firmware to edit a running speaker.";
    el("connection").textContent = (next.available ? "Speaker controller connected" :
      next.connection.connected ? "Connected firmware lacks speaker control":"Controller disconnected") +
      (own ? " · you have control":next.lease.active ? " · held by " + next.lease.operator_name:" · available lease");
    const stale = live?.enabled && Date.now()-Date.parse(live.received_utc) > (d.interval_s+3)*1000;
    el("status").textContent = !next.available ? "Unavailable":stale ? "Stale · last report " + live.reason :
      live?.reason || "Awaiting controller report";
    el("drive").textContent = next.available && live?.enabled && !stale ? live.frequency_hz + " Hz · " + live.duty_percent + "%" : "—";
    el("rms").textContent = next.available && live?.rms_g != null ?
      live.rms_g.toFixed(3) + " g at " + live.measured_hz + " Hz / " + live.measured_duty + "% · device " +
      (live.sample_uptime_us/1e6).toFixed(3) + " s" : "—";
    el("stamp").textContent = live?.received_utc ? new Date(live.received_utc).toLocaleString() : "—";
    el("journal").textContent = next.recording_error || "";
    const select = el("history"), selected = select.value;
    const version = next.recent.map(r => r.id + ":" + (r.last?.reason || "requested")).join(",");
    if (version !== historyVersion) {
      historyVersion = version;
      select.replaceChildren(new Option("Choose a trial",""), ...next.recent.map(r =>
        new Option(new Date(r.requested).toLocaleString() + " · " + (r.last?.reason || "requested") + " · " + r.id, r.id)));
      if (selected) select.value = selected;
      if (select.value) void history();
    }
    if (live?.run_id === pendingRun) pendingRun = null;
    displayButtons();
  }
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      const next = await api("state");
      lastPoll = Date.now();
      render(next);
    } catch (e) {
      lastPoll = 0;
      el("connection").textContent = "Station unavailable · " + e.message;
      el("status").textContent = "Current state unknown";
      el("drive").textContent = "—";
      displayButtons();
    } finally { polling = false; }
  }
  async function act(path, body = {}) {
    busy = true;
    displayButtons();
    try {
      await api(path, body);
      if (path === "acquire") own = true;
      if (path === "release") own = false;
      if (path === "apply") dirty = false;
      if (path === "stop") pendingRun = null;
      if (path === "note") { el("note").value = ""; await history(); }
      el("message").textContent = path === "start" ? "Start request accepted. Check the controller report." : path === "apply" ? "Speaker settings applied." : "";
    } catch (e) { el("message").textContent = e.message; }
    finally { busy = false; await poll(); displayButtons(); }
  }
  el("acquire").onclick = () => act("acquire", {operator_name:el("operator").value});
  el("release").onclick = () => act("release");
  el("stop").onclick = () => act("stop");
  const currentRun = () => state?.live?.enabled ? {run_id:state.live.run_id, revision:state.live.settings_revision + 1} : {};
  el("settings").oninput = () => { draftRun = currentRun(); dirty = true; displayButtons(); };
  el("settings").onsubmit = e => { e.preventDefault(); void act("apply", {settings:settings(), ...(dirty ? draftRun : currentRun())}); };
  el("start").onclick = () => {
    if (!el("duration").reportValidity()) return;
    pendingRun ??= newId();
    void act("start", {settings:settings(),run_id:pendingRun,duration_s:el("duration").valueAsNumber});
  };
  el("history").onchange = () => { displayButtons(); void history(); };
  el("save-note").onclick = () => act("note", {run_id:el("history").value,text:el("note").value});
  setInterval(async () => {
    if (!own || beating || Date.now()-lastPoll > 3500) return;
    beating = true;
    try { await api("heartbeat", {}); }
    catch (e) { el("message").textContent = e.message; }
    finally { beating = false; }
  }, 650);
  window.addEventListener("pagehide", () => {
    if (own) { own = false; void api("release", {}, true).catch(() => {}); }
  });
  void poll();
  setInterval(poll,1000);
})();
