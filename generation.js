const byId = (id) => document.getElementById(id);
const activeStates = new Set(['queued', 'preparing', 'submitting', 'provider_queued', 'running', 'downloading']);

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, options) {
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

async function upload(file, kind) {
  const data = new FormData();
  data.append('kind', kind);
  data.append('file', file);
  const asset = await api('/api/assets', { method: 'POST', body: data });
  return { upload_id: asset.id };
}

function el(tag, className, text) {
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
    el('span', 'field-hint', job.model.replace('seedance-', 'Seedance ') + ' · ' + job.duration + ' 秒'),
    el('span', 'field-hint', job.label + (job.progress == null ? '' : ' · ' + job.progress + '%'))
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
  if (job.task_id) item.append(el('small', 'field-hint', '方舟单号 ' + job.task_id));

  const action = {
    queued: ['cancel', '取消未提交任务'],
    query_failed: ['resume', '恢复查询'],
    archive_failed: ['resume', '重新归档'],
    submit_unknown: ['reconcile', '关联方舟单号'],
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
    video.src = job.video_url;
    preview.append(video);
    const link = el('a', 'link-btn', '下载 MP4');
    link.href = job.download_url;
    actions.append(preview, link);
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
  let offset = null;
  let historyExpanded = false;
  const visibleJobs = new Map();
  const button = byId('submitBtn');
  const strip = byId('runsStrip');
  const historyMore = byId('historyMore');
  const message = byId('generationMessage');
  const keyForm = byId('arkKeyForm');
  const keyInput = byId('arkKeyInput');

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
      keyForm.hidden = config.generation_ready;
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
  }

  function updateJob(job) {
    const existing = visibleJobs.get(job.id);
    if (existing && (existing.updated_at > job.updated_at ||
        (existing.updated_at === job.updated_at && existing.state === job.state))) return existing.node;
    const node = jobElement(job, runAction);
    if (existing) existing.node.replaceWith(node);
    visibleJobs.set(job.id, { node, state: job.state, updated_at: job.updated_at });
    return node;
  }

  async function refreshHistory(loadMore = false) {
    if (refreshing || (loadMore && offset === null)) return;
    refreshing = true;
    historyMore.disabled = true;
    try {
      const data = await api('/api/jobs' + (loadMore ? '?offset=' + offset : ''));
      if (loadMore) {
        historyExpanded = true;
        for (const job of data.jobs) {
          const node = updateJob(job);
          if (!node.isConnected) strip.append(node);
        }
      } else {
        for (const job of [...data.jobs].reverse()) {
          const node = updateJob(job);
          if (!node.isConnected) strip.prepend(node);
        }
        const recent = new Set(data.jobs.map((job) => job.id));
        const olderActiveJobs = [...visibleJobs].filter(([id, job]) => !recent.has(id) && activeStates.has(job.state));
        const refreshed = await Promise.allSettled(olderActiveJobs.map(([id]) => api('/api/jobs/' + id)));
        for (const result of refreshed) {
          if (result.status === 'fulfilled') updateJob(result.value);
        }
      }
      if (loadMore || !historyExpanded) offset = data.next_offset;
      historyMore.hidden = offset === null;
      byId('runCount').textContent = String(visibleJobs.size);
      byId('historyMessage').textContent = '';
    } catch (error) {
      byId('historyMessage').textContent = error.message;
    } finally {
      refreshing = false;
      historyMore.disabled = false;
    }
  }

  async function makeRequest() {
    const { spec, video, garment, scene, characterId } = readForm();
    if (!video) throw new Error('请先上传参考视频，或应用 HTTPS 文件直链、方舟素材 ID。');
    if (video.file && !config.local_video_ready) {
      throw new Error('本地视频需要配置私有 TOS。可以先使用 HTTPS 文件直链或方舟素材 ID。');
    }
    const references = {
      video: video.file ? await upload(video.file, 'video') : video,
    };
    if (garment) references.garment = await upload(garment, 'image');
    if (scene) references.scene = await upload(scene, 'image');
    if (characterId) references.character = { asset_id: characterId };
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
      keyForm.hidden = true;
      report(config.local_video_ready ? '火山方舟鉴权通过。' : '火山方舟鉴权通过。可使用 HTTPS 文件直链或方舟素材 ID。');
      updateButton();
    } catch (error) {
      report(error.message, true);
      if (error.status === 409) await loadConfig();
    } finally {
      submitKey.disabled = false;
    }
  });

  button.addEventListener('click', submit);
  historyMore.addEventListener('click', () => refreshHistory(true));
  updateButton();
  loadConfig();
  refreshHistory();
  setInterval(() => {
    if (!document.hidden) refreshHistory();
  }, 3000);
}
