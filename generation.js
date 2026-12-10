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
    throw new ApiError(data?.error || '后端响应异常，暂时无法核对结果。', response.ok ? 0 : response.status);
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

function jobElement(job, onAction) {
  const item = el('article', 'run-item');
  const header = el('div', 'run-heading');
  header.append(
    el('strong', '', job.title),
    el('span', 'field-hint', [job.white_model ? 'RunningHub 白模' : job.model.replace('seedance-', 'Seedance '),
      job.duration == null ? '' : job.duration + ' 秒'].filter(Boolean).join(' · ')),
    el('span', 'job-status status-' + job.group, job.label + (job.progress == null ? '' : ' · ' + job.progress + '%'))
  );
  item.append(header);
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
  taskInfo.append(el('small', 'field-hint', (job.task_id ? (job.white_model ? 'RunningHub 单号 ' : '方舟单号 ') : '本地单号 ') + taskId));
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
    submit_unknown: job.white_model ? null : ['reconcile', '关联方舟单号'],
  }[job.state];
  if (action) {
    const form = el('form', 'run-actions');
    const input = action[0] === 'reconcile' ? el('input', 'input') : null;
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
  const pendingKey = 'jinyan-pending-job';
  try {
    pending = JSON.parse(sessionStorage.getItem(pendingKey));
  } catch {
    // A blocked session store still permits in-page retries.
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

  function showConfig() {
    keyForm.hidden = config.generation_ready;
    tosForm.hidden = config.local_video_ready;
    byId('tosState').textContent = config.local_video_ready ? 'TOS 已启用' : '尚未配置 TOS';
    updateButton();
  }

  function report(text, error = false) {
    message.textContent = text;
    message.classList.toggle('warn', error);
  }

  function updateButton() {
    button.disabled = busy || !config?.generation_ready;
    button.textContent = busy ? '正在提交…' : pending ? '重查上次提交' : '开始生成';
  }

  async function loadConfig() {
    try {
      config = await api('/api/config');
      showConfig();
      if (!config.generation_ready) {
        report('火山方舟 API Key 尚未配置，请在上方验证金颜专用 Key。', true);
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
    if (taskId) {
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
    const node = jobElement(job, runAction);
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
    const { spec, video, garment, scene, sceneId, characterReferences, poseImage, endPoseImage } = readForm();
    if (!video) throw new Error('请先上传参考视频，或应用 HTTPS 文件直链、方舟素材 ID。');
    if ((video.file || video.white_job_id) && !config.local_video_ready) {
      throw new Error('本地视频需要配置私有 TOS。可以先使用 HTTPS 文件直链或方舟素材 ID。');
    }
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
    for (const [role, asset_id] of Object.entries(characterReferences)) references[role] = { asset_id };
    if (startFile) references.pose = await upload(startFile, 'image');
    if (endFile) references.pose_end = await upload(endFile, 'image');
    return { ...spec, references, request_id: crypto.randomUUID() };
  }

  async function submit() {
    if (busy || !config?.generation_ready) return;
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
      await refreshHistory();
    } catch (error) {
      if ((error.status >= 400 && error.status < 500) || error.status === 503) savePending(null);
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
  loadConfig();
  setInterval(() => {
    if (!document.hidden) refreshHistory();
  }, 3000);
}
