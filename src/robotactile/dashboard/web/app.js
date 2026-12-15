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
  if (days) return `${days}天${hours ? `${hours}小时` : ""}`;
  if (hours) return `${hours}小时${rest ? `${rest}分钟` : ""}`;
  return `${rest}分钟`;
}

function renderEta(snapshot) {
  const eta = estimateCompletion(snapshot);
  const value = $("eta-value");
  const detail = $("eta-detail");
  value.className = "";
  if (eta.status === "complete") {
    value.textContent = "已完成";
    value.classList.add("good");
    detail.textContent = "全部 expected accepted groups 已生成";
  } else if (eta.status === "available") {
    value.textContent = new Intl.DateTimeFormat([], {
      month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
    }).format(new Date(eta.completionMs));
    detail.textContent = `剩余约 ${durationLabel(eta.remainingSeconds)} · ${eta.groupsPerHour.toFixed(1)} groups/h · ${eta.confidence} confidence（最近 ${eta.sampleGroups} 个 accepted）`;
  } else if (eta.status === "stalled") {
    value.textContent = "暂缓估算";
    value.classList.add("warn");
    detail.textContent = `最近没有新 accepted 工件 · 尚余 ${eta.remainingGroups} groups`;
  } else if (eta.status === "unavailable") {
    value.textContent = "快照异常";
    value.classList.add("bad");
    detail.textContent = "连接恢复后自动重新估算";
  } else {
    value.textContent = "样本不足";
    detail.textContent = `已有 ${eta.sampleGroups || 0} 个 accepted 时间点，至少需要 4 个`;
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
    boundary.textContent = "当前批次真实记录：按固定 observation index 抽样，不重放 noise、不借用历史图片。";
    detail.textContent = "展示本批次真实 delivery 和 policy.infer 调用凭据；未采集服务端 encoder tensor，不做适配重建。抽样图不等于全条件注入验收或任务成功。";
    return;
  }
  if (workspace?.historical_campaign) {
    boundary.textContent = "历史 campaign 的结果独立保留；上方 Accepted seed groups 是该批次进度，不是当前正式批次的在线注入校验数。";
    detail.textContent = "本区的逐条件在线 delivery validator 只覆盖当前正式 scheduler；历史批次没有对应的在线证据索引，因此不显示 0/160，也不推断旧结果的注入成功或失败。";
    return;
  }
  const experiments = workspace?.scheduler?.experiments || [];
  const formal = experiments.filter((item) => item.phase === "formal_s5" && item.noise_evidence);
  if (!formal.length) {
    boundary.textContent = `${workspace?.model || "当前模型"} 尚无可核查的正式在线注入证据；空白不等于注入成功或失败。`;
    detail.textContent = "本区只使用当前冻结 formal scheduler 的 accepted group，不混用历史 campaign。";
    return;
  }
  const evidence = formal[0].noise_evidence;
  const counts = new Map(evidence.conditions.map((item) => [item.condition, item]));
  const expected = evidence.expected_groups;
  boundary.textContent = workspace.stale
    ? "调度快照已过期；以下是上次确认的正式结果，不能视为实时进展。"
    : "真实正式运行：仅 accepted group 的在线 delivery validator 通过才显示已验证；校验包含注入窗口内实际改变记录及 operator 语义。";
  for (const condition of ["clean", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "T1", "T2", "T3", "C1", "C2", "A1", "A2"]) {
    const unsupported = condition === "A1" || condition === "A2";
    const item = counts.get(condition);
    const count = unsupported ? evidence.typed_unsupported?.[condition] || 0 : item?.validated_groups || 0;
    const cell = document.createElement("div");
    cell.className = "noise-evidence-cell";
    cell.dataset.state = unsupported ? "unsupported" : count ? "verified" : "pending";
    const label = document.createElement("strong");
    label.textContent = condition === "clean" ? "Clean 基线" : condition;
    const value = document.createElement("span");
    value.textContent = `${count} / ${expected} group`;
    const note = document.createElement("small");
    note.textContent = unsupported ? "typed unsupported" : condition === "clean" ? "无噪声基线" : count ? "在线注入已验证" : "尚无 accepted 证据";
    if (item?.example?.result_sha256) cell.title = `结果 SHA256: ${item.example.result_sha256}\n示例: ${item.example.task_seed}`;
    cell.append(label, value, note);
    grid.append(cell);
  }
  detail.textContent = `证据源：${evidence.source} · 冻结 noise ${String(evidence.noise_contract_sha256 || "未知").slice(0, 12)} · ${evidence.capture_profile}。正式 rollout 未保存触觉帧，下面图片仅为 N0-TWAM 历史 recorded RGB 的离线效果示意，不能证明当前模型该次运行的逐像素画面。`;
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
    showFaultNotice("", "实际 rollout 工件的只读预览；非实时摄像流。每幅图绑定明确的 attempt、condition 和 observation index。");
    $("fault-error").hidden = true;
    return;
  }
  if (!workspace) {
    showFaultNotice("尚未选择模型。", "故障样例必须绑定到明确的模型 workspace。");
    return;
  }
  if (workspace.capabilities.fault_samples === false && !sharedReferenceAvailable(workspace)) {
    showFaultNotice(
      `${workspace.model} 当前阶段尚无模型专属正式故障样例。`,
      "不会展示其他模型的离线回放；正式样例生成后将在同一面板自动出现。",
    );
    return;
  }
  if (!state.faultCatalog) {
    showFaultNotice(state.faultCatalogError || "正在读取当前模型的故障样例目录…",
      state.faultCatalogError ? "故障样例不可用；主看板状态不受影响。" : "目录加载完成前不会沿用其他模型样例。");
    return;
  }
  if (!faultCatalogMatchesWorkspace(workspace) && !sharedReferenceAvailable(workspace)) {
    showFaultNotice(
      `现有样例属于 ${state.faultCatalog.model || "另一模型"}，不适用于 ${workspace.model}。`,
      "模型与样例目录不匹配，已 fail closed。",
    );
    return;
  }
  $("fault-toolbar").hidden = false;
  const faultError = $("fault-error");
  faultError.hidden = true;
  faultError.classList.remove("notice");
  $("fault-boundary").textContent = sharedReferenceAvailable(workspace)
    ? workspace.historical_campaign
      ? "历史 N0-TWAM manifests × 已记录 UniVTAC RGB 的离线效果示意；不是历史正式 rollout 保存帧，也不能代替该批次的在线注入校验证据。"
      : "跨模型共享的效果示意：旧 N0-TWAM manifests × 已记录 UniVTAC RGB；不是当前模型正式 rollout 的画面或注入成功证据。上方绿色格才是当前模型正式运行的在线校验结果。"
    : "精确离线回放：当前冻结 formal manifests × 已记录 UniVTAC RGB。不是 formal scored rollout 保存帧，也不是真实机器人证据。";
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
    const timer = window.setTimeout(() => reject(new Error(`图片加载超时：${url}`)), timeoutMs);
    image.addEventListener("load", () => {
      window.clearTimeout(timer);
      resolve(url);
    }, { once: true });
    image.addEventListener("error", () => {
      window.clearTimeout(timer);
      reject(new Error(`图片加载失败：${url}`));
    }, { once: true });
    image.src = url;
  });
}

async function loadFaultImages(task, fault, generation) {
  const images = fault.images?.[state.sensor];
  if (!images?.clean || !images?.delivered || !images?.difference_x4 || !task.scene_image) {
    throw new Error(`${task.id}/${fault.short}/${state.sensor} 缺少图片索引`);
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
      faultError.textContent = `${error.message}。切换 Task/Fault/Sensor 或点击“立即刷新”可重试。`;
    });
  } else {
    $("unsupported-reason").textContent = fault.reason || "当前模型输入 contract 不支持此条件。";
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
    if (!Array.isArray(catalog.tasks) || !catalog.tasks.length) throw new Error("目录不含任务");
    state.faultCatalog = catalog;
    renderFaultWorkspace(activeWorkspace());
  } catch (error) {
    const faultError = $("fault-error");
    faultError.hidden = false;
    faultError.classList.remove("notice");
    state.faultCatalogError = `故障样例目录读取失败：${error.message}。主实验看板仍可独立使用。`;
    faultError.textContent = state.faultCatalogError;
    $("fault-boundary").textContent = "故障样例不可用；主看板状态不受影响。";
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
  const labels = { fresh: "已同步", partial: "部分未知", unknown: "未知", stale: "过期", not_required: "无待核验任务" };
  const label = state.connectionError ? "未更新" : labels[runtime.state] || "未知";
  const verified = runtime.verified_active_workers ?? workspace.progress?.verified_active_workers;
  const unknown = runtime.unknown_workers ?? workspace.progress?.runtime_unknown_workers;
  const count = (value) => value == null ? "未知" : String(value);
  const counts = `${state.connectionError || runtime.state === "stale" ? "上次验证" : "已验证"} ${count(verified)} · 未知 ${count(unknown)}`;
  const hosts = asArray(runtime.hosts)
    .filter((host) => host.error || host.stale || host.unknown_workers > 0)
    .map((host) => `${host.name || host.host || "主机"}：${host.error || (host.stale ? "遥测过期" : `${host.unknown_workers} workers 未核验`)}`);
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
    const node = String(slot.node ?? "未知节点");
    nodes.set(node, (nodes.get(node) || 0) + 1);
  });
  const breakdown = [...nodes].map(([node, total]) => {
    const host = asArray(workspace.hosts).find((item) => String(item.host) === node);
    const names = asArray(host?.gpus).map((gpu) => gpu.name || "").join(" ");
    const label = names.match(/\b(?:A800|H800)\b/)?.[0] || node;
    return `${label} ${total} 组`;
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
    setProgressCard("groups", p.scope === "full_cohort" ? "Cohort accepted groups" : "Engineering accepted groups", p.accepted_groups, p.expected_groups, p.scope === "full_cohort" ? "冻结完整 cohort 的历史与当前唯一验收记录；不是 task success" : "当前 execution lineage 的组验收；accepted 不等于 task success");
    if (workspace.continuation) {
      const joined = workspace.continuation;
      setProgressCard("groups", "累计验收 · 完整批次", p.accepted_groups, p.expected_groups,
        `历史 ${joined.historical_accepted} 组 + 本次续跑 ${joined.current_queue_accepted} 组，按任务与 seed 去重；accepted 不等于任务成功`);
    }
    if (workspace.execution_progress) {
      const execution = workspace.execution_progress;
      const freshness = execution.state === "current" && !workspace.stale && !workspace.error && !state.connectionError
        ? "当前检查点快照" : execution.state === "unavailable" ? "检查点不可用" : "过期记录，非实时";
      setProgressCard("live", "Condition checkpoints", execution.completed_conditions, execution.expected_conditions,
        `${freshness}；检查点不是 accepted/task success；accepted 条件工件 ${p.accepted_condition_artifacts ?? "未知"}/${p.expected_condition_artifacts ?? "未知"}`);
    } else {
      setProgressCard("live", "Condition artifacts", p.accepted_condition_artifacts, p.expected_condition_artifacts, "当前批次条件工件（含 typed unsupported），不是正式 live rollouts；未知不补零");
    }
    const recorded = workspace.recorded_metrics;
    if (recorded?.state === "current") {
      setProgressCard("unsupported", "Recorded task success", recorded.successes, recorded.eligible_conditions,
        recorded.continuity_complete === false ? recorded.scope_label :
        `已 accepted 组的逐条件任务记录；并非正式评分；历史排除 ${p.historical_excluded ?? "未知"} 组`);
    } else {
      setProgressCard("unsupported", "Historical excluded", p.historical_excluded, null, "独立排除的历史组数，不加入当前批次分子或分母");
      $("unsupported-value").textContent = p.historical_excluded == null ? "未知" : String(p.historical_excluded);
    }
    const rollout = rolloutView(workspace);
    $("quality-label").textContent = "实时闭环仿真";
    quality.textContent = rollout.countLabel;
    quality.classList.add(rollout.available && !rollout.partial ? "good" : "warn");
    $("quality-detail").textContent = rollout.available
      ? `按当前 worker 的新鲜动作进度统计；另有 ${rollout.data.unknown_count ?? 0} 路待确认。每卡可含多个独立 slot。`
      : "等待有效动作进度；调度 running 和 GPU 显存占用不代替闭环计数。";
    const parallel = parallelEvaluationView(workspace);
    if (parallel.applicable) {
      $("quality-label").textContent = "活跃评测组";
      quality.textContent = parallel.available ? `${parallel.count} 组` : "未知";
      quality.className = parallel.available ? "good" : "warn";
      $("quality-detail").textContent = parallel.available
        ? parallel.breakdown || "当前节点无活跃评测组"
        : "等待节点的活跃评测记录";
    }
    $("eta-label").textContent = "Blocked units";
    eta.textContent = p.blocked_units == null ? "未知" : String(p.blocked_units);
    eta.classList.add(p.blocked_units > 0 ? "warn" : "good");
    $("eta-detail").textContent = `Queue ${p.queue_accepted_groups ?? p.accepted_groups ?? "未知"}/${p.queue_planned_groups ?? p.expected_groups ?? "未知"} · ${p.queue_complete ? "队列完成" : "队列未完成"}；${p.scope === "full_cohort" ? `cohort ${p.cohort_complete ? "完成" : "仍有缺口"} · 历史未解决 owner ${p.historical_unresolved ?? "未知"}（不代表 live） · ${Object.entries(p.recovery_blockers || {}).map(([key, count]) => `${key} ${count}`).join(" / ")}；` : ""}formal_results_added=${p.formal_results_added ?? "未知"}，不推断 task success。`;
    if (workspace.continuation) {
      $("eta-detail").textContent = `本次续跑队列 ${p.queue_accepted_groups}/${p.queue_planned_groups}，当前阻塞 ${p.queue_blocked_units ?? "未知"} 组；历史未完成 ${p.historical_unresolved ?? 0} 组，历史阻塞 ${p.historical_blocked_units ?? "未知"} 组，未纳入续跑 ${p.recovery_blockers?.not_in_continuation ?? 0} 组；历史状态不计为正在运行。`;
    }
    return;
  }
  if (p.unit_kind === "reset_prerequisite") {
    const target = p.expected_clean_seeds;
    setProgressCard("groups", "Reset accepted", p.accepted_reset, target, "调度器已验收的完整 reset reference + trajectory；非 Clean success 数");
    setProgressCard("live", "Blocked units", p.blocked_units, target, "调度器已登记的阻塞；下方另列未入账的 worker 失败");
    setProgressCard("unsupported", "Pending units", p.pending_units, target, "最后调度记录中待运行的唯一 task/seed");
    $("quality-label").textContent = "Verified active workers";
    const runtime = runtimeHealth(workspace);
    quality.textContent = runtime ? runtime.counts : workspace.error || p.active_lanes == null ? "未知" : String(p.active_lanes);
    quality.classList.add(state.connectionError ? "bad" : runtime?.warning || p.active_lanes == null ? "warn" : p.active_lanes > 0 ? "good" : "warn");
    const count = (value) => value == null ? "未知" : value;
    $("quality-detail").textContent = `${runtime ? `Workers 遥测${runtime.label}；未知不代表 GPU 空闲。` : ""}实时 PID + execution ID 核验；${count(p.failed_unreconciled)} 失败 / ${count(p.completed_unreconciled)} 完成待验收 / ${count(p.lost_unreconciled)} 进程消失 / ${count(p.launching_unverified)} 启动待 PID。调度分配记录 ${count(p.scheduled_running)} 不作活跃依据。`;
    $("eta-label").textContent = "Formal S5 live";
    eta.textContent = ratio(p.accepted_live, p.expected_live);
    eta.classList.add("warn");
    $("eta-detail").textContent = "当前为 reset prerequisite；前置结果与进程数不计入正式 S5";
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
    setProgressCard("groups", "Clean terminal", completed, expectedClean, "已生成终态 Clean prerequisite");
    setProgressCard("live", "Clean eligible", eligible, expectedClean, "validation_passed 且 score_eligible");
    setProgressCard("unsupported", "Clean success", success, expectedClean, "仅表示 Clean prerequisite 成功");
    $("quality-label").textContent = "Active lanes";
    quality.textContent = runtime ? runtime.counts : activeLanes == null ? "未知" : String(activeLanes);
    quality.classList.add(state.connectionError ? "bad" : runtime?.warning || activeLanes == null ? "warn" : activeLanes > 0 ? "good" : "warn");
    $("quality-detail").textContent = workspace.error
      ? "进度源不可用；错误详情见上方提示。"
      : `${completed}/${expectedClean} terminal · ${workspace.phase || "prerequisite"}${runtime ? ` · Workers 遥测${runtime.label}；未知不代表 GPU 空闲` : ""}`;
    $("eta-label").textContent = "Formal S5 live";
    eta.textContent = expectedFormalLive ? ratio(formalLive, expectedFormalLive) : "未开始";
    eta.classList.add(formalLive > 0 ? "good" : "warn");
    $("eta-detail").textContent = "Clean/reset 前置结果不计入正式 13 条件 S5 指标";
    return;
  }

  setProgressCard("groups", "Accepted seed groups", p.accepted_groups, p.expected_groups, "唯一完整且协议合格的 paired groups");
  setProgressCard("live", "Formal live rollouts", p.accepted_live, p.expected_live, "正式 live cells，不含进程或预热");
  setProgressCard("unsupported", "Typed unsupported", p.accepted_unsupported, p.expected_unsupported, "A1/A2 contract 边界");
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
  $("eta-label").textContent = "预计完成时间";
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
  $("workspace-title").textContent = `${workspace.model}${workspace.campaign_label ? ` · ${workspace.campaign_label}` : ""} · ${isEngineeringWorkspace(workspace) ? "工程批次" : workspace.phase === "clean_reset_prerequisite" ? "Clean / reset 前置" : workspace.phase || "实验状态"}`;
  const sampledAt = workspace.generated_at || workspace.sampled_at;
  const sampled = sampledAt
    ? new Date(sampledAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : "等待首个快照";
  const runtime = runtimeHealth(workspace);
  const progressState = workspace.lifecycle?.terminal_verified ? "已验证终态（保留记录）" : state.connectionError ? "保留上次记录" : workspace.error || workspace.stale || workspace.status === "stale" ? "过期或不可用" : "已同步";
  $("workspace-sync-status").textContent = `进度${progressState} · ${workspace.source || "workspace snapshot"} · ${sampled}${workspace.lifecycle?.terminal_verified ? ` · 终态 ${workspace.lifecycle.outcome} @ ${new Date(workspace.lifecycle.stopped_at_unix * 1000).toLocaleString()} · GPU 新鲜度以实时遥测区为准` : runtime ? ` · Workers 遥测${runtime.label}` : ""}`;
  $("workspace-boundary").textContent = isEngineeringWorkspace(workspace)
    ? `${workspace.campaign_id || workspace.model} · delivery_and_recorded_task_facts：accepted 不等于 task success；${workspace.progress?.scope === "full_cohort" ? "完整 cohort 只读去重展示；immutable queue 不扩大；历史 running 不视作 live" : "历史独立排除，不混算"}；不新增正式结果。源快照 availability：${workspace.source_snapshot?.availability ?? "未知"}。${(workspace.source_snapshot?.historical_sources || []).map(source => `历史 ${source.plan || source.ledger || "source"} @ ${source.captured_at_unix == null ? "未知" : new Date(source.captured_at_unix * 1000).toISOString()} · age ${source.age_s == null ? "未知" : Math.round(source.age_s) + "s"}`).join("；")}`
    : isPrerequisiteWorkspace(workspace)
    ? `${workspace.campaign_id || workspace.model} · 当前仅展示 Clean/reset prerequisite；正式 13 条件 S5 尚未开始。`
    : `${workspace.campaign_id || workspace.model} · ${workspace.historical_campaign
      ? "历史 campaign 的独立快照，不计入新正式 campaign。"
      : workspace.selected_campaign
        ? "仅展示当前 campaign 唯一完整、协议合格的正式结果。"
        : "仅展示该模型唯一完整、协议合格的正式结果。"}`;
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
        : "Clean 尚无合格结果 · SR —"
      : "task success 未知";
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
  $("inflight-progress-title").textContent = execution ? "条件检查点与收尾（未验收）" : "进行中组内条件（未验收）";
  const executionSummary = $("execution-progress-summary");
  executionSummary.hidden = !execution;
  const checkpointState = execution && (state.connectionError || workspace.stale || workspace.error) && execution.state === "current"
    ? "stale" : execution?.state;
  const countLabel = (value) => Number.isInteger(value) && value >= 0 ? String(value) : "未知";
  const observationLabel = (value) => typeof value === "number" && Number.isFinite(value) && value > 0
    ? new Date(value * 1000).toLocaleString() : "未知";
  if (execution) {
    const sampled = observationLabel(execution.observed_at_unix);
    const availability = checkpointState === "current" ? "当前检查点快照"
      : checkpointState === "stale" ? "过期检查点记录（非实时）" : "检查点不可用（未知不补零）";
    const age = typeof execution.age_s === "number" && Number.isFinite(execution.age_s)
      ? `${Math.round(execution.age_s)}s` : "未知";
    const groups = workspace.progress?.queue_planned_groups;
    const finalizing = workspace.progress?.group_states ? workspace.progress.group_states.finalizing ?? 0 : null;
    executionSummary.textContent = `${availability} · 条件检查点 ${countLabel(execution.completed_conditions)}/${countLabel(execution.expected_conditions)} · 完整条件组 ${countLabel(execution.groups_condition_complete)}/${countLabel(groups)} · 收尾中组（Ledger 记录）${countLabel(finalizing)} · 采样 ${sampled} · age ${age}；检查点和完整条件组不等于 accepted 或 task success。${asArray(execution.errors).length ? ` 问题：${execution.errors.join("；")}` : ""}`;
  } else {
    executionSummary.textContent = "";
  }
  const grid = $("inflight-progress-grid");
  grid.replaceChildren();
  if (progressRows.length) {
    const completed = isEngineeringWorkspace(workspace) && progressRows.some((row) => row.terminal_conditions == null)
      ? "未知" : progressRows.reduce((sum, row) => sum + Number(row.terminal_conditions || 0), 0);
    const expected = isEngineeringWorkspace(workspace) && progressRows.some((row) => row.expected_conditions == null)
      ? "未知" : progressRows.reduce((sum, row) => sum + Number(row.expected_conditions ?? (isEngineeringWorkspace(workspace) ? 0 : 13)), 0);
    $("inflight-progress-boundary").textContent = execution
      ? `${progressRows.length} 组检查点记录（当前 task 筛选）；条件终态不是组验收，finalizing 表示 publication/验证/登记仍在收尾。${checkpointState !== "current" ? " 当前检查点不是实时进度。" : ""}`
      : `${progressRows.length} 个 active execution 已写 ${completed}/${expected} 条条件终态；仅表示同一 execution 的组内工件，不计入 accepted 或正式 SR。${workspace.stale ? "当前投影已过期。" : ""}`;
    progressRows.forEach((row) => {
      const item = document.createElement("article");
      const label = document.createElement("strong");
      label.textContent = `${row.task || row.unit_id || "unknown"}${row.seed == null ? "" : ` · seed ${row.seed}`}`;
      const value = document.createElement("span");
      value.textContent = `${row.terminal_conditions ?? (isEngineeringWorkspace(workspace) ? "未知" : 0)}/${row.expected_conditions ?? (isEngineeringWorkspace(workspace) ? "未知" : 13)} 条条件终态`;
      const detail = document.createElement("small");
      const latest = Number(row.latest_terminal_mtime_unix);
      detail.textContent = execution
        ? `${row.current_condition ? `当前条件 ${row.current_condition} · ` : ""}stage ${row.stage || "未知"} · 采样 ${observationLabel(row.observed_at_unix)}${checkpointState !== "current" ? " · 非实时记录" : ""}`
        : Number.isFinite(latest) && latest > 0
        ? `最近工件 ${new Date(latest * 1000).toLocaleString()}`
        : "尚无条件终态";
      item.title = row.attempt_id || row.execution_id || "";
      item.append(label, value, detail);
      grid.append(item);
    });
  } else if (execution) {
    $("inflight-progress-boundary").textContent = "尚无逐组检查点记录；不推断条件数、accepted 或 GPU 状态。";
  }
}

function renderMetricsWorkspace(workspace) {
  if (isEngineeringWorkspace(workspace)) {
    const recorded = workspace.recorded_metrics;
    const available = recorded?.state === "current";
    $("metrics-title").textContent = `${workspace.model} · ${available ? "已记录任务指标" : "工程证据边界"}`;
    $("metrics-eyebrow").textContent = "ENGINEERING BATCH · RECORDED FACTS";
    $("metrics-scope").textContent = available
      ? `仅当前批次 ${recorded.accepted_groups} 个 accepted 完整组，${recorded.recorded_conditions} 条条件记录。${recorded.scope_label || ""}SR 和 Δ Clean 来自同 seed 配对的已记录 outcome；未完成和 unsupported 不进分母，不是独立科学评分。${workspace.lifecycle?.terminal_verified ? " 已验证终态的保留指标，不因结果时间停止更新而失效。" : ""}${workspace.stale || state.connectionError ? " 同步暂不可用，保留历史记录。" : ""}终态分布：${Object.entries(recorded.outcomes || {}).map(([name, count]) => `${name} ${count}`).join(" · ")}。`
      : `任务指标${recorded ? "暂不可读取" : "尚未接入"}；不从 accepted 数推断 task success。${asArray(recorded?.errors).join("；")}`;
    $("matrix").replaceChildren();
    $("metrics-body").replaceChildren();
    $("metrics-table-wrap").hidden = !available;
    $("metrics-empty").hidden = false;
    if (available) {
      const rows = filteredMetrics(workspace);
      renderMatrix(rows);
      renderMetrics(rows);
    }
    $("metrics-empty").textContent = available ? "当前筛选尚无已记录指标。" : "Task success 未知；历史结果独立保留，不混入当前工程批次。";
    return;
  }
  const canShowMetrics = workspace.capabilities.metrics !== false;
  $("metrics-title").textContent = `${workspace.model} · SR 与相对 Clean 下降`;
  $("metrics-eyebrow").textContent = "SELECTED MODEL · PRIMARY EVIDENCE";
  if (!canShowMetrics) {
    const unavailable = workspace.evidence_kind === "unavailable";
    $("metrics-scope").textContent = unavailable
      ? "该模型数据源不可用；结果未知，不代表零结果，不会沿用其他模型的数据。"
      : "当前阶段没有正式故障指标；不会沿用其他模型的数据。";
    $("matrix").replaceChildren();
    $("metrics-body").replaceChildren();
    $("metrics-table-wrap").hidden = true;
    $("metrics-empty").hidden = false;
    $("metrics-empty").textContent = unavailable
      ? `${workspace.model} 正式 S5 结果未知，等待数据源恢复。`
      : `${workspace.model} 正式 S5 尚未开始。`;
    return;
  }
  $("metrics-table-wrap").hidden = false;
  const batches = workspace.batches;
  $("metrics-scope").textContent = state.batch === "all"
    ? workspace.selected_campaign
      ? `${workspace.campaign_label ? `${workspace.campaign_label} · ` : ""}仅累计当前 campaign 内 ${batches.length || 1} 个兼容批次；相同 seed 按 batch 独立计数。`
      : `累计当前模型全部 ${batches.length || 1} 个兼容批次；相同 seed 按 batch 独立计数。`
    : `当前仅查看批次：${batches.find((batch) => (batch.id || batch.batch_id || batch.campaign_id) === state.batch)?.label || state.batch}。`;
  const rows = filteredMetrics(workspace);
  renderMatrix(rows);
  renderMetrics(rows);
  $("metrics-empty").textContent = "当前模型尚无 accepted 正式结果。";
}

function renderHosts(hosts, gpuSync = {}, workspace = activeWorkspace()) {
  const root = $("hosts");
  root.replaceChildren();
  const parallel = parallelEvaluationView(workspace);
  const parallelStatus = $("parallel-evaluation-status");
  if (parallelStatus) {
    parallelStatus.hidden = !parallel.applicable;
    const status = parallel.available
      ? [`当前活跃评测组 ${parallel.count} 组`, parallel.breakdown].filter(Boolean).join(" · ")
      : "当前活跃评测组：未知";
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
  const processSummary = processMeasured.length ? ` · 计算进程占卡 ${compute}/${processMeasured.length}（不代表任务完成）` : "";
  const scope = workspace?.capabilities?.model_scoped_runtime
    ? `${workspace.model} lane 遥测`
    : "共享集群遥测 · 不宣称模型进程归属";
  const interval = Number(gpuSync.refresh_seconds) > 0 ? ` · 每节点目标间隔 ${gpuSync.refresh_seconds}s（失败独立退避）` : "";
  sync.textContent = hosts.length
    ? `${scope} · ${parallel.applicable ? "近期闭环动作" : "实时闭环"} ${rollout.countLabel} · 当前有效 GPU 实测 ${measured}/${allGpus.length}${processSummary}${interval}${hosts.some((host) => freshness.get(host).stale) ? " · 过期/不可用数据不计入当前统计" : ""}${failedHosts.length ? ` · 探测失败：${failedHosts.map((host) => host.id || host.host).join("、")}` : ""}${otherErrors.length ? ` · 其他异常：${otherErrors.map(([host]) => host).join("、")}` : ""}`
    : errors.length ? `GPU 探测失败：${errors.map(([host]) => host).join("、")}`
      : gpuSync.refreshing ? "正在获取实时 GPU 遥测…" : "尚无实时 GPU 遥测";
  hosts.forEach((host) => {
    const { age, stale } = freshness.get(host);
    const article = document.createElement("article");
    article.className = "host";
    const header = document.createElement("header");
    const name = document.createElement("strong");
    name.textContent = host.host || host.source || "unknown host";
    const sampled = document.createElement("span");
    sampled.textContent = host.sampled_at
      ? `${stale ? "上次有效采样（已过期）" : "采样"} ${host.sampled_at} · ${age === null || age < 0 ? "时间未知" : `${Math.floor(age)}s 前`}`
      : "采样时间未知";
    header.append(name, sampled);
    if (stale) {
      const warning = document.createElement("p");
      warning.className = "host-warning";
      warning.textContent = "当前 GPU 状态未知；下方保留值仅代表上次有效采样，无值显示为占位，不能据此判断当前 GPU 空闲或占用。";
      if (host.error) warning.textContent += ` 最近错误：${host.error}`;
      if (host.error && host.next_attempt_at) {
        const retryAt = Date.parse(host.next_attempt_at);
        if (Number.isFinite(retryAt)) {
          warning.textContent += retryAt > Date.now()
            ? `；下次独立重试：${new Date(retryAt).toLocaleTimeString()}`
            : "；正在等待本节点下一次采集结果";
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
        `${node.node} · 闭环 ${rollout.available && node.active_count != null ? node.active_count : "未知"} 路`
        + ` · 初始化 ${node.initializing_count ?? "未知"} · reset ${node.resetting_count ?? "未知"}`
        + ` · 收尾 ${node.finalizing_count ?? "未知"} · 待确认 ${node.unknown_count ?? "未知"}`
      ).join("；");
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
      title.textContent = `GPU ${gpu.index}${hasMeasurement && stale ? " · 历史值（stale）" : ""}`;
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
        processes.textContent = `${stale ? "上次采样：" : ""}计算进程 ${gpu.compute_process_count} · 图形进程 ${gpu.graphics_process_count ?? "未知"}`;
        processes.title = gpu.uuid || "GPU UUID 未记录";
        item.append(processes);
      }
      if (gpu.assignment_state) {
        const assignment = document.createElement("small");
        const reasons = {
          reserved_for_other_user: "其他用户保留",
          telemetry_unavailable: "遥测不可用",
          occupied_by_existing_process: "已有计算进程",
          runnable_work_waiting: "有可运行任务，等待补位",
          completed: "已完成",
          no_compatible_ready_work: "暂无就绪任务，检查模型阻塞项",
        };
        assignment.textContent = stale && !gpu.lease
          ? "当前占用未知"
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
        liveCount.textContent = `闭环 ${!rollout.available || !nodeKnown ? "未知" : `${unknownLoops ? "已确认 " : ""}${closedLoops}`} 路`;
        item.append(liveCount);
      }
      slots.forEach((slot) => {
        const detail = document.createElement("small");
        const unavailable = stale || slot.stale || workspace?.stale || workspace?.historical_campaign;
        const activity = !rollout.available || slot.rollout_active == null
          ? ["assigned", "launching"].includes(slot.execution_state) ? "已领取，待运行确认" : "闭环状态待确认"
          : rolloutStatusLabel(slot.rollout_status);
        const finalizing = slot.execution_state === "finalizing" && slot.active === false && !unavailable;
        const progressAge = Number.isFinite(slot.rollout_progress_age_s)
          ? ` · 动作进度 ${Math.floor(slot.rollout_progress_age_s)}s 前` : "";
        detail.textContent = `${finalizing ? "工件收尾 · 原 " : ""}slot ${slot.slot ?? "未知"} · ${slot.task || "未知任务"} · seed ${slot.seed ?? "未知"} · ${slot.rollout_condition || slot.last_stage || "未知阶段"} · ${activity}${progressAge}`;
        detail.title = `${slot.attempt_id || "未知 attempt"} · ${slot.lane_key || "未知 lane"} · sequence ${slot.rollout_sequence ?? "未知"}；闭环按当前 worker 的新鲜动作进度计数，任务领取和显存占用不计入。`;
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
    active: "闭环运行中", rollout: "闭环运行中",
    initializing: "初始化中", resetting: "reset 中",
    finalizing: "工件收尾", inactive: "已停止", stopped: "已停止",
    unknown: "待确认", stale: "进度过期",
  }[status] || status || "待确认";
}

function rolloutView(workspace) {
  const data = workspace?.rollout_activity;
  const available = Boolean(data && !state.connectionError && !workspace.historical_campaign
    && !workspace.stale && !workspace.error && ["current", "partial"].includes(data.state));
  const partial = available && data.state === "partial";
  const countLabel = available && data.active_count != null
    ? `${partial ? "已确认 " : ""}${data.active_count} 路` : "未知";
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
  $("rollout-title").textContent = isVtla ? "近期闭环动作" : "正在跑的闭环仿真";
  $("rollout-count").textContent = view.countLabel;
  $("rollout-count").className = view.available && !view.partial ? "good" : "warn";
  const nodes = asArray(data?.per_node).map((node) => {
    const host = asArray(workspace.hosts).find((host) =>
      asArray(node.gpu_uuids).some((uuid) => asArray(host.gpus).some((gpu) => gpu.uuid === uuid)));
    const label = node.node === "unreported_current_claims" ? "缺少节点进度的任务" : host?.host || node.node;
    return `${label}：${view.available && node.active_count != null ? `${node.active_count} 路${isVtla ? "近期动作已确认" : "闭环"}` : "状态未知"}`
      + (node.unknown_count ? `，${node.unknown_count} 路待确认` : "");
  });
  $("rollout-nodes").textContent = nodes.join(" · ") || "等待节点动作进度";
  $("rollout-stages").textContent = view.available
    ? `初始化 ${data.initializing_count ?? 0} · reset ${data.resetting_count ?? 0} · 工件收尾 ${data.finalizing_count ?? 0} · 待确认 ${data.unknown_count ?? 0}`
    : "实时数据不可用；缓存记录不计为当前运行。";
  const age = data?.source_age_seconds;
  $("rollout-freshness").textContent = `页面每 ${STATUS_POLL_MS / 1000}s 刷新`
    + (data?.refresh_seconds ? ` · 动作状态采集目标间隔 ${data.refresh_seconds}s` : "")
    + (Number.isFinite(age) ? ` · 状态快照 ${Math.floor(age)}s 前` : "")
    + `。仅统计新鲜动作进度；初始化、reset、工件收尾不计入闭环。`;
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
      { value: "all", label: `All batches · ${workspace.selected_campaign ? "当前 campaign" : "累计"}${batches.length ? ` (${batches.length})` : ""}` },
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
  $("campaign-id").textContent = `${workspace.model} · ${workspace.campaign_label ? `${workspace.campaign_label} · ` : ""}${workspace.campaign_id || "campaign pending"}${batches.length > 1 ? ` · ${workspace.selected_campaign ? "当前 campaign" : "累计"} ${batches.length} 批次` : ""}`;
  const status = ["error", "stale"].includes(workspace.status)
    ? workspace.manifest_status || "unknown" : workspace.status || workspace.manifest_status || "unknown";
  const runtime = runtimeHealth(workspace);
  const experimentLabel = workspace.status === "blocked" && !workspace.stale && !workspace.error
    && !workspace.historical_campaign && asArray(workspace.runtime_slots).some((slot) => slot.active === true && !slot.stale)
    ? "运行中 · 存在阻塞组" : String(status).toUpperCase();
  const progressState = workspace.lifecycle?.terminal_verified ? "已验证终态（非实时遥测）" : state.connectionError ? "保留上次记录" : workspace.error || workspace.stale || workspace.status === "stale" ? workspace.historical_campaign ? "历史旧快照" : "STALE" : "已同步";
  $("manifest-status").textContent = `${state.connectionError ? "页面 DISCONNECTED" : "页面已连接"} · 进度${progressState} · 实验 ${experimentLabel}${runtime ? ` · Workers ${runtime.label}` : ""}`;
  const generatedAt = workspace.source === "act_scheduler_state_v2"
    ? workspace.generated_at
    : workspace.generated_at || (workspace.selected_campaign ? null : state.snapshot?.generated_at);
  const checkedAt = state.lastStatusCheckAt
    ? ` · 最近成功读取 ${state.lastStatusCheckAt.toLocaleString()}` : "";
  const sampleMs = Date.parse(generatedAt);
  const sampleAge = Date.now() - sampleMs;
  const mirrorAge = workspace.rollout_activity?.source_age_seconds;
  const freshnessLabel = workspace.integration_id === "n0_vtla"
    && Number.isFinite(mirrorAge) && mirrorAge >= 0
    ? `镜像同步 ${Math.round(mirrorAge)} 秒前`
    : sampleAge < 0 ? "采样时间超前，请检查时钟" : `${Math.round(sampleAge / 1000)} 秒前`;
  $("updated-at").textContent = Number.isFinite(sampleMs)
    ? `${workspace.lifecycle?.terminal_verified ? "终态记录" : "采样"} ${new Date(sampleMs).toLocaleString()} · ${freshnessLabel}${checkedAt} · 页面每 ${STATUS_POLL_MS / 1000} 秒刷新${workspace.scheduler_updated_at ? ` · 调度记录 ${new Date(workspace.scheduler_updated_at).toLocaleString()}` : ""}`
    : `${generatedAt ? "采样时间无效" : "尚无快照"}${checkedAt} · 页面每 ${STATUS_POLL_MS / 1000} 秒刷新`;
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
  if (runtime?.warning) messages.push(`Workers 遥测${runtime.label}：${runtime.errors.join("；") || runtime.counts}。未知不代表 GPU 空闲，也不改变已读取的实验进度。`);
  if (workspace.stale && !state.connectionError) messages.unshift(workspace.historical_campaign
    ? "历史 campaign 旧快照：仅供查阅，不能计入新正式 campaign 的 accepted 结果。"
    : "STALE：存在未更新或不可用的数据；保留最后有效记录，不代表实验正在推进。");
  if (upstreamStale) messages.unshift("主监控上游暂不可用；正式进度来自独立调度投影，GPU 状态以各主机实测为准。");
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
  for (const row of rows) counts.set(row.label || "诊断未知", (counts.get(row.label || "诊断未知") || 0) + 1);
  const locallyExplained = diagnostic.local_sidecar_path && !diagnostic.local_sidecar_error
    && allRows.length > 0 && allRows.every((row) => row.source === "attempt_sidecar" && row.category && row.category !== "unknown");
  $("failure-diagnostics-summary").textContent = `${rows.length} 组 · ${[...counts].map(([label, count]) => `${label} ${count}`).join(" / ")}${locallyExplained ? " · 已用本地绑定证据补充" : diagnostic.sidecar_error || diagnostic.local_sidecar_error ? " · 存在不可用的诊断文件，未匹配项保留未知" : ""}`;
  $("failure-diagnostics-summary").title = [diagnostic.sidecar_error, diagnostic.local_sidecar_error].filter(Boolean).join("；");
  $("failure-diagnostics-body").replaceChildren(...rows.map((row) => {
    const tr = document.createElement("tr");
    const categoryLabels = {
      no_contact_phase: "未记录 contact phase",
      insufficient_local_optical_response: "局部光学响应见证不足",
      no_above_knee_response: "缺少 above-knee 响应见证",
    };
    const conditionText = asArray(row.conditions).map((condition) => [
      `${condition.condition || "未知条件"}: ${condition.label || categoryLabels[condition.category] || "未分类"}`,
      asArray(condition.validation_codes).join(" / ") || "无分类码",
      asArray(condition.evidence_categories).map((category) => categoryLabels[category] || category).join(" / "),
      Number.isInteger(condition.contact_phase_samples) ? `contact phase 样本 ${condition.contact_phase_samples}` : "",
      asArray(condition.missing_evidence).length ? `缺少证据：${asArray(condition.missing_evidence).join(" / ")}` : "",
      condition.reason || "",
    ].filter(Boolean).join(" · ")).join("；");
    const evidence = row.evidence && typeof row.evidence === "object" ? JSON.stringify(row.evidence) : "";
    const physicalEvidence = [row.evidence || {}, ...asArray(row.conditions)];
    const noiseRelated = [row, ...asArray(row.conditions)].some((item) =>
      Object.hasOwn(categoryLabels, item.category) || item.category === "noise_prerequisite_missing"
      || asArray(item.validation_codes).some((code) => ["NO_CONTACT_SAMPLE", "NO_LOCAL_CONTACT_RESPONSE", "NO_ABOVE_KNEE_SAMPLE"].includes(code)));
    const physicalCaveat = noiseRelated
      && physicalEvidence.some((item) => item.physical_attribution_confirmed === false)
      && !physicalEvidence.some((item) => item.physical_attribution_confirmed === true)
      ? " · 物理归因未证实；NO_CONTACT_SAMPLE 本身不证明真实物理未接触" : "";
    const execution = row.execution_evidence || {};
    const sensor = row.sensor_input_evidence || {};
    const executionStatus = {complete: "执行完整", incomplete: "执行未完整", unknown: "执行完整性未知"};
    const executionText = [
      executionStatus[execution.status] || "执行完整性未知",
      Number.isInteger(execution.completed_conditions) && Number.isInteger(execution.expected_conditions)
        ? `条件 ${execution.completed_conditions}/${execution.expected_conditions}` : "",
      execution.published === true ? "工件已 published" : execution.published === false ? "工件尚未 published" : "发布证据未知",
      execution.reason || "",
    ].filter(Boolean).join(" · ");
    const sensorText = [
      sensor.label || "sensor 输入证据未知",
      sensor.scope === "failed_conditions" ? "范围：仅失败条件" : "证据范围未注明",
      asArray(sensor.conditions).join(" / "),
      sensor.reason || "尚无当前 attempt 的输入诊断",
      sensor.freshness === "unknown" || !sensor.freshness
        ? "帧 freshness 未确定；RGB 静态本身不能证明 stale"
        : `帧 freshness：${sensor.freshness}`,
    ].filter(Boolean).join(" · ");
    const cells = [
      `${row.task} / ${row.seed} / ${row.attempt_id || "未知 attempt"}`,
      `${row.failure_code || "未记录 code"}: ${row.failure_message || row.state || "未知"}`,
      executionText,
      sensorText,
      `${row.label || categoryLabels[row.category] || "诊断未知"} · ${row.reason || ""}${physicalCaveat} · 来源 ${row.source || "unknown"}`,
      [conditionText, evidence && evidence !== "{}" ? evidence : ""].filter(Boolean).join("；") || "尚无条件诊断证据",
      `${row.recovery_blocker || row.state || "未知"} · 重试需授权`,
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
    banner.textContent = "状态接口未提供任何可展示的 model workspace。";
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
  refreshButton.textContent = "刷新中…";
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), STATUS_TIMEOUT_MS);
  let previousState = null;
  try {
    const response = await fetch("/api/status", { cache: "no-store", signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const snapshot = await response.json();
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)
        || (!asArray(snapshot.model_workspaces).length && !snapshot.progress && !snapshot.campaign_id)) {
      throw new Error("状态响应不含有效的 workspace 或 campaign");
    }
    previousState = { ...state };
    state.connectionError = null;
    state.lastStatusCheckAt = new Date();
    render(snapshot);
  } catch (error) {
    // Keep the last successfully rendered data and its original source timestamps.
    if (previousState) Object.assign(state, previousState);
    state.connectionError = error.name === "AbortError"
      ? "看板连接超时（45 秒）；保留最后有效记录"
      : `看板读取失败：${error.message}；保留最后有效记录`;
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
    refreshButton.textContent = "立即刷新";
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
