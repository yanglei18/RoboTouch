"use strict";

// Read-only view of immutable, campaign-bound observation previews. Never runs noise.
window.InputPreview = (() => {
  const el = (name) => document.getElementById(`input-preview-${name}`);
  let campaign = null, model = null, catalog = null, sample = null, selected = null;
  let generation = 0, lastRead = 0, pending = false, timer = null, sampleBase = null;
  let indexBase = null, version = null;
  let guide = null, guideRead = null;
  let anchorPending = location.hash === "#fault-panel";
  const text = (value) => value == null ? "Unknown" : String(value);

  function activeFaults(frame) {
    return [...new Set(Object.values(frame.delivered?.sensors || {})
      .flatMap((sensor) => sensor.source_metadata?.active_fault_ids || []))];
  }

  function initialFrame(frames) {
    // Choose by delivery/query metadata, never by pixel difference or task score.
    const infer = frames.findIndex((frame) => frame.usage === "infer" && activeFaults(frame).length);
    return infer >= 0 ? infer : Math.max(0, frames.findIndex((frame) => activeFaults(frame).length));
  }

  function stop() {
    clearInterval(timer); timer = null;
    el("play").textContent = "Play samples";
  }

  function clearImages() {
    for (const key of ["clean", "delivered", "model", "difference"]) {
      el(key).removeAttribute("src"); el(key).hidden = true;
      el(`${key}-note`).textContent = "";
    }
    el("metadata").replaceChildren();
    el("content").hidden = true;
  }

  // Confine every fetch/image to this campaign, including nested sample paths.
  function asset(path, base) {
    if (typeof path !== "string" || !path || path.includes("\\")) throw Error("Invalid preview path");
    const url = new URL(path, base);
    if (url.origin !== location.origin || !url.pathname.startsWith(indexBase.pathname)) {
      throw Error("Previews cannot reference other campaigns or remote resources");
    }
    return url;
  }

  async function read(url) {
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw Error(response.status === 404 ? "No preview exported for this batch yet" : `Failed to load preview (HTTP ${response.status})`);
    return response.json();
  }

  function loadGuide() {
    if (!guideRead) guideRead = read(new URL("/fault-guide.json?v=1", location.origin))
      .then((data) => data.schema === "robotactile.fault-guide.v1" ? data.entries : null)
      .catch(() => null);
    return guideRead;
  }

  function renderGuide(condition) {
    const id = condition.split("-")[0], item = guide?.[id];
    el("guide").hidden = !item;
    if (!item) return;
    el("guide-title").textContent = item.title;
    el("guide-family").textContent = item.family;
    for (const name of ["principle", "input", "watch"]) el(`guide-${name}`).textContent = item[name];
  }

  function options(node, values, label, previous) {
    node.replaceChildren(...values.map((value) => {
      const option = document.createElement("option"); option.value = value;
      option.textContent = label(value); return option;
    }));
    if (values.includes(previous)) node.value = previous;
    node.disabled = values.length === 0;
  }

  function conditionOptions() {
    const rows = catalog.samples.filter((row) => row.task === el("task").value);
    const prior = el("condition").value || (rows.some((row) => row.condition === "F1-s5") ? "F1-s5" : "");
    options(el("condition"), rows.map((row) => row.condition),
      (value) => guide?.[value.split("-")[0]] ? `${value} · ${guide[value.split("-")[0]].title.split(" · ")[1]}` : value, prior);
    const row = rows.find((item) => item.condition === el("condition").value);
    if (sample && row?.sample_path === selected?.sample_path) {
      selected = row; renderFrame(); summaryStatus();
    }
    else loadSample();
  }

  function summaryStatus() {
    el("status").textContent = `${catalog.samples.length} / ${catalog.expected_samples ?? "?"} condition samples · Task seed ${selected.seed} · Index updated ${catalog.generated_at}. Fixed samples only. No full video or live stream. Coverage of all seeds is unverified.${catalog.errors?.length ? ` ${catalog.errors.length} export errors. Failed items are hidden.` : ""}`;
  }

  async function loadSample() {
    const mine = ++generation; stop(); clearImages(); sample = null;
    const row = catalog?.samples.find((item) => item.task === el("task").value && item.condition === el("condition").value);
    selected = row;
    if (!row) return;
    el("status").textContent = `Loading ${row.task} / ${row.condition} / seed ${row.seed}…`;
    try {
      const url = asset(row.sample_path, indexBase);
      const data = await read(url);
      if (mine !== generation) return;
      if (data.schema !== "robotactile.observation-preview.v1" || !data.frames?.length
          || data.binding_sha256 !== row.binding_sha256 || data.condition !== row.condition) {
        throw Error("Preview artifact does not match the current attempt or condition");
      }
      const expectedManifest = row.fault_timing?.manifest_sha256;
      const observedManifest = data.source?.binding?.["episode.manifest_sha256"];
      if (expectedManifest && observedManifest && expectedManifest !== observedManifest) {
        throw Error("Preview does not match the frozen manifest");
      }
      sample = data; sampleBase = new URL(".", url);
      renderGuide(row.condition);
      el("frame").max = data.frames.length - 1; el("frame").value = initialFrame(data.frames);
      renderFrame();
      summaryStatus();
      // Initial hash navigation happens before asynchronous progress cards expand.
      // Realign once the preview is mounted; subsequent polls must not steal scroll.
      if (anchorPending && location.hash === "#fault-panel") {
        document.getElementById("fault-panel").scrollIntoView({ block: "start" });
        anchorPending = false;
      }
    } catch (error) {
      if (mine === generation) { clearImages(); el("status").textContent = `${error.message}. Previous images cleared.`; }
    }
  }

  function image(key, sensor, missing) {
    const img = el(key);
    img.removeAttribute("src"); img.hidden = true;
    el(`${key}-note`).textContent = sensor?.image ? `${text(sensor.dtype)} · ${text(sensor.shape?.join("×"))}` : missing;
    if (sensor?.image) {
      const url = asset(sensor.image, sampleBase);
      img.onload = () => { if (img.src === url.href) img.hidden = false; };
      img.onerror = () => { if (img.src === url.href) { img.hidden = true; el(`${key}-note`).textContent = "Cannot read image artifact. Status unknown."; } };
      img.src = url;
    }
  }

  function renderFrame() {
    if (!sample) return;
    const frame = sample.frames[Number(el("frame").value)], side = el("sensor").value;
    el("index").textContent = text(frame.index);
    const faults = activeFaults(frame);
    el("phase").textContent = faults.length
      ? `Faults recorded as active in this frame — ${faults.join(", ")}. The preview starts at the first inference sample with a recorded activation, or the first active sample if none qualify. Visual intensity does not affect selection.`
      : "No fault activation recorded for this frame, as in Clean or before injection. Drag the timeline to inspect other samples.";
    el("usage").textContent = frame.usage === "infer"
      ? `Recorded policy.infer call · Query ${text(frame.query_indices?.join(", "))}. This record does not establish server-side tensor capture.`
      : "Delivery recorded without a direct inference receipt for this frame. Its use in a later commit or history window is unknown.";
    const clean = frame.clean?.sensors?.[side], delivered = frame.delivered?.sensors?.[side];
    const timing = selected.fault_timing;
    let timingText = "Timing was omitted from the frozen manifest export. Onset and ramp remain unknown and cannot be inferred from the name.";
    if (timing) {
      if (!timing.operator_id) timingText = "Clean · No fault injection.";
      else {
        const enabled = frame.index >= timing.start_index && frame.index < timing.stop_index;
        timingText = `Frozen manifest · Onset index ${timing.start_index} · Window [${timing.start_index}, ${timing.stop_index}) · This frame is ${enabled ? "inside" : "outside"} the enabled window.`;
        if (timing.rise_duration_frames != null) timingText += timing.rise_duration_frames === 1
          ? " F1 reaches target intensity on the first frame without a ramp." : ` F1 ramps up over ${timing.rise_duration_frames} frames.`;
        if (timing.hold_duration_frames != null) timingText += ` T2 holds one frame for ${timing.hold_duration_frames} frames, then resumes the current feed.`;
        if (timing.startup_policy === "hold_first") timingText += " With insufficient history, hold_first repeats the first frame without negative indices or fabricated history.";
        if (timing.contact_gated) timingText += " Contact gating still applies. Frames without contact may remain unchanged in the enabled window.";
      }
    }
    el("timing").textContent = timingText;
    let effect = "Pixel effect unknown. Comparable payload hashes are missing.";
    if (clean?.present === true && delivered?.present === false) effect = "Input changed. The payload was removed without substituting a black image.";
    else if (clean?.sha256 && delivered?.sha256) effect = clean.sha256 === delivered.sha256
      ? "Pixels unchanged. Activation can leave pixels unchanged on the first frame of a temporal fault or when contact gating applies."
      : "Pixels changed. Raw and delivered payload hashes differ.";
    el("effect").textContent = effect;
    const reconstructed = frame.model_input?.status === "deterministic_reconstruction";
    image("clean", clean, "Raw frame was not retained");
    image("delivered", delivered, delivered?.present === false ? "Recorded delivery has no payload. No black image was substituted." : "Delivered image was not retained");
    image("model", reconstructed ? frame.model_input?.sensors?.[side] : null, "No encoder tensor was captured for this batch. Reconstructions are excluded.");
    const diff = frame.difference?.sensors?.[side];
    image("difference", diff, "Frame missing or pixel difference unavailable. Missing frames are excluded from comparison.");
    if (diff?.image) el("difference-note").textContent = `MAE ${Number(diff.mae).toFixed(3)} / 255 · Difference shown at ×4`;
    const metadata = {
      Campaign: campaign, Attempt: selected.attempt_id, Task: selected.task, Seed: selected.seed,
      Condition: selected.condition, "Observation index": frame.index, "Binding SHA256": selected.binding_sha256,
      "Raw observation SHA256": frame.clean?.observation_sha256,
      "Delivered observation SHA256": frame.delivered?.observation_sha256,
      "Delivery index / time": `${text(delivered?.delivery_index)} / ${text(delivered?.delivery_time_s)}`,
      "Visible source time": delivered?.visible_source_time_s,
      "Source index / time": `${text(delivered?.source_metadata?.source_index)} / ${text(delivered?.source_metadata?.source_time_s)}`,
      "Source sensor": delivered?.source_metadata?.physical_source_id,
      "Active fault IDs": delivered?.source_metadata?.active_fault_ids?.join(", "),
      "Frozen manifest SHA256": timing?.manifest_sha256,
      "Delivered pixel SHA256": delivered?.sha256,
      "Model input evidence": reconstructed ? "deterministic_reconstruction / no server-side capture" : "unavailable",
      "Server conditioning tensor": "Unknown (not captured)",
    };
    el("metadata").replaceChildren(...Object.entries(metadata).flatMap(([key, value]) => {
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = key; dd.textContent = text(value); return [dt, dd];
    }));
    el("content").hidden = false;
  }

  async function refresh() {
    if (!campaign || pending || Date.now() - lastRead < 30000) return;
    const current = campaign; pending = true; lastRead = Date.now();
    try {
      const [data, descriptions] = await Promise.all([read(new URL("index.json", indexBase)), loadGuide()]);
      guide = descriptions;
      if (campaign !== current) return;
      if (data.schema !== "robotactile.input-preview-index.v1" || data.campaign_id !== campaign
          || data.workspace_id !== model || !Array.isArray(data.samples)) throw Error("Preview catalog does not match the campaign or model");
      const nextVersion = JSON.stringify(data.samples);
      catalog = data;
      if (nextVersion !== version) {
        version = nextVersion;
        const tasks = [...new Set(data.samples.map((row) => row.task))];
        options(el("task"), tasks, (task) => `${task} · seed ${data.samples.find((r) => r.task === task).seed}`, el("task").value);
        conditionOptions();
        if (!tasks.length) el("status").textContent = "No recorded observations have been exported for this batch yet.";
      } else if (sample && selected) summaryStatus();
    } catch (error) {
      if (campaign === current) el("status").textContent = `${error.message}${sample ? ". Showing the last verified artifact without live updates." : ". No evidence available for this batch."}`;
    } finally { pending = false; }
  }

  function setWorkspace(workspace) {
    const next = workspace?.campaign_id || null;
    document.getElementById("input-preview").hidden = !workspace;
    if (next !== campaign || workspace?.id !== model) {
      ++generation; stop(); clearImages(); catalog = sample = selected = version = null;
      campaign = next; model = workspace?.id; lastRead = 0;
      el("task").replaceChildren(); el("condition").replaceChildren();
      el("status").textContent = "Loading recorded input previews for the current campaign…";
      indexBase = new URL(`/input-previews/${encodeURIComponent(next)}/`, location.origin);
    }
    refresh();
  }

  el("task").addEventListener("change", conditionOptions);
  el("condition").addEventListener("change", loadSample);
  el("sensor").addEventListener("change", renderFrame);
  el("frame").addEventListener("input", () => { stop(); renderFrame(); });
  el("play").addEventListener("click", () => {
    if (timer) return stop();
    if (!sample) return;
    el("play").textContent = "Pause";
    timer = setInterval(() => {
      el("frame").value = (Number(el("frame").value) + 1) % sample.frames.length; renderFrame();
    }, 1000);
  });
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
  return { setWorkspace };
})();
