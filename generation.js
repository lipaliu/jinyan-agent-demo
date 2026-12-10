const byId = (id) => document.getElementById(id);
const activeStates = new Set(['queued', 'preparing', 'submitting', 'provider_queued', 'running', 'downloading']);

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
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
    throw new ApiError(ident ? label + '（请求 ' + ident + '）' : label, response.ok ? 0 : response.status);
  }
  return data;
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

function jobElement(job, onAction, canReconcile) {
  const item = el('article', 'run-item');
  const header = el('div', 'run-heading');
  header.append(
    el('strong', '', job.title),
    el('span', 'field-hint', [job.white_model ? 'RunningHub 白模' : job.model.replace('seedance-', 'Seedance '),
      job.duration == null ? '' : job.duration + ' 秒'].filter(Boolean).join(' · ')),
    el('span', 'job-status status-' + job.group, job.label + (job.progress == null ? '' : ' · ' + job.progress + '%'))
  );
  item.append(header);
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
  if (job.error) item.append(el('p', 'field-hint warn', job.error));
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
  item.append(taskInfo);

  const action = {
    queued: ['cancel', '取消未提交任务'],
    query_failed: ['resume', '恢复查询'],
    archive_failed: ['resume', '重新归档'],
    submit_unknown: canReconcile && !job.white_model ? ['reconcile', relay ? '按原请求核对' : '关联方舟单号'] : null,
  }[job.state];
  if (job.state === 'submit_unknown' && !canReconcile) {
    const link = el('a', 'link-btn', '联系管理员核对');
    link.href = '/account';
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
    const outcome = el('span', 'field-hint warn');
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
  return item;
}

export function mountGeneration(readForm) {
  let config = null;
  let busy = false;
  let pending = null;
  let pendingKey = 'jinyan-pending-job';
  let defaultsApplied = false;
  let canReconcile = false;
  let priceQuote = null;
  let quoteRequest = 0;

  function readPending() {
    try {
      pending = JSON.parse(sessionStorage.getItem(pendingKey));
    } catch {
      // A blocked session store still permits in-page retries.
    }
  }

  function savePending(value) {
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
  const message = byId('generationMessage');
  const keyForm = byId('arkKeyForm');
  const keyInput = byId('arkKeyInput');
  const tosForm = byId('tosForm');
  const tosMessage = byId('tosMessage');
  const quoteBanner = byId('pointsQuote');

  function quoteKey(model = byId('modelSelect').value, duration = byId('durationSelect').value) {
    return model + ':' + duration;
  }

  async function refreshQuote() {
    if (!config?.managed) return;
    const attempt = ++quoteRequest;
    const model = byId('modelSelect').value;
    const duration = byId('durationSelect').value;
    try {
      const quote = await api('/api/account/points-quote?' + new URLSearchParams({ model, duration }));
      if (attempt !== quoteRequest || quoteKey() !== quoteKey(model, duration)) return;
      priceQuote = { ...quote, key: quoteKey(model, duration) };
      quoteBanner.hidden = !quote.enabled && quote.allowed;
      if (!quote.allowed) {
        quoteBanner.textContent = quote.blocked_reason;
      } else if (quote.enabled) {
        quoteBanner.textContent = quote.account_type === 'internal' ? '内部用量 · ' + quote.points + ' 积分'
          : '预计 ' + quote.points + ' 积分 · 可用 ' + quote.available + ' 积分';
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
    if (config.managed) {
      const model = byId('modelSelect');
      for (const option of model.options) {
        option.disabled = !config.models.includes(option.value);
        option.hidden = option.disabled;
      }
      if (!defaultsApplied || !config.models.includes(model.value)) model.value = config.default_model;
      if (!defaultsApplied) {
        byId('durationSelect').value = String(config.default_duration);
        byId('chkSilent').checked = !config.default_audio;
      }
      defaultsApplied = true;
    }
    byId('tosState').textContent = config.local_video_ready ? 'TOS 已启用' : '尚未配置 TOS';
    byId('characterAssets').hidden = relay;
    byId('relayCharacter').hidden = !relay;
    if (relay) {
      byId('videoUrlInput').placeholder = 'HTTPS 视频文件直链';
      byId('videoUrlInput').setAttribute('aria-label', '参考视频直链');
      byId('characterGuide').href = 'https://docs.toapis.cn/docs/zh/api-reference/videos/seedance-2-5/generation';
    }
    updateButton();
  }

  function report(text, error = false) {
    message.textContent = text;
    message.classList.toggle('warn', error);
  }

  function updateButton() {
    button.disabled = busy || (!pending && (!config?.generation_ready || config.paused));
    button.textContent = busy ? '正在提交…' : pending ? '重查上次提交' : '开始生成';
  }

  async function loadConfig() {
    try {
      config = await api('/api/config');
      showConfig();
      void refreshQuote();
      if (!config.generation_ready) {
        report(config.managed ? '生成渠道尚未就绪，请联系管理员。' : '火山方舟 API Key 尚未配置，请在上方验证金颜专用 Key。', true);
      } else if (config.paused) {
        report('管理员已暂停接收新任务。', true);
      } else if (!config.local_video_ready) {
        report('可使用 HTTPS 视频文件直链或方舟素材 ID。本地视频上传需要配置私有 TOS。');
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
    if (existing?.job.updated_at === job.updated_at && existing.job.state === job.state) return existing.node;
    const node = jobElement(job, runAction, canReconcile);
    if (existing) existing.node.replaceWith(node);
    visibleJobs.set(job.id, { node, job });
    return node;
  }

  async function refreshHistory(loadMore = false) {
    if (refreshing || byId('historyView').hidden || (loadMore && cursor === null)) return;
    const version = historyVersion;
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
        const older = [...visibleJobs].filter(([id]) => !recent.has(id));
        if (!historyExpanded) {
          for (const [id] of older) removeJob(id);
        } else {
          const refreshed = await Promise.allSettled(
            older.filter(([, item]) => activeStates.has(item.job.state) || item.job.group === 'attention')
              .map(([id]) => api('/api/jobs/' + id))
          );
          if (version !== historyVersion) return;
          for (const result of refreshed) {
            if (result.status === 'fulfilled') updateJob(result.value);
          }
        }
      }
      if (loadMore || !historyExpanded) cursor = data.next_cursor;
      historyMore.hidden = cursor === null;
      historyMessage.textContent = visibleJobs.size ? '' : '没有符合条件的任务记录。';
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

  async function makeRequest() {
    const { spec, video, garment, scene, sceneId, characterReferences, characterUrl, characterGroup, poseImage, endPoseImage } = readForm();
    if (!video) throw new Error('请先上传参考视频，或应用 HTTPS 文件直链、方舟素材 ID。');
    const relay = config.generation_provider === 'toapis';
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
    const key = quoteKey(spec.model, spec.duration);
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
    const references = {
      video: video.file ? await upload(video.file, 'video') : video,
    };
    if (garment) references.garment = await upload(garment, 'image');
    if (scene) references.scene = await upload(scene, 'image');
    else if (sceneId) references.scene = { upload_id: sceneId };
    if (relay && characterUrl) references.character = { url: characterUrl, real_avatar_group_id: characterGroup };
    if (!relay) for (const [role, asset_id] of Object.entries(characterReferences)) references[role] = { asset_id };
    if (startFile) references.pose = await upload(startFile, 'image');
    if (endFile) references.pose_end = await upload(endFile, 'image');
    return { ...spec, ...pointsRate, references, request_id: crypto.randomUUID() };
  }

  async function submit() {
    if (busy || (!pending && (!config?.generation_ready || config.paused))) return;
    busy = true;
    updateButton();
    try {
      if (!pending) {
        report('正在核验并上传参考素材…');
        savePending(await makeRequest());
      } else {
        report('正在用原单号查询上次提交…');
      }
      const job = await api('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(pending),
      });
      savePending(null);
      report('任务已建单 · ' + job.id);
      recentJobLink.hidden = false;
      void refreshQuote();
      await refreshHistory();
    } catch (error) {
      if ((error.status >= 400 && error.status < 500) || error.status === 503) savePending(null);
      if (error.status === 402 || error.status === 409) void refreshQuote();
      report(error.message + (pending ? ' 可点「重查上次提交」核对原单。' : ''), true);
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
  byId('modelSelect').addEventListener('change', refreshQuote);
  byId('durationSelect').addEventListener('change', refreshQuote);
  historyMore.addEventListener('click', () => refreshHistory(true));
  byId('historyRefresh').addEventListener('click', () => refreshHistory());
  historyFilter.addEventListener('change', resetHistory);
  historySearch.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(resetHistory, 200);
  });
  window.addEventListener('workspace-view', (event) => {
    if (event.detail === '/history') refreshHistory();
    else for (const video of strip.querySelectorAll('video')) video.pause();
  });
  updateButton();
  api('/api/account/session').then(session => {
    if (session.enabled && !session.user) {
      location.replace('/login');
      return;
    }
    if (session.user) pendingKey += ':' + session.user.id;
    canReconcile = !session.enabled || session.user?.role === 'admin';
    readPending();
    return loadConfig();
  }).catch(error => report(error.message, true));
  setInterval(() => {
    if (!document.hidden) refreshHistory();
  }, 3000);
}
