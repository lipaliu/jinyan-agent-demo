import { api, recoverSubmission, upload } from './generation.js';
import { findSubmission, forgetSubmission, retainSubmission } from './submission-recovery.js';

export function bindWhiteModel(readVideo, useVideo) {
  const submit = document.getElementById('submitWhiteModel');
  const status = document.getElementById('whiteModelStatus');
  const history = document.getElementById('whiteModelHistory');
  const result = document.getElementById('whiteModelResult');
  const availability = document.getElementById('whiteModelAvailability');
  const configLink = document.getElementById('whiteModelConfig');
  const player = document.getElementById('whiteModelPreview');
  const download = document.getElementById('downloadWhiteModel');
  let state;
  let completed;
  let pollTimer;
  let config;
  let storageKey;

  const remember = (record) => {
    if (record?.pending) retainSubmission(storageKey, record.pending);
    else forgetSubmission(storageKey, state?.pending?.request_id);
    state = record;
    try {
      if (record) sessionStorage.setItem(storageKey, JSON.stringify(record));
      else sessionStorage.removeItem(storageKey);
    } catch { /* Keep the receipt in the current page when storage is unavailable. */ }
  };
  const report = (message, warning = false) => {
    status.hidden = !message;
    status.textContent = message;
    status.classList.toggle('warn', warning);
  };
  function applyAvailability() {
    const blocked = config && !config.white_model_ready && !state?.pending;
    submit.disabled = !config || Boolean(blocked);
    availability.hidden = !blocked;
    availability.textContent = blocked ? '白模暂不可用' : '';
    configLink.hidden = !blocked || !config.canManage;
  }
  window.addEventListener('generation-config', event => {
    config = event.detail;
    if (!storageKey) {
      storageKey = 'jinyan-runninghub-white-model:' + config.storageScope;
      try {
        state = JSON.parse(sessionStorage.getItem(storageKey));
      } catch { /* The task always remains available in the server history. */ }
      if (!state?.pending) {
        const unfinished = findSubmission(storageKey);
        if (unfinished) state = { pending: unfinished };
      }
      if (state?.jobId) watch(state.jobId);
      if (state?.pending) report('上次提交未收到回执。再次点「转白模」可核对同一请求。', true);
    }
    applyAvailability();
  });
  applyAvailability();
  const setResult = (job) => {
    completed = job?.video_url ? job : null;
    result.hidden = !completed;
    if (completed) {
      player.src = completed.video_url;
      download.href = completed.download_url;
    } else {
      player.pause();
      player.removeAttribute('src');
    }
  };
  const watch = async (id) => {
    try {
      const job = await api(`/api/jobs/${id}`);
      if (state?.jobId !== id) return;
      history.hidden = false;
      report(job.error || job.label, job.group === 'attention');
      if (job.video_url) setResult(job);
      if (job.group === 'active') pollTimer = setTimeout(() => watch(id), 4500);
    } catch (error) {
      if (state?.jobId !== id) return;
      report(error.message, true);
      if (error.status !== 404) pollTimer = setTimeout(() => watch(id), 8000);
    }
  };

  submit.addEventListener('click', async () => {
    submit.disabled = true;
    try {
      let payload = state?.pending;
      let job = payload ? await recoverSubmission(payload) : null;
      if (!payload) {
        const { video, title } = readVideo();
        if (!video || video.asset_id || video.white_job_id) throw new Error('请选择原始视频文件或支持的分享链接。');
        if (!config.white_model_ready) throw new Error('管理员尚未配置 RunningHub 白模。');
        if (video.file) report('正在上传原视频…');
        const reference = video.file ? await upload(video.file, 'video') : video;
        payload = { video: reference, title: `${title} · 白模`.slice(0, 160), request_id: crypto.randomUUID() };
      }
      clearTimeout(pollTimer);
      setResult(null);
      remember({ pending: payload });
      report('正在创建 RunningHub 白模任务…');
      job ||= await api('/api/white-model/jobs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      remember({ jobId: job.id });
      watch(job.id);
    } catch (error) {
      if (state?.pending && [400, 409, 413].includes(error.status)) remember(null);
      report(error.message, true);
    } finally {
      applyAvailability();
    }
  });
  document.getElementById('useWhiteModel').addEventListener('click', () => completed && useVideo(completed));
  window.addEventListener('white-model-reference', (event) => useVideo(event.detail));
}
