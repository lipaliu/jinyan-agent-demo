import { findSubmission, forgetSubmission, retainSubmission } from './submission-recovery.js';

const byId = (id) => document.getElementById(id);
const activeStates = new Set(['queued', 'preparing', 'submitting', 'provider_queued', 'running', 'downloading']);

class ApiError extends Error {
  constructor(message, status, requestId = null) {
    super(message);
    this.status = status;
    this.requestId = requestId;
  }
}

export async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError('无法连接本地金颜后端，请刷新页面重试。', 0);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const ident = response.headers.get('X-Request-Id');
    const label = data?.error || '后端响应异常，暂时无法核对结果。';
    throw new ApiError(ident ? label + '（请求 ' + ident + '）' : label, response.ok ? 0 : response.status, ident);
  }
  return data;
}

export async function recoverSubmission(payload) {
  try {
    return await api('/api/jobs/receipts/' + encodeURIComponent(payload.request_id));
  } catch (error) {
    if (error.status === 404) return null;
    throw error;
  }
}

export async function upload(file, kind) {
  const data = new FormData();
  data.append('kind', kind);
  data.append('file', file);
  const asset = await api('/api/assets', { method: 'POST', body: data });
  return { upload_id: asset.id };
}

export async function fetchAtlasImage(url, signal) {
  const timeout = AbortSignal.timeout(20000);
  const response = await fetch(url, { signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
  if (!response.ok) throw new Error('原图暂时无法读取，请重试。');
  const blob = await response.blob();
  if (!blob.size || blob.size > 8 * 1024 * 1024 || !/^image\/(png|jpeg|webp)$/.test(blob.type)) {
    throw new Error('原图格式或大小超出了参考图限制。');
  }
  return new File([blob], new URL(url).pathname.split('/').at(-1), { type: blob.type });
}

async function preparePoseImage(reference, label) {
  if (!reference || reference.file) return reference?.file;
  try {
    return await fetchAtlasImage(reference.full);
  } catch (error) {
    const reason = error instanceof TypeError || error.name === 'TimeoutError' ? '原图加载失败，请检查网络后重试。' : error.message;
    throw new Error(label + '：' + reason);
  }
}

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

const videoFields = {
  model: 'modelSelect', duration: 'durationSelect', resolution: 'resolutionSelect', ratio: 'ratioSelect',
};

export const resolutionLabel = value => value === '4k' ? '4K' : value;
export const ratioLabel = value => value === 'adaptive' ? '自动适配' : value;

export function fillOptions(control, options, selected, label = value => value) {
  control.replaceChildren(...options.map(value => new Option(label(value), value)));
  if (options.some(value => String(value) === String(selected))) control.value = selected;
}

export function fillDurations(control, range, selected) {
  const { min, max } = range;
  const seconds = Math.min(max, Math.max(min, Number(selected) || 10));
  fillOptions(control, Array.from({ length: max - min + 1 }, (_, i) => min + i), seconds, value => value + ' 秒');
}

export function readVideoOptions() {
  return Object.fromEntries(Object.entries(videoFields).map(([name, id]) => {
    const value = byId(id).value;
    return [name, name === 'duration' ? Number(value) : value];
  }));
}

export function applyVideoOptions(config, selected = readVideoOptions()) {
  if (!config?.video_options) return;
  const { durations, resolutions, ratios } = config.video_options;
  const model = config.models.includes(selected.model) ? selected.model : config.default_model;
  byId('modelSelect').value = model;
  fillDurations(byId('durationSelect'), durations[model], selected.duration || config.default_duration);
  fillOptions(byId('resolutionSelect'), resolutions,
    resolutions.includes(selected.resolution) ? selected.resolution : config.default_resolution, resolutionLabel);
  fillOptions(byId('ratioSelect'), ratios, ratios.includes(selected.ratio) ? selected.ratio : config.default_ratio, ratioLabel);
}

export function videoOptionsLabel({ duration, resolution, ratio }) {
  return [duration == null ? '' : duration + ' 秒', resolutionLabel(resolution), ratioLabel(ratio)].filter(Boolean).join(' · ');
}

export function addPreviewError(video, host) {
  const hint = el('p', 'field-hint', '当前无法预览成片，可下载原 MP4 播放。');
  hint.hidden = true;
  hint.role = 'status';
  host.append(hint);
  video.addEventListener('error', () => { hint.hidden = false; });
  video.addEventListener('loadedmetadata', () => { hint.hidden = true; });
}

function timing(job) {
  if (job.group !== 'active') return new Date(job.updated_at * 1000).toLocaleString('zh-CN', { hour12: false });
  const minutes = Math.floor(Math.max(0, Date.now() / 1000 - job.created_at) / 60);
  return minutes < 1 ? '提交不足 1 分钟' : '已提交 ' + minutes + ' 分钟';
}

function jobElement(job, onAction, canReconcile) {
  const item = el('article', 'run-item');
  const header = el('div', 'run-heading');
  header.append(
    el('strong', '', job.title),
    el('span', 'field-hint', [job.white_model ? 'RunningHub 白模' : job.model.replace('seedance-', 'Seedance '),
      videoOptionsLabel(job)].filter(Boolean).join(' · ')),
    el('span', 'job-status status-' + job.group, job.label + (job.progress == null ? '' : ' · ' + job.progress + '%'))
  );
  item.append(header);
  item.append(el('p', 'field-hint job-timing', timing(job)));
  if (job.points != null) {
    const states = { pending: job.points_account_type === 'internal' ? '待记账' : '已预留',
      settled: job.points_account_type === 'internal' ? '已记账' : '已扣除', released: '已释放' };
    item.append(el('p', 'field-hint', (states[job.points_state] || '任务积分') + ' ' + job.points + ' 积分'));
  }
  if (job.progress != null) {
    const bar = el('progress', 'run-progress');
    bar.max = 100;
    bar.value = job.progress;
    bar.setAttribute('aria-label', '生成进度');
    item.append(bar);
  }
  const detail = el('details', 'job-details');
  detail.append(el('summary', '', '任务详情'));
  if (job.error) detail.append(el('p', 'field-hint warn', job.error));
  const taskInfo = el('div', 'run-actions');
  const stamp = new Date(job.created_at * 1000).toLocaleString('zh-CN', { hour12: false });
  taskInfo.append(el('time', 'field-hint', stamp));
  const taskId = job.task_id || job.id;
  const relay = job.provider === 'toapis';
  taskInfo.append(el('small', 'field-hint', (job.task_id ? (job.white_model ? 'RunningHub 单号 ' : relay ? 'ToAPIs 单号 ' : '方舟单号 ') : '本地单号 ') + taskId));
  const copy = el('button', 'link-btn', '复制单号');
  copy.type = 'button';
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(taskId);
      copy.textContent = '已复制';
    } catch {
      copy.textContent = '请手动复制单号';
    }
  });
  taskInfo.append(copy);
  detail.append(taskInfo);
  const feedback = el('a', 'link-btn', '反馈此任务');
  feedback.href = '/account?job_id=' + encodeURIComponent(job.id) + '#account-feedback';
  detail.append(feedback);

  const action = {
    queued: ['cancel', '取消未提交任务'],
    query_failed: ['resume', '恢复查询'],
    archive_failed: ['resume', '重新归档'],
    submit_unknown: canReconcile && !job.white_model ? ['reconcile', relay ? '按原请求核对' : '关联方舟单号'] : null,
  }[job.state];
  if (job.state === 'submit_unknown' && !canReconcile) {
    const link = el('a', 'link-btn', '联系管理员核对');
    link.href = feedback.href;
    item.append(link);
  }
  if (action) {
    const form = el('form', 'run-actions');
    const input = action[0] === 'reconcile' && !relay ? el('input', 'input') : null;
    if (input) {
      input.required = true;
      input.maxLength = 124;
      input.placeholder = 'cgt-…';
      input.setAttribute('aria-label', '方舟任务单号');
      form.append(input);
    }
    const button = el('button', 'btn-secondary', action[1]);
    button.type = 'submit';
    const outcome = el('span', 'field-hint warn action-outcome');
    outcome.setAttribute('role', 'status');
    form.append(button, outcome);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      button.disabled = true;
      outcome.textContent = '';
      try {
        await onAction(job.id, action[0], input?.value.trim());
      } catch (error) {
        outcome.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    item.append(form);
  }

  if (job.video_url) {
    const actions = el('div', 'run-actions');
    const preview = el('details', 'run-preview');
    preview.append(el('summary', 'link-btn', '预览成片'));
    const video = el('video');
    video.preload = 'none';
    video.controls = true;
    video.playsInline = true;
    video.src = job.video_url;
    preview.append(video);
    addPreviewError(video, preview);
    const link = el('a', 'link-btn', '下载 MP4');
    link.href = job.download_url;
    actions.append(preview, link);
    if (job.white_model) {
      const use = el('button', 'btn-secondary', '用作参考视频');
      use.type = 'button';
      use.addEventListener('click', () => window.dispatchEvent(new CustomEvent('white-model-reference', { detail: job })));
      actions.append(use);
    }
    item.append(actions);
  }
  item.append(detail);
  return item;
}

export function mountGeneration(readForm, { hasVideo, onConfig, onReady }) {
  let config = null;
  let busy = false;
  let pending = null;
  let pendingKey = 'jinyan-pending-job';
  let storageScope = 'local-demo';
  let defaultsApplied = false;
  let canReconcile = false;
  let sessionReady = false;
  let formReady = false;
  let focusedJob = null;
  let priceQuote = null;
  let quoteRequest = 0;

  function readPending() {
    try {
      pending = JSON.parse(sessionStorage.getItem(pendingKey));
    } catch {
      // A blocked session store still permits in-page retries.
    }
    pending ||= findSubmission(pendingKey);
  }

  function savePending(value) {
    if (value) retainSubmission(pendingKey, value);
    else forgetSubmission(pendingKey, pending?.request_id);
    pending = value;
    try {
      if (value) sessionStorage.setItem(pendingKey, JSON.stringify(value));
      else sessionStorage.removeItem(pendingKey);
    } catch {
      // Keep retrying with the in-memory request if storage is unavailable.
    }
  }
  let refreshing = false;
  let historyVersion = 0;
  let cursor = null;
  let historyExpanded = false;
  let searchTimer;
  const visibleJobs = new Map();
  const button = byId('submitBtn');
  const strip = byId('runsStrip');
  const historyMore = byId('historyMore');
  const historyFilter = byId('historyFilter');
  const historySearch = byId('historySearch');
  const historyMessage = byId('historyMessage');
  const recentJobLink = byId('recentJobLink');
  const feedbackLink = byId('generationFeedback');
  const message = byId('generationMessage');
  const keyForm = byId('arkKeyForm');
  const keyInput = byId('arkKeyInput');
  const tosForm = byId('tosForm');
  const tosMessage = byId('tosMessage');
  const quoteBanner = byId('pointsQuote');

  function quoteKey({ model, duration, resolution, ratio } = readVideoOptions()) {
    return [model, duration, resolution, ratio].join('|');
  }

  function showOutputHint() {
    const { model, resolution } = readVideoOptions();
    const hint = byId('outputHint');
    if (!config?.video_options?.durations[model]) return;
    const codecHint = resolution === '4k' || model === 'seedance-2.5' && resolution === '1080p';
    hint.hidden = !codecHint;
    hint.textContent = codecHint ? '高清成片可能采用 HEVC 编码。预览失败时可下载原文件。' : '';
  }

  async function refreshQuote() {
    if (!config?.managed) return;
    const attempt = ++quoteRequest;
    const selection = readVideoOptions();
    const key = quoteKey(selection);
    try {
      const quote = await api('/api/account/points-quote?' + new URLSearchParams(selection));
      if (attempt !== quoteRequest || quoteKey() !== key) return;
      priceQuote = { ...quote, key };
      quoteBanner.hidden = false;
      if (!quote.allowed) {
        quoteBanner.textContent = quote.blocked_reason;
      } else if (quote.enabled) {
        quoteBanner.textContent = quote.account_type === 'internal' ? '内部用量 · ' + quote.points + ' 积分'
          : '预计 ' + quote.points + ' 积分 · 可用 ' + quote.available + ' 积分';
      } else {
        quoteBanner.textContent = '内部账号 · 积分规则未启用';
      }
    } catch (error) {
      if (attempt !== quoteRequest) return;
      priceQuote = null;
      quoteBanner.hidden = false;
      quoteBanner.textContent = error.message;
    }
  }

  function showConfig() {
    const relay = config.generation_provider === 'toapis';
    document.documentElement.dataset.videoProvider = config.generation_provider;
    keyForm.hidden = relay || config.managed || config.generation_ready;
    tosForm.hidden = relay || config.managed || config.local_video_ready;
    byId('tosDetails').hidden = relay || Boolean(config.managed);
    for (const option of byId('modelSelect').options) {
      option.disabled = !config.models.includes(option.value);
      option.hidden = option.disabled;
    }
    if (defaultsApplied) applyVideoOptions(config);
    else {
      applyVideoOptions(config, {});
      byId('chkSilent').checked = !config.default_audio;
      defaultsApplied = true;
    }
    showOutputHint();
    byId('tosState').textContent = config.local_video_ready ? 'TOS 已启用' : '尚未配置 TOS';
    byId('characterAssets').hidden = relay;
    byId('relayCharacter').hidden = !relay;
    const sources = ['HTTPS 视频文件直链', ...(!relay ? ['方舟素材 ID'] : []), ...(config.share_links_ready ? ['抖音、小红书、快手分享链接'] : [])];
    byId('videoUrlInput').placeholder = sources.join(' / ');
    byId('videoUrlInput').setAttribute('aria-label', sources.join('、'));
    const canChooseFile = config.local_video_ready || config.white_model_ready;
    byId('videoSourceHint').textContent = config.local_video_ready
      ? '支持 MP4 / MOV，也可使用下方的地址'
      : canChooseFile ? '视频文件可用于转白模。生成视频请使用下方的地址。'
        : '视频文件上传暂不可用，请使用下方的地址';
    byId('videoPicker').setAttribute('aria-disabled', String(!canChooseFile));
    byId('videoFileInput').disabled = !canChooseFile;
    byId('videoConnectionLink').hidden = !canReconcile || (!config.paused && config.generation_ready && config.local_video_ready);
    if (relay) {
      byId('characterGuide').href = 'https://docs.toapis.cn/docs/zh/api-reference/videos/seedance-2-5/generation';
    }
    onConfig(config);
    window.dispatchEvent(new CustomEvent('generation-config', { detail: { ...config, canManage: canReconcile, storageScope } }));
    updateButton();
  }

  function report(text, error = false) {
    message.textContent = text;
    message.classList.toggle('warn', error);
    if (!error) feedbackLink.hidden = true;
  }

  function updateButton() {
    button.disabled = !formReady || busy || (!pending && (!config?.generation_ready || config.paused));
    const needsVideo = formReady && !pending && config?.generation_ready && !hasVideo();
    button.textContent = !formReady ? '正在读取…' : busy ? '正在提交…' : pending ? '重查上次提交' : needsVideo ? '添加参考视频' : '开始生成';
    button.dataset.incomplete = String(Boolean(needsVideo));
    if (needsVideo && !busy && !message.classList.contains('warn')) report('先添加参考视频');
    else if (!needsVideo && message.textContent === '先添加参考视频') report('');
  }

  function highlightVideo(error) {
    const validation = byId('videoValidation');
    validation.textContent = error;
    validation.hidden = false;
    const source = byId('videoPicker').hidden || !config.local_video_ready || byId('videoUrlInput').value.trim()
      ? byId('videoUrlInput') : byId('videoPicker');
    source.focus({ preventScroll: true });
    byId('videoField').scrollIntoView({ block: 'center' });
  }

  async function loadConfig() {
    try {
      config = await api('/api/config');
      showConfig();
      if (formReady) void refreshQuote();
      if (!config.generation_ready) {
        report(config.managed ? '生成渠道尚未就绪，请联系管理员。' : '火山方舟 API Key 尚未配置，请在上方验证金颜专用 Key。', true);
      } else if (config.paused) {
        report('管理员已暂停接收新任务。', true);
      } else if (!config.local_video_ready) {
        report('本地视频暂无法上传，请使用上方的可用地址。');
      }
    } catch (error) {
      report(error.message, true);
    }
    updateButton();
  }

  async function runAction(id, action, taskId) {
    const options = { method: 'POST' };
    if (action === 'reconcile') {
      options.headers = { 'Content-Type': 'application/json' };
      options.body = JSON.stringify({ task_id: taskId });
    }
    updateJob(await api('/api/jobs/' + id + '/' + action, options));
    refreshHistory();
  }

  function removeJob(id) {
    visibleJobs.get(id)?.node.remove();
    visibleJobs.delete(id);
  }

  function updateJob(job) {
    const existing = visibleJobs.get(job.id);
    if (existing?.job.updated_at > job.updated_at) return existing.node;
    if (historyFilter.value && historyFilter.value !== job.group) {
      removeJob(job.id);
      return null;
    }
    if (existing?.job.updated_at === job.updated_at && existing.job.state === job.state) {
      existing.node.querySelector('.job-timing').textContent = timing(job);
      return existing.node;
    }
    const node = jobElement(job, runAction, canReconcile);
    if (existing?.node.querySelector('.job-details')?.open) node.querySelector('.job-details').open = true;
    if (existing) existing.node.replaceWith(node);
    visibleJobs.set(job.id, { node, job });
    return node;
  }

  async function refreshHistory(loadMore = false) {
    if (!sessionReady || refreshing || byId('historyView').hidden || (loadMore && cursor === null)) return;
    const version = historyVersion;
    const target = new URLSearchParams(location.search).get('job');
    refreshing = true;
    historyMore.disabled = true;
    const params = new URLSearchParams({ status: historyFilter.value, q: historySearch.value.trim() });
    if (loadMore) params.set('before', cursor);
    try {
      const data = await api('/api/jobs?' + params);
      if (version !== historyVersion) return;
      if (loadMore) {
        historyExpanded = true;
        for (const job of data.jobs) {
          const node = updateJob(job);
          if (node && !node.isConnected) strip.append(node);
        }
      } else {
        for (const job of [...data.jobs].reverse()) {
          const node = updateJob(job);
          if (node && !node.isConnected) strip.prepend(node);
        }
        const recent = new Set(data.jobs.map((job) => job.id));
        const older = [...visibleJobs].filter(([id]) => !recent.has(id) && id !== target);
        if (!historyExpanded) {
          for (const [id] of older) removeJob(id);
        } else {
          const tracked = older.filter(([, item]) => activeStates.has(item.job.state) || item.job.group === 'attention');
          for (let offset = 0; offset < tracked.length; offset += 50) {
            const query = new URLSearchParams(tracked.slice(offset, offset + 50).map(([id]) => ['id', id]));
            const result = await api('/api/jobs/status?' + query);
            if (version !== historyVersion) return;
            result.jobs.forEach(updateJob);
          }
        }
      }
      if (loadMore || !historyExpanded) cursor = data.next_cursor;
      historyMore.hidden = cursor === null;
      historyMessage.textContent = visibleJobs.size ? '' : '没有符合条件的任务记录。';
      arrangeJobs();
      if (!loadMore && target && target !== focusedJob && /^[a-f0-9]{32}$/.test(target)) {
        focusedJob = target;
        let head = visibleJobs.get(target)?.node;
        if (!head) {
          const selected = await api('/api/jobs/' + target);
          if (version !== historyVersion || byId('historyView').hidden) return;
          head = updateJob(selected);
        }
        if (version !== historyVersion || byId('historyView').hidden || !head) return;
        arrangeJobs();
        head.querySelector('.job-details').open = true;
        head.querySelector('summary').focus({ preventScroll: true });
        head.scrollIntoView({ block: 'center' });
        head.classList.add('job-target');
        historyMessage.textContent = '';
      }
    } catch (error) {
      if (version === historyVersion) historyMessage.textContent = error.message;
    } finally {
      refreshing = false;
      historyMore.disabled = false;
      if (version !== historyVersion) refreshHistory();
    }
  }

  function resetHistory() {
    historyVersion += 1;
    cursor = null;
    historyExpanded = false;
    visibleJobs.clear();
    strip.replaceChildren();
    historyMore.hidden = true;
    historyMessage.textContent = '正在加载任务…';
    refreshHistory();
  }

  function filterHistory() {
    const address = new URL(location.href);
    if (address.searchParams.has('job')) {
      address.searchParams.delete('job');
      history.replaceState(null, '', address);
    }
    focusedJob = null;
    resetHistory();
  }

  function arrangeJobs() {
    const labels = { active: '处理中', attention: '待处理', success: '已完成', cancelled: '已取消' };
    const sections = new Map([...strip.querySelectorAll('[data-job-group]')].map(section => [section.dataset.jobGroup, section]));
    for (const [group, label] of Object.entries(labels)) {
      const entries = [...visibleJobs.values()].filter(item => item.job.group === group)
        .sort((first, second) => second.job.created_at - first.job.created_at);
      let section = sections.get(group);
      if (!entries.length) {
        section?.remove();
        continue;
      }
      if (!section) {
        section = el('section', 'job-group');
        section.dataset.jobGroup = group;
        section.append(el('h2'), el('div', 'job-group-list'));
        const following = [...strip.children].find(item => Object.keys(labels).indexOf(item.dataset.jobGroup) > Object.keys(labels).indexOf(group));
        strip.insertBefore(section, following || null);
      }
      section.firstElementChild.textContent = label + ' · 已显示 ' + entries.length + ' 单';
      const list = section.lastElementChild;
      entries.forEach(({ node }, index) => {
        if (list.children[index] !== node) list.insertBefore(node, list.children[index] || null);
      });
    }
  }

  async function makeRequest() {
    const { spec, video, garment, scene, sceneId, characterReferences, characterUrl, characterGroup, poseImage, endPoseImage } = readForm();
    const relay = config.generation_provider === 'toapis';
    if (!video) throw new Error(relay ? '请上传参考视频或使用 HTTPS 视频文件直链。'
      : '请上传参考视频，或填写 HTTPS 直链、方舟素材 ID。');
    if ((video.file || video.white_job_id) && !config.local_video_ready) {
      throw new Error(relay ? 'ToAPIs 素材上传暂未可用，请联系管理员。' : '本地视频需要配置私有 TOS。可以先使用 HTTPS 文件直链或方舟素材 ID。');
    }
    if (relay && video.asset_id) throw new Error('请用文件或 HTTPS 直链作为 ToAPIs 参考视频。');
    if (relay && Boolean(characterUrl) !== Boolean(characterGroup)) {
      throw new Error('使用 ToAPIs 授权人物时，请同时填写图片直链和认证组 ID。');
    }
    if (relay && video.file?.size > config.video_upload_limit) {
      throw new Error('ToAPIs 本地参考视频不得超过 50 MB。');
    }
    const key = quoteKey(spec);
    if (config.managed && (priceQuote?.key !== key || !priceQuote.allowed)) await refreshQuote();
    if (config.managed && priceQuote?.key !== key) throw new Error('请刷新积分预估后重试。');
    if (config.managed && !priceQuote.allowed) throw new Error(priceQuote.blocked_reason);
    const pointsRate = config.managed ? { points_rate_revision: priceQuote.rate_revision } : {};
    if (video.share_url && !config.share_links_ready) {
      throw new Error('分享链接解析未配置，请上传视频或使用 HTTPS 视频文件直链。');
    }
    const [startFile, endFile] = await Promise.all([
      preparePoseImage(poseImage, '起始姿势图'),
      preparePoseImage(endPoseImage, '结束姿势图'),
    ]);
    const references = { video: video.file ? await uploadReference(video.file, 'video', '参考视频') : video };
    if (garment) references.garment = await uploadReference(garment, 'image', '穿搭图片');
    if (scene) references.scene = await uploadReference(scene, 'image', '场景图片');
    else if (sceneId) references.scene = { upload_id: sceneId };
    if (relay && characterUrl) references.character = { url: characterUrl, real_avatar_group_id: characterGroup };
    if (!relay) for (const [role, asset_id] of Object.entries(characterReferences)) references[role] = { asset_id };
    if (startFile) references.pose = await uploadReference(startFile, 'image', '起始姿势');
    if (endFile) references.pose_end = await uploadReference(endFile, 'image', '结束姿势');
    return { ...spec, ...pointsRate, references, request_id: crypto.randomUUID() };
  }

  const uploadedFiles = new WeakMap();
  async function uploadReference(file, kind, label) {
    const previous = uploadedFiles.get(file);
    if (previous) return previous;
    report('正在上传' + label + '…');
    try {
      const reference = await upload(file, kind);
      uploadedFiles.set(file, reference);
      return reference;
    } catch (error) {
      error.message = label + '：' + error.message;
      throw error;
    }
  }

  async function submit() {
    if (busy || !formReady || (!pending && (!config?.generation_ready || config.paused))) return;
    if (!pending && !hasVideo()) {
      const error = config.generation_provider === 'toapis' ? '请上传参考视频或使用 HTTPS 视频文件直链。'
        : '请上传参考视频，或填写 HTTPS 直链、方舟素材 ID。';
      report(error, true);
      highlightVideo(error);
      return;
    }
    busy = true;
    feedbackLink.hidden = true;
    updateButton();
    try {
      let job;
      if (!pending) {
        report('正在核验并上传参考素材…');
        savePending(await makeRequest());
      } else {
        report('正在用原单号查询上次提交…');
        job = await recoverSubmission(pending);
      }
      job ||= await api('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(pending),
      });
      savePending(null);
      readPending();
      report('任务已建单 · ' + job.id);
      recentJobLink.href = '/history?job=' + encodeURIComponent(job.id);
      recentJobLink.hidden = false;
      void refreshQuote();
      window.dispatchEvent(new CustomEvent('workspace-navigate', { detail: recentJobLink.href }));
    } catch (error) {
      if ([400, 402, 403, 409, 413, 422, 429].includes(error.status)) savePending(null);
      if (error.status === 402 || error.status === 409) void refreshQuote();
      report(error.message + (pending ? ' 可点「重查上次提交」核对原单。' : ''), true);
      if (error.requestId && config.managed) {
        feedbackLink.href = '/account?request_id=' + encodeURIComponent(error.requestId) + '#account-feedback';
        feedbackLink.hidden = false;
      }
      if (!error.status && /视频|分享链接/.test(error.message)) highlightVideo(error.message);
    } finally {
      busy = false;
      updateButton();
    }
  }

  keyForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const submitKey = keyForm.querySelector('button');
    submitKey.disabled = true;
    try {
      config = await api('/api/config/ark', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: keyInput.value.trim() }),
      });
      keyInput.value = '';
      showConfig();
      report(config.local_video_ready ? '火山方舟鉴权通过。' : '火山方舟鉴权通过。可使用 HTTPS 文件直链或方舟素材 ID。');
      updateButton();
    } catch (error) {
      report(error.message, true);
      if (error.status === 409) await loadConfig();
    } finally {
      submitKey.disabled = false;
    }
  });

  tosForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const apply = tosForm.querySelector('button[type="submit"]');
    apply.disabled = true;
    tosMessage.textContent = '正在验证私有桶…';
    try {
      config = await api('/api/config/tos', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          bucket: byId('tosBucket').value.trim(),
          region: byId('tosRegion').value,
          access: byId('tosAccess').value.trim(),
          secret: byId('tosSecret').value.trim(),
          token: byId('tosToken').value.trim(),
        }),
      });
      tosForm.reset();
      showConfig();
      tosMessage.textContent = '桶访问已验证。提交本地视频时会检查对象写入权限。';
    } catch (error) {
      tosMessage.textContent = error.message;
      if (error.status === 409) await loadConfig();
    } finally {
      apply.disabled = false;
    }
  });
  button.addEventListener('click', submit);
  window.addEventListener('generation-input', () => {
    if (!busy && message.classList.contains('warn') && /请上传参考视频|请输入.*视频直链/.test(message.textContent)) report('');
    updateButton();
  });
  function selectionChanged() {
    showOutputHint();
    if (formReady) void refreshQuote();
  }
  window.addEventListener('generation-controls', selectionChanged);
  byId('modelSelect').addEventListener('input', () => applyVideoOptions(config));
  for (const id of Object.values(videoFields)) byId(id).addEventListener('change', selectionChanged);
  historyMore.addEventListener('click', () => refreshHistory(true));
  byId('historyRefresh').addEventListener('click', () => refreshHistory());
  historyFilter.addEventListener('change', filterHistory);
  historySearch.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(filterHistory, 200);
  });
  window.addEventListener('workspace-view', (event) => {
    if (event.detail === '/history') {
      if (new URLSearchParams(location.search).has('job')) {
        focusedJob = null;
        historyFilter.value = '';
        historySearch.value = '';
        resetHistory();
      } else refreshHistory();
    } else {
      focusedJob = null;
      for (const video of strip.querySelectorAll('video')) video.pause();
    }
  });
  updateButton();
  api('/api/account/session').then(async session => {
    if (session.enabled && !session.user) {
      location.replace('/login');
      return;
    }
    if (session.user) {
      storageScope = session.user.id;
      pendingKey += ':' + storageScope;
    }
    canReconcile = !session.enabled || session.user?.role === 'admin';
    sessionReady = true;
    readPending();
    await Promise.all([loadConfig(), refreshHistory()]);
    await onReady(session);
    formReady = true;
    showOutputHint();
    updateButton();
    void refreshQuote();
  }).catch(error => report(error.message, true));
  setInterval(() => {
    if (!document.hidden) refreshHistory();
  }, 3000);
}
