"use strict";

const state = {
  snapshot: null,
  workspaces: [],
  workspaceId: null,
  campaignId: null,
  batch: "all",
  task: "all",
  condition: "",
  faultCatalog: null,
  sampleTask: null,
  sampleFault: null,
  sensor: "left",
  sampleGeneration: 0,
  lastStatusCheckAt: null,
  connectionError: null,
};
const STATUS_POLL_MS = 5000;
const STATUS_TIMEOUT_MS = 45000;
let statusRefreshPending = false;
let statusPollTimer = null;
let faultCatalogPending = false;
const $ = (id) => document.getElementById(id);

function percent(value, digits = 1) {
  return value === null || value === undefined ? "—" : `${(100 * value).toFixed(digits)}%`;
}

function ratio(value, target) {
  const display = (number) => number === null || number === undefined ? "—" : Number(number).toLocaleString();
  return `${display(value)} / ${display(target)}`;
}

function setMeter(id, value, target) {
  const width = target ? Math.min(100, 100 * value / target) : 0;
  $(id).style.width = `${width}%`;
}

function estimateCompletion(snapshot, nowMs = Date.now()) {
  const progress = snapshot.progress || {};
  const accepted = Number(progress.accepted_groups || 0);
  const expected = Number(progress.expected_groups || 0);
  const remaining = Math.max(0, expected - accepted);
  if (expected > 0 && remaining === 0) {
    return { status: "complete", remainingGroups: 0 };
  }
  if (snapshot.error || snapshot.stale) {
    return { status: "unavailable", remainingGroups: remaining };
  }
  const timestamps = (snapshot.events || [])
    .filter((event) => event.status === "accepted_group")
    .map((event) => Date.parse(event.timestamp))
    .filter(Number.isFinite)
    .sort((left, right) => left - right);
  const sample = timestamps.slice(-24);
  if (sample.length < 4) {
    return { status: "insufficient", remainingGroups: remaining, sampleGroups: sample.length };
  }
  const spanSeconds = (sample.at(-1) - sample[0]) / 1000;
  if (spanSeconds < 300) {
    return { status: "insufficient", remainingGroups: remaining, sampleGroups: sample.length };
  }
  const groupsPerSecond = (sample.length - 1) / spanSeconds;
  const secondsPerGroup = 1 / groupsPerSecond;
  const idleSeconds = Math.max(0, (nowMs - sample.at(-1)) / 1000);
  if (idleSeconds > Math.max(2700, secondsPerGroup * 6)) {
    return { status: "stalled", remainingGroups: remaining, sampleGroups: sample.length };
  }
  const remainingSeconds = remaining / groupsPerSecond;
  const confidence = sample.length >= 16 && spanSeconds >= 7200
    ? "high"
    : sample.length >= 8 && spanSeconds >= 1800
      ? "medium"
      : "low";
  return {
    status: "available",
    confidence,
    sampleGroups: sample.length,
    remainingGroups: remaining,
    groupsPerHour: groupsPerSecond * 3600,
    remainingSeconds,
    completionMs: nowMs + remainingSeconds * 1000,
  };
}

function durationLabel(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  const minutes = Math.max(1, Math.round(seconds / 60));
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const rest = minutes % 60;
  if (days) return `${days}d${hours ? ` ${hours}h` : ""}`;
  if (hours) return `${hours}h${rest ? ` ${rest}min` : ""}`;
  return `${rest}min`;
}

function renderEta(snapshot) {
  const eta = estimateCompletion(snapshot);
  const value = $("eta-value");
  const detail = $("eta-detail");
  value.className = "";
  if (eta.status === "complete") {
    value.textContent = "Complete";
    value.classList.add("good");
    detail.textContent = "All expected groups have been accepted";
  } else if (eta.status === "available") {
    value.textContent = new Intl.DateTimeFormat([], {
      month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
    }).format(new Date(eta.completionMs));
    detail.textContent = `Time left ≈ ${durationLabel(eta.remainingSeconds)} · ${eta.groupsPerHour.toFixed(1)} groups/h · ${eta.confidence} confidence (last ${eta.sampleGroups} accepted groups)`;
  } else if (eta.status === "stalled") {
    value.textContent = "Estimate paused";
    value.classList.add("warn");
    detail.textContent = `No recent accepted artifacts · remaining: ${eta.remainingGroups} groups`;
  } else if (eta.status === "unavailable") {
    value.textContent = "Snapshot error";
    value.classList.add("bad");
    detail.textContent = "Estimates resume on reconnect";
  } else {
    value.textContent = "Too few samples";
    detail.textContent = `Acceptance timestamps available: ${eta.sampleGroups || 0} (minimum 4)`;
  }
}

function optionValues(id, values, label, selected = "all") {
  const select = $(id);
  select.replaceChildren(new Option(`All ${label}`, "all"));
  [...new Set(values)].sort().forEach((value) => select.add(new Option(value, value)));
  select.value = [...select.options].some((option) => option.value === selected) ? selected : "all";
  return select.value;
}

function replaceOptions(select, options, selected) {
  select.replaceChildren(...options.map(({ value, label }) => new Option(label, value)));
  if (selected && options.some((option) => option.value === selected)) select.value = selected;
}

function modelId(model) {
  return String(model || "model")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function legacyWorkspaces(snapshot) {
  const metrics = asArray(snapshot.metrics);
  const n0Model = metrics.find((row) => row.model)?.model || "N0-TWAM";
  const workspaces = [{
    id: modelId(n0Model),
    model: n0Model,
    campaign_id: snapshot.campaign_id,
    phase: "formal_s5",
    evidence_kind: "formal_paired_results",
    status: snapshot.error ? "error" : snapshot.stale ? "stale" : "active",
    manifest_status: snapshot.manifest_status,
    generated_at: snapshot.generated_at,
    error: snapshot.error,
    progress: snapshot.progress || {},
    tasks: [],
    metrics,
    batch_metrics: asArray(snapshot.batch_metrics),
    batches: asArray(snapshot.batches),
    events: asArray(snapshot.events),
    issues: asArray(snapshot.issues),
    hosts: asArray(snapshot.hosts),
    gpu_sync: snapshot.gpu_sync || {},
    capabilities: {
      metrics: true,
      fault_samples: true,
      model_scoped_runtime: false,
    },
    source: "legacy_root_snapshot",
  }];
  if (snapshot.act_campaign) {
    const campaign = snapshot.act_campaign;
    workspaces.push({
      id: modelId(campaign.model || "ACT-official"),
      model: campaign.model || "ACT-official",
      campaign_id: campaign.campaign_id,
      phase: campaign.phase || "clean_reset_prerequisite",
      evidence_kind: "clean_reset_prerequisite",
      status: campaign.error ? "error" : campaign.refreshing ? "refreshing" : "active",
      manifest_status: campaign.error ? "error" : "live",
      generated_at: campaign.sampled_at || snapshot.generated_at,
      error: campaign.error,
      progress: { ...campaign },
      tasks: asArray(campaign.tasks),
      metrics: [],
      batch_metrics: [],
      batches: [],
      events: [],
      issues: asArray(campaign.issues),
      hosts: asArray(snapshot.hosts),
      gpu_sync: snapshot.gpu_sync || {},
      capabilities: {
        metrics: false,
        fault_samples: false,
        campaign_progress: true,
        model_scoped_runtime: false,
      },
      source: campaign.source || "legacy_act_sidecar",
    });
  }
  return workspaces;
}

function normalizeWorkspaces(snapshot) {
  const source = asArray(snapshot.model_workspaces).length
    ? snapshot.model_workspaces
    : legacyWorkspaces(snapshot);
  return source.map((workspace) => ({
    ...workspace,
    id: workspace.id || modelId(workspace.model),
    model: workspace.model || workspace.id || "Unknown model",
    progress: workspace.progress || {},
    tasks: asArray(workspace.tasks),
    metrics: asArray(workspace.metrics),
    batch_metrics: asArray(workspace.batch_metrics),
    batches: asArray(workspace.batches),
    events: asArray(workspace.events),
    issues: asArray(workspace.issues),
    hosts: asArray(workspace.hosts),
    gpu_sync: workspace.gpu_sync || {},
    capabilities: workspace.capabilities || {},
    campaigns: asArray(workspace.campaigns)
      .filter((campaign) => campaign && campaign.id)
      .map((campaign) => ({
        ...campaign,
        id: String(campaign.id),
        model: workspace.model || workspace.id || "Unknown model",
        campaign_id: campaign.campaign_id || String(campaign.id),
        progress: campaign.progress || {},
        tasks: asArray(campaign.tasks),
        metrics: asArray(campaign.metrics),
        batch_metrics: asArray(campaign.batch_metrics),
        batches: asArray(campaign.batches),
        events: asArray(campaign.events),
        issues: asArray(campaign.issues),
        hosts: asArray(campaign.hosts),
        gpu_sync: campaign.gpu_sync || {},
        capabilities: campaign.capabilities || {},
      })),
  }));
}

function activeModelWorkspace() {
  return state.workspaces.find((workspace) => workspace.id === state.workspaceId) || null;
}

function activeWorkspace() {
  const model = activeModelWorkspace();
  if (!model) return null;
  const campaign = model.campaigns.find((item) => item.id === state.campaignId);
  const workspace = campaign
    ? { ...campaign, id: model.id, campaign_label: campaign.label,
        selected_campaign: true,
        historical_campaign: Boolean(model.default_campaign_id && campaign.id !== model.default_campaign_id) }
    : model;
  return state.connectionError
    ? { ...workspace, stale: true, error: [state.connectionError, workspace.error].filter(Boolean).join(" · ") }
    : workspace;
}

function selectCampaign(model) {
  if (!model?.campaigns.length) {
    state.campaignId = null;
    return;
  }
  const available = new Set(model.campaigns.map((campaign) => campaign.id));
  const requested = new URLSearchParams(window.location.search).get("campaign");
  state.campaignId = [state.campaignId, requested, model.default_campaign_id, model.campaigns[0].id]
    .find((id) => id && available.has(id));
}

function selectInitialWorkspace(snapshot) {
  const available = new Set(state.workspaces.map((workspace) => workspace.id));
  if (state.workspaceId && available.has(state.workspaceId)) return state.workspaceId;
  const requested = new URLSearchParams(window.location.search).get("model");
  if (requested && available.has(requested)) return requested;
  if (snapshot.default_workspace_id && available.has(snapshot.default_workspace_id)) {
    return snapshot.default_workspace_id;
  }
  const legacyActId = snapshot.act_campaign && !snapshot.act_campaign.error
    ? modelId(snapshot.act_campaign.model || "ACT-official")
    : null;
  if (legacyActId && available.has(legacyActId)) return legacyActId;
  return state.workspaces[0]?.id || null;
}

function persistWorkspaceSelection() {
  const url = new URL(window.location.href);
  if (state.workspaceId) url.searchParams.set("model", state.workspaceId);
  else url.searchParams.delete("model");
  if (state.campaignId) url.searchParams.set("campaign", state.campaignId);
  else url.searchParams.delete("campaign");
  window.history.replaceState(null, "", url);
}

function resetDependentFilters() {
  state.batch = "all";
  state.task = "all";
  state.condition = "";
  $("condition-filter").value = "";
}

function textOrDash(value) {
  return value === null || value === undefined || value === "" ? "—" : String(value);
}

function compactHash(value) {
  if (!value) return "—";
  return value.length > 20 ? `${value.slice(0, 12)}…${value.slice(-8)}` : value;
}

function metadataItem(label, value, fullValue = value) {
  const group = document.createElement("div");
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  dd.textContent = textOrDash(value);
  if (fullValue && fullValue !== value) dd.title = fullValue;
  group.append(dt, dd);
  return group;
}

function selectedSample() {
  const task = state.faultCatalog?.tasks.find((item) => item.id === state.sampleTask);
  const fault = task?.faults.find((item) => item.short === state.sampleFault);
  return { task, fault };
}

function sameModel(left, right) {
  return String(left || "").trim().toLowerCase() === String(right || "").trim().toLowerCase();
}

function faultCatalogMatchesWorkspace(workspace) {
  return Boolean(workspace && state.faultCatalog && sameModel(state.faultCatalog.model, workspace.model));
}

function sharedReferenceAvailable(workspace) {
  return Boolean(workspace?.evidence_kind === "formal_paired_results"
    && state.faultCatalog?.evidence_kind === "frozen_manifest_offline_replay_on_recorded_univtac_rgb_v1"
    && state.faultCatalog?.model === "N0-TWAM");
}

function renderNoiseEvidence(workspace) {
  const grid = $("noise-evidence-grid");
  const boundary = $("noise-evidence-boundary");
  const detail = $("noise-evidence-detail");
  grid.replaceChildren();
  if (isEngineeringWorkspace(workspace)) {
    boundary.textContent = "Current batch, sampled at fixed observation indices. No noise replay or historical images.";
    detail.textContent = "Delivery records and policy.infer receipts come from this batch. Server-side encoder tensors were neither captured nor reconstructed. Sampled images cannot establish injection acceptance across conditions or task success.";
    return;
  }
  if (workspace?.historical_campaign) {
    boundary.textContent = "Historical results remain separate. Accepted seed groups above track that batch only. They do not count online checks for the current formal batch.";
    detail.textContent = "The online delivery validator covers only the current formal scheduler. Historical batches lack a matching evidence index, so injection status stays unknown and no 0/160 count appears.";
    return;
  }
  const experiments = workspace?.scheduler?.experiments || [];
  const formal = experiments.filter((item) => item.phase === "formal_s5" && item.noise_evidence);
  if (!formal.length) {
    boundary.textContent = `${workspace?.model || "This model"} has no verifiable online injection records for formal runs yet. Blank entries indicate unknown status.`;
    detail.textContent = "Only accepted groups from the current frozen formal scheduler appear here. Historical campaigns are excluded.";
    return;
  }
  const evidence = formal[0].noise_evidence;
  const counts = new Map(evidence.conditions.map((item) => [item.condition, item]));
  const expected = evidence.expected_groups;
  boundary.textContent = workspace.stale
    ? "Scheduler snapshot expired. These are the last confirmed formal results. Live progress is unknown."
    : "A formal run shows as verified only when an accepted group passes online delivery validation, including recorded changes within the injection window and checks of operator semantics.";
  for (const condition of ["clean", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "T1", "T2", "T3", "C1", "C2", "A1", "A2"]) {
    const unsupported = condition === "A1" || condition === "A2";
    const item = counts.get(condition);
    const count = unsupported ? evidence.typed_unsupported?.[condition] || 0 : item?.validated_groups || 0;
    const cell = document.createElement("div");
    cell.className = "noise-evidence-cell";
    cell.dataset.state = unsupported ? "unsupported" : count ? "verified" : "pending";
    const label = document.createElement("strong");
    label.textContent = condition === "clean" ? "Clean baseline" : condition;
    const value = document.createElement("span");
    value.textContent = `${count} / ${expected} group`;
    const note = document.createElement("small");
    note.textContent = unsupported ? "typed unsupported" : condition === "clean" ? "No noise" : count ? "Verified online" : "No accepted evidence yet";
    if (item?.example?.result_sha256) cell.title = `Result SHA256: ${item.example.result_sha256}\nExample: ${item.example.task_seed}`;
    cell.append(label, value, note);
    grid.append(cell);
  }
  detail.textContent = `Source: ${evidence.source} · frozen noise contract ${String(evidence.noise_contract_sha256 || "Unknown").slice(0, 12)} · ${evidence.capture_profile}. Formal rollouts saved no tactile frames. The offline examples below use historical N0-TWAM RGB recordings and cannot establish the exact pixels seen by this model.`;
}

function showFaultNotice(message, boundary) {
  ++state.sampleGeneration;
  $("fault-toolbar").hidden = true;
  $("fault-loading").hidden = true;
  $("fault-content").hidden = true;
  $("sample-title").textContent = "";
  $("sample-operator").textContent = "";
  $("sample-status").textContent = "";
  $("sample-metadata").replaceChildren();
  ["scene-image", "clean-image", "delivered-image", "difference-image"].forEach((id) => {
    $(id).removeAttribute("src");
  });
  const notice = $("fault-error");
  notice.hidden = false;
  notice.classList.add("notice");
  notice.textContent = message;
  $("fault-boundary").textContent = boundary;
}

function renderFaultWorkspace(workspace) {
  renderNoiseEvidence(workspace);
  window.InputPreview?.setWorkspace(isEngineeringWorkspace(workspace) ? workspace : null);
  if (isEngineeringWorkspace(workspace)) {
    showFaultNotice("", "Read-only preview of saved rollout artifacts. Each image identifies an attempt, condition and observation index. No live feed.");
    $("fault-error").hidden = true;
    return;
  }
  if (!workspace) {
    showFaultNotice("No model selected.", "Select a model workspace to view fault samples.");
    return;
  }
  if (workspace.capabilities.fault_samples === false && !sharedReferenceAvailable(workspace)) {
    showFaultNotice(
      `${workspace.model} has no formal fault samples at this stage.`,
      "Samples for this model will appear here automatically. Replays from other models are excluded.",
    );
    return;
  }
  if (!state.faultCatalog) {
    showFaultNotice(state.faultCatalogError || "Loading fault catalog for this model…",
      state.faultCatalogError ? "Fault samples unavailable. The main dashboard remains available." : "Samples from other models remain hidden while loading.");
    return;
  }
  if (!faultCatalogMatchesWorkspace(workspace) && !sharedReferenceAvailable(workspace)) {
    showFaultNotice(
      `These samples belong to ${state.faultCatalog.model || "another model"} and do not apply to ${workspace.model}.`,
      "Samples hidden because the catalog does not match the model.",
    );
    return;
  }
  $("fault-toolbar").hidden = false;
  const faultError = $("fault-error");
  faultError.hidden = true;
  faultError.classList.remove("notice");
  $("fault-boundary").textContent = sharedReferenceAvailable(workspace)
    ? workspace.historical_campaign
      ? "Offline illustration using historical N0-TWAM manifests and recorded UniVTAC RGB. These images cannot replace saved formal rollout frames or online injection checks for that batch."
      : "Shared offline illustration using historical N0-TWAM manifests and recorded UniVTAC RGB. These images show neither this model’s formal rollout nor proof of injection. Green cells above show its online checks."
    : "Exact offline replay using frozen formal manifests and recorded UniVTAC RGB. These images provide neither saved frames from scored rollouts nor real-robot evidence.";
  if (state.task !== "all" && state.faultCatalog.tasks.some((task) => task.id === state.task)) {
    state.sampleTask = state.task;
  }
  renderFaultOptions();
}

function assetUrl(path) {
  return new URL(path, document.baseURI).href;
}

function preloadImage(url, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const timer = window.setTimeout(() => reject(new Error(`Image load timed out: ${url}`)), timeoutMs);
    image.addEventListener("load", () => {
      window.clearTimeout(timer);
      resolve(url);
    }, { once: true });
    image.addEventListener("error", () => {
      window.clearTimeout(timer);
      reject(new Error(`Image load failed: ${url}`));
    }, { once: true });
    image.src = url;
  });
}

async function loadFaultImages(task, fault, generation) {
  const images = fault.images?.[state.sensor];
  if (!images?.clean || !images?.delivered || !images?.difference_x4 || !task.scene_image) {
    throw new Error(`${task.id}/${fault.short}/${state.sensor} has no image index`);
  }
  const urls = {
    scene: assetUrl(task.scene_image),
    clean: assetUrl(images.clean),
    delivered: assetUrl(images.delivered),
    difference: assetUrl(images.difference_x4),
  };
  await Promise.all(Object.values(urls).map((url) => preloadImage(url)));
  if (generation !== state.sampleGeneration) return;
  $("scene-image").src = urls.scene;
  $("clean-image").src = urls.clean;
  $("delivered-image").src = urls.delivered;
  $("difference-image").src = urls.difference;
  $("fault-loading").hidden = true;
  $("supported-sample").hidden = false;
  $("supported-sample").setAttribute("aria-busy", "false");
}

function renderFaultOptions() {
  const catalog = state.faultCatalog;
  if (!catalog?.tasks?.length || !(faultCatalogMatchesWorkspace(activeWorkspace()) || sharedReferenceAvailable(activeWorkspace()))) return;
  const taskSelect = $("sample-task");
  const previousTask = state.sampleTask;
  const requestedTask = catalog.tasks.some((task) => task.id === previousTask) ? previousTask : catalog.tasks[0].id;
  state.sampleTask = requestedTask;
  replaceOptions(taskSelect, catalog.tasks.map((task) => ({ value: task.id, label: task.label || task.id })), requestedTask);
  taskSelect.disabled = false;

  const task = catalog.tasks.find((item) => item.id === requestedTask);
  const previousFault = state.sampleFault;
  const requestedFault = task.faults.some((fault) => fault.short === previousFault) ? previousFault : task.faults[0].short;
  state.sampleFault = requestedFault;
  const faultSelect = $("sample-fault");
  replaceOptions(faultSelect, task.faults.map((fault) => ({
    value: fault.short,
    label: `${fault.short} · ${fault.label_en}`,
  })), requestedFault);
  faultSelect.disabled = false;
  renderFaultSample();
}

function renderFaultSample() {
  const { task, fault } = selectedSample();
  if (!task || !fault) return;
  $("fault-content").hidden = false;
  $("sample-title").textContent = `${fault.short} · ${fault.label_zh} / ${fault.label_en}`;
  $("sample-operator").textContent = `${task.label || task.id} · ${fault.condition}`;
  const status = $("sample-status");
  status.textContent = fault.status;
  status.dataset.status = fault.status;

  const generation = ++state.sampleGeneration;
  const supported = fault.status === "offline_replay" && fault.images;
  $("fault-error").hidden = true;
  $("fault-loading").hidden = !supported;
  $("supported-sample").hidden = true;
  $("supported-sample").setAttribute("aria-busy", String(Boolean(supported)));
  $("unsupported-sample").hidden = supported;
  if (supported) {
    $("scene-image").alt = `${task.label || task.id} scene context at index ${task.scene_index}`;
    loadFaultImages(task, fault, generation).catch((error) => {
      if (generation !== state.sampleGeneration) return;
      $("fault-loading").hidden = true;
      const faultError = $("fault-error");
      faultError.hidden = false;
      faultError.textContent = `${error.message}. Change the task, fault or sensor, or click Refresh now to retry.`;
    });
  } else {
    $("unsupported-reason").textContent = fault.reason || "The model input contract does not support this condition.";
  }

  const slot = fault.slot_metrics?.[state.sensor];
  const receiptHash = fault.manifest_sha256 || fault.unsupported_receipt_sha256;
  const replayObservation = slot
    ? `obs ${fault.sample_index} @ ${Number(fault.sample_time_s).toFixed(3)} s`
    : "not materialized by contract";
  const deliveredSource = slot
    ? `obs ${slot.source_index} @ ${Number(slot.source_time_s).toFixed(3)} s`
    : null;
  const recordedTime = fault.recorded_source_time_s === undefined
    ? null
    : `${Number(fault.recorded_source_time_s).toFixed(3)} s before clock binding`;
  const clock = task.recorded_source_native_sample_period_s && task.replay_sample_period_s
    ? `${Math.round(1 / task.recorded_source_native_sample_period_s)} Hz recorded → ${Math.round(1 / task.replay_sample_period_s)} Hz replay`
    : null;
  const metadata = [
    metadataItem("Formal manifest", compactHash(fault.manifest_sha256), fault.manifest_sha256),
    metadataItem("Seed", task.formal_seed),
    metadataItem("Replay observation", replayObservation),
    metadataItem("Recorded frame time", recordedTime),
    metadataItem("Delivered source", deliveredSource),
    metadataItem("Clock binding", clock),
    metadataItem("Registry", fault.registry),
    metadataItem("MAE RGB", slot ? Number(slot.mean_absolute_rgb).toFixed(3) : null),
    metadataItem("Changed fraction", slot ? percent(slot.changed_pixel_fraction, 2) : null),
    metadataItem("Physical source", slot?.physical_source_id),
    metadataItem("Receipt / hash", compactHash(receiptHash), receiptHash),
    metadataItem("Formal group", compactHash(task.formal_group_sha256), task.formal_group_sha256),
    metadataItem("Recorded source", task.recorded_source_artifact),
  ];
  $("sample-metadata").replaceChildren(...metadata);
}

function syncSampleTask(taskId) {
  if (taskId === "all" || !state.faultCatalog?.tasks.some((task) => task.id === taskId)) return;
  state.sampleTask = taskId;
  renderFaultOptions();
}

async function loadFaultCatalog() {
  if (faultCatalogPending) return;
  faultCatalogPending = true;
  state.faultCatalogError = null;
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), STATUS_TIMEOUT_MS);
  try {
    const response = await fetch("fault-samples/index.json", { cache: "no-store", signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const catalog = await response.json();
    if (!Array.isArray(catalog.tasks) || !catalog.tasks.length) throw new Error("Catalog contains no tasks");
    state.faultCatalog = catalog;
    renderFaultWorkspace(activeWorkspace());
  } catch (error) {
    const faultError = $("fault-error");
    faultError.hidden = false;
    faultError.classList.remove("notice");
    state.faultCatalogError = `Failed to load fault catalog: ${error.message}. The main dashboard remains available.`;
    faultError.textContent = state.faultCatalogError;
    $("fault-boundary").textContent = "Fault samples unavailable. The main dashboard remains available.";
  } finally {
    window.clearTimeout(timeout);
    faultCatalogPending = false;
  }
}

function filteredMetrics(workspace = activeWorkspace()) {
  if (!workspace) return [];
  const needle = state.condition.trim().toLowerCase();
  const rows = state.batch === "all"
    ? workspace.metrics
    : workspace.batch_metrics.filter((row) => row.batch_id === state.batch);
  return rows.filter((row) => {
    const taskMatch = state.task === "all" || row.task === state.task;
    const haystack = `${row.condition} ${row.condition_label} ${row.operator_id || ""}`.toLowerCase();
    return taskMatch && (!needle || haystack.includes(needle));
  });
}

function progressValue(workspace, key, fallback = 0) {
  return workspace?.progress?.[key] ?? workspace?.[key] ?? fallback;
}

function setProgressCard(prefix, label, value, target, detail) {
  $(`${prefix}-label`).textContent = label;
  $(`${prefix}-value`).textContent = ratio(value, target);
  $(`${prefix}-detail`).textContent = detail;
  setMeter(`${prefix}-meter`, value, target);
}

function isPrerequisiteWorkspace(workspace) {
  return workspace.phase === "clean_reset_prerequisite"
    || workspace.evidence_kind === "clean_reset_prerequisite";
}

function runtimeHealth(workspace) {
  const runtime = workspace.runtime_sync;
  if (!runtime) return null;
  const labels = { fresh: "Synced", partial: "Partially known", unknown: "Unknown", stale: "Stale", not_required: "No pending checks" };
  const label = state.connectionError ? "No update" : labels[runtime.state] || "Unknown";
  const verified = runtime.verified_active_workers ?? workspace.progress?.verified_active_workers;
  const unknown = runtime.unknown_workers ?? workspace.progress?.runtime_unknown_workers;
  const count = (value) => value == null ? "Unknown" : String(value);
  const counts = `${state.connectionError || runtime.state === "stale" ? "Last verified" : "Verified"} ${count(verified)} · unknown ${count(unknown)}`;
  const hosts = asArray(runtime.hosts)
    .filter((host) => host.error || host.stale || host.unknown_workers > 0)
    .map((host) => `${host.name || host.host || "Host"}: ${host.error || (host.stale ? "Stale telemetry" : `${host.unknown_workers} unverified workers`)}`);
  // Per-host diagnostics already carry the aggregate runtime error's context.
  const errors = uniqueMessages(hosts.length ? hosts : [runtime.error]);
  return { label, counts, warning: !["fresh", "not_required"].includes(runtime.state), errors };
}

function uniqueMessages(messages) {
  const unique = [...new Set(messages.filter(Boolean).map((message) => String(message).trim()).filter(Boolean))];
  return unique.filter((message, index) => !unique.some((other, otherIndex) => otherIndex !== index && other.includes(message)));
}

function isEngineeringWorkspace(workspace) {
  return workspace?.phase === "engineering_batch";
}

function parallelEvaluationView(workspace) {
  const applicable = workspace?.integration_id === "n0_vtla" && isEngineeringWorkspace(workspace);
  const count = workspace?.progress?.active_lanes;
  const slots = asArray(workspace?.runtime_slots).filter((slot) => slot.active === true && slot.stale === false);
  const available = applicable && !state.connectionError && !workspace.stale && !workspace.error
    && !workspace.historical_campaign && Array.isArray(workspace.runtime_slots)
    && Number.isInteger(count) && count >= 0 && slots.length === count;
  const nodes = new Map();
  if (available) slots.forEach((slot) => {
    const node = String(slot.node ?? "Unknown node");
    nodes.set(node, (nodes.get(node) || 0) + 1);
  });
  const breakdown = [...nodes].map(([node, total]) => {
    const host = asArray(workspace.hosts).find((item) => String(item.host) === node);
    const names = asArray(host?.gpus).map((gpu) => gpu.name || "").join(" ");
    const label = names.match(/\b(?:A800|H800)\b/)?.[0] || node;
    return `${label} ${total} groups`;
  }).join(" · ");
  return { applicable, available, count, breakdown };
}

function renderSummary(workspace) {
  const p = workspace.progress || {};
  const quality = $("quality-value");
  quality.className = "";
  const eta = $("eta-value");
  eta.className = "";
  if (isEngineeringWorkspace(workspace)) {
    setProgressCard("groups", p.scope === "full_cohort" ? "Cohort accepted groups" : "Engineering accepted groups", p.accepted_groups, p.expected_groups, p.scope === "full_cohort" ? "Unique historical and current acceptances in the frozen cohort. Task success is separate." : "Groups accepted in this execution lineage. Task success is separate.");
    if (workspace.continuation) {
      const joined = workspace.continuation;
      setProgressCard("groups", "Accepted across full batch", p.accepted_groups, p.expected_groups,
        `Historical: ${joined.historical_accepted} groups + resumed: ${joined.current_queue_accepted} groups, deduplicated by task and seed. Task success is separate.`);
    }
    if (workspace.execution_progress) {
      const execution = workspace.execution_progress;
      const freshness = execution.state === "current" && !workspace.stale && !workspace.error && !state.connectionError
        ? "Current checkpoint snapshot" : execution.state === "unavailable" ? "Checkpoint unavailable" : "Stale record, no live data";
      setProgressCard("live", "Condition checkpoints", execution.completed_conditions, execution.expected_conditions,
        `${freshness}. Checkpoints imply neither acceptance nor task success. Accepted condition artifacts: ${p.accepted_condition_artifacts ?? "Unknown"}/${p.expected_condition_artifacts ?? "Unknown"}`);
    } else {
      setProgressCard("live", "Condition artifacts", p.accepted_condition_artifacts, p.expected_condition_artifacts, "Batch artifacts include typed unsupported conditions. Formal live rollouts are counted separately. Unknown counts stay unknown.");
    }
    const recorded = workspace.recorded_metrics;
    if (recorded?.state === "current") {
      setProgressCard("unsupported", "Recorded task success", recorded.successes, recorded.eligible_conditions,
        recorded.continuity_complete === false ? recorded.scope_label :
        `Condition records for accepted groups, outside formal scoring. Historical exclusions: ${p.historical_excluded ?? "Unknown"} groups`);
    } else {
      setProgressCard("unsupported", "Historical excluded", p.historical_excluded, null, "Historical groups excluded from both numerator and denominator for this batch");
      $("unsupported-value").textContent = p.historical_excluded == null ? "Unknown" : String(p.historical_excluded);
    }
    const rollout = rolloutView(workspace);
    $("quality-label").textContent = "Live closed-loop simulations";
    quality.textContent = rollout.countLabel;
    quality.classList.add(rollout.available && !rollout.partial ? "good" : "warn");
    $("quality-detail").textContent = rollout.available
      ? `Based on recent worker action updates. Another ${rollout.data.unknown_count ?? 0} pending confirmation. Each GPU can host multiple independent slots.`
      : "Waiting for action updates. Scheduler status and GPU memory use cannot confirm active rollouts.";
    const parallel = parallelEvaluationView(workspace);
    if (parallel.applicable) {
      $("quality-label").textContent = "Active evaluation groups";
      quality.textContent = parallel.available ? `${parallel.count} groups` : "Unknown";
      quality.className = parallel.available ? "good" : "warn";
      $("quality-detail").textContent = parallel.available
        ? parallel.breakdown || "No active evaluation groups on this node"
        : "Waiting for node activity";
    }
    $("eta-label").textContent = "Blocked units";
    eta.textContent = p.blocked_units == null ? "Unknown" : String(p.blocked_units);
    eta.classList.add(p.blocked_units > 0 ? "warn" : "good");
    $("eta-detail").textContent = `Queue ${p.queue_accepted_groups ?? p.accepted_groups ?? "Unknown"}/${p.queue_planned_groups ?? p.expected_groups ?? "Unknown"} · ${p.queue_complete ? "Queue complete" : "Queue incomplete"} · ${p.scope === "full_cohort" ? `cohort ${p.cohort_complete ? "complete" : "incomplete"} · unresolved historical owners: ${p.historical_unresolved ?? "Unknown"} (excluded from live counts) · ${Object.entries(p.recovery_blockers || {}).map(([key, count]) => `${key} ${count}`).join(" / ")} · ` : ""}formal_results_added=${p.formal_results_added ?? "Unknown"}. Task success is separate.`;
    if (workspace.continuation) {
      $("eta-detail").textContent = `Resumed queue ${p.queue_accepted_groups}/${p.queue_planned_groups}, currently blocked: ${p.queue_blocked_units ?? "Unknown"} groups. Historical counts: incomplete ${p.historical_unresolved ?? 0} groups, blocked ${p.historical_blocked_units ?? "Unknown"} groups, excluded from resumed queue ${p.recovery_blockers?.not_in_continuation ?? 0} groups. Historical records do not count as live.`;
    }
    return;
  }
  if (p.unit_kind === "reset_prerequisite") {
    const target = p.expected_clean_seeds;
    setProgressCard("groups", "Reset accepted", p.accepted_reset, target, "Complete reset references and trajectories accepted by the scheduler. Clean successes are separate.");
    setProgressCard("live", "Blocked units", p.blocked_units, target, "Scheduler-recorded blocks. Unreconciled worker failures appear below.");
    setProgressCard("unsupported", "Pending units", p.pending_units, target, "Unique pending task/seed pairs in the last scheduler record");
    $("quality-label").textContent = "Verified active workers";
    const runtime = runtimeHealth(workspace);
    quality.textContent = runtime ? runtime.counts : workspace.error || p.active_lanes == null ? "Unknown" : String(p.active_lanes);
    quality.classList.add(state.connectionError ? "bad" : runtime?.warning || p.active_lanes == null ? "warn" : p.active_lanes > 0 ? "good" : "warn");
    const count = (value) => value == null ? "Unknown" : value;
    $("quality-detail").textContent = `${runtime ? `Worker telemetry: ${runtime.label}. Unknown GPU status does not imply availability. ` : ""}Live PID and execution ID checks: ${count(p.failed_unreconciled)} failed / ${count(p.completed_unreconciled)} complete pending acceptance / ${count(p.lost_unreconciled)} missing processes / ${count(p.launching_unverified)} launching pending PID. Scheduler assignments (${count(p.scheduled_running)}) do not establish activity.`;
    $("eta-label").textContent = "Formal S5 live";
    eta.textContent = ratio(p.accepted_live, p.expected_live);
    eta.classList.add("warn");
    $("eta-detail").textContent = "Reset prerequisite results and process counts are excluded from formal S5";
    return;
  }
  if (isPrerequisiteWorkspace(workspace)) {
    const expectedClean = Number(progressValue(workspace, "expected_clean_seeds"));
    const completed = Number(progressValue(workspace, "completed_clean"));
    const eligible = Number(progressValue(workspace, "eligible_clean"));
    const success = Number(progressValue(workspace, "success_clean"));
    const activeLanes = progressValue(workspace, "active_lanes", null);
    const runtime = runtimeHealth(workspace);
    const formalLive = Number(progressValue(workspace, "accepted_live", progressValue(workspace, "formal_live", 0)));
    const expectedFormalLive = Number(progressValue(
      workspace,
      "expected_formal_live",
      progressValue(workspace, "expected_live"),
    ));
    setProgressCard("groups", "Clean terminal", completed, expectedClean, "Terminal Clean prerequisite results");
    setProgressCard("live", "Clean eligible", eligible, expectedClean, "validation_passed and score_eligible");
    setProgressCard("unsupported", "Clean success", success, expectedClean, "Clean prerequisite successes only");
    $("quality-label").textContent = "Active lanes";
    quality.textContent = runtime ? runtime.counts : activeLanes == null ? "Unknown" : String(activeLanes);
    quality.classList.add(state.connectionError ? "bad" : runtime?.warning || activeLanes == null ? "warn" : activeLanes > 0 ? "good" : "warn");
    $("quality-detail").textContent = workspace.error
      ? "Progress source unavailable. See error above."
      : `${completed}/${expectedClean} terminal · ${workspace.phase || "prerequisite"}${runtime ? ` · Worker telemetry: ${runtime.label}. Unknown GPU status does not imply availability.` : ""}`;
    $("eta-label").textContent = "Formal S5 live";
    eta.textContent = expectedFormalLive ? ratio(formalLive, expectedFormalLive) : "Not started";
    eta.classList.add(formalLive > 0 ? "good" : "warn");
    $("eta-detail").textContent = "Clean/reset prerequisites are excluded from formal 13-condition S5 metrics";
    return;
  }

  setProgressCard("groups", "Accepted seed groups", p.accepted_groups, p.expected_groups, "Unique, complete paired groups meeting protocol requirements");
  setProgressCard("live", "Formal live rollouts", p.accepted_live, p.expected_live, "Formal live cells excluding processes and warmup");
  setProgressCard("unsupported", "Typed unsupported", p.accepted_unsupported, p.expected_unsupported, "A1/A2 contract limits");
  $("quality-label").textContent = "Data quality";
  if (workspace.error || workspace.stale || workspace.status === "stale") {
    quality.textContent = "STALE";
    quality.classList.add("bad");
  } else if ((p.failed_attempts || 0) + (p.blocked_units || 0) + (p.rejected_groups || 0) + (p.duplicate_seed_groups || 0) > 0 || workspace.issues.length) {
    quality.textContent = "CHECK";
    quality.classList.add("warn");
  } else {
    quality.textContent = "CLEAN";
    quality.classList.add("good");
  }
  $("quality-detail").textContent = `${p.failed_attempts || 0} failed attempts · ${p.retrying_units || 0} retrying · ${p.active_partial_terminal_conditions || 0} partial conditions (not accepted) · ${p.rejected_groups || 0} rejected · ${workspace.issues.length} issues`;
  $("eta-label").textContent = "Estimated completion";
  renderEta(workspace);
}

function renderMatrix(rows) {
  const matrix = $("matrix");
  matrix.replaceChildren();
  rows.forEach((row) => {
    const cell = document.createElement("article");
    const sr = row.success_rate;
    const delta = row.delta_clean;
    cell.className = "matrix-cell";
    cell.dataset.state = row.completed === 0 ? "pending" : sr === null ? "unknown" : delta >= 0.2 ? "bad" : delta >= 0.05 ? "warn" : "good";
    const name = document.createElement("span");
    name.textContent = `${row.condition} · ${row.task}`;
    name.title = `${row.task} · ${row.condition}`;
    const value = document.createElement("strong");
    value.textContent = percent(sr, 0);
    const detail = document.createElement("small");
    detail.textContent = `${row.completed}/${row.expected} · Δ ${delta === null ? "—" : `${(100 * delta).toFixed(0)} pp`}`;
    cell.append(name, value, detail);
    matrix.append(cell);
  });
}

function renderMetrics(rows) {
  const body = $("metrics-body");
  body.replaceChildren();
  rows.forEach((row) => {
    const tr = document.createElement("tr");
    const ci = row.wilson95 ? `${percent(row.wilson95[0])}–${percent(row.wilson95[1])}` : "—";
    const delta = row.delta_clean === null ? "—" : `${(100 * row.delta_clean).toFixed(1)} pp`;
    const values = [
      [row.model, false], [row.task, false], [row.condition_label, false],
      [`${row.completed}/${row.expected}`, true], [`${row.success}/${row.eligible}`, true],
      [percent(row.success_rate), true], [ci, true], [delta, true],
      [row.mean_observation_count === null ? "—" : row.mean_observation_count.toFixed(1), true],
    ];
    values.forEach(([value, numeric], index) => {
      const td = document.createElement("td");
      td.textContent = value;
      if (numeric) td.classList.add("number");
      if (index === 7 && row.delta_clean !== null) td.classList.add(row.delta_clean >= .05 ? "delta-bad" : "delta-good");
      tr.append(td);
    });
    body.append(tr);
  });
  $("metrics-empty").hidden = rows.length !== 0;
}

function deriveTaskProgress(workspace) {
  if (workspace.tasks.length) return workspace.tasks.map((task) => ({
    task: task.task || task.id || "unknown task",
    planned: Number(task.planned ?? task.expected ?? 0),
    completed: Number(task.completed ?? task.terminal ?? 0),
    eligible: Number(task.eligible ?? task.accepted ?? 0),
    success: isEngineeringWorkspace(workspace) ? null : Number(task.success ?? 0),
    details: task.details == null ? asArray(task.lane_states).join(" / ") : String(task.details),
  }));
  const grouped = new Map();
  workspace.metrics.forEach((row) => {
    const current = grouped.get(row.task) || { task: row.task, planned: 0, completed: 0, eligible: 0, success: 0, details: "formal paired results" };
    current.planned = Math.max(current.planned, Number(row.expected || 0));
    current.completed = Math.max(current.completed, Number(row.completed || 0));
    current.eligible = Math.max(current.eligible, Number(row.eligible || row.completed || 0));
    current.success = Math.max(current.success, Number(row.success || 0));
    grouped.set(row.task, current);
  });
  return [...grouped.values()];
}

function renderWorkspaceProgress(workspace) {
  $("workspace-title").textContent = `${workspace.model}${workspace.campaign_label ? ` · ${workspace.campaign_label}` : ""} · ${isEngineeringWorkspace(workspace) ? "Engineering batch" : workspace.phase === "clean_reset_prerequisite" ? "Clean/reset prerequisites" : workspace.phase || "Experiment status"}`;
  const sampledAt = workspace.generated_at || workspace.sampled_at;
  const sampled = sampledAt
    ? new Date(sampledAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : "Waiting for first snapshot";
  const runtime = runtimeHealth(workspace);
  const progressState = workspace.lifecycle?.terminal_verified ? "Verified final record (retained)" : state.connectionError ? "Last record retained" : workspace.error || workspace.stale || workspace.status === "stale" ? "Stale or unavailable" : "Synced";
  $("workspace-sync-status").textContent = `Progress: ${progressState} · ${workspace.source || "workspace snapshot"} · ${sampled}${workspace.lifecycle?.terminal_verified ? ` · final outcome ${workspace.lifecycle.outcome} @ ${new Date(workspace.lifecycle.stopped_at_unix * 1000).toLocaleString()} · See live telemetry for GPU freshness` : runtime ? ` · Worker telemetry: ${runtime.label}` : ""}`;
  $("workspace-boundary").textContent = isEngineeringWorkspace(workspace)
    ? `${workspace.campaign_id || workspace.model} · delivery_and_recorded_task_facts · Acceptance does not establish task success. ${workspace.progress?.scope === "full_cohort" ? "Read-only, deduplicated cohort. The immutable queue stays fixed and historical runs do not count as live" : "Historical records are excluded"}. No formal results added. Source snapshot availability: ${workspace.source_snapshot?.availability ?? "Unknown"}. ${(workspace.source_snapshot?.historical_sources || []).map(source => `Historical: ${source.plan || source.ledger || "source"} @ ${source.captured_at_unix == null ? "Unknown" : new Date(source.captured_at_unix * 1000).toISOString()} · age ${source.age_s == null ? "Unknown" : Math.round(source.age_s) + "s"}`).join(" · ")}`
    : isPrerequisiteWorkspace(workspace)
    ? `${workspace.campaign_id || workspace.model} · Clean/reset prerequisites only. Formal 13-condition S5 has yet to start.`
    : `${workspace.campaign_id || workspace.model} · ${workspace.historical_campaign
      ? "Historical snapshot excluded from the new formal campaign."
      : workspace.selected_campaign
        ? "Only unique, complete formal results meeting this campaign’s protocol appear here."
        : "Only unique, complete formal results meeting the protocol for this model appear here."}`;
  const rows = deriveTaskProgress(workspace)
    .filter((task) => state.task === "all" || task.task === state.task);
  const root = $("task-progress");
  root.replaceChildren();
  rows.forEach((task) => {
    const item = document.createElement("article");
    item.dataset.state = task.eligible >= task.planned && task.planned > 0
      ? "complete"
      : task.completed > 0 ? "running" : "pending";
    const name = document.createElement("strong");
    name.textContent = task.task;
    const progress = document.createElement("span");
    progress.textContent = isEngineeringWorkspace(workspace)
      ? `${task.eligible}/${task.planned || "—"} group accepted · ${task.completed} completed`
      : workspace.progress?.unit_kind === "reset_prerequisite"
      ? `${task.eligible}/${task.planned || "—"} reset accepted`
      : `${task.eligible}/${task.planned || "—"} eligible · ${task.completed} terminal`;
    const lanes = document.createElement("small");
    const clean = workspace.recorded_metrics?.state === "current"
      ? workspace.metrics.filter((row) => row.task === task.task && row.condition === "Clean") : [];
    const taskOutcome = clean.length === 1
      ? clean[0].eligible > 0
        ? `Clean recorded success ${clean[0].success}/${clean[0].eligible}`
        : "No eligible Clean results yet · SR —"
      : "Task success unknown";
    lanes.textContent = isEngineeringWorkspace(workspace)
      ? `${task.details ? `${task.details} · ` : ""}${taskOutcome}`
      : task.details || `${task.success} success`;
    item.append(name, progress, lanes);
    root.append(item);
  });
  $("task-progress-empty").hidden = rows.length !== 0;
  const inflight = $("inflight-progress");
  const execution = isEngineeringWorkspace(workspace) ? workspace.execution_progress : null;
  const progressRows = asArray(execution ? execution.groups : workspace.active_condition_progress)
    .filter((row) => row && (state.task === "all" || row.task === state.task));
  inflight.hidden = !execution && progressRows.length === 0;
  $("inflight-progress-title").textContent = execution ? "Condition checkpoints and finalization (pending acceptance)" : "Conditions in active groups (pending acceptance)";
  const executionSummary = $("execution-progress-summary");
  executionSummary.hidden = !execution;
  const checkpointState = execution && (state.connectionError || workspace.stale || workspace.error) && execution.state === "current"
    ? "stale" : execution?.state;
  const countLabel = (value) => Number.isInteger(value) && value >= 0 ? String(value) : "Unknown";
  const observationLabel = (value) => typeof value === "number" && Number.isFinite(value) && value > 0
    ? new Date(value * 1000).toLocaleString() : "Unknown";
  if (execution) {
    const sampled = observationLabel(execution.observed_at_unix);
    const availability = checkpointState === "current" ? "Current checkpoint snapshot"
      : checkpointState === "stale" ? "Stale checkpoint (no live data)" : "Checkpoint unavailable (counts unknown)";
    const age = typeof execution.age_s === "number" && Number.isFinite(execution.age_s)
      ? `${Math.round(execution.age_s)}s` : "Unknown";
    const groups = workspace.progress?.queue_planned_groups;
    const finalizing = workspace.progress?.group_states ? workspace.progress.group_states.finalizing ?? 0 : null;
    executionSummary.textContent = `${availability} · condition checkpoints ${countLabel(execution.completed_conditions)}/${countLabel(execution.expected_conditions)} · groups with all conditions complete ${countLabel(execution.groups_condition_complete)}/${countLabel(groups)} · groups finalizing in ledger: ${countLabel(finalizing)} · sampled ${sampled} · age ${age}. Checkpoints and complete condition sets establish neither acceptance nor task success.${asArray(execution.errors).length ? ` Issues: ${execution.errors.join(" · ")}` : ""}`;
  } else {
    executionSummary.textContent = "";
  }
  const grid = $("inflight-progress-grid");
  grid.replaceChildren();
  if (progressRows.length) {
    const completed = isEngineeringWorkspace(workspace) && progressRows.some((row) => row.terminal_conditions == null)
      ? "Unknown" : progressRows.reduce((sum, row) => sum + Number(row.terminal_conditions || 0), 0);
    const expected = isEngineeringWorkspace(workspace) && progressRows.some((row) => row.expected_conditions == null)
      ? "Unknown" : progressRows.reduce((sum, row) => sum + Number(row.expected_conditions ?? (isEngineeringWorkspace(workspace) ? 0 : 13)), 0);
    $("inflight-progress-boundary").textContent = execution
      ? `${progressRows.length} group checkpoint records for the selected tasks. Terminal conditions alone do not establish group acceptance. Finalizing groups await publication, validation or registration.${checkpointState !== "current" ? " Checkpoints are currently offline." : ""}`
      : `${progressRows.length} active executions recorded ${completed}/${expected} terminal conditions. These are artifacts within each execution, excluded from acceptance counts and formal SR. ${workspace.stale ? "This view is stale." : ""}`;
    progressRows.forEach((row) => {
      const item = document.createElement("article");
      const label = document.createElement("strong");
      label.textContent = `${row.task || row.unit_id || "unknown"}${row.seed == null ? "" : ` · seed ${row.seed}`}`;
      const value = document.createElement("span");
      value.textContent = `${row.terminal_conditions ?? (isEngineeringWorkspace(workspace) ? "Unknown" : 0)}/${row.expected_conditions ?? (isEngineeringWorkspace(workspace) ? "Unknown" : 13)} terminal conditions`;
      const detail = document.createElement("small");
      const latest = Number(row.latest_terminal_mtime_unix);
      detail.textContent = execution
        ? `${row.current_condition ? `Current condition ${row.current_condition} · ` : ""}stage ${row.stage || "Unknown"} · sampled ${observationLabel(row.observed_at_unix)}${checkpointState !== "current" ? " · historical record" : ""}`
        : Number.isFinite(latest) && latest > 0
        ? `Latest artifact ${new Date(latest * 1000).toLocaleString()}`
        : "No terminal conditions yet";
      item.title = row.attempt_id || row.execution_id || "";
      item.append(label, value, detail);
      grid.append(item);
    });
  } else if (execution) {
    $("inflight-progress-boundary").textContent = "No group checkpoints yet. Condition counts, acceptance and GPU status remain unknown.";
  }
}

function renderMetricsWorkspace(workspace) {
  if (isEngineeringWorkspace(workspace)) {
    const recorded = workspace.recorded_metrics;
    const available = recorded?.state === "current";
    $("metrics-title").textContent = `${workspace.model} · ${available ? "Recorded task metrics" : "Engineering evidence scope"}`;
    $("metrics-eyebrow").textContent = "ENGINEERING BATCH · RECORDED FACTS";
    $("metrics-scope").textContent = available
      ? `Current batch only: ${recorded.accepted_groups} complete accepted groups, ${recorded.recorded_conditions} condition records. ${recorded.scope_label || ""} SR and Δ Clean use recorded outcomes paired by seed. Denominators exclude incomplete and unsupported entries. These metrics have no independent scientific scoring.${workspace.lifecycle?.terminal_verified ? " Verified final metrics remain valid after updates stop." : ""}${workspace.stale || state.connectionError ? " Sync unavailable. Retaining previous records." : ""} Terminal outcomes: ${Object.entries(recorded.outcomes || {}).map(([name, count]) => `${name} ${count}`).join(" · ")}.`
      : `Task metrics ${recorded ? "temporarily unavailable" : "not connected yet"}. Acceptance counts cannot establish task success. ${asArray(recorded?.errors).join(" · ")}`;
    $("matrix").replaceChildren();
    $("metrics-body").replaceChildren();
    $("metrics-table-wrap").hidden = !available;
    $("metrics-empty").hidden = false;
    if (available) {
      const rows = filteredMetrics(workspace);
      renderMatrix(rows);
      renderMetrics(rows);
    }
    $("metrics-empty").textContent = available ? "No recorded metrics match these filters." : "Task success unknown. Historical results remain separate from this engineering batch.";
    return;
  }
  const canShowMetrics = workspace.capabilities.metrics !== false;
  $("metrics-title").textContent = `${workspace.model} · SR and drop from Clean`;
  $("metrics-eyebrow").textContent = "SELECTED MODEL · PRIMARY EVIDENCE";
  if (!canShowMetrics) {
    const unavailable = workspace.evidence_kind === "unavailable";
    $("metrics-scope").textContent = unavailable
      ? "Model data unavailable. Results remain unknown. Other models’ data are excluded."
      : "No formal fault metrics at this stage. Other models’ data are excluded.";
    $("matrix").replaceChildren();
    $("metrics-body").replaceChildren();
    $("metrics-table-wrap").hidden = true;
    $("metrics-empty").hidden = false;
    $("metrics-empty").textContent = unavailable
      ? `${workspace.model} formal S5 results unknown until the data source recovers.`
      : `${workspace.model} formal S5 has yet to start.`;
    return;
  }
  $("metrics-table-wrap").hidden = false;
  const batches = workspace.batches;
  $("metrics-scope").textContent = state.batch === "all"
    ? workspace.selected_campaign
      ? `${workspace.campaign_label ? `${workspace.campaign_label} · ` : ""}Current campaign only: ${batches.length || 1} compatible batches. Repeated seeds count separately per batch.`
      : `This model: ${batches.length || 1} compatible batches. Repeated seeds count separately per batch.`
    : `Selected batch: ${batches.find((batch) => (batch.id || batch.batch_id || batch.campaign_id) === state.batch)?.label || state.batch}.`;
  const rows = filteredMetrics(workspace);
  renderMatrix(rows);
  renderMetrics(rows);
  $("metrics-empty").textContent = "No accepted formal results for this model yet.";
}

function renderHosts(hosts, gpuSync = {}, workspace = activeWorkspace()) {
  const root = $("hosts");
  root.replaceChildren();
  const parallel = parallelEvaluationView(workspace);
  const parallelStatus = $("parallel-evaluation-status");
  if (parallelStatus) {
    parallelStatus.hidden = !parallel.applicable;
    const status = parallel.available
      ? [`Active evaluation groups: ${parallel.count} groups`, parallel.breakdown].filter(Boolean).join(" · ")
      : "Active evaluation groups: unknown";
    if (parallelStatus.textContent !== status) parallelStatus.textContent = status;
  }
  const sync = $("gpu-sync-status");
  const errors = Object.entries(gpuSync.errors || {});
  const freshness = new Map(hosts.map((host) => {
    const sampledAt = Date.parse(host.sampled_at || "");
    const age = Number.isFinite(sampledAt) ? (Date.now() - sampledAt) / 1000 : null;
    return [host, { age, stale: Boolean(host.error || host.stale)
      || age === null || age < 0 || age > 90 }];
  }));
  const failedHosts = hosts.filter((host) => Boolean(host.error));
  const failedNames = new Set(failedHosts.map((host) => host.host));
  const otherErrors = errors.filter(([host]) => !failedNames.has(host));
  const allGpus = hosts.flatMap((host) => (host.gpus || []).map((gpu) => ({ host, gpu })));
  const measured = allGpus.filter(({ host, gpu }) => !freshness.get(host).stale
    && gpu.utilization_percent !== null && gpu.utilization_percent !== undefined
    && gpu.memory_used_mib !== null && gpu.memory_used_mib !== undefined).length;
  const rollout = rolloutView(workspace);
  const processMeasured = allGpus.filter(({ host, gpu }) => !freshness.get(host).stale && Number.isInteger(gpu.compute_process_count));
  const compute = processMeasured.filter(({ gpu }) => gpu.compute_process_count > 0).length;
  const processSummary = processMeasured.length ? ` · GPUs with compute processes ${compute}/${processMeasured.length} (task completion unverified)` : "";
  const scope = workspace?.capabilities?.model_scoped_runtime
    ? `${workspace.model} lane telemetry`
    : "Shared cluster telemetry · process ownership unknown";
  const interval = Number(gpuSync.refresh_seconds) > 0 ? ` · target interval per node ${gpuSync.refresh_seconds}s (independent backoff on failure)` : "";
  sync.textContent = hosts.length
    ? `${scope} · ${parallel.applicable ? "Recent closed-loop actions" : "Live rollouts"} ${rollout.countLabel} · GPUs with current readings ${measured}/${allGpus.length}${processSummary}${interval}${hosts.some((host) => freshness.get(host).stale) ? " · stale or missing readings excluded" : ""}${failedHosts.length ? ` · failed probes: ${failedHosts.map((host) => host.id || host.host).join(", ")}` : ""}${otherErrors.length ? ` · other errors: ${otherErrors.map(([host]) => host).join(", ")}` : ""}`
    : errors.length ? `GPU probes failed: ${errors.map(([host]) => host).join(", ")}`
      : gpuSync.refreshing ? "Fetching live GPU telemetry…" : "No live GPU telemetry yet";
  hosts.forEach((host) => {
    const { age, stale } = freshness.get(host);
    const article = document.createElement("article");
    article.className = "host";
    const header = document.createElement("header");
    const name = document.createElement("strong");
    name.textContent = host.host || host.source || "unknown host";
    const sampled = document.createElement("span");
    sampled.textContent = host.sampled_at
      ? `${stale ? "Last valid sample (stale)" : "Sampled"} ${host.sampled_at} · ${age === null || age < 0 ? "Age unknown" : `${Math.floor(age)}s ago`}`
      : "Sample time unknown";
    header.append(name, sampled);
    if (stale) {
      const warning = document.createElement("p");
      warning.className = "host-warning";
      warning.textContent = "Current GPU status unknown. Values below show the last valid sample. Placeholders indicate missing readings. Neither establishes current GPU usage.";
      if (host.error) warning.textContent += ` Latest error: ${host.error}`;
      if (host.error && host.next_attempt_at) {
        const retryAt = Date.parse(host.next_attempt_at);
        if (Number.isFinite(retryAt)) {
          warning.textContent += retryAt > Date.now()
            ? ` · next retry for this node: ${new Date(retryAt).toLocaleTimeString()}`
            : " · awaiting next sample from this node";
        }
      }
      warning.title = String(host.error || "GPU sample exceeds freshness window or has unknown timestamp");
      article.append(header, warning);
    } else {
      article.append(header);
    }
    const nodeActivity = asArray(rollout.data?.per_node).filter((node) =>
      String(node.node) === String(host.host)
      || asArray(node.gpu_uuids).some((uuid) => asArray(host.gpus).some((gpu) => gpu.uuid === uuid)));
    if (nodeActivity.length) {
      const activity = document.createElement("p");
      activity.className = "host-rollout";
      activity.textContent = nodeActivity.map((node) =>
        `${node.node} · active rollouts ${rollout.available && node.active_count != null ? node.active_count : "Unknown"}`
        + ` · initializing ${node.initializing_count ?? "Unknown"} · reset ${node.resetting_count ?? "Unknown"}`
        + ` · finalizing ${node.finalizing_count ?? "Unknown"} · pending confirmation ${node.unknown_count ?? "Unknown"}`
      ).join(" · ");
      article.append(activity);
    }
    const gpuGrid = document.createElement("div");
    gpuGrid.className = "gpu-grid";
    (host.gpus || []).forEach((gpu) => {
      const item = document.createElement("div");
      item.className = "gpu";
      const hasMeasurement = gpu.utilization_percent !== null && gpu.utilization_percent !== undefined
        && gpu.memory_used_mib !== null && gpu.memory_used_mib !== undefined;
      const utilization = Number(gpu.utilization_percent || 0);
      const memoryUsed = Number(gpu.memory_used_mib || 0);
      const memoryTotal = Number(gpu.memory_total_mib || 0);
      item.dataset.state = !hasMeasurement || stale ? "unknown" : utilization > 0 || memoryUsed >= 1000 ? "active" : "idle";
      const title = document.createElement("strong");
      title.textContent = `GPU ${gpu.index}${hasMeasurement && stale ? " · stale reading" : ""}`;
      const util = document.createElement("span");
      util.textContent = hasMeasurement ? `${gpu.utilization_percent}% util` : "— util";
      const memory = document.createElement("span");
      memory.textContent = !hasMeasurement ? "— MiB" : memoryTotal
        ? `${memoryUsed.toLocaleString()} / ${memoryTotal.toLocaleString()} MiB`
        : `${gpu.memory_used_mib} MiB`;
      const meter = document.createElement("div");
      meter.className = "gpu-meter";
      meter.hidden = !hasMeasurement || stale;
      const bar = document.createElement("i");
      bar.style.width = `${Math.max(0, Math.min(100, utilization))}%`;
      meter.append(bar);
      item.append(title, util, memory, meter);
      if (hasMeasurement && Number.isInteger(gpu.compute_process_count)) {
        const processes = document.createElement("small");
        processes.textContent = `${stale ? "Last sample: " : ""}Compute processes ${gpu.compute_process_count} · graphics processes ${gpu.graphics_process_count ?? "Unknown"}`;
        processes.title = gpu.uuid || "GPU UUID unavailable";
        item.append(processes);
      }
      if (gpu.assignment_state) {
        const assignment = document.createElement("small");
        const reasons = {
          reserved_for_other_user: "Reserved for another user",
          telemetry_unavailable: "Telemetry unavailable",
          occupied_by_existing_process: "Compute process present",
          runnable_work_waiting: "Runnable work waiting for a slot",
          completed: "Complete",
          no_compatible_ready_work: "No ready work. Check model blockers.",
        };
        assignment.textContent = stale && !gpu.lease
          ? "Current usage unknown"
          : gpu.lease
          ? `${gpu.lease.model} · ${gpu.lease.task} · seed ${gpu.lease.seed}`
          : reasons[gpu.assignment_state] || gpu.assignment_state;
        item.append(assignment);
      }
      const slots = asArray(workspace?.runtime_slots)
        .filter((slot) => slot.gpu_uuid === gpu.uuid)
        .sort((left, right) => Number(left.execution_state === "finalizing" && left.active === false)
          - Number(right.execution_state === "finalizing" && right.active === false)
          || Number(left.slot || 0) - Number(right.slot || 0));
      const closedLoops = slots.filter((slot) => slot.rollout_active === true).length;
      const unknownLoops = slots.some((slot) => slot.rollout_active == null);
      if (rollout.data) {
        const liveCount = document.createElement("strong");
        liveCount.className = "gpu-rollout-count";
        const nodeKnown = nodeActivity.some((node) => ["current", "partial"].includes(node.state));
        liveCount.textContent = `Active rollouts: ${!rollout.available || !nodeKnown ? "Unknown" : `${unknownLoops ? "confirmed " : ""}${closedLoops}`}`;
        item.append(liveCount);
      }
      slots.forEach((slot) => {
        const detail = document.createElement("small");
        const unavailable = stale || slot.stale || workspace?.stale || workspace?.historical_campaign;
        const activity = !rollout.available || slot.rollout_active == null
          ? ["assigned", "launching"].includes(slot.execution_state) ? "Assigned, awaiting execution" : "Rollout pending confirmation"
          : rolloutStatusLabel(slot.rollout_status);
        const finalizing = slot.execution_state === "finalizing" && slot.active === false && !unavailable;
        const progressAge = Number.isFinite(slot.rollout_progress_age_s)
          ? ` · action update ${Math.floor(slot.rollout_progress_age_s)}s ago` : "";
        detail.textContent = `${finalizing ? "Finalizing artifacts · previous " : ""}slot ${slot.slot ?? "Unknown"} · ${slot.task || "Unknown task"} · seed ${slot.seed ?? "Unknown"} · ${slot.rollout_condition || slot.last_stage || "Unknown stage"} · ${activity}${progressAge}`;
        detail.title = `${slot.attempt_id || "Unknown attempt"} · ${slot.lane_key || "Unknown lane"} · sequence ${slot.rollout_sequence ?? "Unknown"}. Only recent worker action updates count toward live rollouts. Assignments and GPU memory usage are excluded.`;
        item.append(detail);
      });
      gpuGrid.append(item);
    });
    article.append(gpuGrid);
    root.append(article);
  });
  $("hosts-empty").hidden = hosts.length !== 0;
}

function rolloutStatusLabel(status) {
  return {
    active: "Rollout active", rollout: "Rollout active",
    initializing: "Initializing", resetting: "Resetting",
    finalizing: "Finalizing artifacts", inactive: "Stopped", stopped: "Stopped",
    unknown: "Pending confirmation", stale: "Stale progress",
  }[status] || status || "Pending confirmation";
}

function rolloutView(workspace) {
  const data = workspace?.rollout_activity;
  const available = Boolean(data && !state.connectionError && !workspace.historical_campaign
    && !workspace.stale && !workspace.error && ["current", "partial"].includes(data.state));
  const partial = available && data.state === "partial";
  const countLabel = available && data.active_count != null
    ? `${partial ? "confirmed " : ""}${data.active_count}` : "Unknown";
  return { data, available, partial, countLabel };
}

function renderRolloutActivity(workspace) {
  const panel = $("rollout-panel");
  if (!panel) return;
  const view = rolloutView(workspace);
  panel.hidden = !isEngineeringWorkspace(workspace);
  if (panel.hidden) return;
  const data = view.data;
  const isVtla = workspace.integration_id === "n0_vtla";
  $("rollout-title").textContent = isVtla ? "Recent closed-loop actions" : "Active closed-loop simulations";
  $("rollout-count").textContent = view.countLabel;
  $("rollout-count").className = view.available && !view.partial ? "good" : "warn";
  const nodes = asArray(data?.per_node).map((node) => {
    const host = asArray(workspace.hosts).find((host) =>
      asArray(node.gpu_uuids).some((uuid) => asArray(host.gpus).some((gpu) => gpu.uuid === uuid)));
    const label = node.node === "unreported_current_claims" ? "Tasks without node updates" : host?.host || node.node;
    return `${label}: ${view.available && node.active_count != null ? `${node.active_count}${isVtla ? " with confirmed recent actions" : " active rollouts"}` : "Status unknown"}`
      + (node.unknown_count ? `, ${node.unknown_count} pending confirmation` : "");
  });
  $("rollout-nodes").textContent = nodes.join(" · ") || "Waiting for action updates from nodes";
  $("rollout-stages").textContent = view.available
    ? `Initializing ${data.initializing_count ?? 0} · reset ${data.resetting_count ?? 0} · finalizing artifacts ${data.finalizing_count ?? 0} · pending confirmation ${data.unknown_count ?? 0}`
    : "Live data unavailable. Cached records are excluded from live counts.";
  const age = data?.source_age_seconds;
  $("rollout-freshness").textContent = `Page refresh every ${STATUS_POLL_MS / 1000}s`
    + (data?.refresh_seconds ? ` · target action sampling interval ${data.refresh_seconds}s` : "")
    + (Number.isFinite(age) ? ` · snapshot ${Math.floor(age)}s ago` : "")
    + `. Only recent action updates count. Initialization, resets and artifact finalization are excluded.`;
}

function renderEvents(events, workspace = activeWorkspace()) {
  const root = $("events");
  root.replaceChildren();
  events.slice(0, 20).forEach((event) => {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.dateTime = event.timestamp;
    time.textContent = new Date(event.timestamp).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const text = document.createElement("div");
    const title = document.createElement("strong");
    const batch = (workspace?.batches || []).length > 1 ? ` · ${event.batch_label || event.batch_id}` : "";
    title.textContent = `${event.status} · ${event.task} · seed ${event.seed ?? "—"}${batch}`;
    const detail = document.createElement("span");
    detail.textContent = event.detail;
    text.append(title, detail);
    li.append(time, text);
    root.append(li);
  });
  $("events-empty").hidden = events.length !== 0;
}

function renderWorkspaceFilters(workspace) {
  const model = activeModelWorkspace();
  replaceOptions(
    $("model-filter"),
    state.workspaces.map((item) => ({ value: item.id, label: item.model })),
    workspace.id,
  );
  const campaignLabel = $("campaign-filter-label");
  campaignLabel.hidden = !model.campaigns.length;
  if (model.campaigns.length) {
    replaceOptions(
      $("campaign-filter"),
      model.campaigns.map((campaign) => ({
        value: campaign.id,
        label: `${campaign.label || campaign.id} · ${campaign.progress?.accepted_groups ?? 0}/${campaign.progress?.expected_groups ?? "?"} groups`,
      })),
      state.campaignId,
    );
  } else {
    $("campaign-filter").replaceChildren();
  }
  const batches = workspace.batches;
  const batchId = (batch) => batch.id || batch.batch_id || batch.campaign_id;
  const batchIds = new Set(batches.map(batchId).filter(Boolean));
  if (state.batch !== "all" && !batchIds.has(state.batch)) state.batch = "all";
  replaceOptions(
    $("batch-filter"),
    [
      { value: "all", label: `All batches · ${workspace.selected_campaign ? "current campaign" : "cumulative"}${batches.length ? ` (${batches.length})` : ""}` },
      ...batches.map((batch) => ({
        value: batchId(batch),
        label: batch.label
          ? `${batch.label} · ${batch.accepted_groups}/${batch.expected_groups}`
          : batch.campaign_id || batchId(batch),
      })),
    ],
    state.batch,
  );
  const taskNames = [
    ...workspace.tasks.map((task) => task.task || task.id).filter(Boolean),
    ...workspace.metrics.map((row) => row.task).filter(Boolean),
  ];
  state.task = optionValues("task-filter", taskNames, "tasks", state.task);
}

function renderWorkspaceHeader(workspace) {
  const batches = workspace.batches;
  $("campaign-id").textContent = `${workspace.model} · ${workspace.campaign_label ? `${workspace.campaign_label} · ` : ""}${workspace.campaign_id || "campaign pending"}${batches.length > 1 ? ` · ${workspace.selected_campaign ? "current campaign" : "cumulative"} ${batches.length} batches` : ""}`;
  const status = ["error", "stale"].includes(workspace.status)
    ? workspace.manifest_status || "unknown" : workspace.status || workspace.manifest_status || "unknown";
  const runtime = runtimeHealth(workspace);
  const experimentLabel = workspace.status === "blocked" && !workspace.stale && !workspace.error
    && !workspace.historical_campaign && asArray(workspace.runtime_slots).some((slot) => slot.active === true && !slot.stale)
    ? "Running · some groups blocked" : String(status).toUpperCase();
  const progressState = workspace.lifecycle?.terminal_verified ? "Verified final record (no live telemetry)" : state.connectionError ? "Last record retained" : workspace.error || workspace.stale || workspace.status === "stale" ? workspace.historical_campaign ? "Historical snapshot" : "STALE" : "Synced";
  $("manifest-status").textContent = `${state.connectionError ? "Disconnected" : "Connected"} · Progress: ${progressState} · Experiment: ${experimentLabel}${runtime ? ` · Workers ${runtime.label}` : ""}`;
  const generatedAt = workspace.source === "act_scheduler_state_v2"
    ? workspace.generated_at
    : workspace.generated_at || (workspace.selected_campaign ? null : state.snapshot?.generated_at);
  const checkedAt = state.lastStatusCheckAt
    ? ` · last successful read ${state.lastStatusCheckAt.toLocaleString()}` : "";
  const sampleMs = Date.parse(generatedAt);
  const sampleAge = Date.now() - sampleMs;
  const mirrorAge = workspace.rollout_activity?.source_age_seconds;
  const freshnessLabel = workspace.integration_id === "n0_vtla"
    && Number.isFinite(mirrorAge) && mirrorAge >= 0
    ? `Mirror synced ${Math.round(mirrorAge)}s ago`
    : sampleAge < 0 ? "Future sample time. Check the clock." : `${Math.round(sampleAge / 1000)}s ago`;
  $("updated-at").textContent = Number.isFinite(sampleMs)
    ? `${workspace.lifecycle?.terminal_verified ? "Final record" : "Sampled"} ${new Date(sampleMs).toLocaleString()} · ${freshnessLabel}${checkedAt} · refresh every ${STATUS_POLL_MS / 1000}s${workspace.scheduler_updated_at ? ` · scheduler record ${new Date(workspace.scheduler_updated_at).toLocaleString()}` : ""}`
    : `${generatedAt ? "Invalid sample time" : "No snapshot yet"}${checkedAt} · refresh every ${STATUS_POLL_MS / 1000}s`;
  const dot = $("state-dot");
  const upstreamStale = state.snapshot?.stale && !workspace.historical_campaign
    && (workspace.source === "formal_batch_scheduler_v2"
      || activeModelWorkspace()?.source === "formal_batch_scheduler_v2");
  dot.className = `state-dot ${workspace.error ? "bad" : workspace.stale || upstreamStale || workspace.status === "stale" || workspace.status === "blocked" || runtime?.warning || workspace.issues.length ? "warn" : "ok"}`;
  const banner = $("error-banner");
  const runtimeErrors = workspace.runtime_sync
    ? [workspace.runtime_sync.error, ...asArray(workspace.runtime_sync.hosts).map((host) => host.error)].filter(Boolean)
    : [];
  const messages = [workspace.error, ...workspace.issues.filter((issue) => !runtimeErrors.includes(issue))].filter(Boolean);
  if (runtime?.warning) messages.push(`Worker telemetry: ${runtime.label}: ${runtime.errors.join(" · ") || runtime.counts}. Unknown worker status implies neither GPU availability nor a change to recorded progress.`);
  if (workspace.stale && !state.connectionError) messages.unshift(workspace.historical_campaign
    ? "Historical campaign snapshot for reference only. Excluded from acceptance counts for the new formal campaign."
    : "STALE · Some data are outdated or unavailable. The last valid records cannot confirm ongoing progress.");
  if (upstreamStale) messages.unshift("Primary monitoring feed unavailable. Formal progress comes from a separate scheduler view. GPU status comes from host measurements.");
  const distinctMessages = uniqueMessages(messages);
  banner.hidden = distinctMessages.length === 0;
  banner.textContent = distinctMessages.join(" · ");
}

function renderFailureDiagnostics(workspace) {
  const diagnostic = workspace.failure_diagnostics || {};
  const allRows = asArray(diagnostic.rows);
  const rows = allRows.filter((row) => state.task === "all" || row.task === state.task);
  $("failure-diagnostics-panel").hidden = allRows.length === 0;
  const counts = new Map();
  for (const row of rows) counts.set(row.label || "Unknown diagnosis", (counts.get(row.label || "Unknown diagnosis") || 0) + 1);
  const locallyExplained = diagnostic.local_sidecar_path && !diagnostic.local_sidecar_error
    && allRows.length > 0 && allRows.every((row) => row.source === "attempt_sidecar" && row.category && row.category !== "unknown");
  $("failure-diagnostics-summary").textContent = `${rows.length} groups · ${[...counts].map(([label, count]) => `${label} ${count}`).join(" / ")}${locallyExplained ? " · supplemented with linked local evidence" : diagnostic.sidecar_error || diagnostic.local_sidecar_error ? " · some diagnostic files unavailable. Unmatched entries remain unknown." : ""}`;
  $("failure-diagnostics-summary").title = [diagnostic.sidecar_error, diagnostic.local_sidecar_error].filter(Boolean).join(" · ");
  $("failure-diagnostics-body").replaceChildren(...rows.map((row) => {
    const tr = document.createElement("tr");
    const categoryLabels = {
      no_contact_phase: "No contact phase recorded",
      insufficient_local_optical_response: "Insufficient local optical response evidence",
      no_above_knee_response: "No evidence of above-knee response",
    };
    const conditionText = asArray(row.conditions).map((condition) => [
      `${condition.condition || "Unknown condition"}: ${condition.label || categoryLabels[condition.category] || "Unclassified"}`,
      asArray(condition.validation_codes).join(" / ") || "No classification code",
      asArray(condition.evidence_categories).map((category) => categoryLabels[category] || category).join(" / "),
      Number.isInteger(condition.contact_phase_samples) ? `Contact phase samples: ${condition.contact_phase_samples}` : "",
      asArray(condition.missing_evidence).length ? `Missing evidence: ${asArray(condition.missing_evidence).join(" / ")}` : "",
      condition.reason || "",
    ].filter(Boolean).join(" · ")).join(" · ");
    const evidence = row.evidence && typeof row.evidence === "object" ? JSON.stringify(row.evidence) : "";
    const physicalEvidence = [row.evidence || {}, ...asArray(row.conditions)];
    const noiseRelated = [row, ...asArray(row.conditions)].some((item) =>
      Object.hasOwn(categoryLabels, item.category) || item.category === "noise_prerequisite_missing"
      || asArray(item.validation_codes).some((code) => ["NO_CONTACT_SAMPLE", "NO_LOCAL_CONTACT_RESPONSE", "NO_ABOVE_KNEE_SAMPLE"].includes(code)));
    const physicalCaveat = noiseRelated
      && physicalEvidence.some((item) => item.physical_attribution_confirmed === false)
      && !physicalEvidence.some((item) => item.physical_attribution_confirmed === true)
      ? " · Physical cause unconfirmed. NO_CONTACT_SAMPLE alone cannot rule out physical contact." : "";
    const execution = row.execution_evidence || {};
    const sensor = row.sensor_input_evidence || {};
    const executionStatus = {complete: "Execution complete", incomplete: "Execution incomplete", unknown: "Execution completeness unknown"};
    const executionText = [
      executionStatus[execution.status] || "Execution completeness unknown",
      Number.isInteger(execution.completed_conditions) && Number.isInteger(execution.expected_conditions)
        ? `Conditions ${execution.completed_conditions}/${execution.expected_conditions}` : "",
      execution.published === true ? "Artifacts published" : execution.published === false ? "Artifacts pending publication" : "Publication unknown",
      execution.reason || "",
    ].filter(Boolean).join(" · ");
    const sensorText = [
      sensor.label || "Sensor input evidence unknown",
      sensor.scope === "failed_conditions" ? "Failed conditions only" : "Evidence scope unspecified",
      asArray(sensor.conditions).join(" / "),
      sensor.reason || "No input diagnostics for this attempt",
      sensor.freshness === "unknown" || !sensor.freshness
        ? "Frame freshness unknown. Static RGB alone cannot establish staleness."
        : `Frame freshness: ${sensor.freshness}`,
    ].filter(Boolean).join(" · ");
    const cells = [
      `${row.task} / ${row.seed} / ${row.attempt_id || "Unknown attempt"}`,
      `${row.failure_code || "No code recorded"}: ${row.failure_message || row.state || "Unknown"}`,
      executionText,
      sensorText,
      `${row.label || categoryLabels[row.category] || "Unknown diagnosis"} · ${row.reason || ""}${physicalCaveat} · source: ${row.source || "unknown"}`,
      [conditionText, evidence && evidence !== "{}" ? evidence : ""].filter(Boolean).join(" · ") || "No condition diagnostics yet",
      `${row.recovery_blocker || row.state || "Unknown"} · retries require authorization`,
    ];
    for (const value of cells) {
      const td = document.createElement("td");
      td.textContent = value;
      tr.append(td);
    }
    return tr;
  }));
}

function renderWorkspace(workspace) {
  if (!workspace) return;
  renderWorkspaceFilters(workspace);
  renderWorkspaceHeader(workspace);
  renderSummary(workspace);
  renderRolloutActivity(workspace);
  renderWorkspaceProgress(workspace);
  renderFaultWorkspace(workspace);
  renderMetricsWorkspace(workspace);
  renderHosts(workspace.hosts, workspace.gpu_sync, workspace);
  renderFailureDiagnostics(workspace);
  renderEvents(workspace.events, workspace);
}

function render(snapshot) {
  state.snapshot = snapshot;
  state.workspaces = normalizeWorkspaces(snapshot);
  state.workspaceId = selectInitialWorkspace(snapshot);
  selectCampaign(activeModelWorkspace());
  const workspace = activeWorkspace();
  if (!workspace) {
    const banner = $("error-banner");
    banner.hidden = false;
    banner.textContent = "Status endpoint returned no displayable model workspaces.";
    $("state-dot").className = "state-dot bad";
    $("manifest-status").textContent = "NO MODELS";
    return;
  }
  persistWorkspaceSelection();
  renderWorkspace(workspace);
}

function scheduleStatusRefresh() {
  window.clearTimeout(statusPollTimer);
  statusPollTimer = null;
  if (!document.hidden && !statusRefreshPending) {
    statusPollTimer = window.setTimeout(refresh, STATUS_POLL_MS);
  }
}

async function refresh() {
  if (statusRefreshPending) return;
  statusRefreshPending = true;
  window.clearTimeout(statusPollTimer);
  const refreshButton = $("refresh-button");
  refreshButton.disabled = true;
  refreshButton.textContent = "Refreshing…";
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), STATUS_TIMEOUT_MS);
  let previousState = null;
  try {
    const response = await fetch("/api/status", { cache: "no-store", signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const snapshot = await response.json();
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)
        || (!asArray(snapshot.model_workspaces).length && !snapshot.progress && !snapshot.campaign_id)) {
      throw new Error("Status response contains no valid workspace or campaign");
    }
    previousState = { ...state };
    state.connectionError = null;
    state.lastStatusCheckAt = new Date();
    render(snapshot);
  } catch (error) {
    // Keep the last successfully rendered data and its original source timestamps.
    if (previousState) Object.assign(state, previousState);
    state.connectionError = error.name === "AbortError"
      ? "Dashboard connection timed out after 45 seconds. Last valid records retained."
      : `Dashboard read failed: ${error.message}. Last valid records retained.`;
    const banner = $("error-banner");
    banner.hidden = false;
    banner.textContent = state.connectionError;
    $("state-dot").className = "state-dot bad";
    $("manifest-status").textContent = "DISCONNECTED";
    const workspace = activeWorkspace();
    if (workspace) {
      renderWorkspace(workspace);
    }
  } finally {
    window.clearTimeout(timeout);
    refreshButton.disabled = false;
    refreshButton.textContent = "Refresh now";
    statusRefreshPending = false;
    scheduleStatusRefresh();
  }
}

$("model-filter").addEventListener("change", (event) => {
  state.workspaceId = event.target.value;
  state.campaignId = null;
  resetDependentFilters();
  persistWorkspaceSelection();
  selectCampaign(activeModelWorkspace());
  persistWorkspaceSelection();
  renderWorkspace(activeWorkspace());
});
$("campaign-filter").addEventListener("change", (event) => {
  state.campaignId = event.target.value;
  resetDependentFilters();
  persistWorkspaceSelection();
  renderWorkspace(activeWorkspace());
});
$("batch-filter").addEventListener("change", (event) => {
  state.batch = event.target.value;
  renderMetricsWorkspace(activeWorkspace());
});
$("task-filter").addEventListener("change", (event) => {
  state.task = event.target.value;
  renderMetricsWorkspace(activeWorkspace());
  renderWorkspaceProgress(activeWorkspace());
  syncSampleTask(state.task);
});
$("condition-filter").addEventListener("input", (event) => {
  state.condition = event.target.value;
  renderMetricsWorkspace(activeWorkspace());
});
$("refresh-button").addEventListener("click", () => { refresh(); loadFaultCatalog(); });
$("sample-task").addEventListener("change", (event) => { state.sampleTask = event.target.value; state.sampleFault = null; renderFaultOptions(); });
$("sample-fault").addEventListener("change", (event) => { state.sampleFault = event.target.value; renderFaultSample(); });
document.querySelectorAll("[data-sensor]").forEach((button) => {
  button.addEventListener("click", () => {
    state.sensor = button.dataset.sensor;
    document.querySelectorAll("[data-sensor]").forEach((item) => {
      const active = item.dataset.sensor === state.sensor;
      item.classList.toggle("active", active);
      item.setAttribute("aria-pressed", String(active));
    });
    renderFaultSample();
  });
});
refresh();
loadFaultCatalog();
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    window.clearTimeout(statusPollTimer);
    statusPollTimer = null;
  } else {
    refresh();
  }
});
