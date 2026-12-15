"use strict";

// Read-only view of immutable, campaign-bound observation previews. Never runs noise.
window.InputPreview = (() => {
  const el = (name) => document.getElementById(`input-preview-${name}`);
  let campaign = null, model = null, catalog = null, sample = null, selected = null;
  let generation = 0, lastRead = 0, pending = false, timer = null, sampleBase = null;
  let indexBase = null, version = null;
  let guide = null, guideRead = null;
  let anchorPending = location.hash === "#fault-panel";
  const text = (value) => value == null ? "未知" : String(value);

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
    el("play").textContent = "播放离散样本";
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
    if (typeof path !== "string" || !path || path.includes("\\")) throw Error("无效预览路径");
    const url = new URL(path, base);
    if (url.origin !== location.origin || !url.pathname.startsWith(indexBase.pathname)) {
      throw Error("预览不能引用其他 campaign 或远程资源");
    }
    return url;
  }

  async function read(url) {
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw Error(response.status === 404 ? "当前批次预览尚未导出" : `预览读取失败 HTTP ${response.status}`);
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
    el("status").textContent = `${catalog.samples.length} / ${catalog.expected_samples ?? "?"} 条条件样例 · 本任务 seed ${selected.seed} · 索引更新 ${catalog.generated_at}。固定离散抽样，非完整视频、非实时流；不代表所有 seeds 已检查。${catalog.errors?.length ? ` ${catalog.errors.length} 条导出错误，未成功项不展示。` : ""}`;
  }

  async function loadSample() {
    const mine = ++generation; stop(); clearImages(); sample = null;
    const row = catalog?.samples.find((item) => item.task === el("task").value && item.condition === el("condition").value);
    selected = row;
    if (!row) return;
    el("status").textContent = `正在读取 ${row.task} / ${row.condition} / seed ${row.seed}…`;
    try {
      const url = asset(row.sample_path, indexBase);
      const data = await read(url);
      if (mine !== generation) return;
      if (data.schema !== "robotactile.observation-preview.v1" || !data.frames?.length
          || data.binding_sha256 !== row.binding_sha256 || data.condition !== row.condition) {
        throw Error("预览工件与当前 attempt / condition 不匹配");
      }
      const expectedManifest = row.fault_timing?.manifest_sha256;
      const observedManifest = data.source?.binding?.["episode.manifest_sha256"];
      if (expectedManifest && observedManifest && expectedManifest !== observedManifest) {
        throw Error("预览与冻结 manifest 不匹配");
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
      if (mine === generation) { clearImages(); el("status").textContent = `${error.message}；不会沿用旧图片。`; }
    }
  }

  function image(key, sensor, missing) {
    const img = el(key);
    img.removeAttribute("src"); img.hidden = true;
    el(`${key}-note`).textContent = sensor?.image ? `${text(sensor.dtype)} · ${text(sensor.shape?.join("×"))}` : missing;
    if (sensor?.image) {
      const url = asset(sensor.image, sampleBase);
      img.onload = () => { if (img.src === url.href) img.hidden = false; };
      img.onerror = () => { if (img.src === url.href) { img.hidden = true; el(`${key}-note`).textContent = "图像工件不可读取，状态未知"; } };
      img.src = url;
    }
  }

  function renderFrame() {
    if (!sample) return;
    const frame = sample.frames[Number(el("frame").value)], side = el("sensor").value;
    el("index").textContent = text(frame.index);
    const faults = activeFaults(frame);
    el("phase").textContent = faults.length
      ? `本帧激活记录：${faults.join(", ")}。默认定位首个有激活记录的 infer 样本；无则首个激活样本，不按视觉强度筛选。`
      : "本帧没有 fault 激活记录（例如注入前或 Clean）；可拖动时间轴查看其他样本。";
    el("usage").textContent = frame.usage === "infer"
      ? `已记录 policy.infer 调用 · query ${text(frame.query_indices?.join(", "))}；不等于服务端 tensor 捕获。`
      : "delivery 记录；本帧无直接 infer 收据，不能据此推断是否参与后续 commit / 历史窗口。";
    const clean = frame.clean?.sensors?.[side], delivered = frame.delivered?.sensors?.[side];
    const timing = selected.fault_timing;
    let timingText = "冻结 manifest 时序未导出：onset / ramp 未知，不从名称推断。";
    if (timing) {
      if (!timing.operator_id) timingText = "Clean：无故障注入。";
      else {
        const enabled = frame.index >= timing.start_index && frame.index < timing.stop_index;
        timingText = `冻结 manifest：onset index ${timing.start_index} · 窗口 [${timing.start_index}, ${timing.stop_index}) · 本帧${enabled ? "处于启用窗口" : "不在启用窗口"}。`;
        if (timing.rise_duration_frames != null) timingText += timing.rise_duration_frames === 1
          ? " F1 首帧即目标强度，无渐变。" : ` F1 ${timing.rise_duration_frames} 帧 ramp。`;
        if (timing.hold_duration_frames != null) timingText += ` T2 冻结 ${timing.hold_duration_frames} 帧，之后恢复当前帧。`;
        if (timing.startup_policy === "hold_first") timingText += " 缺历史时使用首帧 hold_first，不生成负索引或虚构历史。";
        if (timing.contact_gated) timingText += " 仍保留接触门控；启用不等于非接触帧必然改变。";
      }
    }
    el("timing").textContent = timingText;
    let effect = "像素效果未知：缺少可比较的 payload hash。";
    if (clean?.present === true && delivered?.present === false) effect = "实际输入变化：payload 已移除，非黑图。";
    else if (clean?.sha256 && delivered?.sha256) effect = clean.sha256 === delivered.sha256
      ? "实际像素未变化；启用记录不保证每帧像素不同（例如 temporal 首帧、接触门控）。"
      : "实际像素已变化：raw 与 delivered payload hash 不同。";
    el("effect").textContent = effect;
    const reconstructed = frame.model_input?.status === "deterministic_reconstruction";
    image("clean", clean, "原始帧未留存");
    image("delivered", delivered, delivered?.present === false ? "真实 delivery：payload 缺失（不是黑图）" : "delivery 图片未留存");
    image("model", reconstructed ? frame.model_input?.sensors?.[side] : null, "本批次未采集 encoder tensor；不以重建图替代");
    const diff = frame.difference?.sensors?.[side];
    image("difference", diff, "缺失帧或无兼容像素差值；不将缺失视作黑图");
    if (diff?.image) el("difference-note").textContent = `MAE ${Number(diff.mae).toFixed(3)} / 255 · 差值显示 ×4`;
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
      "Model input evidence": reconstructed ? "deterministic_reconstruction / 非服务端捕获" : "unavailable",
      "Server conditioning tensor": "未采集，未知",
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
          || data.workspace_id !== model || !Array.isArray(data.samples)) throw Error("预览目录 campaign / model 不匹配");
      const nextVersion = JSON.stringify(data.samples);
      catalog = data;
      if (nextVersion !== version) {
        version = nextVersion;
        const tasks = [...new Set(data.samples.map((row) => row.task))];
        options(el("task"), tasks, (task) => `${task} · seed ${data.samples.find((r) => r.task === task).seed}`, el("task").value);
        conditionOptions();
        if (!tasks.length) el("status").textContent = "当前批次尚无已导出的真实 observation 样例。";
      } else if (sample && selected) summaryStatus();
    } catch (error) {
      if (campaign === current) el("status").textContent = `${error.message}${sample ? "；保留上次已验证工件，不表示实时更新。" : "；无可展示的当前批次证据。"}`;
    } finally { pending = false; }
  }

  function setWorkspace(workspace) {
    const next = workspace?.campaign_id || null;
    document.getElementById("input-preview").hidden = !workspace;
    if (next !== campaign || workspace?.id !== model) {
      ++generation; stop(); clearImages(); catalog = sample = selected = version = null;
      campaign = next; model = workspace?.id; lastRead = 0;
      el("task").replaceChildren(); el("condition").replaceChildren();
      el("status").textContent = "正在读取当前 campaign 的真实输入预览…";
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
    el("play").textContent = "暂停";
    timer = setInterval(() => {
      el("frame").value = (Number(el("frame").value) + 1) % sample.frames.length; renderFrame();
    }, 1000);
  });
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
  return { setWorkspace };
})();
