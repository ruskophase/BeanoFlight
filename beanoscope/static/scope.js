"use strict";
const $ = (id) => document.getElementById(id);
const pages = {
  dashboard: ["Dashboard", "◫", "Spatial illumination across both camera fields."],
  live: ["Live Illumination", "☼", "Adjust a bank and compare the useful field against a locked reference."],
  scope: ["Optical Oscilloscope", "∿", "Measure integrated exposures and reconstruct the optical pulse."],
  capacitor: ["Capacitor Bank Tuning", "∥", "Compare optical sag across labelled capacitor configurations."],
  banks: ["LED Bank Analyser", "⊙", "Compare bank positions and camera-native responses."],
  exposure: ["Exposure Optimiser", "◧", "Predict exposure windows from a saved optical waveform."],
  colour: ["Colour Analysis", "◈", "Inspect native red, green and blue response in each field."],
  calibration: ["Calibration", "⊞", "Set the useful field and acquire exposure-matched baselines."],
  history: ["Experiment History", "◷", "Reopen measurements, annotations and numerical exports."],
  settings: [
    "Hardware and System Settings",
    "⚙",
    "Inspect the source, timing assumptions and acquisition settings.",
  ],
};
const escapeHtml = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const fmt = (v, n = 1) => (v == null || !Number.isFinite(v) ? "—" : Number(v).toFixed(n));
const number = (id) => ($(id).value === "" ? NaN : Number($(id).value));
const choice = (id, opts, val) =>
  '<select id="' +
  id +
  '">' +
  opts
    .map((o) => {
      const [k, title] = Array.isArray(o) ? o : [o, o];
      return (
        '<option value="' +
        escapeHtml(k) +
        '" ' +
        (String(k) === String(val) ? "selected" : "") +
        ">" +
        escapeHtml(title) +
        "</option>"
      );
    })
    .join("") +
  "</select>";
const field = (label, input) => "<label>" + label + input + "</label>";
const num = (id, v, step = "any") =>
  '<input type="number" required step="' + step + '" id="' + id + '" value="' + v + '">';
const button = (id, text, primary = false) =>
  '<button id="' + id + '" class="' + (primary ? "primary" : "") + '">' + text + "</button>";
const card = (title, body) => '<section class="card"><h2>' + title + "</h2>" + body + "</section>";
const on = (id, event, fn) => {
  if ($(id))
    $(id).addEventListener(event, (e) => {
      Promise.resolve()
        .then(() => fn(e))
        .catch((err) => notice(err.message, true));
    });
};
const CAMERA = ["CamL", "CamR"],
  channelNames = ["Red", "Green", "Blue"];
const chanOptions = channelNames.map((c, i) => [i, c]);
let info,
  frame = {},
  current,
  generation = 0,
  highlight = [],
  run = null,
  curveList = [],
  mapSeq = 0,
  animation = null,
  mapTimer = null;
let cellTimer = 0,
  cellToken = 0;
let viewState = {
  metric: "brightness",
  max: 1500,
  min: 0,
  palette: "viridis",
  opacity: 0.92,
  labels: false,
  auto: false,
  preview: true,
};
let limits = { low: 300, high: 3000 };
let job = {},
  busy = false,
  referenceId = null,
  measurePoll = 0,
  lastCurveRequest = 0,
  curveZoom = [0, 1];
let scoreWeights = Object.assign(
  { adequacy: 1, uniformity: 1, darkest: 1, balance: 1, saturation: 1, colour: 1, repeatability: 1 },
  JSON.parse(localStorage.getItem("scopeWeights") || "{}"),
);
async function api(path, data) {
  const opts =
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Scope-Token": info.csrf, "X-Scope-Generation": String(info.mode.source_generation) },
          body: JSON.stringify(data),
        };
  const res = await fetch(path, opts);
  const v = await res.json();
  if (!res.ok) throw Error(v.error || res.statusText);
  return v;
}
function notice(msg, error = false) {
  $("notice").textContent = msg;
  $("notice").className = error ? "error" : "";
}
function act(k) {
  return pages[k] ? k : "dashboard";
}
function chooseDialog(title, fields, save) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = fields;
  $("modalSave").onclick = async (e) => {
    e.preventDefault();
    if (!$("modal").querySelector("form").reportValidity()) return;
    try {
      await save();
      $("modal").close();
    } catch (err) {
      $("modal").close();
      notice(err.message, true);
    }
  };
  $("modal").showModal();
}
function saveCapture(kind = "reference") {
  chooseDialog(
    kind === "reference" ? "Capture reference" : "Capture " + kind + " baseline",
    field(
      "Measurement name",
      '<input required maxlength="120" id="recordName" value="' +
        (kind === "reference" ? "Illumination reference" : kind + " baseline") +
        '">',
    ) +
      field(
        "Configuration and notes",
        '<textarea id="recordNotes" rows="3" placeholder="Bank position, target, supply and thermal conditions"></textarea>',
      ) +
      (kind === "reference"
        ? ""
        : '<label class="check"><input type="checkbox" required id="baselineCheck">' +
          (kind === "dark" ? "Lens covered" : "LED banks off, target in place") +
          "</label>"),
    async () => {
      let token = null;
      if (kind !== "reference") {
        const begin = await api("/api/baseline/start", { kind, confirmed: !!$("baselineCheck")?.checked });
        token = begin.token;
      }
      $("modalSave").disabled = true;
      $("modalSave").textContent = "Averaging…";
      try {
        const end = Date.now() + 30000;
        while (Date.now() < end) {
          if (!$("modal").open) return;
          const current = await api("/api/live");
          if (
            CAMERA.every(
              (k) =>
                current.cameras[k] &&
                !current.cameras[k].stale &&
                current.cameras[k].window >= info.settings.average,
            )
          )
            break;
          await new Promise((resolve) => setTimeout(resolve, 260));
        }
      } finally {
        $("modalSave").disabled = false;
        $("modalSave").textContent = "Save";
      }
      if (!$("modal").open) return;
      const result = await api("/api/capture", {
        token,
        kind,
        equipment,
        name: $("recordName").value,
        notes: $("recordNotes").value,
        confirmed: !!$("baselineCheck")?.checked,
      });
      if (kind === "reference") referenceId = result.id;
      notice("Saved " + kind + " measurement.");
      await poll();
    },
  );
}
function legend(p, t) {
  t = Math.max(0, Math.min(1, t));
  const ramps = {
    viridis: [
      [61, 31, 85],
      [54, 76, 135],
      [36, 133, 140],
      [101, 183, 114],
      [245, 224, 79],
    ],
    positioning: [
      [164, 43, 54],
      [225, 126, 46],
      [239, 211, 99],
      [91, 173, 102],
      [35, 119, 76],
    ],
    difference: [
      [54, 85, 173],
      [156, 188, 213],
      [241, 241, 224],
      [234, 171, 101],
      [172, 65, 45],
    ],
  };
  const colors = ramps[p] || ramps.viridis,
    n = t * (colors.length - 1),
    i = Math.min(colors.length - 2, Math.floor(n));
  return "rgb(" + colors[i].map((a, k) => Math.round(a + (colors[i + 1][k] - a) * (n - i))).join(",") + ")";
}
function metricGrid(f, key) {
  if (!f) return null;
  if (key === "snr") return f.snr_green || null;
  if (key === "sat") return f.sat.map((row) => row.map((x) => x * 100));
  const source =
    key === "difference"
      ? f.difference
      : key === "corrected"
        ? f.corrected
        : key === "variation"
          ? f.variation
          : f.grid;
  if (!source) return null;
  return source.map((row) =>
    row.map((a) => {
      if (a.some((v) => v == null)) return null;
      if (key === "rg" || key === "bg") return a[1] > 0 ? a[key === "rg" ? 0 : 2] / a[1] : null;
      return ["r", "g", "b"].includes(key) ? a[["r", "g", "b"].indexOf(key)] : (a[0] + 2 * a[1] + a[2]) / 4;
    }),
  );
}
async function previews(frames) {
  await Promise.all(
    Object.values(frames).map(async (f) => {
      if (typeof f.preview === "string") {
        const img = new Image();
        img.src = f.preview;
        await img.decode();
        f.preview = img;
      }
    }),
  );
  return frames;
}
function paint(canvas, grid, opts = {}) {
  const W = (canvas.width = 720),
    H = (canvas.height = 500),
    ctx = canvas.getContext("2d");
  ctx.fillStyle = "#52615a";
  ctx.fillRect(0, 0, W, H);
  if (!grid) return;
  const rows = grid.length,
    cols = grid[0].length;
  if (opts.preview && viewState.preview) {
    ctx.drawImage(opts.preview, 0, 0, W, H);
  }
  const opacity = opts.preview && viewState.preview ? viewState.opacity : 1,
    lo = opts.lo,
    hi = opts.hi,
    dx = W / cols,
    dy = H / rows;
  grid.forEach((line, y) =>
    line.forEach((v, x) => {
      const sat = opts.sat?.[y]?.[x] > 0;
      const col =
        opts.palette === "positioning" && v != null && opts.thresholds
          ? v < limits.low * 0.6
            ? "#a63643"
            : v < limits.low
              ? "#dc8e3b"
              : v <= limits.high
                ? "#479662"
                : "#8e689c"
          : legend(opts.palette, (v - lo) / (hi - lo || 1));
      ctx.globalAlpha = opacity;
      ctx.fillStyle = v == null ? "#73797b" : sat ? "#be5cb7" : col;
      ctx.fillRect(x * dx, y * dy, dx - 0.8, dy - 0.8);
      ctx.globalAlpha = 1;
      if (viewState.labels && cols <= 20) {
        ctx.font = "12px monospace";
        ctx.textAlign = "center";
        ctx.fillStyle = "#101e18";
        ctx.fillText(fmt(v, 0), dx * (x + 0.5), dy * (y + 0.57));
      }
    }),
  );
  ctx.lineWidth = 3;
  ctx.strokeStyle = "#fff";
  (opts.selected || []).forEach((a) => ctx.strokeRect(a.col * dx + 1.5, a.row * dy + 1.5, dx - 3, dy - 3));
}
function mapMarkup() {
  return (
    '<div class="maps">' +
    CAMERA.map(
      (key, i) =>
        '<section class="card mapcard"><div class="cardhead"><h2>' +
        (i ? "Right camera" : "Left camera") +
        '</h2><span class="status" id="status' +
        i +
        '">' +
        key +
        '</span></div><canvas tabindex="0" aria-label="' +
        key +
        ' illumination map" id="map' +
        i +
        '"></canvas><footer id="hover' +
        i +
        '">Point to a region for its measurement</footer></section>',
    ).join("") +
    "</div>"
  );
}
let scopeGeometry = "";
const geometry = (s) => JSON.stringify([s.rows, s.cols, s.roi]);
function mapEvents(fetchGrid, scope = false) {
  CAMERA.forEach((_, cam) => {
    const el = $("map" + cam);
    if (!el) return;
    const locate = (e) => {
      const r = el.getBoundingClientRect(),
        grid = fetchGrid(cam);
      if (!grid) return null;
      return {
        cam,
        geometry: scope ? scopeGeometry : geometry(info.settings),
        row: Math.min(
          grid.length - 1,
          Math.max(0, Math.floor(((e.clientY - r.top) / r.height) * grid.length)),
        ),
        col: Math.min(
          grid[0].length - 1,
          Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * grid[0].length)),
        ),
      };
    };
    el.onpointermove = (e) => {
      const a = locate(e),
        grid = fetchGrid(cam);
      if (a)
        $("hover" + cam).textContent =
          "Row " +
          (a.row + 1) +
          " · Col " +
          (a.col + 1) +
          "  |  " +
          fmt(grid[a.row][a.col], 2) +
          " " +
          (scope ? scopeUnit() : liveUnit());
      clearTimeout(cellTimer);
      const token = ++cellToken;
      if (a && !scope)
        cellTimer = setTimeout(async () => {
          try {
            const v = await api(
              "/api/cell?" + new URLSearchParams({ cam: CAMERA[cam], row: a.row, col: a.col }),
            );
            if (cellToken === token && $("hover" + cam))
              $("hover" + cam).textContent +=
                " · RAW P05 / median / P95 " +
                [v.p05, v.median, v.p95].map((x) => fmt(x, 0)).join(" / ") +
                " DN · SD " +
                fmt(v.sd, 1) +
                " · #" +
                v.sequence;
          } catch (_) {}
        }, 220);
    };
    el.onclick = (e) => {
      const a = locate(e);
      if (!a) return;
      const i = highlight.findIndex((b) => b.cam === a.cam && b.row === a.row && b.col === a.col);
      if (i >= 0) highlight.splice(i, 1);
      else if (highlight.length < 6) highlight.push(a);
      else return notice("Select up to six cells. Click a selected cell to remove it.");
      if (scope) {
        loadCurves().catch((e) => notice(e.message, true));
        paintTime();
      } else {
        drawLive();
        notice(
          highlight.length + " selected regions. Open Optical Oscilloscope to inspect their saved waveforms.",
        );
      }
    };
  });
}
function liveUnit() {
  return ["rg", "bg", "snr"].includes(viewState.metric) ? "ratio" : viewState.metric === "sat" ? "%" : "DN";
}
function liveControls() {
  return (
    '<section class="card"><div class="toolbar">' +
    field(
      "Measurement",
      choice(
        "metric",
        [
          ["brightness", "Raw brightness"],
          ["corrected", "Baseline-corrected"],
          ["difference", "Reference difference"],
          ["variation", "Frame-to-frame SD"],
          ["snr", "Green SNR (matched baseline)"],
          ["sat", "Saturated pixels"],
          ["r", "Red"],
          ["g", "Green"],
          ["b", "Blue"],
          ["rg", "R/G ratio"],
          ["bg", "B/G ratio"],
        ],
        viewState.metric,
      ),
    ) +
    field(
      "Palette",
      choice(
        "palette",
        [
          ["viridis", "Perceptual"],
          ["positioning", "Positioning thresholds"],
          ["difference", "Diverging"],
        ],
        viewState.palette,
      ),
    ) +
    field(
      "Shared scale",
      choice(
        "scaleMode",
        [
          ["locked", "Locked"],
          ["auto", "Auto, shared"],
          ["independent", "Auto per camera"],
        ],
        viewState.auto || "locked",
      ),
    ) +
    field("Minimum", num("min", viewState.min)) +
    field("Maximum", num("max", viewState.max)) +
    field(
      "Overlay",
      '<input type="range" id="opacity" min="0" max="1" step=".05" value="' + viewState.opacity + '">',
    ) +
    '<label class="check"><input id="labels" type="checkbox" ' +
    (viewState.labels ? "checked" : "") +
    ">Cell values</label>" +
    '<label class="check"><input id="preview" type="checkbox" ' +
    (viewState.preview ? "checked" : "") +
    ">RAW preview</label></div>" +
    '<div class="scale"><span id="scaleLo"></span><i class="legend" id="ramp"></i><span id="scaleHi"></span></div></section>'
  );
}
function wireControls() {
  on("metric", "change", () => {
    viewState.metric = $("metric").value;
    const k = viewState.metric;
    [viewState.min, viewState.max] =
      k === "difference"
        ? [-300, 300]
        : ["rg", "bg"].includes(k)
          ? [0, 2]
          : k === "sat"
            ? [0, 100]
            : k === "variation"
              ? [0, 10]
              : [0, 1500];
    $("min").value = viewState.min;
    $("max").value = viewState.max;
    drawLive();
  });
  for (const [id, key] of [
    ["palette", "palette"],
    ["scaleMode", "auto"],
    ["min", "min"],
    ["max", "max"],
    ["opacity", "opacity"],
    ["labels", "labels"],
    ["preview", "preview"],
  ]) {
    on(id, "input", () => {
      let v = $(id).value;
      if (["min", "max", "opacity"].includes(id)) {
        v = number(id);
        if (!Number.isFinite(v)) return;
      }
      if (["labels", "preview"].includes(id)) v = $(id).checked;
      if (id === "scaleMode" && v === "locked") v = false;
      viewState[key] = v;
      drawLive();
    });
  }
}
function quality() {
  const a = CAMERA.map((k) => frame[k]);
  if (a.some((f) => !f || f.stale || f.window < 2)) return null;
  const cells = a.map((f) => metricGrid(f, "brightness").flat()),
    m = a.map((f) => f.metrics),
    scores = {
      adequacy:
        cells.flat().filter((v) => v >= limits.low && v <= limits.high).length /
        (cells[0].length + cells[1].length),
      uniformity: Math.min(...m.map((x) => x.uniformity ?? 0)),
      darkest: Math.min(1, ...m.map((x) => x.p05 / limits.low)),
      balance: Math.min(...m.map((x) => x.mean)) / Math.max(1, ...m.map((x) => x.mean)),
      saturation: 1 - Math.max(...m.map((x) => x.saturation)),
      colour: Math.min(
        ...a.map((f) => {
          const v = metricGrid(f, "rg").flat().concat(metricGrid(f, "bg").flat());
          if (v.some((x) => x === null)) return 0;
          const avg = v.reduce((s, x) => s + x, 0) / v.length;
          return Math.max(
            0,
            1 - Math.sqrt(v.reduce((s, x) => s + (x - avg) ** 2, 0) / v.length) / Math.max(0.001, avg),
          );
        }),
      ),
      repeatability: Math.max(0, 1 - Math.max(...m.map((x) => x.variation / Math.max(1, x.mean)))),
    };
  const w = Object.entries(scoreWeights),
    sum = w.reduce((t, [k, v]) => t + v, 0);
  return { scores, total: sum > 0 ? (100 * w.reduce((t, [k, v]) => t + v * scores[k], 0)) / sum : null };
}
function drawLive() {
  if (!$("map0") || current === "scope") return;
  const grids = CAMERA.map((k) => metricGrid(frame[k], viewState.metric)),
    all = grids.flatMap((g) => (g ? g.flat().filter(Number.isFinite) : []));
  let lo = viewState.min,
    hi = viewState.max;
  if (viewState.auto && all.length) {
    lo = Math.min(...all);
    hi = Math.max(...all);
  }
  const palette = viewState.metric === "difference" ? "difference" : viewState.palette;
  $("scaleLo").textContent = fmt(lo);
  $("scaleHi").textContent = fmt(hi) + " " + liveUnit();
  $("ramp").style.background =
    "linear-gradient(90deg," + [0, 0.25, 0.5, 0.75, 1].map((x) => legend(palette, x)).join(",") + ")";
  if (palette === "positioning" && viewState.metric === "brightness") {
    $("scaleLo").textContent = "Low < " + limits.low;
    $("scaleHi").textContent = "High > " + limits.high + " DN";
  }
  CAMERA.forEach((k, c) => {
    const f = frame[k],
      g = grids[c],
      arr = g?.flat().filter(Number.isFinite) || [];
    const l = viewState.auto === "independent" && arr.length ? Math.min(...arr) : lo,
      h = viewState.auto === "independent" && arr.length ? Math.max(...arr) : hi;
    paint($("map" + c), g, {
      lo: l,
      hi: h,
      palette,
      preview: f?.preview,
      sat: f?.sat,
      thresholds: viewState.metric === "brightness",
      selected: highlight.filter((a) => a.cam === c),
    });
    $("status" + c).textContent = !f
      ? "Awaiting frames"
      : f.stale
        ? "Stale · " + fmt(f.age_s) + " s"
        : !g
          ? "Measurement unavailable"
          : k +
            " · #" +
            f.sequence +
            (viewState.auto === "independent" ? " · " + fmt(l, 0) + "–" + fmt(h, 0) : "");
    $("status" + c).className = "status" + (!f || f.stale || !g ? " bad" : "");
  });
  const q = quality(),
    values = [
      fmt(frame.CamL?.metrics.mean, 0),
      fmt(frame.CamR?.metrics.mean, 0),
      fmt(q?.total, 0),
      fmt(100 * Math.max(...CAMERA.map((k) => frame[k]?.metrics.saturation ?? NaN)), 2),
    ];
  values.forEach((v, i) => {
    if ($("k" + i)) $("k" + i).textContent = v;
  });
  if ($("stats")) {
    const rows = [
      ["Uniformity · P05 / P95", "uniformity"],
      ["Minimum / mean", "min_mean"],
      ["Coefficient of variation", "cv"],
      ["Darkest region · DN", "minimum"],
      ["5th percentile · DN", "p05"],
      ["Temporal SD · DN", "variation"],
      ["Horizontal gradient · DN", "horizontal_dn"],
      ["Vertical gradient · DN", "vertical_dn"],
      ["Native R/G", "rg"],
      ["Native B/G", "bg"],
    ];
    $("stats").innerHTML = rows
      .map(
        ([n, k]) =>
          "<tr><td>" +
          n +
          "</td>" +
          CAMERA.map((c) => "<td>" + fmt(frame[c]?.metrics[k], 2) + "</td>").join("") +
          "</tr>",
      )
      .join("");
  }
  if ($("streamInfo"))
    $("streamInfo").textContent =
      CAMERA.map(
        (k) =>
          k +
          " " +
          fmt(frame[k]?.source_rate_hz, 1) +
          " Hz source · " +
          (frame[k]?.window ?? 0) +
          " averaged · " +
          (frame[k]?.skipped_sequences ?? 0) +
          " skipped sequences",
      ).join("   /   ") +
      ". " +
      (referenceId ? "Reference saved." : "No active reference.");
  if ($("contrib"))
    $("contrib").textContent = q
      ? Object.entries(q.scores)
          .map(([k, v]) => k + " " + fmt(100 * v, 0) + "%")
          .join(" · ")
      : "Awaiting repeat measurements.";
}
function livePage() {
  $("source").textContent = info.source === "simulation" ? "Simulation" : info.source;
  const labels = [
    ["Left mean", "decoded DN"],
    ["Right mean", "decoded DN"],
    ["Quality score", "of 100 · current weights"],
    ["Peak camera saturation", "% of useful pixels"],
  ];
  $("view").innerHTML =
    '<div class="kpis">' +
    labels
      .map(
        ([t, u], i) =>
          '<div class="kpi">' + t + '<strong id="k' + i + '">—</strong><small>' + u + "</small></div>",
      )
      .join("") +
    "</div>" +
    liveControls() +
    mapMarkup() +
    card(
      "Field measurements",
      '<div class="tablewrap"><table><thead><tr><th>Metric</th><th>CamL</th><th>CamR</th></tr></thead><tbody id="stats"></tbody></table></div><p id="streamInfo" class="muted"></p><details><summary>Quality score contributions</summary><p id="contrib"></p><a href="#settings">Edit weights and thresholds</a></details>',
    ) +
    card(
      "Timing and source",
      info.source === "simulation"
        ? "<p>Synthetic pulse " +
            info.settings.pulse +
            " µs · " +
            info.settings.hz +
            " Hz · duty " +
            fmt((info.settings.pulse * info.settings.hz) / 1e4, 2) +
            "% · requested exposure " +
            info.settings.exposure +
            " µs.</p><small>Simulation clock. Open Optical Oscilloscope for physical sweep status.</small>"
        : "<p>" +
            escapeHtml(info.source) +
            " · fixed-setting spatial acquisition.</p><small>Camera timestamps identify the frames. Optical exposure edges and per-trigger associations are unverified.</small>",
    ) +
    (current === "live"
      ? card(
          "Positioning controls",
          configFields(["position", "bank", "brightness", "cols", "rows", "average"]) +
            '<div class="actions">' +
            button("apply", "Apply acquisition settings") +
            "</div>",
        )
      : "");
  wireControls();
  mapEvents((c) => metricGrid(frame[CAMERA[c]], viewState.metric));
  on("apply", "click", applySettings);
  drawLive();
}
const names = {
  cols: "Grid columns",
  rows: "Grid rows",
  average: "Frames averaged",
  pulse: "LED duration (µs)",
  hz: "Repetition (Hz)",
  exposure: "Exposure (µs)",
  offset: "Exposure start from LED on (µs)",
  shutter_extra: "XTR duration correction (µs)",
  shutter_delay: "XTR to shutter start (µs)",
  rise: "Optical rise constant (µs)",
  fall: "Optical fall constant (µs)",
  sag: "Model droop fraction",
  overshoot: "Overshoot coefficient",
  capacitance: "Capacitance (µF)",
  position: "Neutral bank position (0–1)",
  bank: "Bank configuration",
  sag_shape: "Model sag shape",
  brightness: "Simulated intensity scale",
  ambient: "Ambient (DN/µs)",
  noise: "Read noise SD (DN)",
  jitter: "Jitter SD (µs)",
  drop: "Frame drop probability",
  drift: "Thermal drift fraction",
  seed: "Random seed",
};
function configFields(keys) {
  return (
    '<div class="fields controls">' +
    keys
      .filter((k) => info.source === "simulation" || ["cols", "rows", "average"].includes(k))
      .map((k) =>
        field(
          names[k],
          k === "bank"
            ? choice(
                "set_" + k,
                [
                  ["both", "All banks"],
                  ["neutral", "Neutral bank"],
                  ["cool", "Cool bank"],
                  ["off", "Banks off"],
                  ["covered", "Lens covered"],
                ],
                info.settings[k],
              )
            : k === "sag_shape"
              ? choice("set_" + k, ["linear", "exponential"], info.settings[k])
              : num("set_" + k, info.settings[k]),
        ),
      )
      .join("") +
    "</div>"
  );
}
async function applySettings() {
  const next = { ...info.settings };
  for (const k of Object.keys(names))
    if ($("set_" + k)) next[k] = ["bank", "sag_shape"].includes(k) ? $("set_" + k).value : number("set_" + k);
  if ($("roi0")) next.roi = [0, 1, 2, 3].map((i) => number("roi" + i));
  info = await api("/api/settings", next);
  frame = {};
  highlight = [];
  notice("Acquisition settings applied. Averaging a fresh window.");
  await poll();
}
let timeGrid = null,
  timingIndex = 0,
  overlay = "",
  inspectCam = 0,
  channel = 1,
  sweepField = "smooth",
  normalised = false,
  showBand = true;
const axisColours = ["#c3ed82", "#68d2da", "#f2b166", "#bf99ef", "#f188aa", "#a3b7ff", "#f4dc7f", "#83ddac"];
function timingCanvas() {
  drawTiming(false);
  if ($("physicalTiming")) drawTiming(true);
}
function drawTiming(physical) {
  const el = $(physical ? "physicalTiming" : "timing");
  if (!el) return;
  if (info.source !== "simulation") {
    el.hidden = true;
    return;
  }
  const inputMultiplier = physical ? $("physicalLampMultiplier") : $("simLampMultiplier");
  const mult = inputMultiplier ? Number(inputMultiplier.value) : 1;
  const ctx = el.getContext("2d"),
    w = (el.width = 850),
    h = (el.height = mult > 1 ? 190 : 150);
  const input = (id, key) => ($(id) ? number(id) : info.settings[key]),
    pulse = physical ? ($("opticalPurpose").value === "camera_only" ? 0 : number("physicalPulse")) : input("set_pulse", "pulse"),
    hz = physical ? number("physicalHz") : ($("simRate") ? number("simRate") : input("set_hz", "hz"));
  const delta = physical ? number("physicalStartDelay") : input("set_shutter_delay", "shutter_delay"),
    extra = physical ? number("physicalExtra") : input("set_shutter_extra", "shutter_extra"),
    requested = $("sExposure") ? number("sExposure") : input("set_exposure", "exposure"),
    T = physical ? Math.round(requested-extra)+extra : requested;
  const first = $("start") ? number("start") : input("set_offset", "offset"),
    last = $("end") ? number("end") : first;
  const axis = !physical && run && current === "scope" && timeGrid ? timeGrid.time : first;
  const planned = axis - ($("method")?.value === "end" ? T : 0) - delta;
  const XTR = physical ? Math.round(planned) : planned, start = XTR + delta;
  const lo = Math.min(-10, start, XTR, first - ($("method")?.value === "end" ? T : 0)),
    hi = Math.max(pulse + 10, start + T, last + ($("method")?.value === "end" ? 0 : T));
  const pos = (x) => 148 + ((x - lo) / (hi - lo || 1)) * (w - 170);
  ctx.fillStyle = "#f4f7f2";
  ctx.fillRect(0, 0, w, h);
  for (const [i, title, l, r, c, low] of [
    [0, "LED driver", 0, pulse, "#548344", false],
    [1, "XTR · active low", XTR, XTR + T - extra, "#227a85", true],
    [2, "Estimated exposure", start, start + T, "#99793e", false],
  ]) {
    const y = 22 + i * 36;
    ctx.fillStyle = "#3f5149";
    ctx.font = "14px system-ui";
    ctx.fillText(title, 6, y + 3);
    ctx.strokeStyle = c;
    ctx.lineWidth = 2;
    ctx.beginPath();
    const base = y + (low ? -5 : 5),
      active = y + (low ? 6 : -6);
    ctx.moveTo(146, base);
    ctx.lineTo(pos(l), base);
    ctx.lineTo(pos(l), active);
    ctx.lineTo(pos(r), active);
    ctx.lineTo(pos(r), base);
    ctx.lineTo(w - 12, base);
    ctx.stroke();
  }
  ctx.fillStyle = "#48574c";
  ctx.fillText(
    (physical ? "S3 first offset · CH1 reference" : "LED on") + " = 0 µs   ·   view " +
      fmt(lo, 1) +
      " to " +
      fmt(hi, 1) +
      " µs   ·   period " +
      fmt(physical ? mult * Math.ceil(1e6 / (hz * mult)) : 1e6 / hz, 1) +
      " µs",
    146,
    138,
  );
  if (mult > 1) {
    ctx.fillText("One camera cycle", 6, 170);
    const slot = (w - 170) / mult;
    ctx.beginPath();
    for (let i = 0; i < mult; i++) {
      const x = 148 + i * slot;
      const width = Math.max(2, slot * pulse * hz * mult / 1e6);
      ctx.moveTo(x, 170);
      if (pulse) { ctx.lineTo(x, 156); ctx.lineTo(x + width, 156); ctx.lineTo(x + width, 170); }
      ctx.lineTo(x + slot, 170);
    }
    ctx.strokeStyle = "#548344";
    ctx.stroke();
  }
}
let externalTrace = null;
let attendedSweep = null;
let scopeLive = false;
let opticalStatus = null;
function showRateLimits(fitFrames = false) {
  if (!$("physicalRateLimits")) return;
  const profile = info.mode.sweep_camera;
  const caps = opticalStatus?.scope_limits || {max_camera_hz:45, max_lamp_hz:45, duty_permille:9};
  const lights = $("opticalPurpose").value !== "camera_only";
  const control = $("physicalLampMultiplier");
  if (!lights) control.value = "1";
  control.disabled = !lights;
  const mult = Number(control.value);
  const cameraMax = Math.min(profile.max_fps, caps.max_camera_hz);
  const rate = number("physicalHz"), pulse = number("physicalPulse");
  const slot = Math.ceil(1e6 / (rate * mult));
  const frameMax = Math.floor(16 / mult) - 1;
  const previousFrames = number("frames");
  const adjusted = fitFrames && previousFrames > frameMax;
  if (adjusted) $("frames").value = frameMax;
  const problems = [];
  if (mult > (caps.max_lamp_multiplier || 1)) problems.push("The connected firmware does not support this multiplier.");
  if (!(rate >= 20 && rate <= cameraMax)) problems.push("Choose a camera rate from 20 to " + cameraMax + " fps.");
  if (lights && rate * mult > caps.max_lamp_hz) {
    const maxFps = Math.min(cameraMax, caps.max_lamp_hz / mult);
    problems.push(rate * mult + " Hz illumination exceeds the S3 lamp limit of " + caps.max_lamp_hz +
      " Hz at any pulse width. " + (maxFps >= 20 ? "At " + mult + "×, use at most " +
      Math.floor(maxFps * 100) / 100 + " fps." : "Use a lower multiplier."));
  } else if (lights && rate > 0) {
    const maxWidth = Math.min(200, Math.floor(slot * caps.duty_permille / 1000));
    if (!Number.isInteger(pulse) || pulse < 1 || pulse > maxWidth)
      problems.push("At " + fmt(rate * mult, 2) + " Hz, choose a whole CH1 pulse width from 1 to " + maxWidth + " µs.");
  }
  const frames = number("frames");
  if (!Number.isInteger(frames) || frames < 1 || frames > frameMax)
    problems.push("At " + mult + "×, set Frames per point to a whole number from 1 to " + frameMax + ".");
  $("physicalHz").min = 20;
  $("physicalHz").max = lights ? Math.min(cameraMax, caps.max_lamp_hz / mult) : cameraMax;
  $("physicalRateLimits").textContent = profile.name + " · pair " + profile.max_fps + " fps · controller " +
    caps.max_camera_hz + " fps · lamp " + caps.max_lamp_hz + " Hz, " + (caps.duty_permille/10) + "% maximum duty." +
    (lights ? " Selected " + fmt(rate*mult,2) + " Hz illumination · " + mult + " flash(es) per camera cycle." : " CH1 off.") +
    (adjusted ? " Frames per point changed from " + previousFrames + " to " + frameMax + " to fit the 16-pulse burst." : "") +
    (problems.length ? " " + problems.join(" ") : "");
  $("prepareOptics").disabled = problems.length > 0 || !opticalStatus?.supported || opticalStatus?.connected === false ||
    opticalStatus?.busy || info.source !== "simulation";
}
function scopeModeSwitch() {
  return current === "scope" && info.mode.switchable && info.mode.s3_sweeps && info.source === "simulation";
}
function updateScopeControls() {
  if (!$("physicalSweepPanel")) return;
  const live = !scopeModeSwitch() || scopeLive;
  $("physicalSweepPanel").hidden = !live || info.source !== "simulation";
  if (scopeModeSwitch()) {
    $("simRate").closest("label").hidden = live;
    $("simLampMultiplier").closest("label").hidden = live;
    $("startSweep").hidden = $("stopSweep").hidden = $("timing").hidden = live;
  }
}
function sweepInputs(physical = false) {
  const p = {};
  for (const k of ["start", "end", "step", "frames", "repeats", "smooth"]) p[k] = number(k);
  p.order = $("order").value;
  p.method = $("method").value;
  p.lamp_multiplier = number(physical ? "physicalLampMultiplier" : "simLampMultiplier");
  return {equipment, name: $("expName").value, hz: number("simRate"), exposure: number("sExposure"), sweep: p};
}
function lampMultiplier(id) {
  return field("Lamp flashes per camera frame", choice(id, [1,2,3,4,5,6,7,8].map(m => [m, m + "×"]), 1));
}
function hardwareSweepPanel() {
  if (!info.mode.s3_sweeps) return "";
  const purposes = [["camera_only","Camera triggers only"],["electrical","Camera and CH1 · lamp supply isolated"]];
  if (info.mode.illuminated_sweeps) purposes.push(["illuminated","Illuminated grey target"]);
  return '<div id="physicalSweepPanel" hidden>' + card("S3 optical acquisition",
    '<p>Review the timing settings, then select Prepare S3 sweep. BeanoScope takes control of the cameras and S3 when you arm the sweep.</p><div class="fields">' +
    field("Test configuration",choice("opticalPurpose",purposes,info.mode.illuminated_sweeps ? "illuminated" : "camera_only")) +
    field("Camera acquisition",choice("cameraMode",[["isolated","Reopen at each offset"],["persistent","Keep open across offsets (fast)"]],"persistent")) +
    field("Camera burst rate (fps)",num("physicalHz",45)) + lampMultiplier("physicalLampMultiplier") + field("CH1 pulse (µs)",num("physicalPulse",200,1)) +
    field("Optical tail allowance (µs)",num("physicalTail",100,1)) +
    field("Assumed XTR to shutter start (µs)",num("physicalStartDelay",info.mode.sweep_camera.shutter_delay)) +
    field("Assumed exposure beyond XTR LOW (µs)",num("physicalExtra",info.mode.sweep_camera.shutter_extra)) +
    '</div><canvas id="physicalTiming" class="timing" aria-label="Planned S3 timing at the first offset"></canvas><p id="physicalRateLimits" role="status"></p><div class="actions">' + button("prepareOptics","Prepare S3 sweep",true) +
    button("checkOptics","Check controller") + button("abortOptics","Stop S3 sweep") +
    '</div><p id="opticStatus" role="status"></p>') + '</div>';
}
async function checkOptics() {
  const result = await api("/api/optical/status");
  if (!$("opticStatus")) return;
  $("opticStatus").textContent = result.message || "S3 optical burst firmware available · " + result.firmware;
  opticalStatus = result;
  showRateLimits();
}
async function prepareOptics() {
  const purpose = $("opticalPurpose").value;
  const plan = await api("/api/optical/prepare", {...sweepInputs(true), purpose, camera_mode:$("cameraMode").value, hz:number("physicalHz"),
    pulse:number("physicalPulse"), tail_us:number("physicalTail"), rows:info.settings.rows, cols:info.settings.cols,
    roi:info.settings.roi, shutter_delay:number("physicalStartDelay"), shutter_extra:number("physicalExtra")});
  if (current !== "scope" || (scopeModeSwitch() && !scopeLive)) return;
  const condition = purpose === "illuminated" ? "The bank is rated for these pulses, the target is in place and the emitters are shielded."
     : "The external lamp power supply is isolated.";
  chooseDialog("Arm physical S3 sweep",
    "<p>" + plan.points + " offsets · " + plan.bursts + " finite bursts including baseline · " +
    plan.period_us + " µs between camera triggers · CH1 width " + plan.lamp_us +
    " µs · " + fmt(plan.lamp_hz,2) + " Hz illumination · " + plan.lamp_edges_per_burst +
    " lamp pulses per measurement burst. Keep this page open throughout the acquisition.</p>" +
    '<label class="check"><input required id="confirmOptics" type="checkbox">The feeder and valves are isolated. ' +
    condition + "</label>",
    async () => {
      if (current !== "scope" || (scopeModeSwitch() && !scopeLive)) throw Error("Select Live and prepare the sweep again.");
      job = await api("/api/optical/start",{token:plan.token, armed:$("confirmOptics").checked});
      attendedSweep = plan.token;
      showProgress();
    });
  $("modalSave").textContent = "Arm and run";
  $("modal").addEventListener("close", () => { $("modalSave").textContent = "Save"; }, {once:true});
}
async function scopePage(g) {
  const entries = (await api("/api/history")).filter((x) => x.kind === "sweep");
  if (g !== generation) return;
  if (!run && entries.length) run = entries[0].id;
  $("view").innerHTML =
    card(
      "Timing experiment",
      '<p class="dim">Offsets are referenced to LED activation. Cumulative sweeps use a long exposure with one edge in darkness.</p><div class="fields">' +
        field(
          "Method",
          choice(
            "method",
            [
              ["end", "Cumulative · end traverses"],
              ["start", "Complementary · start traverses"],
              ["direct", "Direct · integrated short exposure"],
            ],
            "end",
          ),
        ) +
        field("Simulated burst rate (1–500 fps)", num("simRate", info.settings.hz || 60)) +
        lampMultiplier("simLampMultiplier") +
        field("Exposure (µs)", num("sExposure", 500)) +
        field("From (µs)", num("start", -40)) +
        field("Through (µs)", num("end", 320)) +
        field("Increment (µs)", choice("step", [1, 2, 5, 10, 20, 50], 5)) +
        field("Frames per point", num("frames", 8, 1)) +
        field("Repeated sweeps", num("repeats", 2, 1)) +
        field("Order", choice("order", ["alternating", "random", "ascending"], "alternating")) +
        field("Slope fit window", choice("smooth", [1, 3, 5, 7, 9], 5)) +
        field("Experiment name", '<input id="expName" value="Optical timing sweep" maxlength="120">') +
        '</div><canvas id="timing" class="timing" aria-label="Planned electrical and exposure timing"></canvas><div class="actions">' +
        button("startSweep", "Run simulated sweep", true) +
        button("stopSweep", "Stop sweep") +
        '<span id="progress" role="status"></span></div>',
    ) +
    hardwareSweepPanel() +
    card(
      "Optical waveform",
      '<div class="toolbar">' +
        field(
          "Experiment",
          choice("runId", [["", "Choose a sweep"], ...entries.map((x) => [x.id, x.name])], run),
        ) +
        field(
          "Overlay",
          choice(
            "overlay",
            [["", "None"], ...entries.filter((x) => x.id !== run).map((x) => [x.id, x.name])],
            overlay,
          ),
        ) +
        field("Channel", choice("channel", chanOptions, channel)) +
        field(
          "Quantity",
          choice(
            "sweepField",
            [
              ["energy", "Integrated brightness · DN"],
              ["slope", "Unsmoothed slope · DN/µs"],
              ["smooth", "Fitted slope · DN/µs"],
            ],
            sweepField,
          ),
        ) +
        '<label class="check"><input id="norm" type="checkbox">Normalise</label><label class="check"><input id="bands" type="checkbox" checked>±1 SE</label></div>' +
        '<p id="sweepEvidence" class="muted"></p><canvas class="chart" id="chart" aria-label="Waveforms against timing offset"></canvas><div id="curveKeys" class="choices controls"></div>' +
        '<p id="cursor" class="muted">Point to the trace for timing and amplitude.</p><div class="toolbar">' +
        button("zIn", "Zoom in") +
        button("zOut", "Reset axes") +
        button("panL", "Pan left") +
        button("panR", "Pan right") +
        button("clearCells", "Whole fields") +
        button("png", "Save graph PNG") +
        '</div><p id="edges" class="muted"></p><details><summary>Independent scope trace</summary><p>Import a two-column CSV with time_us and a named signal (for example photodiode_V). Use LED activation as zero. The dashed overlay uses its own peak normalisation.</p><input type="file" id="traceFile" accept=".csv,text/csv"><button id="removeTrace">Clear trace</button><p id="traceName"></p></details>',
    ) +
    card(
      "Time-resolved fields",
      '<div class="toolbar">' +
        button("play", "Play") +
        '<input type="range" id="timepoint" min="0" max="1" value="0" aria-label="Pulse time"><output id="timeLabel"></output></div><p class="muted">Click cells to overlay their waveforms. Magenta in live maps marks saturation. Grey here indicates unusable data.</p>',
    ) +
    mapMarkup();
  if (info.source !== "simulation") {
    $("startSweep").disabled = true;
    $("progress").textContent = "End the current external camera session to prepare an S3 sweep.";
  }
  if ($("prepareOptics")) {
    updateScopeControls();
    $("prepareOptics").disabled = true;
    on("prepareOptics", "click", prepareOptics);
    on("checkOptics", "click", checkOptics);
    for (const id of ["physicalHz","physicalPulse","physicalStartDelay","physicalExtra","opticalPurpose","physicalLampMultiplier","frames"])
      on(id,"input",() => { showRateLimits(id === "physicalLampMultiplier"); timingCanvas(); });
    on("abortOptics", "click", async () => { const r = await api("/api/optical/stop", {}); notice(r.state); });
    if (!$("physicalSweepPanel").hidden) await checkOptics();
    if (g !== generation) return;
  }
  $("traceName").textContent = externalTrace?.label || "";
  on("removeTrace", "click", () => {
    externalTrace = null;
    $("traceName").textContent = "";
    drawChart();
  });
  on("traceFile", "change", async () => {
    const f = $("traceFile").files[0];
    if (!f) return;
    if (f.size > 1024 * 1024) throw Error("Use a CSV smaller than 1 MiB");
    const lines = (await f.text()).trim().split(/\r?\n/);
    const head = lines.shift().trim().split(",");
    if (
      head.length !== 2 ||
      head[0].trim() !== "time_us" ||
      !head[1].trim() ||
      lines.length < 2 ||
      lines.length > 20000
    )
      throw Error("Expected time_us,signal_name and 2–20000 samples");
    const ts = [],
      samples = [];
    for (const line of lines) {
      const pair = line.trim().split(",");
      if (pair.length !== 2 || pair.some((v) => !v.trim() || !Number.isFinite(Number(v))))
        throw Error("Invalid trace sample");
      const [t, v] = pair.map(Number);
      if (ts.length && ts.at(-1) >= t) throw Error("Trace times must increase");
      ts.push(t);
      samples.push(v);
    }
    const peak = Math.max(...samples.map(Math.abs));
    if (!peak) throw Error("Trace has no amplitude");
    externalTrace = {
      values: { time: ts },
      ys: samples.map((x) => x / peak),
      label: f.name + " · " + head[1] + " · dashed, normalised",
    };
    normalised = true;
    $("norm").checked = true;
    $("traceName").textContent = externalTrace.label;
    drawChart();
  });
  on("method", "change", () => {
    $("sExposure").value = $("method").value === "direct" ? 64.26 : 500;
    timingCanvas();
  });
  for (const k of ["start", "end", "sExposure", "simRate", "simLampMultiplier"]) on(k, "input", timingCanvas);
  on("startSweep", "click", async () => {
    job = await api("/api/sweep", sweepInputs());
    notice("Acquiring synthetic integrated exposures.");
    showProgress();
  });
  on("stopSweep", "click", async () => {
    await api("/api/stop", {});
    notice("Stop requested.");
  });
  on("runId", "change", async () => {
    run = $("runId").value;
    overlay = "";
    highlight = [];
    timeGrid = null;
    await render();
  });
  on("overlay", "change", () => {
    overlay = $("overlay").value;
    return loadCurves();
  });
  on("channel", "change", async () => {
    channel = number("channel");
    await loadCurves();
    await getMap();
  });
  on("sweepField", "change", async () => {
    sweepField = $("sweepField").value;
    await loadCurves();
    await getMap();
  });
  on("norm", "change", () => {
    normalised = $("norm").checked;
    drawChart();
  });
  $("norm").checked = normalised;
  on("bands", "change", () => {
    showBand = $("bands").checked;
    drawChart();
  });
  $("bands").checked = showBand;
  on("clearCells", "click", async () => {
    highlight = [];
    await loadCurves();
    paintTime();
  });
  on("zIn", "click", () => {
    const [a, b] = curveZoom;
    if (b - a > 0.08) curveZoom = [a + 0.18 * (b - a), b - 0.18 * (b - a)];
    drawChart();
  });
  on("zOut", "click", () => {
    curveZoom = [0, 1];
    drawChart();
  });
  for (const [id, sign] of [
    ["panL", -1],
    ["panR", 1],
  ])
    on(id, "click", () => {
      let [a, b] = curveZoom;
      const v = Math.max(-a, Math.min(1 - b, (b - a) * 0.25 * sign));
      curveZoom = [a + v, b + v];
      drawChart();
    });
  on("png", "click", () => {
    const a = document.createElement("a");
    a.download = "beanoscope-waveform.png";
    a.href = $("chart").toDataURL();
    a.click();
  });
  on("timepoint", "input", () => {
    timingIndex = number("timepoint");
    clearTimeout(mapTimer);
    mapTimer = setTimeout(() => getMap().catch((e) => notice(e.message, true)), 45);
  });
  on("play", "click", () => {
    if (animation) {
      clearInterval(animation);
      animation = null;
      $("play").textContent = "Play";
      return;
    }
    $("play").textContent = "Pause";
    animation = setInterval(async () => {
      if (busy || !$("timepoint")) return;
      busy = true;
      try {
        timingIndex = (timingIndex + 1) % (Number($("timepoint").max) + 1);
        $("timepoint").value = timingIndex;
        await getMap();
      } catch (e) {
        notice(e.message, true);
      } finally {
        busy = false;
      }
    }, 175);
  });
  mapEvents((c) => timeGrid?.grid[c], true);
  timingCanvas();
  showProgress();
  if (run) {
    await loadCurves();
    await getMap();
  }
}
function scopeUnit() {
  return sweepField === "energy" ? "DN" : "DN/µs";
}
async function loadCurves() {
  const token = ++lastCurveRequest;
  if (!run || current !== "scope") return;
  const meta = (await api("/api/experiment?id=" + run)).metadata;
  if (token !== lastCurveRequest || !$("sweepField")) return;
  $("sweepEvidence").dataset.source = meta.source;
  $("sweepEvidence").textContent = "Evidence · " + meta.source + (meta.timing_basis ? " · " + meta.timing_basis : "");
  if (meta.burst_rate) {
    const rate = meta.burst_rate;
    const measured = Object.entries(rate.measured_fps).map(([cam,fps]) => cam + " " + fmt(fps, 2)).join(", ");
    $("sweepEvidence").textContent += " · Requested " + rate.requested_fps + " fps · measured within bursts " + measured + " fps";
  }
  if (meta.illumination) {
    $("sweepEvidence").textContent += " · " + fmt(meta.illumination.scheduled_hz, 2) +
      " Hz scheduled illumination (" + meta.illumination.multiplier + "× setting)";
  }
  if (meta.sweep.method === "direct") {
    sweepField = "energy";
    $("sweepField").value = "energy";
  }
  scopeGeometry = geometry(meta.settings);
  if (highlight.some((a) => a.geometry !== scopeGeometry)) {
    highlight = [];
    notice("This sweep uses a different grid or ROI. Select regions on its time-resolved maps.");
  }
  const cells = highlight.filter((a) => a.row < meta.settings.rows && a.col < meta.settings.cols);
  const sels = cells.length ? cells : CAMERA.map((_, cam) => ({ cam, row: -1, col: -1 }));
  const jobs = sels.map((a) => ({ ...a, id: run }));
  if (overlay) jobs.push({ ...sels[0], id: overlay });
  const data = await Promise.all(
    jobs.map(async (a) => ({
      ...a,
      values: await api(
        "/api/curve?" + new URLSearchParams({ id: a.id, cam: a.cam, row: a.row, col: a.col, channel }),
      ),
      visible: true,
    })),
  );
  if (token !== lastCurveRequest || current !== "scope") return;
  curveList = data;
  $("curveKeys").innerHTML = curveList
    .map(
      (a, i) =>
        '<label class="check"><input checked type="checkbox" id="line' +
        i +
        '"><i class="swatch" style="background:' +
        axisColours[i] +
        '"></i>' +
        CAMERA[a.cam] +
        (a.row < 0 ? " · full field" : " · " + (a.row + 1) + "," + (a.col + 1)) +
        (a.id === overlay ? " · comparison" : "") +
        "</label>",
    )
    .join("");
  curveList.forEach((a, i) =>
    on("line" + i, "change", () => {
      a.visible = $("line" + i).checked;
      drawChart();
    }),
  );
  const m = data[0].values.metrics;
  $("edges").textContent = m
    ? "First trace · peak " +
      fmt(m.peak, 2) +
      " DN/µs · rise " +
      fmt(m.rise_us) +
      " µs · fall " +
      fmt(m.fall_us) +
      " µs · FWHM " +
      fmt(m.fwhm_us) +
      " µs · sag " +
      fmt(m.sag_pct) +
      "%"
    : "Direct exposures measure integrated DN.";
  $("timepoint").max = data[0].values.time.length - 1;
  timingIndex = Math.min(timingIndex, Number($("timepoint").max));
  $("timepoint").value = timingIndex;
  drawChart();
}
function drawChart() {
  const el = $("chart");
  if (!el || !curveList.length) return;
  const W = (el.width = 1000),
    H = (el.height = 310),
    ctx = el.getContext("2d");
  ctx.fillStyle = "#172920";
  ctx.fillRect(0, 0, W, H);
  const base = curveList[0].values.time,
    t0 = base[0],
    span = base.at(-1) - t0,
    lo = t0 + span * curveZoom[0],
    hi = t0 + span * curveZoom[1];
  const series = curveList
    .filter((a) => a.visible && a.values[sweepField])
    .map((a) => {
      const xy = a.values[sweepField],
        peak = Math.max(1e-10, ...xy.filter(Number.isFinite).map(Math.abs));
      return {
        a,
        ys: xy.map((v) => (v == null ? null : v / (normalised ? peak : 1))),
        err: (a.values[sweepField + "_se"] || []).map((v) =>
          v == null ? null : v / (normalised ? peak : 1),
        ),
      };
    });
  if (externalTrace && normalised) series.push({ a: externalTrace, ys: externalTrace.ys, err: [] });
  const ys = series.flatMap((s) =>
    s.ys.filter((v, i) => v != null && s.a.values.time[i] >= lo && s.a.values.time[i] <= hi),
  );
  const bottom = Math.min(0, ...ys),
    top = Math.max(0.01, ...ys) * 1.08;
  const X = (t) => 60 + ((t - lo) / (hi - lo)) * 916,
    Y = (v) => 260 - ((v - bottom) / (top - bottom)) * 228;
  ctx.font = "13px monospace";
  for (let k = 0; k <= 5; k++) {
    let t = lo + ((hi - lo) * k) / 5,
      v = bottom + ((top - bottom) * k) / 5;
    ctx.strokeStyle = "#365044";
    ctx.beginPath();
    ctx.moveTo(X(t), 30);
    ctx.lineTo(X(t), 260);
    ctx.moveTo(60, Y(v));
    ctx.lineTo(976, Y(v));
    ctx.stroke();
    ctx.fillStyle = "#c1d5c7";
    ctx.fillText(fmt(t, 0), X(t) - 10, 282);
    ctx.fillText(fmt(v, 1), 5, Y(v) + 3);
  }
  ctx.fillText(normalised ? "relative amplitude" : scopeUnit(), 12, 18);
  ctx.fillText("offset (µs)", 450, 304);
  ctx.save();
  ctx.beginPath();
  ctx.rect(60, 25, 916, 236);
  ctx.clip();
  for (const { a, ys, err } of series) {
    ctx.setLineDash(a === externalTrace ? [6, 4] : []);
    const c = a === externalTrace ? "#f4eeea" : axisColours[curveList.indexOf(a)],
      ts = a.values.time;
    if (showBand) {
      ctx.fillStyle = c;
      ctx.globalAlpha = 0.2;
      for (let i = 1; i < ts.length; i++) {
        if ([ys[i], ys[i - 1], err[i], err[i - 1]].some((v) => v == null)) continue;
        ctx.beginPath();
        ctx.moveTo(X(ts[i - 1]), Y(ys[i - 1] - err[i - 1]));
        ctx.lineTo(X(ts[i]), Y(ys[i] - err[i]));
        ctx.lineTo(X(ts[i]), Y(ys[i] + err[i]));
        ctx.lineTo(X(ts[i - 1]), Y(ys[i - 1] + err[i - 1]));
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }
    ctx.beginPath();
    ctx.strokeStyle = c;
    ctx.lineWidth = 2.5;
    let pen = false;
    ys.forEach((v, i) => {
      if (v == null) {
        pen = false;
        return;
      }
      if (pen) ctx.lineTo(X(ts[i]), Y(v));
      else ctx.moveTo(X(ts[i]), Y(v));
      pen = true;
    });
    ctx.stroke();
  }
  ctx.restore();
  el.onpointermove = (e) => {
    const r = el.getBoundingClientRect(),
      t = lo + ((((e.clientX - r.left) / r.width) * W - 60) / 916) * (hi - lo);
    $("cursor").textContent =
      fmt(t, 2) +
      " µs   " +
      series
        .map(({ a, ys }) => {
          const ts = a.values.time;
          let n = ts.findIndex((x) => x >= t);
          if (n < 0) n = ts.length - 1;
          return (a === externalTrace ? "Scope" : CAMERA[a.cam]) + " " + fmt(ys[n], 2);
        })
        .join("  /  ") +
      " " +
      (normalised ? "relative" : scopeUnit());
  };
}
async function getMap() {
  if (!run || current !== "scope") return;
  const token = ++mapSeq;
  const result = await api(
    "/api/map?" + new URLSearchParams({ id: run, i: timingIndex, field: sweepField, channel }),
  );
  if (token !== mapSeq || current !== "scope") return;
  timeGrid = result;
  paintTime();
  timingCanvas();
}
function paintTime() {
  if (!timeGrid || current !== "scope") return;
  $("timeLabel").textContent = fmt(timeGrid.time, 1) + " µs";
  const stableMax =
    Math.max(0.1, ...curveList.flatMap((a) => (a.values[sweepField] || []).filter(Number.isFinite))) * 1.25;
  timeGrid.grid.forEach((grid, c) => {
    paint($("map" + c), grid, {
      lo: 0,
      hi: stableMax,
      palette: "viridis",
      selected: highlight.filter((a) => a.cam === c),
    });
    $("status" + c).textContent = $("sweepEvidence").dataset.source + " · " + scopeUnit() + " · 0–" + fmt(stableMax, 1);
  });
}
function showProgress() {
  if (current === "scope") $("source").textContent = job.source === "S3" && job.state === "acquiring"
    ? "S3 optical sweep" : scopeLive ? "Live optical oscilloscope" : info.source;
  if ($("progress"))
    $("progress").textContent =
      job.state === "acquiring"
        ? "Acquiring " + job.done + " / " + job.total + (job.source === "S3" ? " hardware bursts" : " exposures")
        : (job.error ?? job.state);
}
let equipment = JSON.parse(localStorage.getItem("scopeEquipment") || "{}");
const equipNames = {
  label: "Hardware configuration",
  uf: "Installed capacitance (µF)",
  capacitor_type: "Capacitor type",
  rating: "Voltage rating (V)",
  count: "Capacitor count",
  esr: "Specified ESR (Ω)",
  location: "Bank location",
  voltage: "Supply (V)",
  current: "Pulse current (A)",
  wiring: "Wiring",
  temperature: "Thermal condition",
  led: "LED bank identifier",
  position: "LED position / angle",
  led_type: "LED type and count",
  resistor: "Current limiting resistance (Ω)",
  lens: "Lens / aperture",
  target: "Target and measurement plane",
};
function equipFields(keys) {
  return (
    '<div class="fields controls">' +
    keys
      .map((k) =>
        field(
          equipNames[k],
          '<input id="eq_' + k + '" maxlength="150" value="' + escapeHtml(equipment[k] || "") + '">',
        ),
      )
      .join("") +
    '</div><div class="actions">' +
    button("saveEq", "Save setup for next measurement") +
    "</div>"
  );
}
function wireEquipment() {
  on("saveEq", "click", () => {
    for (const k in equipNames) if ($("eq_" + k)) equipment[k] = $("eq_" + k).value.trim();
    localStorage.setItem("scopeEquipment", JSON.stringify(equipment));
    notice("Setup saved for subsequent captures and sweeps.");
  });
}
async function capPage() {
  $("view").innerHTML =
    '<div class="split">' +
    card(
      "Ideal capacitance",
      '<p class="dim">Estimate the capacitance if the bank supplies the entire pulse current.</p><div class="fields">' +
        [
          ["Pulse current (A)", "amp", 20],
          ["Pulse width (µs)", "width", 200],
          ["Supply voltage (V)", "volt", 30],
          ["Permitted voltage sag (%)", "sagV", 0.5],
        ]
          .map(([n, k, v]) => field(n, num(k, v)))
          .join("") +
        '</div><p><strong id="capResult"></strong></p><small>Excludes supply current, ESR, inductance and recharge. Optical sag is measured separately.</small>',
    ) +
    card(
      "Electrical isolation",
      "<p>Before changing capacitors, isolate the supply and verify stored charge has discharged. Keep high-power emitters shielded from direct view.</p><p>Record the wiring and thermal condition for each comparison.</p>",
    ) +
    "</div>" +
    card(
      "Configuration record",
      equipFields([
        "label",
        "uf",
        "capacitor_type",
        "rating",
        "count",
        "esr",
        "location",
        "voltage",
        "current",
        "wiring",
        "temperature",
      ]),
    ) +
    card(
      "Compare optical results",
      '<p class="dim">Native green response for the full left field. Open sweeps in Optical Oscilloscope to overlay regions and channels.</p><div class="tablewrap"><table><thead><tr><th>Experiment</th><th>Capacitance</th><th>Peak (DN/µs)</th><th>Sag</th><th>Rise</th><th>Pulse integral</th><th>Comparability</th></tr></thead><tbody id="comparisons"></tbody></table></div>',
    );
  const calc = () => {
    const [I, t, V, s] = ["amp", "width", "volt", "sagV"].map(number);
    $("capResult").textContent = [I, t, V, s].every((v) => v > 0 && Number.isFinite(v))
      ? ((I * t) / ((V * s) / 100)).toLocaleString(undefined, { maximumFractionDigits: 0 }) + " µF ideal"
      : "Enter positive values";
  };
  ["amp", "width", "volt", "sagV"].forEach((k) => on(k, "input", calc));
  calc();
  wireEquipment();
  const items = (await api("/api/history")).filter((x) => x.kind === "sweep").slice(0, 16);
  let first = null;
  for (const i of items) {
    const item = await api("/api/experiment?id=" + i.id),
      m = item.metadata;
    if (m.sweep.method === "direct" || (m.purpose && m.purpose !== "illuminated")) continue;
    const curve = await api("/api/curve?id=" + i.id + "&channel=1");
    if (!$("comparisons")) return;
    const v = curve.metrics;
    const cfg = { ...m.settings };
    delete cfg.capacitance;
    delete cfg.seed;
    const eq = m.equipment || {},
      criteria = JSON.stringify([m.source, cfg, m.sweep, eq.voltage, eq.wiring, eq.temperature]);
    if (!first) first = criteria;
    const tr = document.createElement("tr");
    tr.innerHTML =
      '<td><button class="link">' +
      escapeHtml(item.name) +
      "</button></td><td>" +
      (m.source === "simulation" ? fmt(m.settings.capacitance,0) + " µF (model)"
        : eq.uf ? escapeHtml(eq.uf) + " µF (operator)" : "Unknown") + "</td><td>" +
      fmt(v.peak, 2) +
      "</td><td>" +
      fmt(v.sag_pct, 2) +
      "%</td><td>" +
      fmt(v.rise_us, 1) +
      " µs</td><td>" +
      fmt(v.area_dn, 1) +
      " DN</td><td>" +
      (first === criteria ? "Matching recorded conditions" : "Different conditions") +
      "</td>";
    tr.querySelector("button").onclick = () => {
      run = i.id;
      location.hash = "scope";
    };
    $("comparisons").append(tr);
  }
  if ($("comparisons") && !$("comparisons").children.length)
    $("comparisons").innerHTML = '<tr><td colspan="7">Run a cumulative sweep to compare results.</td></tr>';
}
async function banksPage() {
  $("view").innerHTML =
    card(
      "Bank configuration",
      "<p>The installed lamps share CH1. Identify the connected banks and position when capturing measurements. Isolate and discharge the supply before changing wiring.</p>" +
        equipFields(["led", "position", "led_type", "resistor", "wiring", "lens", "target"]),
    ) +
    card(
      "Simulated banks",
      info.source === "simulation"
        ? configFields(["bank", "position", "capacitance", "sag", "brightness"]) +
            '<div class="actions">' +
            button("apply", "Apply to simulator") +
            '<a href="#live">View spatial illumination</a></div>'
        : "Bank identity is recorded manually for this RAW source.",
    ) +
    card(
      "Spatial comparison",
      '<p>Capture a reference before repositioning. Select Reference difference in Live Illumination for the change in each region.</p><a href="#live">Open Live Illumination</a>',
    );
  wireEquipment();
  on("apply", "click", applySettings);
  const history = await api("/api/history");
  if (current !== "banks") return;
  const refs = history.filter((x) => x.kind === "reference").map((x) => [x.id, x.name]),
    ambient = history.filter((x) => x.kind === "ambient").map((x) => [x.id, x.name]);
  $("view").insertAdjacentHTML(
    "beforeend",
    card(
      "Simultaneous bank contribution",
      '<p class="dim">Compare all banks with the sum of two separately measured banks after removing the common ambient baseline. Match target and thermal condition.</p><div class="fields">' +
        [
          ["a", "First bank"],
          ["b", "Second bank"],
          ["both", "Both banks together"],
          ["ambient", "Ambient baseline"],
        ]
          .map(([k, n]) =>
            field(
              n,
              choice("bank_" + k, [["", "Select measurement"], ...(k === "ambient" ? ambient : refs)], ""),
            ),
          )
          .join("") +
        '</div><div class="actions">' +
        button("bankDiff", "Calculate residual maps") +
        '</div><div id="bankMaps"></div>',
    ),
  );
  on("bankDiff", "click", async () => {
    const ids = {};
    for (const k of ["a", "b", "both", "ambient"]) ids[k] = $("bank_" + k).value;
    if (Object.values(ids).some((x) => !x)) throw Error("Select all four measurements");
    const result = await api("/api/banks?" + new URLSearchParams(ids));
    $("bankMaps").innerHTML = mapMarkup();
    const grids = result.residual.map((grid) => grid.map((row) => row.map((rgb) => rgb[1]))),
      peak = Math.max(1, ...grids.flat(2).filter(Number.isFinite).map(Math.abs));
    grids.forEach((grid, c) => {
      paint($("map" + c), grid, { lo: -peak, hi: peak, palette: "difference" });
      $("status" + c).textContent = "Simultaneous − predicted";
      $("hover" + c).textContent = "Green · ±" + fmt(peak, 1) + " DN";
    });
  });
}
async function exposurePage() {
  const items = (await api("/api/history")).filter((x) => x.kind === "sweep");
  $("view").innerHTML =
    card(
      "Predict integrated exposure",
      '<p class="dim">Compare candidate integration windows using the reconstructed green waveform. Motion blur uses the duration of the window as an upper bound.</p><div class="fields">' +
        field(
          "Waveform",
          choice(
            "optRun",
            items.map((x) => [x.id, x.name]),
            run,
          ),
        ) +
        field(
          "Camera",
          choice(
            "optCam",
            [
              [0, "CamL"],
              [1, "CamR"],
            ],
            0,
          ),
        ) +
        field("Candidate durations (µs)", '<input id="durations" value="30, 45, 64.26, 90">') +
        field("Bean speed (optional, pixels/s)", '<input type="number" id="speed" min="0" step="any">') +
        '</div><div class="actions">' +
        button("predict", "Calculate windows", true) +
        "</div>",
    ) +
    card(
      "Candidate windows",
      '<div id="predictions">Choose a cumulative waveform to calculate predictions.</div>',
    );
  on("predict", "click", async () => {
    const key = $("optRun").value;
    if (!key) throw Error("First acquire a cumulative sweep");
    const durations = $("durations").value.split(",").map(Number);
    if (durations.length > 10 || durations.some((v) => !Number.isFinite(v) || v <= 0))
      throw Error("Enter up to ten positive durations");
    const a = await api("/api/curve?id=" + key + "&cam=" + number("optCam") + "&channel=1");
    if (!a.smooth) throw Error("Choose a reconstructed cumulative sweep");
    const matrix = [];
    const out = durations.map((T) => {
      let best = null;
      const line = Array(a.time.length).fill(null);
      matrix.push(line);
      for (let i = 0; i < a.time.length; i++) {
        const end = a.time[i] + T;
        if (end > a.time.at(-1)) break;
        let energy = 0,
          valid = true;
        for (let j = i; j < a.time.length - 1 && a.time[j] < end; j++) {
          const d = a.time[j + 1] - a.time[j],
            dt = Math.min(d, end - a.time[j]),
            v = a.smooth[j],
            w = a.smooth[j + 1];
          if (v == null || w == null) {
            valid = false;
            break;
          }
          energy += dt * (v + ((w - v) * dt) / (2 * d));
        }
        if (valid) line[i] = energy;
        if (valid && (!best || energy > best.energy)) best = { start: a.time[i], energy };
      }
      return { T, best };
    });
    $("predictions").innerHTML =
      "<table><tr><th>Duration (µs)</th><th>Brightest start (µs)</th><th>Predicted energy (DN)</th><th>Blur bound (px)</th></tr>" +
      out
        .map(
          ({ T, best }) =>
            "<tr><td>" +
            fmt(T, 2) +
            "</td><td>" +
            fmt(best?.start, 1) +
            "</td><td>" +
            fmt(best?.energy, 1) +
            "</td><td>" +
            fmt((number("speed") * T) / 1e6, 2) +
            "</td></tr>",
        )
        .join("") +
      '</table><p class="muted">Validate candidate windows on both cameras before applying any sorter setting.</p><h3>Predicted energy by duration and start offset</h3><canvas id="energyMap" class="timing"></canvas><p id="energyCursor" class="muted"></p>';
    const canvas = $("energyMap"),
      peak = Math.max(1, ...matrix.flat().filter(Number.isFinite));
    paint(canvas, matrix, { lo: 0, hi: peak, palette: "viridis" });
    $("energyCursor").textContent =
      "Rows: " +
      durations.join(", ") +
      " µs · offsets " +
      fmt(a.time[0], 1) +
      " to " +
      fmt(a.time.at(-1), 1) +
      " µs · colour scale 0–" +
      fmt(peak, 1) +
      " DN";
    canvas.onpointermove = (e) => {
      const r = canvas.getBoundingClientRect(),
        i = Math.min(matrix.length - 1, Math.floor(((e.clientY - r.top) / r.height) * matrix.length)),
        j = Math.min(a.time.length - 1, Math.floor(((e.clientX - r.left) / r.width) * a.time.length));
      $("energyCursor").textContent =
        "Duration " +
        fmt(durations[i], 2) +
        " µs · start " +
        fmt(a.time[j], 2) +
        " µs · " +
        fmt(matrix[i][j], 1) +
        " predicted DN";
    };
  });
}
function calibration() {
  $("view").innerHTML =
    card(
      "Target and optical path",
      "<ol><li>Schedule downtime, confirm the sorter is idle, isolate the valves and feed, and insert the matte grey target in the bean plane.</li><li>Fix camera gains, aperture, target position and external exposure timing. Record these with the reference.</li><li>Cover the lens for a dark measurement. Uncover with lamps off for ambient plus black. Subtract only one matched baseline.</li><li>Inspect saturation at the brightest intended exposure. Compare repeated readings and vary known exposure to test linearity.</li></ol>" +
        equipFields(["target", "lens", "wiring", "temperature"]),
    ) +
    card(
      "Useful field and averaging",
      configFields(["cols", "rows", "average", "bank"]) +
        '<div class="fields controls">' +
        ["Left edge", "Top edge", "Right edge", "Bottom edge"]
          .map((n, i) => field(n + " (0–1)", num("roi" + i, info.settings.roi[i], 0.01)))
          .join("") +
        '</div><div class="actions">' +
        button("apply", "Apply field") +
        "</div>",
    ) +
    card(
      "Capture baseline",
      '<p>Dark and ambient maps remain separate history records. Baseline-corrected view subtracts the active matched map. No illumination-derived flat-field is applied.</p><div class="actions">' +
        button("dark", "Capture dark") +
        button("ambient", "Capture ambient") +
        '<a href="#live">Inspect illumination</a></div>',
    );
  wireEquipment();
  on("apply", "click", applySettings);
  on("dark", "click", () => saveCapture("dark"));
  on("ambient", "click", () => saveCapture("ambient"));
}
function settingsPage() {
  $("view").innerHTML =
    card(
      "Acquisition source",
      "<p><strong>" +
        escapeHtml(info.source) +
        "</strong> · Read-only hardware interface</p><p>Source selection is local to the launcher. Physical sweep timing and shutter uncertainty require commissioning.</p><details><summary>Camera configuration and provenance</summary><pre>" +
        escapeHtml(JSON.stringify(info.cameras, null, 2)) +
        "</pre></details>",
    ) +
    card(
      "Measurement settings",
      configFields(Object.keys(names)) +
        '<canvas id="timing" class="timing"></canvas><div class="actions">' +
        button("apply", "Apply settings") +
        "</div>",
    ) +
    card(
      "Illumination scoring preset",
      '<p class="dim">Weights and positioning thresholds are saved in this browser. Camera balance assumes comparable settings and target reflectance.</p><div class="fields">' +
        field("Minimum useful DN", num("low", limits.low)) +
        field("Maximum useful DN", num("high", limits.high)) +
        Object.entries(scoreWeights)
          .map(([k, v]) => field(k, num("w_" + k, v, 0.1)))
          .join("") +
        '</div><div class="actions">' +
        button("weights", "Save scoring preset") +
        "</div>",
    );
  $("view").insertAdjacentHTML(
    "beforeend",
    card("Hardware discovery", button("probe", "Read connection status") + '<pre id="hardwareStatus"></pre>'),
  );
  on("probe", "click", async () => {
    $("hardwareStatus").textContent = JSON.stringify(await api("/api/hardware"), null, 2);
  });
  on("apply", "click", applySettings);
  for (const k of ["pulse", "hz", "exposure", "offset", "shutter_extra", "shutter_delay"])
    on("set_" + k, "input", timingCanvas);
  timingCanvas();
  on("weights", "click", () => {
    const l = number("low"),
      h = number("high"),
      next = {};
    if (!(l > 0 && h > l)) throw Error("Choose ordered, positive DN thresholds");
    for (const k in scoreWeights) {
      next[k] = number("w_" + k);
      if (!(next[k] >= 0) || !Number.isFinite(next[k]))
        throw Error("Weights must be finite and non-negative");
    }
    if (!Object.values(next).some((v) => v > 0)) throw Error("At least one criterion needs positive weight");
    scoreWeights = next;
    limits = { low: l, high: h };
    localStorage.setItem("scopeWeights", JSON.stringify(next));
    localStorage.setItem("scopeLimits", JSON.stringify(limits));
    notice("Scoring preset saved.");
  });
}
async function historyPage() {
  $("view").innerHTML =
    card(
      "Saved measurements",
      '<div class="toolbar">' +
        field("Search names or notes", '<input id="search" type="search">') +
        field("Filter", choice("filter", ["all", "reference", "sweep", "ambient", "dark"], "all")) +
        '</div><div class="tablewrap"><table><thead><tr><th>Experiment</th><th>Type</th><th>Created (local)</th><th></th></tr></thead><tbody id="hist"></tbody></table></div>',
    ) + '<section class="card" id="detail" hidden></section>';
  const reload = async () => {
    const list = await api("/api/history?q=" + encodeURIComponent($("search").value)),
      body = $("hist");
    if (!body) return;
    body.replaceChildren();
    const visible = list.filter((x) => $("filter").value === "all" || x.kind === $("filter").value);
    for (const item of visible) {
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" +
        escapeHtml(item.name) +
        "</td><td>" +
        escapeHtml(item.kind) +
        "</td><td>" +
        escapeHtml(new Date(item.created).toLocaleString()) +
        "</td><td><button>Inspect</button></td>";
      tr.querySelector("button").onclick = () => detail(item.id).catch((e) => notice(e.message, true));
      body.append(tr);
    }
    if (!visible.length) body.innerHTML = '<tr><td colspan="4">No matching experiments.</td></tr>';
  };
  on("search", "input", reload);
  on("filter", "change", reload);
  await reload();
}
async function detail(id) {
  const item = await api("/api/experiment?id=" + id),
    el = $("detail");
  if (!el) return;
  el.hidden = false;
  const m = item.metadata;
  el.innerHTML =
    "<h2>" +
    escapeHtml(item.name) +
    "</h2><p>" +
    escapeHtml(m.source) +
    " · " +
    escapeHtml(item.created) +
    "</p><p>" +
    escapeHtml(item.notes) +
    "</p>" +
    '<div class="actions">' +
    button("inspect", item.kind === "sweep" ? "Open waveform" : "Use this " + item.kind, true) +
    button("restore", "Restore acquisition settings") +
    (item.kind === "sweep" ? button("reprocess", "Reprocess readings") : "") +
    button("edit", "Edit name and notes") +
    '<a class="button" download href="/api/experiment?id=' +
    id +
    '">Metadata JSON</a><a class="button" download href="/api/npz?id=' +
    id +
    '">Numeric NPZ</a>' +
    (item.kind === "sweep"
      ? '<a class="button" download href="/api/csv?id=' + id + '&channel=1">CamL green CSV</a>'
      : "") +
    button("print", "Print summary") +
    "</div><pre>" +
    escapeHtml(JSON.stringify(m, null, 2)) +
    "</pre>";
  on("inspect", "click", async () => {
    if (item.kind === "sweep") {
      run = id;
      overlay = "";
      highlight = [];
      location.hash = "scope";
    } else {
      await api("/api/use", { id });
      location.hash = "live";
    }
  });
  on("restore", "click", async () => {
    if (info.source !== m.source) throw Error("Open a matching acquisition source first");
    info = await api("/api/settings", m.settings);
    location.hash = "settings";
  });
  if (item.kind !== "sweep") {
    const snap = await previews(await api("/api/snapshot?id=" + id));
    if (!$("detail") || !el.isConnected) return;
    const maps = document.createElement("div");
    maps.innerHTML = mapMarkup();
    el.insertBefore(maps, el.querySelector("pre"));
    const upper = Math.max(1, ...CAMERA.flatMap((k) => metricGrid(snap[k], "brightness").flat()));
    CAMERA.forEach((k, c) => {
      paint($("map" + c), metricGrid(snap[k], "brightness"), {
        lo: 0,
        hi: upper,
        palette: "viridis",
        preview: snap[k].preview,
        sat: snap[k].sat,
      });
      $("status" + c).textContent = "Saved · " + m.source;
      $("hover" + c).textContent = "Shared display scale 0–" + fmt(upper, 0) + " DN";
    });
  }
  on("reprocess", "click", () =>
    chooseDialog(
      "Reprocess integrated readings",
      field(
        "New experiment name",
        '<input id="reName" value="' + escapeHtml(item.name) + ' (reprocessed)">',
      ) + field("Slope-fit window", choice("reSmooth", [1, 3, 5, 7, 9], 5)),
      async () => {
        const saved = await api("/api/reprocess", {
          id,
          name: $("reName").value,
          smooth: number("reSmooth"),
        });
        await historyPage();
        await detail(saved.id);
      },
    ),
  );
  on("edit", "click", () =>
    chooseDialog(
      "Edit experiment",
      field("Name", '<input id="newName" maxlength="120" required value="' + escapeHtml(item.name) + '">') +
        field("Notes", '<textarea id="newNotes">' + escapeHtml(item.notes) + "</textarea>"),
      async () => {
        await api("/api/edit", { id, name: $("newName").value, notes: $("newNotes").value });
        await historyPage();
        await detail(id);
      },
    ),
  );
  on("print", "click", () => window.print());
  el.scrollIntoView({ block: "nearest" });
}
async function render() {
  const g = ++generation;
  clearInterval(animation);
  animation = null;
  timeGrid = null;
  curveList = [];
  mapSeq++;
  lastCurveRequest++;
  current = act(location.hash.slice(1));
  if (current !== "scope") scopeLive = false;
  $("source").textContent = scopeLive ? "Live optical oscilloscope" : info.source;
  updateMode(info.mode);
  $("title").textContent = pages[current][0];
  $("subtitle").textContent = pages[current][2];
  document.title = pages[current][0] + " · BeanoScope";
  $("snapshot").hidden = !["dashboard", "live", "colour", "calibration", "banks"].includes(current);
  $("notice").textContent = "";
  $("view").innerHTML = "";
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.hash === "#" + current));
  if (["dashboard", "live", "colour"].includes(current)) {
    if (current === "colour") {
      viewState.metric = "rg";
      viewState.min = 0;
      viewState.max = 2;
    }
    livePage();
    await poll();
  }
  if (current === "scope") await scopePage(g);
  if (current === "history") await historyPage();
  if (current === "exposure") await exposurePage();
  if (current === "capacitor") await capPage();
  if (current === "banks") await banksPage();
  if (current === "calibration") calibration();
  if (current === "settings") settingsPage();
}
function updateMode(mode) {
  if (!mode.switchable) return;
  if (mode.source_generation !== info.mode.source_generation) {
    location.reload();
    return;
  }
  const scope = scopeModeSwitch();
  const live = scope ? scopeLive : mode.source === "diagnostic RAW";
  $("sourceMode").hidden = false;
  $("liveMode").checked = live;
  $("simulationMode").checked = !live;
  const status = $("sessionStatus");
  const text = scope
    ? (live ? "Live optical oscilloscope. Review the S3 settings below and arm each sweep when ready."
            : "Select Live to prepare a physical S3 sweep.")
    : live
    ? "Live cameras · " + mode.remaining_s + " s remaining. Select Simulation to release the cameras. Adjust illumination in the"
    : mode.message ? mode.message + " Showing simulation. End external illumination in the" : "";
  $("sessionText").textContent = text;
  $("sessionController").hidden = scope;
  $("interfaceType").textContent = scope && live ? "S3 optical acquisition" : "Read-only hardware interface";
  status.hidden = !text;
}
function wireMode() {
  if (!info.mode.switchable) return;
  updateMode(info.mode);
  const controller = new URL(location.href);
  controller.port = "8000";
  $("waveformLink").href = $("sessionController").href = controller.origin;
  const dialog = $("cameraDialog");
  on("liveMode", "change", async () => {
    if (scopeModeSwitch()) {
      scopeLive = true;
      updateMode(info.mode);
      updateScopeControls();
      showProgress();
      if ($("prepareOptics")) {
        $("prepareOptics").disabled = true;
        await checkOptics();
      }
      return;
    }
    updateMode(info.mode);
    if (!dialog.open) {
      $("isolation").checked = false;
      $("cameraError").textContent = "";
      dialog.showModal();
    }
  });
  on("cancelCamera", "click", () => dialog.close());
  on("simulationMode", "change", async () => {
    updateMode(info.mode);
    if (scopeModeSwitch()) {
      if (attendedSweep) {
        await api("/api/optical/stop", {token: attendedSweep});
        attendedSweep = null;
      }
      scopeLive = false;
      updateMode(info.mode);
      updateScopeControls();
      showProgress();
      return;
    }
    await api("/api/mode", {mode: "simulation"});
    location.reload();
  });
  $("cameraForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if ($("startCamera").disabled) return;
    $("startCamera").disabled = $("cancelCamera").disabled = true;
    $("cameraError").textContent = "Opening both cameras…";
    try {
      await api("/api/mode", {mode: "live", duration: $("cameraDuration").valueAsNumber, isolated: $("isolation").checked});
      history.replaceState(null, "", "#live");
      location.reload();
    } catch (error) {
      $("cameraError").textContent = error.message;
    } finally {
      $("startCamera").disabled = $("cancelCamera").disabled = false;
    }
  });
  dialog.addEventListener("cancel", (event) => {
    if ($("startCamera").disabled) event.preventDefault();
  });
}
async function poll() {
  if (!["dashboard", "live", "colour", "calibration"].includes(current)) {
    if (info.mode.switchable) updateMode(await api("/api/mode"));
    return;
  }
  const value = await api("/api/live");
  if (value.mode.source_generation !== info.mode.source_generation) {
    updateMode(value.mode);
    return;
  }
  updateMode(value.mode);
  frame = await previews(value.cameras);
  referenceId = value.reference;
  drawLive();
}
async function initialise() {
  info = await api("/api/settings");
  job = info.job;
  wireMode();
  if (info.mode.switchable && info.source === "diagnostic RAW") viewState.max = 600;
  limits = JSON.parse(localStorage.getItem("scopeLimits") || "null") || limits;
  $("source").textContent = info.source === "simulation" ? "Simulation" : info.source;
  $("nav").innerHTML = Object.entries(pages)
    .map(
      ([k, [name, icon]]) =>
        '<a href="#' + k + '"><span aria-hidden="true">' + icon + "</span>" + name + "</a>",
    )
    .join("");
  on("snapshot", "click", () => saveCapture());
  window.addEventListener("hashchange", () => render().catch((e) => notice(e.message, true)));
  await render();
  async function tick() {
    try {
      if (attendedSweep) {
        const state = await api("/api/job");
        if (current === "scope" && !document.hidden && state.source === "S3" && state.state === "acquiring") {
          await api("/api/optical/attending", {token: attendedSweep});
        } else {
          if (state.state === "acquiring") await api("/api/optical/stop", {token:attendedSweep});
          attendedSweep = null;
        }
      }
      if (!document.hidden) {
        await poll();
        if (current === "scope") {
          const old = job;
          job = await api("/api/job");
          showProgress();
          if (job.state === "complete" && job.id !== old.id) {
            run = job.id;
            overlay = "";
            await render();
            notice("Sweep saved. Select a region to explore its waveform.");
          }
        }
      }
    } catch (e) {
      notice(e.message, true);
      if (["live", "dashboard", "colour"].includes(current)) {
        frame = {};
        drawLive();
      }
    } finally {
      setTimeout(tick, 320);
    }
  }
  tick();
}
initialise().catch((e) => notice(e.message, true));
