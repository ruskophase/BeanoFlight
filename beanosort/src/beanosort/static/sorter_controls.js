// Copied from ESP_Web_controller on 2026-11-16; authenticated HTTP transport replaces its direct WebSocket.
"use strict";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

// Per-page identities prevent a delayed unload release affecting a new page.
const clientId = crypto.randomUUID ? crypto.randomUUID() : `client-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const csrf = document.querySelector('meta[name="sorter-csrf"]').content;
const connectionId = document.querySelector('meta[name="sorter-connection"]').content;
let state = null;
let pageClosed = false;
let heartbeatPending = false;
let lastLogSignature = "";
let valveRequestPending = false;
const editedSettings = new Set();
const vibrationFields = ["#vibration-frequency", "#vibration-duty-slider", "#vibration-duty", "#vibration-direction", "#tray-target", "#tray-min-duty", "#tray-max-duty"];
const conveyorFields = ["#conveyor-speed", "#conveyor-acceleration", "#conveyor-direction", "#lidar-enabled", "#lidar-distance", "#lidar-kp", "#lidar-ki"];
const pendingMotorDefaults = new Map();

const speakerNumbers = ["frequency_hz", "duty_percent", "interval_s"];
let speakerDirty = false;
let draftSpeakerRun = null;
let speakerBusy = false;
let appliedSpeaker = null;
let requestedSpeakerRun = null;
let lastPanelUpdate = 0;

function fillSpeakerSettings(settings) {
  const fields = $("#speaker-settings").elements;
  for (const key of speakerNumbers) fields[key].value = settings[key];
}

function renderSpeakerPanel() {
  if ($("#speaker-panel").hidden) return;
  const saved = state?.speaker_defaults;
  const live = state?.speaker;
  const fresh = state?.connection.connected && Date.now() - lastPanelUpdate < 3500;
  const owner = isOwner() && state.lease.scope === "machine" && !state.lease.job_speaker;
  if (appliedSpeaker && matchesSettings(saved, appliedSpeaker)) {
    speakerDirty = false;
    appliedSpeaker = null;
  }
  if (saved && !speakerDirty) fillSpeakerSettings(saved);
  if (live?.run_id === requestedSpeakerRun || !owner) requestedSpeakerRun = null;
  const peakReady = state?.device?.speaker_peak && saved?.method === "speaker-peak-v2";
  const settingsLocked = !peakReady || !fresh || !owner || !saved || !live || speakerBusy || (live.enabled && !state.device.speaker_live_apply);
  $("#speaker-fields").disabled = settingsLocked;
  $("#speaker-duration").disabled = settingsLocked || live.enabled;
  $("#speaker-start").disabled = settingsLocked || live.enabled || speakerDirty;
  $("#speaker-stop").disabled = !owner || speakerBusy || (!live?.enabled && !requestedSpeakerRun);
  $("#speaker-draft").textContent = !peakReady ? "Waiting for the peak-tracking controller update." : live?.enabled && !state.device.speaker_live_apply ? "Install the live Apply firmware to edit a running speaker." : speakerDirty ? "Click Apply settings to use these values." : "";
  const reportAge = Date.now() - Date.parse(live?.received_utc);
  const interval = state.lease.job_speaker?.interval_s ?? saved?.interval_s ?? 5;
  const stale = live?.enabled && !(reportAge < (interval + 3) * 1000);
  const status = $("#speaker-state");
  status.textContent = !fresh ? "Offline" : !live ? "Awaiting report" : stale ? "Stale report" : live.reason.replaceAll("_", " ");
  status.classList.toggle("on", Boolean(fresh && !stale && live?.enabled));
  const reading = [];
  if (fresh && !stale && live?.enabled) reading.push(`Commanded ${live.frequency_hz} Hz at ${live.duty_percent}% drive`);
  if (live?.rms_g != null) {
    const time = new Date(live.received_utc).toLocaleTimeString();
    reading.push(`Last measured ${live.rms_g.toFixed(3)} g RMS at ${live.measured_hz} Hz and ${live.measured_duty}% drive · report received ${time}`);
  }
  $("#speaker-reading").textContent = reading.join(" · ");
}

async function sendSpeakerCommand(command, body) {
  speakerBusy = true;
  renderSpeakerPanel();
  try {
    await post("/api/speaker/" + command, withClient(body));
    if (command === "apply") appliedSpeaker = body.settings;
    if (command === "stop") requestedSpeakerRun = null;
  } finally {
    speakerBusy = false;
    renderSpeakerPanel();
  }
}

function bindSpeakerPanel() {
  const form = $("#speaker-settings");
  form.addEventListener("input", () => {
    appliedSpeaker = null;
    draftSpeakerRun = state?.speaker?.enabled ? {run_id:state.speaker.run_id, revision:state.speaker.settings_revision + 1} : {};
    speakerDirty = true;
    renderSpeakerPanel();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    const settings = {method:"speaker-peak-v2"};
    for (const key of speakerNumbers) settings[key] = form.elements[key].valueAsNumber;
    const run = speakerDirty ? draftSpeakerRun :
      state.speaker.enabled ? {run_id:state.speaker.run_id, revision:state.speaker.settings_revision + 1} : {};
    void action(() => sendSpeakerCommand("apply", {settings, ...run}), "Speaker settings applied.");
  });
  $("#speaker-start").addEventListener("click", () => {
    const duration = $("#speaker-duration");
    if (!duration.reportValidity()) return;
    requestedSpeakerRun ??= Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, "0")).join("");
    void action(() => sendSpeakerCommand("start", {
      settings:state.speaker_defaults, run_id:requestedSpeakerRun, duration_s:duration.valueAsNumber,
    }), "Speaker start requested.");
  });
  $("#speaker-stop").addEventListener("click", () => action(() => sendSpeakerCommand("stop", {}), "Speaker stop acknowledged."));
}

function matchesSettings(saved, requested) {
  return saved && Object.entries(requested).every(([key, value]) =>
    value !== null && typeof value === "object" ? matchesSettings(saved[key], value) : saved[key] === value);
}

function acceptMotorDefaults(fields, saved) {
  const pending = pendingMotorDefaults.get(fields);
  if (pending?.accepted && matchesSettings(saved, pending.settings)) {
    fields.forEach(id => editedSettings.delete(id));
    pendingMotorDefaults.delete(fields);
  }
}

async function applyMotorDefaults(path, fields, settings) {
  const pending = {settings, accepted: false};
  pendingMotorDefaults.set(fields, pending);
  await post(path, withClient({...settings, save_as_default: true}));
  pending.accepted = true;
}

function preserveEditedSettings() {
  const groups = [
    ["#trigger-frequency", "#trigger-low"],
    ["#strobe-lead", "#strobe-lag"],
    ["#high-speed-mode", "#high-speed-multiplier", "#high-speed-frequency", "#high-speed-pulse", "#high-speed-delay", "#high-speed-spacing", "#high-speed-illumination"],
    vibrationFields,
    conveyorFields,
  ];
  groups.forEach((ids) => {
    const preserve = () => {
      ids.forEach((id) => editedSettings.add(id));
      pendingMotorDefaults.delete(ids);
    };
    ids.forEach((id) => {
      $(id).addEventListener("input", preserve);
      $(id).addEventListener("change", preserve);
    });
  });
}

function number(id) {
  return Number($(id).value);
}

async function loadCandidateSettings() {
  const firmware = state?.connection?.firmware;
  if (!state?.connection?.connected || !/-(s2|s3)$/.test(firmware || "")) {
    throw new Error("Connect the waveform controller to load its conveyor direction.");
  }
  let path = "/static/candidate-settings.json";
  if (firmware.endsWith("-s2")) path = "/static/candidate-settings-s2.json";
  if (state.device?.speaker_sorter) path = "/static/candidate-settings-s3-speaker-v11.json";
  const preset = await api(path);
  const values = {
    "#trigger-frequency": preset.cameras.frame_rate_hz,
    "#trigger-low": preset.cameras.trigger_low_us,
    "#strobe-lead": preset.cameras.strobe_lead_us,
    "#strobe-lag": preset.cameras.strobe_lag_us,
    "#conveyor-speed": preset.conveyor.speed_steps_per_second,
    "#conveyor-acceleration": preset.conveyor.acceleration_steps_per_second_squared,
    // The saved S2 bundle used the opposite direction name for the same DIR level.
    "#conveyor-direction": firmware.endsWith("-s2")
      ? (preset.conveyor.legacy_s2_direction ?? preset.conveyor.direction) : preset.conveyor.direction,
  };
  if (preset.vibration_speaker) {
    appliedSpeaker = null;
    draftSpeakerRun = state?.speaker?.enabled ? {run_id:state.speaker.run_id, revision:state.speaker.settings_revision + 1} : {};
    speakerDirty = true;
    fillSpeakerSettings(preset.vibration_speaker);
    renderSpeakerPanel();
  } else {
    Object.assign(values, {
      "#tray-target": preset.vibration_motor.rms_control?.target_g ?? "",
      "#tray-min-duty": preset.vibration_motor.rms_control?.min_duty ?? $("#tray-min-duty").defaultValue,
      "#tray-max-duty": preset.vibration_motor.rms_control?.max_duty ?? $("#tray-max-duty").defaultValue,
      "#vibration-frequency": preset.vibration_motor.frequency_hz,
      "#vibration-duty": preset.vibration_motor.duty_percent,
      "#vibration-duty-slider": preset.vibration_motor.duty_percent,
      "#vibration-direction": preset.vibration_motor.direction,
    });
  }
  if (preset.conveyor.lidar_settings) {
    editedSettings.add("#lidar-enabled");
    $("#lidar-enabled").checked = preset.conveyor.lidar_settings.enabled;
    values["#lidar-distance"] = preset.conveyor.lidar_settings.threshold_mm;
    values["#lidar-kp"] = preset.conveyor.lidar_settings.kp ?? 10;
    values["#lidar-ki"] = preset.conveyor.lidar_settings.ki ?? 1;
  }
  Object.entries(values).forEach(([id, value]) => {
    editedSettings.add(id);
    $(id).value = value;
    $(id).dispatchEvent(new Event("input", { bubbles: true }));
  });
  $("#candidate-settings-status").textContent =
    `${preset.name} loaded. Use Apply settings to send values. Air pressure: ${preset.air_pressure.value} PSI, set manually.`;
}

function setInput(id, value) {
  const element = $(id);
  if (!editedSettings.has(id) && document.activeElement !== element && value !== null && value !== undefined) {
    element.value = value;
  }
}

function stepNumberInput(input, direction) {
  if (input.disabled || !Number.isFinite(input.valueAsNumber)) return;
  const previousValue = input.value;
  const increments = input.id === "vibration-duty" ? 10 : 1;
  if (direction > 0) input.stepUp(increments);
  else input.stepDown(increments);
  if (input.value !== previousValue) {
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

function captureFocusedWheel(input) {
  input.addEventListener("wheel", (event) => {
    if (document.activeElement !== input || event.deltaY === 0) return;
    event.preventDefault();
    stepNumberInput(input, event.deltaY < 0 ? 1 : -1);
  }, { passive: false });
}

function isOwner() {
  return Boolean(state?.lease?.active && state.lease.client_id === clientId);
}

function toast(message, kind = "info") {
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  $("#toast-stack").appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

async function api(path, options = {}, quiet = false) {
  const url = path === "/static/candidate-settings-s3-speaker-v11.json"
    ? "/static/sorter_candidate_settings_speaker_v11.json" : path === "/static/candidate-settings.json"
    ? "/static/sorter_candidate_settings.json" : path === "/static/candidate-settings-s2.json"
      ? "/static/sorter_candidate_settings_s2.json" : "/sorter-controls" + path;
  const response = await fetch(url, {
    ...options, credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf,
      "X-Sorter-Connection": connectionId, "X-Sorter-Client": clientId, ...(options.headers || {}) },
  });
  let payload = null;
  try { payload = await response.json(); } catch (_) { /* Authentication may redirect to HTML. */ }
  if (!response.ok || response.redirected || !payload) {
    const message = payload?.detail || (response.redirected ? "Session expired. Sign in to BeanoSort again." : "Cannot confirm the machine response.");
    if (!quiet) toast(typeof message === "string" ? message : JSON.stringify(message), "error");
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return payload;
}

async function action(fn, successMessage) {
  try {
    await fn();
    if (successMessage) toast(successMessage);
  } catch (error) {
    console.error(error);
  }
}

function post(path, body) {
  return api(path, { method: "POST", body: JSON.stringify(body) });
}

function withClient(values = {}) {
  return { client_id: clientId, ...values };
}

function formatUptime(milliseconds) {
  if (milliseconds === null || milliseconds === undefined) return "—";
  let seconds = Math.floor(milliseconds / 1000);
  const days = Math.floor(seconds / 86400);
  seconds %= 86400;
  const hours = Math.floor(seconds / 3600);
  seconds %= 3600;
  const minutes = Math.floor(seconds / 60);
  return `${days ? `${days}d ` : ""}${hours}h ${minutes}m`;
}

function updateState(next) {
  state = next;
  lastPanelUpdate = Date.now();
  const connected = Boolean(state.connection.connected);
  const owner = isOwner();

  const s3 = state.connection.firmware?.endsWith("-s3");
  const s2 = connected && state.connection.firmware?.endsWith("-s2");
  $("#candidate-title").textContent = s2 ? "CANDIDATE 3 — S2 SETTINGS" : "CANDIDATE 7 — TRAY AND CONVEYOR";
  $("#candidate-feed").textContent = s2 ? "4 kHz · 38% duty · conveyor 20 steps/s reverse" : "Tray 2.15 g RMS · 22% at 1,500 Hz (19–27%) · conveyor forward at 60 steps/s · LiDAR 85 mm (P 5, I 1)";
  $("#load-candidate-settings").textContent = s2 ? "Load Candidate 3" : "Load Candidate 7";
  if (state.device?.speaker_sorter) {
    $("#candidate-title").textContent = "Candidate 11 · 60 Hz / seven valves";
    $("#candidate-feed").textContent = "37 Hz · 8% fixed drive · peak RMS search every 5 s · conveyor forward at 60 steps/s";
    $("#load-candidate-settings").textContent = "Load Candidate 11";
  }
  const options = $("#vibration-direction").options;
  options[0].textContent = s3 ? "CCW from behind (CH4)" : "Clockwise";
  options[1].textContent = s3 ? "CW from behind (CH3)" : "Anti-clockwise";
  const feedback = state.tray_feedback;
  const savedVibration = state.motor_defaults?.vibration_motor;
  const vibrationForm = savedVibration ?? state.vibration_motor;
  const rms = savedVibration ? savedVibration.rms_control : feedback?.settings;
  acceptMotorDefaults(vibrationFields, savedVibration);
  setInput("#tray-target", rms?.target_g ?? "");
  setInput("#tray-min-duty", rms?.min_duty ?? $("#tray-min-duty").defaultValue);
  setInput("#tray-max-duty", rms?.max_duty ?? $("#tray-max-duty").defaultValue);
  const latest = feedback?.latest;
  $("#tray-reading").textContent = !connected ? "" : feedback?.fault ? "Feedback stopped: " + feedback.fault
    : feedback?.running && latest ? `${latest.rms_g.toFixed(2)} g RMS measured · ${latest.applied_duty}% applied`
    : feedback?.settings ? `${feedback.settings.target_g.toFixed(2)} g RMS target · ${feedback.running ? "awaiting sample" : "idle"}` : "";
  const pins = connected ? state.device?.pins : null;
  $("#trigger-wiring").textContent = pins?.cam_l == null ? "Stereo camera triggers · active LOW"
    : s3 ? `J3-2 / J3-3 · GPIO${pins.cam_l} / GPIO${pins.cam_r} · active LOW through XTR dividers · CH2 S is the positive timing output`
         : `GPIO${pins.cam_l} / GPIO${pins.cam_r} · active LOW`;
  $("#strobe-wiring").textContent = pins?.led_l == null ? "Illumination · active HIGH"
    : s3 ? `CH1 · GPIO${pins.led_l} · both illumination banks`
         : `GPIO${pins.led_l} / GPIO${pins.led_r} · active HIGH`;
  $("#fastcam-wiring").textContent = pins?.high_cam == null ? "FastCam external trigger · rising edge"
    : `${s3 ? "CH8 S · reserved for FastCam · " : ""}GPIO${pins.high_cam} · rising edge`;
  $("#conveyor-wiring").textContent = pins?.conv_step == null ? "Stepper driver · active LOW enable"
    : `STEP ${s3 ? "CH6 " : ""}GPIO${pins.conv_step} · DIR ${s3 ? "CH5 " : ""}GPIO${pins.conv_dir} · EN ${s3 ? "CH7 " : ""}GPIO${pins.conv_en} (active LOW)`;

  const connectionChip = $("#connection-chip");
  connectionChip.classList.toggle("connected", connected);
  $("#connection-label").textContent = connected ? `ESP32${s3 ? "-S3" : state.connection.firmware?.endsWith("-s2") ? "-S2" : ""} CONNECTED` : "ESP32 DISCONNECTED";
  $("#mode-chip").textContent = `MODE ${state.mode || "UNKNOWN"}`;
  $("#mode-chip").classList.toggle("failsafe", state.mode === "FAILSAFE");
  $("#stop-all").disabled = !connected && !state.valves?.connected;

  let controlText;
  if (!connected) {
    controlText = state.connection.error || "Waiting for the ESP32 serial connection.";
  } else if (owner) {
    controlText = "You have control. Closing this page or losing its heartbeat stops all outputs.";
  } else if (state.lease.active) {
    controlText = `${state.lease.operator_name || "Another operator"} currently has exclusive control. This page is read-only.`;
  } else {
    controlText = "Outputs are locked. Take control to operate the machine.";
  }
  const speaker = Boolean(connected && state.device?.speaker_v1);
  const speakerOnly = speaker && !state.device.speaker_sorter;
  if (connected) {
    document.body.classList.toggle("speaker-commissioning", speakerOnly);
    document.body.classList.toggle("speaker-board", speaker);
    $("#speaker-panel").hidden = !state.device?.speaker_sorter;
    const shortcut = $("#speaker-shortcut");
    shortcut.href = state.device?.speaker_sorter ? "#speaker-panel" : "/sorter-controls/speaker";
    shortcut.target = state.device?.speaker_sorter ? "_self" : "_top";
  }
  renderSpeakerPanel();
  $("#control-message").textContent = speakerOnly ? "Speaker commissioning firmware connected. Open Speaker feeder to run the tray." : controlText;
  $("#take-control").classList.toggle("hidden", owner);
  $("#take-control").disabled = speakerOnly || !connected || (state.lease.active && !owner);
  $("#release-control").classList.toggle("hidden", !owner);
  $$(".requires-control").forEach((element) => { element.disabled = !owner || !connected; });
  updateValveState();

  const trigger = state.triggers;
  const strobe = state.strobe;
  setInput("#trigger-frequency", trigger.frequency_hz);
  setInput("#trigger-low", trigger.low_us);
  setInput("#strobe-lead", strobe.lead_us);
  setInput("#strobe-lag", strobe.lag_us);
  setOutputState("#trigger-state", trigger.enabled);
  setOutputState("#strobe-state", strobe.enabled);
  setToggle("#toggle-trigger", trigger.enabled, "Stop triggers", "Start triggers");
  setToggle("#toggle-strobe", strobe.enabled, "Stop illumination", "Start illumination");
  $("#toggle-strobe").disabled = !owner || !connected;
  $("#pulse-strobe").disabled = !owner || !connected;
  $("#pulse-trigger").disabled = !owner || !connected || trigger.enabled;

  const high = state.high_speed || {};
  setInput("#high-speed-mode", high.mode);
  setInput("#high-speed-multiplier", high.multiplier);
  setInput("#high-speed-frequency", high.fixed_frequency_hz);
  setInput("#high-speed-pulse", high.pulse_us);
  if (high.flash_spacing_us != null) setInput("#high-speed-spacing", high.flash_spacing_us);
  $("#high-speed-delay-field").hidden = high.flash_delay_us == null;
  if (high.flash_delay_us != null) setInput("#high-speed-delay", high.flash_delay_us);
  if (!editedSettings.has("#high-speed-illumination") && high.illumination !== undefined) {
    $("#high-speed-illumination").checked = high.illumination;
  }
  setOutputState("#high-speed-state", high.enabled);
  setToggle("#toggle-high-speed", high.enabled, "Stop high-speed triggers", "Start high-speed triggers");
  $("#toggle-high-speed").disabled = !owner || !connected || !high.available || (!high.enabled && !high.valid);
  $("#apply-high-speed").disabled = !owner || !connected || !high.available || trigger.enabled || strobe.enabled || high.enabled;
  $("#high-speed-live").textContent = high.available
    ? `Applied rate: ${Number(high.frequency_hz).toFixed(3)} Hz · ${high.mode === "multiple" ? `${high.multiplier}× paired rate` : "fixed rate"} · ${high.enabled ? "running" : "stopped"}${high.valid ? "" : " · cannot start at the current paired rate"}`
    : "High-speed triggers require the updated ESP32 firmware.";
  const ledRate = strobe.effective_frequency_hz ?? (high.enabled && high.illumination ? high.frequency_hz : 1e6 / Math.round(1e6 / trigger.frequency_hz));
  $("#strobe-effective-rate").textContent = strobe.enabled ? `Output rate: ${Number(ledRate).toFixed(3)} Hz` : "Output off";
  updateHighSpeedPreview();

  const vibration = state.vibration_motor;
  const vibrationInputs = [
    $("#vibration-frequency"),
    $("#vibration-duty-slider"),
    $("#vibration-duty"),
    $("#vibration-direction"),
  ];
  if (!vibrationInputs.includes(document.activeElement)) {
    setInput("#vibration-frequency", vibrationForm.frequency_hz);
    setInput("#vibration-duty-slider", vibrationForm.duty_percent);
    setInput("#vibration-duty", vibrationForm.duty_percent);
    setInput("#vibration-direction", vibrationForm.direction);
  }
  setOutputState("#vibration-state", vibration.enabled);
  setToggle("#toggle-vibration", vibration.enabled, "Stop motor", "Start motor");
  updateVibrationPreview();

  const conveyor = state.conveyor;
  const lidar = state.conveyor_lidar;
  const savedConveyor = state.motor_defaults?.conveyor;
  const conveyorForm = savedConveyor ?? conveyor;
  acceptMotorDefaults(conveyorFields, {...savedConveyor, lidar_settings: lidar?.preferences});
  $("#lidar-controls").hidden = !s3 || !lidar;
  if (lidar) {
    if (!editedSettings.has("#lidar-enabled")) $("#lidar-enabled").checked = lidar.preferences.enabled;
    setInput("#lidar-distance", lidar.preferences.threshold_mm);
    setInput("#lidar-kp", lidar.preferences.kp ?? 10);
    setInput("#lidar-ki", lidar.preferences.ki ?? 1);
    const range = lidar.mean_mm == null ? "Awaiting five fresh readings" : `Five-reading average ${lidar.mean_mm.toFixed(1)} mm`;
    const mode = !lidar.running ? "" : ` · ${lidar.normal_sps} normal / ${lidar.effective_sps} commanded steps/s`;
    $("#lidar-reading").textContent = range + mode;
  }
  const conveyorInputs = [
    $("#conveyor-speed"),
    $("#conveyor-acceleration"),
    $("#conveyor-direction"),
  ];
  if (!conveyorInputs.includes(document.activeElement)) {
    setInput("#conveyor-speed", conveyorForm.speed_sps);
    setInput("#conveyor-acceleration", conveyorForm.acceleration_sps2);
    setInput("#conveyor-direction", conveyorForm.direction);
  }
  updateConveyorState(conveyor);

  $("#device-port").textContent = state.connection.port || "—";
  $("#device-firmware").textContent = state.connection.firmware || "—";
  $("#device-uptime").textContent = formatUptime(state.stats.uptime_ms);
  $("#device-error").textContent = state.stats.last_error || state.connection.error || "NONE";

  updateWaveform();
  renderLogs(state.logs || []);
}

function setOutputState(selector, enabled) {
  const element = $(selector);
  element.textContent = enabled ? "ON" : "OFF";
  element.classList.toggle("on", enabled);
}

function updateValveState() {
  const valves = state?.valves || {};
  const channels = Array.isArray(valves.channels) ? valves.channels : [];
  const sequence = Array.isArray(valves.test_sequence) ? valves.test_sequence : [];
  const ready = valves.available && valves.connected && valves.synchronized && channels.length === 7;
  $("#valve-state").textContent = !ready ? "OFFLINE" : valves.testing ? "TESTING" : valves.busy ? "BUSY" : valves.sorting_enabled === false ? "COMMISSIONING" : "READY";
  $("#valve-state").classList.toggle("on", Boolean(valves.testing));
  $("#valve-sequence").textContent = sequence.length ? sequence.join(" → ") : "Waiting for seven-valve mapping…";
  $("#valve-mapping").textContent = channels.length ? "CamL left to right: " + channels.map(channel => `${channel.label} = ${channel.physical_valve} / ${channel.terminal} / GPIO${channel.gpio}`).join(" · ") : "Connect the updated S2 valve controller to read its channel map.";
  if (sequence.length && Number.isFinite(valves.pulse_ms) && Number.isFinite(valves.spacing_ms)) {
    const duration = ((sequence.length - 1) * valves.spacing_ms + valves.pulse_ms) / 1000;
    $("#valve-timing").textContent = `${valves.pulse_ms} ms on per channel, pulse starts ${valves.spacing_ms} ms apart · ${duration.toFixed(2)} seconds total. Also runs at boot and switches LEDs and valve FETs.`;
  }
  $("#valve-status").textContent = valves.error || (!ready
    ? "Start BeanoActuator and connect the S2 with seven-valve firmware."
    : valves.testing ? "Running V1 → V7, right to left as viewed by CamL. All outputs return off after the sequence."
    : valves.busy ? "Sorting outputs are busy. Wait until they are idle to test."
    : valves.sorting_enabled === false ? "Channel tests ready. Automatic sorting is disabled pending nozzle alignment."
    : "Ready for the seven-channel test.");
  $("#test-valves").disabled = !isOwner() || !state?.connection?.connected || !ready || valves.testing || valves.busy || valveRequestPending;
  $("#stop-valves").disabled = !(valves.available && valves.connected && valves.synchronized);
}

function setToggle(selector, enabled, onLabel, offLabel) {
  const button = $(selector);
  button.textContent = enabled ? onLabel : offLabel;
  button.classList.toggle("running", enabled);
}

function conveyorDirectionLabel(direction) {
  if (direction === "forward") return "forwards";
  if (direction === "reverse") return "reverse";
  return direction;
}

function updateConveyorState(conveyor) {
  const moving = conveyor.driver_enabled || conveyor.current_speed_sps > 0;
  const stateElement = $("#conveyor-state");
  const directionLabel = conveyorDirectionLabel(conveyor.direction);
  let label = "OFF";
  let summary = "Stopped · driver disabled";
  if (state.conveyor_lidar?.running && state.conveyor_lidar.mode === "pi_hold") {
    label = moving ? "STOPPING" : "PI HOLD";
    summary = moving ? "Slowing to a LiDAR hold" : "Waiting for the tray to clear";
  } else if (!conveyor.enabled && moving) {
    label = "STOPPING";
    summary = `Decelerating to stop · ${directionLabel}`;
  } else if (conveyor.enabled && conveyor.current_speed_sps < conveyor.speed_sps) {
    label = "STARTING";
    summary = `Accelerating ${directionLabel}`;
  } else if (conveyor.enabled && conveyor.current_speed_sps > conveyor.speed_sps) {
    label = "CHANGING";
    summary = `Decelerating to ${conveyor.speed_sps.toLocaleString()} steps/s`;
  } else if (conveyor.enabled) {
    label = "ON";
    summary = `Running ${directionLabel}`;
  }
  stateElement.textContent = label;
  stateElement.classList.toggle("on", conveyor.enabled || moving);
  $("#conveyor-current-speed").textContent = `${Number(conveyor.current_speed_sps).toLocaleString()} steps/s`;
  $("#conveyor-ramp-summary").textContent = summary;
  setToggle("#toggle-conveyor", conveyor.enabled || state.conveyor_lidar?.running, "Stop conveyor", "Start conveyor");
  validateConveyorForm();
}

function currentTiming() {
  const frequency = number("#trigger-frequency");
  const low = number("#trigger-low");
  const lead = number("#strobe-lead");
  const lag = number("#strobe-lag");
  const period = Number.isFinite(frequency) && frequency > 0 ? Math.round(1_000_000 / frequency) : 0;
  return { frequency, low, lead, lag, period, occupied: lead + low + lag };
}

function validateTimingForm() {
  const timing = currentTiming();
  let message = "";
  if (![timing.frequency, timing.low, timing.lead, timing.lag].every(Number.isFinite)) {
    message = "All timing values must be numbers.";
  } else if (timing.frequency <= 0 || timing.low <= 0 || timing.lead < 0 || timing.lag < 0) {
    message = "Frequency and LOW duration must be positive; lead and lag cannot be negative.";
  } else if (timing.lead === 0 && timing.lag === 0) {
    message = "LED lead and lag cannot both be zero.";
  } else if (timing.occupied >= timing.period) {
    message = `Occupied timing (${timing.occupied} µs) must be shorter than the ${timing.period} µs period.`;
  }
  $("#timing-validation").textContent = message;
  return message ? null : timing;
}

function updateWaveform() {
  const timing = currentTiming();
  if (!timing.period || ![timing.low, timing.lead, timing.lag].every(Number.isFinite)) return;
  const span = Math.min(timing.period, Math.max(timing.occupied * 1.25, 100));
  const x0 = 90;
  const width = 880;
  const x = (microseconds) => x0 + Math.min(microseconds / span, 1) * width;
  const leadX = x(timing.lead);
  const cameraEndX = x(timing.lead + timing.low);
  const ledEndX = x(timing.occupied);

  $("#led-wave").setAttribute("d", `M ${x0} 66 L ${x0} 35 L ${ledEndX} 35 L ${ledEndX} 66 L 970 66`);
  $("#camera-wave").setAttribute("d", `M ${x0} 105 L ${leadX} 105 L ${leadX} 136 L ${cameraEndX} 136 L ${cameraEndX} 105 L 970 105`);

  const markers = [
    [0, "0"],
    [timing.lead, `${timing.lead} µs`],
    [timing.lead + timing.low, `${timing.lead + timing.low} µs`],
    [timing.occupied, `${timing.occupied} µs`],
  ].filter((entry, index, all) => all.findIndex((candidate) => candidate[0] === entry[0]) === index);
  const group = $("#wave-markers");
  group.replaceChildren();
  markers.forEach(([value, label], index) => {
    const markerX = x(value);
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("class", "marker-line");
    line.setAttribute("x1", markerX);
    line.setAttribute("x2", markerX);
    line.setAttribute("y1", "19");
    line.setAttribute("y2", "151");
    const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
    text.setAttribute("class", "marker-text");
    text.setAttribute("x", markerX + (index === 0 ? 3 : 0));
    text.setAttribute("y", "165");
    text.setAttribute("text-anchor", index === 0 ? "start" : "middle");
    text.textContent = label;
    group.append(line, text);
  });

  $("#period-value").textContent = `${timing.period.toLocaleString()} µs`;
  $("#actual-frequency").textContent = `≈ ${(1_000_000 / timing.period).toFixed(5)} Hz`;
  $("#wave-window-label").textContent = span < timing.period
    ? `Detail: first ${Math.round(span).toLocaleString()} µs of ${timing.period.toLocaleString()} µs period`
    : `Full ${timing.period.toLocaleString()} µs period`;
  validateTimingForm();
}

function updateHighSpeedPreview() {
  const mode = $("#high-speed-mode").value;
  const multiplier = number("#high-speed-multiplier");
  const fixed = number("#high-speed-frequency");
  const pulse = number("#high-speed-pulse");
  const independent = state?.high_speed?.flash_delay_us != null;
  const delay = independent ? number("#high-speed-delay") : null;
  const illumination = $("#high-speed-illumination").checked;
  const hasSpacing = state?.high_speed?.flash_spacing_us != null;
  const singleFlash = hasSpacing && illumination && mode === "multiple" && multiplier === 2;
  $("#high-speed-spacing-field").hidden = !hasSpacing || singleFlash;
  const paired = number("#trigger-frequency");
  const period = Math.round(1e6 / paired);
  const slot = mode === "multiple" ? Math.floor(period / multiplier) : Math.round(1e6 / fixed);
  const rate = mode === "multiple" ? 1e6 * multiplier / period : 1e6 / slot;
  let error = "";
  if (mode === "multiple" && (!Number.isInteger(multiplier) || multiplier < 1 || multiplier > 16)) error = "Multiplier must be a whole number from 1 to 16.";
  else if (mode === "fixed" && (!Number.isFinite(fixed) || fixed < 1 || fixed >= 200)) error = "Fixed frequency must be at least 1 Hz and below 200 Hz.";
  else if (!Number.isFinite(rate) || slot <= 5000) error = "High-speed triggers must remain strictly below 200 Hz after timer rounding.";
  else if (!Number.isInteger(pulse) || pulse < 1 || pulse > 1000000) error = "Enter a positive whole-number pulse width.";
  else if (mode === "fixed" && illumination) error = "Faster shared illumination requires multiple mode.";
  else if (independent && (!Number.isInteger(delay) || delay < 0 || (illumination && delay >= slot) ||
           pulse + (illumination ? 0 : number("#strobe-lead")) >= slot)) error = "E-TRG width and flash delay must fit within each interval.";
  else if (number("#strobe-lead") + (independent ? number("#trigger-low") : Math.max(number("#trigger-low"), pulse)) + number("#strobe-lag") >= slot) error = "Trigger and illumination pulse windows must fit between high-speed frames.";
  $("#high-speed-multiplier").disabled = mode !== "multiple";
  $("#high-speed-frequency").disabled = mode !== "fixed";
  const light = singleFlash ? "one flash per FastCam frame" :
    (illumination ? "illumination follows while enabled" : "illumination remains at paired rate");
  $("#high-speed-preview").textContent = Number.isFinite(rate) ? `Settings preview: ${rate.toFixed(3)} Hz · ${light}` : "Enter valid timing.";
  $("#high-speed-validation").textContent = error;
  return error ? null : { mode, multiplier, fixed_frequency_hz: fixed, pulse_us: pulse, illumination, ...(independent ? {flash_delay_us: delay} : {}), ...(hasSpacing ? {flash_spacing_us: singleFlash ? 0 : number("#high-speed-spacing")} : {}) };
}

function validateVibrationForm() {
  const frequency = number("#vibration-frequency");
  const duty = number("#vibration-duty");
  const direction = $("#vibration-direction").value;
  let message = "";
  if (!Number.isFinite(frequency) || frequency < 1 || frequency > 19531 ||
      !Number.isInteger(frequency)) {
    message = "Frequency must be a whole number from 1 to 19,531 Hz.";
  } else if (!Number.isFinite(duty) || duty < 0 || duty > 100 ||
      Math.abs(duty * 10 - Math.round(duty * 10)) > 0.000001) {
    message = "Duty must be from 0.0% to 100.0% in 0.1% increments.";
  } else if (!["clockwise", "anticlockwise"].includes(direction)) {
    message = "Select a valid motor direction.";
  }
  const target = $("#tray-target");
  const minDuty = $("#tray-min-duty");
  const maxDuty = $("#tray-max-duty");
  const feedbackRequested = target.value !== "" || target.validity.badInput;
  minDuty.disabled = maxDuty.disabled = !feedbackRequested;
  const settings = {frequency_hz: frequency, duty_percent: duty, direction};
  if (!message && feedbackRequested) {
    if (!state?.tray_feedback || state.connection.firmware !== "0.9.3-feeder3-s3") message = "Connect the J9-capable waveform controller to use tray feedback.";
    else {
      if (!target.validity.valid || !Number.isFinite(target.valueAsNumber)) {
        message = "Enter a tray target from 0.01 to 3.99 g RMS.";
      } else if (direction !== "clockwise") {
        message = "Tray feedback requires CCW as viewed from behind the motor.";
      } else if (!minDuty.validity.valid || !maxDuty.validity.valid) {
        message = "Enter both feedback duty limits from 0.1% to 100% in 0.1% increments.";
      } else if (minDuty.valueAsNumber > maxDuty.valueAsNumber) {
        message = "Minimum feedback duty cannot exceed maximum feedback duty.";
      } else if (duty < minDuty.valueAsNumber || duty > maxDuty.valueAsNumber) {
        message = "Set starting duty within the feedback duty limits.";
      } else {
        settings.rms_control = {method:"j9-vector-rms-v1", target_g:target.valueAsNumber, min_duty:minDuty.valueAsNumber, max_duty:maxDuty.valueAsNumber};
      }
    }
  }
  $("#vibration-validation").textContent = message;
  return message ? null : settings;
}

function updateVibrationPreview() {
  const frequency = number("#vibration-frequency");
  const duty = number("#vibration-duty");
  const direction = $("#vibration-direction").value;
  $("#vibration-duty-value").textContent = Number.isFinite(duty) ? `${duty.toFixed(1)}%` : "—";
  const pins = state?.connection.connected ? state.device?.pins : null;
  const s3 = state?.connection.firmware?.endsWith("-s3");
  const ccw = direction === "anticlockwise";
  $("#vibration-path").textContent = pins?.vib_in1 == null ? "—"
    : `${s3 ? "CH3 " : ""}GPIO${pins.vib_in1} ${ccw ? "PWM" : "LOW"} · ${s3 ? "CH4 " : ""}GPIO${pins.vib_in2} ${ccw ? "LOW" : "PWM"}`;
  const settings = validateVibrationForm();
  if (!settings) {
    $("#vibration-summary").textContent = "Enter valid motor settings";
    return null;
  }
  const periodUs = 1_000_000 / frequency;
  const highUs = periodUs * duty / 100;
  if (duty === 0) {
    $("#vibration-summary").textContent = `${formatDuration(periodUs)} period · both inputs LOW`;
  } else {
    $("#vibration-summary").textContent = `${formatDuration(periodUs)} period · ${formatDuration(highUs)} HIGH`;
  }
  if (settings.rms_control) {
    $("#vibration-summary").textContent += ` · feedback duty limits ${settings.rms_control.min_duty}–${settings.rms_control.max_duty}%`;
  }
  const reportedHz = state?.vibration_motor.frequency_hz;
  if (state?.connection.connected && Number.isFinite(reportedHz) && reportedHz !== frequency) {
    $("#vibration-summary").textContent += ` · currently configured at ${reportedHz} Hz`;
  }
  return settings;
}

async function applyVibrationSettings() {
  const settings = updateVibrationPreview();
  if (!settings) throw new Error("Invalid vibration motor settings");
  await applyMotorDefaults("/api/vibration/config", vibrationFields, {...settings, rms_control: settings.rms_control ?? null});
}

function formatDuration(microseconds) {
  if (microseconds >= 1000) return `${(microseconds / 1000).toFixed(3)} ms`;
  if (microseconds >= 10) return `${microseconds.toFixed(1)} µs`;
  return `${microseconds.toFixed(3)} µs`;
}

function validateConveyorForm() {
  const speed = number("#conveyor-speed");
  const acceleration = number("#conveyor-acceleration");
  const direction = $("#conveyor-direction").value;
  const minSpeed = state?.conveyor?.min_speed_sps ?? 10;
  const maxSpeed = state?.conveyor?.max_speed_sps ?? 5000;
  let message = "";
  if (!Number.isInteger(speed) || speed < minSpeed || speed > maxSpeed) {
    message = `Speed must be a whole number from ${minSpeed.toLocaleString()} to ${maxSpeed.toLocaleString()} steps/s.`;
  } else if (!Number.isInteger(acceleration) || acceleration < 1 || acceleration > 100000) {
    message = "Acceleration must be a whole number from 1 to 100,000 steps/s².";
  } else if (!["forward", "reverse"].includes(direction)) {
    message = "Select a valid conveyor direction.";
  }
  const settings = {speed_sps: speed, acceleration_sps2: acceleration, direction};
  if (state?.conveyor_lidar) {
    const distance = $("#lidar-distance").valueAsNumber;
    if (!Number.isInteger(distance) || distance < 40 || distance > 4000) message = "Enter a LiDAR distance from 40 to 4000 mm.";
    const kp = $("#lidar-kp").valueAsNumber, ki = $("#lidar-ki").valueAsNumber;
    if (![kp, ki].every(g => Number.isFinite(g) && g >= 0 && g <= 5000)) message = "Enter both PI gains between 0 and 5,000.";
    settings.lidar_settings = {enabled:$("#lidar-enabled").checked, threshold_mm:distance, kp, ki};
  }
  $("#conveyor-validation").textContent = message;
  return message ? null : settings;
}

async function applyConveyorSettings() {
  const settings = validateConveyorForm();
  if (!settings) throw new Error("Invalid conveyor settings");
  await applyMotorDefaults("/api/conveyor/config", conveyorFields, settings);
}

function renderLogs(logs) {
  const signature = logs.map((entry) => `${entry.time}${entry.level}${entry.message}`).join("|");
  if (signature === lastLogSignature) return;
  lastLogSignature = signature;
  const container = $("#log-lines");
  container.replaceChildren();
  if (!logs.length) {
    const empty = document.createElement("p");
    empty.className = "empty-log";
    empty.textContent = "Waiting for controller events…";
    container.appendChild(empty);
    return;
  }
  logs.slice(-80).forEach((entry) => {
    const row = document.createElement("div");
    row.className = `log-line ${entry.level}`;
    const time = document.createElement("span");
    time.className = "time";
    const parsed = new Date(entry.time);
    time.textContent = Number.isNaN(parsed.valueOf()) ? entry.time : parsed.toLocaleTimeString([], { hour12: false });
    const level = document.createElement("span");
    level.className = "level";
    level.textContent = entry.level;
    const message = document.createElement("span");
    message.className = "message";
    message.textContent = entry.message;
    row.append(time, level, message);
    container.appendChild(row);
  });
  container.scrollTop = container.scrollHeight;
}

function markDisconnected(message) {
  if (state) updateState({ ...state,
    connection: { ...state.connection, connected: false, error: message },
    lease: { ...state.lease, active: false }, valves: { ...state.valves, connected: false } });
  $("#connection-label").textContent = "MACHINE UNREACHABLE";
  $("#connection-chip").classList.remove("connected");
  $("#control-message").textContent = message;
  $("#take-control").disabled = true;
  $$(".requires-control").forEach(element => { element.disabled = true; });
  // A stop may still be attempted when status cannot be confirmed.
  $("#stop-all").disabled = false;
}

async function pollState() {
  if (pageClosed) return;
  try { updateState(await api("/api/state", {}, true)); }
  catch (error) { markDisconnected(error.message); }
  finally { if (!pageClosed) setTimeout(pollState, 750); }
}

function bindActions() {
  bindSpeakerPanel();
  preserveEditedSettings();
  ["#high-speed-mode", "#high-speed-multiplier", "#high-speed-frequency", "#high-speed-pulse", "#high-speed-delay", "#high-speed-spacing", "#high-speed-illumination", "#trigger-frequency", "#trigger-low", "#strobe-lead", "#strobe-lag"].forEach((id) => {
    $(id).addEventListener("input", updateHighSpeedPreview);
    $(id).addEventListener("change", updateHighSpeedPreview);
  });
  $("#apply-high-speed").addEventListener("click", () => action(async () => {
    const settings = updateHighSpeedPreview();
    if (!settings) throw new Error("Invalid high-speed settings");
    await post("/api/high-speed/config", withClient(settings));
  }, "High-speed timing applied."));
  $("#toggle-high-speed").addEventListener("click", () => action(
    () => post("/api/high-speed/enabled", withClient({ enabled: !state.high_speed.enabled }))
  ));
  $("#load-candidate-settings").addEventListener("click", () => action(loadCandidateSettings));
  ["#trigger-frequency", "#trigger-low", "#strobe-lead", "#strobe-lag"].forEach((id) => {
    $(id).addEventListener("input", updateWaveform);
  });

  $("#take-control").addEventListener("click", () => action(async () => {
    const next = await post("/api/control/acquire", withClient({ operator_name: $("#operator-name").value.trim() || "Operator" }));
    updateState(next);
  }, "Control acquired. The five-second ESP32 failsafe is active."));

  $("#release-control").addEventListener("click", () => action(async () => {
    await post("/api/control/release", withClient());
  }, "Control released; all outputs stopped."));

  $("#stop-all").addEventListener("click", () => action(async () => {
    await api("/api/stop", { method: "POST" });
  }, "Stop confirmed by both ESP32 controllers."));

  $("#test-valves").addEventListener("click", () => action(async () => {
    valveRequestPending = true;
    updateValveState();
    try {
      const result = await post("/api/valves/test", withClient());
      state.valves = result.valves;
    } finally {
      valveRequestPending = false;
      updateValveState();
    }
  }, "Valve board acknowledged the test: 50 ms pulses, 500 ms apart."));

  $("#stop-valves").addEventListener("click", () => action(
    () => api("/api/valves/stop", { method: "POST" }), "Valve outputs stopped."
  ));

  $("#apply-trigger").addEventListener("click", () => action(async () => {
    const timing = validateTimingForm();
    if (!timing) throw new Error("Invalid timing");
    await post("/api/triggers/config", withClient({ frequency_hz: timing.frequency, low_us: timing.low }));
  }, "Camera timing applied."));

  $("#toggle-trigger").addEventListener("click", () => action(
    () => post("/api/triggers/enabled", withClient({ enabled: !state.triggers.enabled })),
    state?.triggers?.enabled ? "Camera triggers stopped." : "Camera triggers started."
  ));

  $("#pulse-trigger").addEventListener("click", () => action(
    () => post("/api/triggers/pulse", withClient({ count: number("#trigger-count") })),
    "Finite camera pulse train started."
  ));

  $("#apply-strobe").addEventListener("click", () => action(async () => {
    const timing = validateTimingForm();
    if (!timing) throw new Error("Invalid timing");
    await post("/api/strobe/config", withClient({ lead_us: timing.lead, lag_us: timing.lag }));
  }, "Illumination timing applied."));

  $("#toggle-strobe").addEventListener("click", () => action(
    () => post("/api/strobe/enabled", withClient({ enabled: !state.strobe.enabled })),
    state?.strobe?.enabled ? "Illumination stopped." : "Illumination started."
  ));

  $("#pulse-strobe").addEventListener("click", () => action(
    () => post("/api/strobe/pulse", withClient()), "Single illuminated cycle started."
  ));

  const vibrationSlider = $("#vibration-duty-slider");
  const vibrationDuty = $("#vibration-duty");
  vibrationSlider.addEventListener("input", () => {
    vibrationDuty.value = vibrationSlider.value;
    updateVibrationPreview();
  });
  vibrationDuty.addEventListener("input", () => {
    if (Number.isFinite(Number(vibrationDuty.value))) vibrationSlider.value = vibrationDuty.value;
    updateVibrationPreview();
  });
  captureFocusedWheel(vibrationDuty);
  $("#vibration-duty-up").addEventListener("click", () => {
    vibrationDuty.focus();
    stepNumberInput(vibrationDuty, 1);
  });
  $("#vibration-duty-down").addEventListener("click", () => {
    vibrationDuty.focus();
    stepNumberInput(vibrationDuty, -1);
  });
  ["#vibration-frequency", "#vibration-direction", "#tray-target", "#tray-min-duty", "#tray-max-duty"].forEach((id) => {
    $(id).addEventListener("input", updateVibrationPreview);
    $(id).addEventListener("change", updateVibrationPreview);
  });
  $("#apply-vibration").addEventListener("click", () => action(
    applyVibrationSettings, "Vibration motor settings applied."
  ));
  $("#toggle-vibration").addEventListener("click", () => action(async () => {
    const starting = !state.vibration_motor.enabled;
    if (starting) await applyVibrationSettings();
    await post("/api/vibration/enabled", withClient({ enabled: starting }));
  }, state?.vibration_motor?.enabled ? "Vibration motor stopped." : "Vibration motor started."));

  conveyorFields.forEach((id) => {
    $(id).addEventListener("input", validateConveyorForm);
    $(id).addEventListener("change", validateConveyorForm);
  });
  captureFocusedWheel($("#conveyor-speed"));
  $("#apply-conveyor").addEventListener("click", () => action(
    applyConveyorSettings, "Conveyor settings applied."
  ));
  $("#toggle-conveyor").addEventListener("click", () => action(async () => {
    const starting = !(state.conveyor.enabled || state.conveyor_lidar?.running);
    if (starting) await applyConveyorSettings();
    await post("/api/conveyor/enabled", withClient({ enabled: starting, use_lidar_settings: Boolean(state?.conveyor_lidar) }));
  }, state?.conveyor?.enabled ? "Conveyor is decelerating to a stop." : "Conveyor started."));

}

setInterval(async () => {
  if (Date.now() - lastPanelUpdate >= 3500) renderSpeakerPanel();
  if (!isOwner() || heartbeatPending || pageClosed) return;
  heartbeatPending = true;
  try { await api("/api/control/heartbeat", { method: "POST", body: JSON.stringify(withClient()) }, true); }
  catch (error) { markDisconnected(error.message); }
  finally { heartbeatPending = false; }
}, 1000);

window.addEventListener("pagehide", () => {
  pageClosed = true;
  if (isOwner()) api("/api/control/release", {
    method: "POST", body: JSON.stringify(withClient()), keepalive: true,
  }, true).catch(() => {});
});

window.addEventListener("pageshow", event => {
  if (!event.persisted) return;
  pageClosed = false;
  markDisconnected("Reconnecting to the machine…");
  pollState();
});

new ResizeObserver(() => {
  if (window.parent !== window) window.parent.postMessage({type:"sorter-panel-height", height:Math.ceil(document.body.getBoundingClientRect().height)}, location.origin);
}).observe(document.body);

bindActions();
pollState();
updateWaveform();
updateVibrationPreview();
