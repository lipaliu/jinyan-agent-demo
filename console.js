import { api, el, fillDurations, ratioLabel, resolutionLabel, videoOptionsLabel, wireVideoPreview } from './generation.js';
import { managementRoute } from './management-nav.js';
import { mountAccountPicker, mountUserDirectory } from './admin-directory.js';
import { button, count, drawer, empty, filteredTable, labelled, metrics, node, pill, rowCells, section,
  statusLine, submitForm, table, timestamp } from './admin-ui.js';

const byId = id => document.getElementById(id);
const runtime = byId('admin-content');
const adminMessage = byId('admin-message');
let superAdmin = false;
let actor;
const models = ['seedance-2.0', 'seedance-2.5'];
const statusOptions = [['', '全部状态'], ['active', '处理中'], ['success', '已完成'],
  ['attention', '待核查'], ['cancelled', '已取消']];
const tabHeadings = {
  overview: ['配置总览', '查看运行状态、任务容量和供应商连接。'],
  routing: ['模型路由', '查看当前视频渠道并管理供应商连接。'],
  settings: ['生成效果', '设置新任务的模型、并发、队列和重试策略。'],
  jobs: ['全部任务', '按账号、状态和原供应商单号查找任务。'],
  templates: ['复刻模板', '维护创作端爆款库可使用的模板。'],
  assets: ['素材与系统', '查看和管理共享场景与人物授权记录。'],
  users: ['用户与任务', '查找账号、查看任务与积分，并管理登录和访问权限。'],
  billing: ['消费统计', '查看账号积分、任务用量及供应商费用。'],
  pricing: ['计费规则', '按模型、清晰度和素材设置积分费率。'],
  orders: ['套餐与订单', '管理积分套餐，核对收款和积分发放。'],
  operations: ['日志管理', '按账号、操作和请求编号追踪后台与任务事件。'],
  announcements: ['公告管理', '编辑公告、发布变更或下架过期内容。'],
  feedback: ['反馈处理', '查看用户反馈、定位关联任务并回复。'],
};

function message(node, text = '', error = false) {
  node.textContent = text;
  node.dataset.error = String(error);
}

function request(path, body, method = 'POST') {
  return api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

function element(tag, text, className) {
  return el(tag, className || '', text);
}

function card(title, host = runtime) {
  const box = element('section', undefined, 'card');
  box.append(element('h2', title));
  host.append(box);
  return box;
}

function form(host, onSubmit, name = '保存') {
  const f = element('form', undefined, 'fields');
  const output = element('p', '', 'message');
  output.role = 'status';
  const submit = element('button', name, 'primary');
  f.append(submit, output);
  host.append(f);
  f.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    message(output);
    try {
      const result = await onSubmit();
      message(output, result?.message || '已保存');
    } catch (error) {
      message(output, error.message, true);
    } finally {
      submit.disabled = submit.dataset.clean === 'true';
    }
  });
  return f;
}

function input(f, label, name, spec = {}) {
  const wrapper = element('label', label, spec.type === 'checkbox' ? 'check' : '');
  const control = document.createElement(spec.options ? 'select' : spec.rows ? 'textarea' : 'input');
  control.name = name;
  if (spec.options) {
    for (const option of spec.options) {
      const [value, text] = Array.isArray(option) ? option : [option, option];
      control.add(new Option(text, value));
    }
  }
  if (control.tagName === 'INPUT') control.type = spec.type || 'text';
  if (spec.rows) control.rows = spec.rows;
  for (const key of ['required', 'maxLength', 'minLength', 'min', 'max', 'autocomplete', 'placeholder']) {
    if (spec[key] !== undefined) control[key] = spec[key];
  }
  if (spec.type === 'checkbox') control.checked = Boolean(spec.value);
  else if (spec.value !== undefined) control.value = spec.value;
  wrapper.append(control);
  f.insertBefore(wrapper, f.querySelector('button') || null);
  return control;
}

function setFields(f, record) {
  for (const control of f.elements) {
    if (!(control.name in record)) continue;
    if (control.type === 'checkbox') control.checked = Boolean(record[control.name]);
    else control.value = record[control.name];
  }
}

function values(f) {
  const obj = {};
  for (const control of f.elements) {
    if (!control.name) continue;
    obj[control.name] = control.type === 'checkbox' ? control.checked
      : control.type === 'number' ? control.valueAsNumber : control.type === 'password' ? control.value : control.value.trim();
  }
  return obj;
}

function action(text, callback) {
  const button = element('button', text);
  button.type = 'button';
  button.onclick = async () => {
    button.disabled = true;
    try {
      await callback();
    } catch (error) {
      const destination = byId('account-page').hidden ? adminMessage : byId('account-purchase-message');
      message(destination, error.message, true);
    } finally {
      button.disabled = false;
    }
  };
  return button;
}

function row(host, title, description) {
  const box = element('div', undefined, 'row');
  box.append(element('h3', title));
  if (description) box.append(element('p', description));
  host.append(box);
  return box;
}

function url(path, label) {
  const a = element('a', label);
  a.href = path;
  return a;
}

function jobLine(host, job) {
  const info = [job.owner, job.model, videoOptionsLabel(job), job.label, job.task_id || '尚无上游单号', job.error,
    job.usage ? '供应商已返回用量 ' + Object.entries(job.usage).map(([key,value]) => key + ' ' + value).join('，')
      : '暂无供应商用量记录'].filter(Boolean).join('\n');
  const item = row(host, job.title, info);
  const actions = element('div', undefined, 'actions');
  const base = '/api/jobs/' + encodeURIComponent(job.id);
  actions.append(element('small', '任务编号 ' + job.id), element('small', '提交请求 ' + job.request_id));
  if (job.video_url) {
    const details = element('details');
    const video = element('video');
    video.preload = 'none'; video.controls = true; video.playsInline = true;
    details.append(element('summary', '预览'), video);
    wireVideoPreview(details, video, job);
    actions.append(details, url(job.download_url, '下载'));
  }
  if (job.can_cancel) {
    actions.append(action('取消等待', async () => {
      if (!confirm('取消该待提交任务？')) return;
      await request(base + '/cancel', {});
      refreshTab('jobs');
    }));
  }
  if (['query_failed', 'archive_failed'].includes(job.state)) {
    actions.append(action('按原单号恢复', async () => {
      await request(base + '/resume', {});
      refreshTab('jobs');
    }));
  }
  if (job.state === 'submit_unknown' && (!job.white_model || superAdmin)) {
    const receipt = element('input');
    const supplier = job.white_model ? 'RunningHub' : job.provider === 'toapis' ? 'ToAPIs' : '方舟';
    receipt.placeholder = supplier + ' 原任务单号';
    receipt.setAttribute('aria-label', receipt.placeholder);
    receipt.maxLength = 124;
    actions.append(receipt);
    const evidence = job.white_model ? element('input') : null;
    if (evidence) {
      evidence.placeholder = 'RunningHub 提交时间、工作流及核实依据';
      evidence.setAttribute('aria-label', '白模原单核实依据');
      evidence.maxLength = 500;
      actions.append(evidence);
    }
    actions.append(action('核对原单号', async () => {
      await request(base + '/reconcile', { task_id: receipt.value.trim(), evidence: evidence?.value.trim() });
      refreshTab('jobs');
    }));
  }
  item.append(actions);
  if (superAdmin && ['submit_unknown', 'query_failed', 'archive_failed'].includes(job.state)) {
    const details = element('details');
    details.append(element('summary', '核实无法交付后终止'));
    const close = form(details, async () => {
      if (!confirm('确认终止任务并释放用户预留积分？供应商账单仍需独立核查。')) return;
      await request('/api/admin/jobs/' + encodeURIComponent(job.id) + '/close-unfulfilled', values(close));
      await refreshTab('jobs');
    }, '确认终止任务');
    input(close, '核实依据', 'evidence', { required: true, maxLength: 240 });
    item.append(details);
  }
}

async function overview(host) {
  const state = await api('/api/admin/overview');
  const labels = { ark: '方舟', toapis: 'ToAPIs', tos: 'TOS', runninghub: 'RunningHub', links: '链接解析', worker: '任务进程', database: '数据库' };
  const jobStatus = { queued: '等待执行', preparing: '准备素材', submitting: '提交中', running: '生成中',
    provider_queued: '上游排队', downloading: '归档中', submit_unknown: '待核对提交', query_failed: '查询待恢复',
    archive_failed: '归档待恢复', succeeded: '已完成', failed: '失败', cancelled: '已取消', expired: '已过期' };
  const totalOpen = state.diagnostics.open_jobs.reduce((sum, item) => sum + item.count, 0);
  host.append(metrics([
    ['新任务渠道', labels[state.generation_provider], 'violet'],
    ['待处理与在途', count(totalOpen), 'amber'],
    [state.settings.toapis_unlimited_inflight ? '方舟在途上限' : '视频生成在途上限', count(state.settings.max_active), 'blue'],
    ['剩余磁盘', (state.disk.free / 2**30).toFixed(1) + ' GiB', 'green'],
  ]));
  const summary = card('服务状态', host);
  const badges = node('div', undefined, 'connection-status');
  for (const [key, ok] of Object.entries(state.services)) {
    const service = node('div', undefined, 'connection-state');
    service.append(node('strong', labels[key]), pill(ok === null ? '未知' : ok ? '就绪' : '未就绪', ok ? 'green' : 'neutral'));
    badges.append(service);
  }
  summary.append(badges, element('p', '磁盘已用 ' + state.diagnostics.disk_used_percent + '% · 竞争时每账号优先额度 '
    + state.settings.max_active_per_user + ' 单，可借空闲位 · 每账号最多等待 ' + state.settings.max_queued_per_user + ' 单'));
  if (state.tos) summary.append(element('p', ['当前私有桶', state.tos.bucket, state.tos.region].filter(Boolean).join(' · ')));
  if (state.settings.paused) summary.append(pill('已暂停接收新任务', 'amber'));
  if (state.settings.toapis_unlimited_inflight) {
    summary.append(element('p', 'ToAPIs 本机同时准备和提交 1 条任务。显式渠道及分规格上限继续生效。'));
  }
  if (state.diagnostics.queue_p95_seconds != null) {
    summary.append(element('p', '近 24 小时排队 P95 · ' + state.diagnostics.queue_p95_seconds +
      ' 秒 · ' + state.diagnostics.queue_samples_24h + ' 单'));
  }
  if (state.diagnostics.aged_hold_jobs) {
    summary.append(element('p', '待核对积分 · ' + state.diagnostics.aged_hold_jobs + ' 单 · ' +
      state.diagnostics.aged_hold_points + ' 积分已预留超过 6 小时'));
  }
  for (const alert of state.diagnostics.alerts) summary.append(element('p', alert, 'message alert-line'));
  const auxiliary = card('预检与转码队列', host);
  const auxiliaryTable = table(['队列', '等待', '处理中', '最长等待（秒）', '最长处理（秒）']);
  auxiliary.append(auxiliaryTable.wrap);
  for (const queue of Object.values(state.diagnostics.background_queues)) {
    rowCells(auxiliaryTable.body, [queue.label, count(queue.queued), count(queue.running),
      count(queue.oldest_wait_seconds), count(queue.longest_run_seconds)]);
  }
  mountQueueHistory(auxiliary);
  const { panel } = section('队列明细', count(state.usage.receipts) + ' 条供应商回执 · ' + count(state.usage.with_usage) + ' 条用量凭证');
  host.append(panel);
  const { wrap, body } = table(['供应商', '阶段', '任务数', '最早提交']);
  panel.append(wrap);
  for (const item of state.diagnostics.open_jobs) {
    rowCells(body, [labels[item.provider] || item.provider, jobStatus[item.state] || item.state, count(item.count), timestamp(item.oldest)]);
  }
  if (!body.rows.length) empty(body, 4, '暂无排队、执行或待核对的任务。');
  summary.append(element('p', '数据库结构版本 ' + state.schema_version));
  if (!superAdmin) return;
  const databaseResult = element('p', '', 'message');
  databaseResult.role = 'status';
  summary.append(action('检查数据库', async () => {
    const report = await api('/api/admin/database/check');
    const counts = Object.entries(report.counts).map(([name, count]) => name + ' ' + count).join('，');
    message(databaseResult, '完整性检查通过 · 结构版本 ' + report.schema_version + ' · ' + counts);
  }), databaseResult);
}

async function routing(host) {
  const state = await api('/api/admin/overview');
  const current = card('视频生成渠道', host);
  current.append(element('p', state.generation_provider === 'toapis' ? '当前渠道 · ToAPIs' : '当前渠道 · 火山方舟'));
  if (!superAdmin) return;
  const services = element('div', undefined, 'grid');
  host.append(services);

  for (const [service, title] of [['ark', '方舟连接'], ['toapis', 'ToAPIs 连接'], ['tos', 'TOS 对象存储'], ['links', '公开链接解析']]) {
    const box = node('details', undefined, 'card connection-card');
    const heading = node('summary');
    heading.append(node('strong', title), pill(state.services[service] ? '已配置' : '待配置', state.services[service] ? 'green' : 'neutral'));
    box.append(heading);
    services.append(box);
    box.append(element('p', state.persisted.includes(service) ? '凭据已保存。提交新值可替换。' : '可使用工作台专用凭据。'));
    const path = '/api/admin/connection/' + service;
    const connection = form(box, async () => {
      const result = await request(path, { ...values(connection), save: true });
      for (const field of connection.querySelectorAll('input[type=password]')) field.value = '';
      heading.replaceChildren(node('strong', title), pill('已配置', 'green'));
      invalidateTabs('overview');
      window.dispatchEvent(new Event('workspace-config-change'));
      return result;
    }, '验证并保存');
    if (service === 'tos') {
      input(connection, '私有 Bucket', 'bucket', { required: true, maxLength: 63 });
      input(connection, '地域', 'region', { options: [['cn-beijing', '华北 2 北京'], ['cn-shanghai', '华东 2 上海']] });
      input(connection, 'Access Key ID', 'access', { type: 'password', required: true, autocomplete: 'new-password' });
      input(connection, 'Secret Access Key', 'secret', { type: 'password', required: true, autocomplete: 'new-password' });
      input(connection, '临时会话 Token（选填）', 'token', { type: 'password', autocomplete: 'new-password' });
      const policy = element('p', '');
      policy.setAttribute('role', 'status');
      box.append(action('查看参考素材生命周期', async () => {
        const result = await api('/api/admin/connections/tos/lifecycle');
        const states = { verified: '已核验', missing: '没有覆盖该目录的到期规则',
          conflict: '存在可能提前过期的规则', unverified: '当前凭据无法核验规则' };
        message(policy, states[result.status] + ' · 当前签名要求至少保留 ' + result.minimum_days + ' 天');
      }), policy);
    } else {
      input(connection, 'API Key', 'key', { type: 'password', required: true, autocomplete: 'new-password' });
    }
    if (service !== 'links') {
      connection.append(action('只测试连接', async () => {
        if (!connection.reportValidity()) return;
        const result = await request(path, { ...values(connection), save: false });
        message(connection.querySelector('.message'), result.message);
      }));
    } else {
      connection.querySelector('button').textContent = '保存解析凭据';
      box.append(element('p', '当前支持抖音、小红书和快手。保存凭据后，在生成配置中开启公开链接解析。'));
    }
  }
}

function mountQueueHistory(host) {
  const details = element('details');
  const controls = element('div', undefined, 'fields two');
  const period = labelled(controls, '时间范围', 'history-period', {
    options: [['24h', '最近 24 小时'], ['7d', '最近 7 天'], ['30d', '最近 30 天']],
  });
  const queue = labelled(controls, '处理队列', 'history-queue', {
    options: [['preflight', '直链预检'], ['preview', '兼容预览转码']],
  });
  period.setAttribute('aria-label', '时间范围');
  queue.setAttribute('aria-label', '处理队列');
  const status = element('p', '');
  status.setAttribute('role', 'status');
  const columns = ['区间起点', '新入队', '启动次数', '完成', '失败', '超时', '等待峰值', '平均等待（秒）', '平均执行（秒）'];
  const history = table(columns);
  const stages = table(['处理阶段', '样本', 'P95（秒）']);
  const stageNames = { wait: '排队等待', fetch: '直链下载', probe: '源视频探测', fingerprint: '原片指纹校验',
    encode: '编码', verify: '产物验证', publish: '发布预览' };
  let report;
  let requestId = 0;
  let visible = 24;
  const more = button('更多历史');

  function render() {
    history.body.replaceChildren();
    const buckets = report?.queues[queue.value].buckets || [];
    for (const item of [...buckets].reverse().slice(0, visible)) {
      rowCells(history.body, [timestamp(item.interval_start), item.queued, item.started, item.succeeded, item.failed,
        item.timed_out, item.peak_queued, item.average_wait_seconds, item.average_run_seconds]);
    }
    if (!buckets.length) empty(history.body, columns.length, '此范围尚无队列记录。');
    more.hidden = buckets.length <= visible;
    stages.body.replaceChildren();
    const measured = Object.entries(report?.queues[queue.value].stage_p95 || {});
    for (const [stage, sample] of measured) {
      rowCells(stages.body, [stageNames[stage] || stage, sample.samples, sample.p95_seconds]);
    }
    if (!measured.length) empty(stages.body, 3, '此范围尚无分阶段样本。');
  }

  async function load() {
    const current = ++requestId;
    statusLine(status, '正在读取队列历史…');
    try {
      const result = await api('/api/admin/background-queues/history?' + new URLSearchParams({ period: period.value }));
      if (requestId !== current) return;
      report = result;
      visible = 24;
      render();
      const interval = { 300: '5 分钟', 3600: '1 小时', 86400: '1 天' }[report.bucket_seconds];
      statusLine(status, '按 ' + interval + ' 汇总。表格显示已记录的区间。');
    } catch (error) {
      if (requestId === current) statusLine(status, error.message, true);
    }
  }

  details.append(element('summary', '队列历史趋势'), controls, action('刷新趋势', load), status, stages.wrap, history.wrap, more);
  details.addEventListener('toggle', () => { if (details.open && !report) void load(); });
  period.onchange = () => { void load(); };
  queue.onchange = () => { visible = 24; render(); };
  more.onclick = () => { visible += 24; render(); };
  more.hidden = true;
  host.append(details);
}

async function settings(host) {
  const overview = await api('/api/admin/overview');
  const { durations, resolutions, ratios } = overview.video_options;
  let state = overview.settings;
  const box = card('模型、生成默认值与任务调度', host);
  const storageStatus = element('p', '');
  const loadStorage = () => api('/api/admin/preview-cache').then(result => {
    const mib = value => (value / 1048576).toFixed(1);
    storageStatus.textContent = '预览缓存占用 ' + mib(result.used_bytes) + ' / ' + mib(result.quota_bytes) + ' MiB · ' +
      result.files + ' 个预览 · 每账号软配额 ' + mib(result.owner_soft_bytes) + ' MiB · ' + result.over_soft_accounts + ' 个账号超过软配额';
  }).catch(error => { storageStatus.textContent = error.message; });
  const config = form(box, async () => {
    const payload = values(config);
    const savedFields = JSON.stringify(payload);
    payload.models = models.filter(model => payload[model]);
    models.forEach(model => delete payload[model]);
    payload.default_duration = Number(payload.default_duration);
    const saved = await request('/api/admin/settings', { ...payload, revision: state.revision }, 'PUT');
    state = saved;
    invalidateTabs('overview');
    window.dispatchEvent(new Event('workspace-config-change'));
    initial = savedFields;
    updateDirty();
    void loadStorage();
    return { message: '已保存配置版本 ' + saved.revision };
  });
  for (const model of models) {
    input(config, '开放 ' + model, model, { type: 'checkbox', value: state.models.includes(model) });
  }
  const defaultModel = input(config, '默认模型', 'default_model', { options: models, value: state.default_model });
  const defaultDuration = input(config, '默认时长', 'default_duration', { options: [] });
  fillDurations(defaultDuration, durations[defaultModel.value], state.default_duration);
  defaultModel.addEventListener('change', () => fillDurations(defaultDuration, durations[defaultModel.value], defaultDuration.value));
  input(config, '默认清晰度', 'default_resolution', { options: resolutions.map(value => [value, resolutionLabel(value)]), value: state.default_resolution });
  input(config, '默认画幅', 'default_ratio', { options: ratios.map(value => [value, ratioLabel(value)]), value: state.default_ratio });
  input(config, '默认生成音频', 'default_audio', { type: 'checkbox', value: state.default_audio });
  input(config, '工作台创作规范（追加到任务提示词）', 'prompt', { rows: 4, maxLength: 3000, value: state.prompt });
  for (const [label, name, min, max] of [
    ['查询间隔（秒）', 'poll_seconds', 3, 120], ['查询和归档重试上限', 'retry_limit', 1, 12],
    ['上游等待上限（分钟，0 表示不限）', 'provider_wait_minutes', 0, 1440],
    ['视频生成在途上限', 'max_active', 1, 40], ['单账号竞争时优先额度', 'max_active_per_user', 1, 40],
    ['RunningHub 白模在途上限', 'max_white_active', 1, 12], ['同渠道两次提交最小间隔（秒）', 'submit_interval_seconds', 1, 60],
    ['单账号等待队列上限', 'max_queued_per_user', 1, 200], ['参考视频签名时效（秒）', 'tos_expires', 3600, 604800],
    ['兼容预览存储配额（MiB）', 'preview_cache_mib', 40, 32768],
    ['预览每账号软配额（MiB）', 'preview_owner_soft_mib', 1, 32768],
    ['预热开始小时（UTC）', 'preview_warm_hour_utc', 0, 23], ['预热窗口（小时）', 'preview_warm_window_hours', 1, 6],
    ['预检等待数量告警', 'preflight_queue_count', 1, 32], ['预检最长等待告警（秒）', 'preflight_queue_seconds', 5, 3600],
    ['预检最长执行告警（秒）', 'preflight_running_seconds', 5, 3600],
    ['转码等待数量告警', 'preview_queue_count', 1, 24], ['转码最长等待告警（秒）', 'preview_queue_seconds', 5, 3600],
    ['转码最长执行告警（秒）', 'preview_running_seconds', 5, 3600],
  ]) {
    input(config, label, name, { type: 'number', min, max, value: state[name], required: true });
  }
  input(config, '暂停接收和提交新任务', 'paused', { type: 'checkbox', value: state.paused });
  input(config, 'ToAPIs 提交后释放本地槽位', 'toapis_unlimited_inflight',
    { type: 'checkbox', value: state.toapis_unlimited_inflight });
  input(config, '开放作品分享链接解析', 'links_enabled', { type: 'checkbox', value: state.links_enabled });
  input(config, '启用常用成片错峰预热', 'preview_warm_enabled', { type: 'checkbox', value: state.preview_warm_enabled });
  const preview = element('pre');
  preview.hidden = true;
  const previewButton = action('预览生成提示词', async () => {
    const draft = values(config);
    const result = await request('/api/admin/settings/preview', {
      model: draft.default_model, duration: Number(draft.default_duration),
      resolution: draft.default_resolution, ratio: draft.default_ratio, audio: draft.default_audio, prompt: draft.prompt,
    });
    preview.textContent = [result.model, result.ratio, result.resolution, result.duration + ' 秒', '', result.prompt].join('\n');
    preview.hidden = false;
  });
  const actions = node('div', undefined, 'settings-savebar');
  const save = config.querySelector('button.primary');
  save.textContent = '保存生成配置';
  const output = config.querySelector('.message');
  const changed = node('span', '配置已保存');
  changed.role = 'status';
  actions.append(changed, previewButton, save, output);
  for (const [name, fields] of [
    ['生成模型与默认值', [...models, 'default_model', 'default_duration', 'default_resolution', 'default_ratio', 'default_audio', 'prompt']],
    ['并发与排队', ['max_active', 'max_active_per_user', 'max_white_active', 'submit_interval_seconds',
      'max_queued_per_user', 'toapis_unlimited_inflight', 'paused']],
    ['查询重试、素材与预览', ['poll_seconds', 'retry_limit', 'provider_wait_minutes', 'tos_expires', 'links_enabled',
      'preview_cache_mib', 'preview_owner_soft_mib', 'preview_warm_enabled', 'preview_warm_hour_utc', 'preview_warm_window_hours']],
    ['预检与转码告警', ['preflight_queue_count', 'preflight_queue_seconds', 'preflight_running_seconds',
      'preview_queue_count', 'preview_queue_seconds', 'preview_running_seconds']],
  ]) {
    const group = node('fieldset', undefined, 'settings-group');
    group.append(node('legend', name));
    const entries = node('div', undefined, 'fields two');
    for (const field of fields) entries.append(config.elements.namedItem(field).closest('label'));
    group.append(entries);
    config.append(group);
  }
  config.append(preview, actions);
  let initial = JSON.stringify(values(config));
  function updateDirty() {
    const dirty = JSON.stringify(values(config)) !== initial;
    host.dataset.dirty = String(dirty);
    changed.textContent = dirty ? '有未保存的修改' : '配置已保存';
    save.disabled = !superAdmin || !dirty;
    save.dataset.clean = String(save.disabled);
  }
  config.addEventListener('input', updateDirty);
  config.addEventListener('change', updateDirty);
  updateDirty();
  if (!superAdmin) for (const control of config.elements) control.disabled = true;
  box.append(storageStatus);
  void loadStorage();
  await providerCapacity(host, revision => { state.revision = revision; });
}

async function providerCapacity(host, updateRevision) {
  const section = card('供应商实测与调度', host);
  const list = element('div');
  const status = element('p', '');
  status.setAttribute('role', 'status');
  section.append(element('p', '实测建议依据采集启用后最近 7 天的并发峰值、阶段 P95、失败和超时记录。应用后仍受全站并发上限限制。'),
    action('刷新供应商实测', load), status, list);
  const names = { ark: '方舟', toapis: 'ToAPIs', runninghub: 'RunningHub' };
  const fields = [
    ['渠道在途上限', 'max_active', 1, 40], ['最小提交间隔（秒）', 'submit_interval_seconds', 1, 60],
    ['排队告警（秒）', 'queue_alert_seconds', 15, 3600], ['素材准备与提交告警（秒）', 'submission_alert_seconds', 15, 7200],
    ['上游生成告警（秒）', 'generation_alert_seconds', 30, 86400], ['归档告警（秒）', 'archive_alert_seconds', 15, 7200],
    ['15 分钟内限流告警次数', 'rate_limit_alert_count', 1, 100],
  ];
  async function load() {
    const report = await api('/api/admin/provider-capacity');
    list.replaceChildren();
    for (const [provider, metrics] of Object.entries(report.providers)) {
      const pane = element('details');
      pane.append(element('summary', names[provider] + ' · 生效并发 ' + (metrics.effective_max_active ?? '按本地提交限制') +
        ' · 样本 ' + metrics.samples + ' 单'));
      const phases = [
        ['排队', 'queue'], ['准备素材', 'preparation'], ['提交请求', 'submit_request'],
        ['上游生成', 'generation'], ['归档', 'archive'],
      ].flatMap(([name, field]) => metrics.p95[field] == null ? [] : [name + ' ' + metrics.p95[field] + ' 秒']);
      if (phases.length) pane.append(element('p', '阶段 P95 · ' + phases.join(' · ')));
      pane.append(element('p', '实测并发峰值 ' + metrics.observed_peak_active + ' · 最近 15 分钟限流 ' + metrics.rate_limits_15m + ' 次'));
      const { since, ...health } = metrics.health;
      pane.append(element('p', '观测 ' + health.observed_jobs + ' 单 · 失败 ' + health.failed_jobs +
        ' 单 · 超时 ' + health.timed_out_jobs + ' 单 · 受影响 ' + health.affected_percent + '% · 起于 ' + timestamp(since)));
      if (metrics.reason) pane.append(element('p', metrics.reason));
      const cohorts = report.cohorts[provider];
      if (cohorts.length) {
        pane.append(element('h3', '按模型和清晰度拆分的样本'));
        const breakdown = table(['模型', '清晰度', '完整样本', '受影响', '实测并发峰值', '排队 P95（秒）',
          '提交 P95（秒）', '生成 P95（秒）', '归档 P95（秒）']);
        for (const sample of cohorts) {
          const model = { 'seedance-2.0': 'Seedance 2.0', 'seedance-2.5': 'Seedance 2.5',
            'runninghub-video-white-model': 'RunningHub 白模', unknown: '未知模型' }[sample.model];
          const resolution = { source: '源视频规格', unknown: '未知' }[sample.resolution] || resolutionLabel(sample.resolution);
          rowCells(breakdown.body, [model, resolution, sample.samples, sample.health.affected_jobs,
            sample.observed_peak_active, sample.p95.queue, sample.p95.submission, sample.p95.generation, sample.p95.archive]);
        }
        pane.append(breakdown.wrap);
      }
      const proposal = metrics.recommended;
      if (proposal) {
        pane.append(element('p', '建议并发 ' + proposal.max_active + ' · 排队告警 ' + proposal.queue_alert_seconds +
          ' 秒 · 素材准备与提交告警 ' + proposal.submission_alert_seconds + ' 秒 · 生成告警 ' +
          proposal.generation_alert_seconds + ' 秒 · 归档告警 ' + proposal.archive_alert_seconds + ' 秒'));
      }
      if (superAdmin) {
        const path = '/api/admin/provider-capacity/' + provider;
        const save = async body => {
          const result = await request(path, { ...body, revision: report.revision }, 'PUT');
          updateRevision(result.revision);
          await load();
          status.textContent = '已保存 ' + names[provider] + ' 的容量配置。';
        };
        if (proposal) pane.append(action('应用' + names[provider] + '实测建议',
          () => save({ mode: 'measured', samples: metrics.samples, expected: proposal, health })));
        const editor = form(pane, () => save({ mode: 'manual', settings: values(editor) }), '保存' + names[provider] + '策略');
        editor.classList.add('two');
        for (const [label, field, min, maximum] of fields) {
          const max = field === 'max_active' && provider === 'runninghub' ? 12 : maximum;
          input(editor, label, field, { type: 'number', min, max, required: true, value: metrics.settings[field] });
        }
        if (provider !== 'runninghub') {
          const specs = element('details');
          specs.append(element('summary', '分规格并发上限'), element('p', '留空时使用渠道并发限制。'));
          const prefix = provider + '/';
          const specEditor = form(specs, async () => {
            const settings = Object.fromEntries(Object.entries(report.spec_slot_limits).filter(([key]) => !key.startsWith(prefix)));
            for (const [key, value] of Object.entries(values(specEditor))) {
              if (Number.isInteger(value)) settings[key] = value;
            }
            const saved = await request('/api/admin/settings', { revision: report.revision, spec_slot_limits: settings }, 'PUT');
            updateRevision(saved.revision);
            await load();
            status.textContent = '已保存 ' + names[provider] + ' 的分规格并发。';
          }, '保存分规格并发');
          for (const model of models) for (const resolution of ['480p', '720p', '1080p', '4k']) {
            const key = prefix + model + '/' + resolution;
            input(specEditor, model + ' ' + resolutionLabel(resolution), key,
              { type: 'number', min: 1, max: 40, value: report.spec_slot_limits[key] ?? '' });
          }
          pane.append(specs);
        }
      }
      list.append(pane);
    }
  }
  await load();
}

async function jobs(host, url) {
  const box = card('全部任务', host);
  const filters = element('form', undefined, 'inline');
  const query = input(filters, '任务名称或单号', 'q');
  query.value = url.searchParams.get('q') || '';
  const status = input(filters, '任务状态', 'status', { options: statusOptions });
  const findOwner = input(filters, '搜索账号', 'find_owner', { type: 'search', maxLength: 120 });
  const owner = input(filters, '账号', 'owner', { options: [['', '全部账号']] });
  filters.append(element('button', '查询'));
  const output = element('div');
  box.append(filters, output);
  let version = 0;
  async function load(offset = 0) {
    const current = ++version;
    const data = await api('/api/admin/jobs?' + new URLSearchParams({
      q: query.value, status: status.value, owner: owner.value, offset,
    }));
    if (current !== version) return;
    if (!offset) output.replaceChildren();
    output.querySelector('[data-load-more]')?.remove();
    for (const job of data.items) jobLine(output, job);
    if (!data.items.length && !offset) output.append(element('p', '暂无符合筛选条件的任务。'));
    if (data.next_offset !== null) {
      const more = action('加载更多', () => load(data.next_offset));
      more.dataset.loadMore = 'true';
      output.append(more);
    }
  }
  filters.onsubmit = event => {
    event.preventDefault();
    load().catch(error => message(adminMessage, error.message, true));
  };
  await mountAccountPicker(findOwner, owner, url.searchParams.get('owner') || '');
  await load();
}

async function templates(host) {
  const [overview, listing] = await Promise.all([api('/api/admin/overview'), api('/api/admin/templates')]);
  const { settings, video_options: { durations, resolutions, ratios } } = overview;
  const box = card('复刻模板', host);
  const template = form(box, async () => {
    const body = values(template);
    await request('/api/admin/templates', { ...body, duration: Number(body.duration) }, 'PUT');
    window.dispatchEvent(new Event('workspace-templates-change'));
    await refreshTab('templates');
  });
  const id = document.createElement('input');
  id.type = 'hidden'; id.name = 'id'; template.append(id);
  input(template, '模板名称', 'title', { required: true, maxLength: 60 });
  input(template, '复刻要求', 'brief', { required: true, rows: 3, maxLength: 120 });
  input(template, '授权示例视频直链（选填）', 'example_url', {
    type: 'url', maxLength: 2048, placeholder: 'https://…/example.mp4',
  });
  const model = input(template, '模型', 'model', { options: models, value: settings.default_model });
  const duration = input(template, '时长', 'duration', { options: [] });
  fillDurations(duration, durations[model.value], settings.default_duration);
  model.addEventListener('change', () => fillDurations(duration, durations[model.value], duration.value));
  input(template, '清晰度', 'resolution', { options: resolutions.map(value => [value, resolutionLabel(value)]), value: settings.default_resolution });
  input(template, '画幅', 'ratio', { options: ratios.map(value => [value, ratioLabel(value)]), value: settings.default_ratio });
  input(template, '生成音频', 'audio', { type: 'checkbox' });
  input(template, '在爆款库发布', 'enabled', { type: 'checkbox', value: true });
  const defaults = values(template);
  template.append(action('新建模板', () => {
    fillDurations(duration, durations[defaults.model], defaults.duration);
    setFields(template, defaults);
  }));
  for (const item of listing.items) {
    row(box, item.title, [item.enabled ? '已发布' : '草稿', videoOptionsLabel(item)].join(' · ')).append(action('编辑', () => {
      fillDurations(duration, durations[item.model], item.duration);
      setFields(template, { ...item, resolution: item.resolution || defaults.resolution, ratio: item.ratio || defaults.ratio });
    }));
  }
}

async function assets(host) {
  const payload = await api('/api/admin/assets');
  const scene = card('场景素材', host);
  for (const item of payload.scenes) {
    const id = encodeURIComponent(item.id);
    row(scene, item.name, item.shared ? '共享场景' : '个人场景').append(
      url('/api/scenes/' + id + '/image', '查看图片'),
      action(item.shared ? '收回共享' : '共享到场景库', async () => {
        await request('/api/admin/scenes/' + id, { shared: !item.shared }, 'PATCH');
        window.dispatchEvent(new Event('workspace-scenes-change'));
        refreshTab('assets');
      }),
    );
  }
  if (!payload.scenes.length) scene.append(element('p', '场景素材可从创作端上传。'));
  const people = card('已记录的方舟人物素材', host);
  for (const item of payload.portraits) {
    row(people, item.label, item.username + ' · ' + item.asset_id).append(action('移除记录', async () => {
      if (!confirm('移除金颜里的素材引用记录？')) return;
      await api('/api/admin/portraits/' + encodeURIComponent(item.id), { method: 'DELETE' });
      refreshTab('assets');
    }));
  }
  if (!payload.portraits.length) people.append(element('p', '用户可在「我的人物」保存方舟已授权的素材 ID。'));
}

async function users(host) {
  await mountUserDirectory(host, actor);
}

async function announcements(host) {
  const { panel, header } = section('公告列表');
  const add = button('＋ 新建公告', 'primary');
  const result = node('p', '', 'message panel-message');
  result.role = 'status';
  header.append(add);
  panel.append(result);
  host.append(panel);
  const { dialog, title, content } = drawer(host);
  const list = filteredTable(panel, {
    labels: ['公告', '状态', '最近更新', '操作'],
    path: '/api/admin/notices',
    filters: [['搜索公告', 'q', { type: 'search', placeholder: '标题或正文', maxLength: 120 }],
      ['状态', 'status', { options: [['', '全部状态'], ['published', '已发布'], ['draft', '草稿']] }]],
    render(body, item) {
      const identity = node('div', undefined, 'table-description');
      identity.append(node('strong', item.title), node('span', item.body, 'line-clamp'));
      const edit = button('编辑', 'quiet');
      edit.onclick = () => showEditor(item);
      rowCells(body, [identity, pill(item.published ? '已发布' : '草稿', item.published ? 'green' : 'neutral'), timestamp(item.updated_at), edit]);
    },
  });
  panel.querySelector('.table-scroll').classList.add('mobile-records');
  function showEditor(item = {}) {
    title.textContent = item.id ? '编辑公告' : '新建公告';
    const editor = node('form', undefined, 'fields');
    const subject = labelled(editor, '公告标题', 'title', { required: true, maxLength: 80, value: item.title || '' });
    const body = labelled(editor, '正文', 'body', { multiline: true, rows: 7, required: true, maxLength: 3000, value: item.body || '' });
    const state = labelled(editor, '发布状态', 'state', { options: [['draft', '草稿'], ['published', '已发布']] });
    state.value = item.published ? 'published' : 'draft';
    submitForm(editor, '保存公告', async () => {
      await request('/api/admin/notices', { id: item.id, updated_at: item.updated_at,
        title: subject.value.trim(), body: body.value.trim(), published: state.value === 'published' }, 'PUT');
      dialog.close();
      statusLine(result, '公告已保存。');
      await list.load();
    }, { cancel: () => dialog.close() });
    content.replaceChildren(editor);
    dialog.showModal();
    subject.focus();
  }
  add.onclick = () => showEditor();
  await list.load(1);
}

async function feedbackInbox(host) {
  const { panel } = section('反馈列表');
  const result = node('p', '', 'message panel-message');
  result.role = 'status';
  panel.append(result);
  host.append(panel);
  const { dialog, title, content } = drawer(host);
  const list = filteredTable(panel, {
    labels: ['反馈内容', '提交账号', '状态', '最近更新', '操作'],
    path: '/api/admin/feedback',
    filters: [['搜索反馈', 'q', { type: 'search', placeholder: '账号、内容或关联编号', maxLength: 120 }],
      ['状态', 'status', { options: [['', '全部状态'], ['open', '待处理'], ['closed', '已处理']] }]],
    render(body, item) {
      const view = button('查看与回复', 'quiet');
      view.onclick = () => showFeedback(item);
      rowCells(body, [node('div', item.message, 'line-clamp'), item.username,
        pill(item.state === 'closed' ? '已处理' : '待处理', item.state === 'closed' ? 'green' : 'amber'), timestamp(item.updated_at), view]);
    },
  });
  panel.querySelector('.table-scroll').classList.add('mobile-records');
  function showFeedback(item) {
    title.textContent = item.username + '的反馈';
    content.replaceChildren(node('p', item.message, 'feedback-message'), node('p', '最近更新 · ' + timestamp(item.updated_at)));
    const links = node('div', undefined, 'actions detail-links');
    if (item.job_id) links.append(url('/admin/settings?q=' + encodeURIComponent(item.job_id) + '#jobs', '查看关联任务'));
    if (item.request_id) links.append(url('/admin/logs?q=' + encodeURIComponent(item.request_id) + '&kind=requests', '查看请求日志'));
    if (links.childElementCount) content.append(links);
    const editor = node('form', undefined, 'fields drawer-section');
    const reply = labelled(editor, '回复', 'reply', { multiline: true, rows: 5, maxLength: 2000, value: item.reply });
    const state = labelled(editor, '处理状态', 'status', { options: [['open', '待处理'], ['closed', '已处理']] });
    state.value = item.state;
    submitForm(editor, '保存回复', async () => {
      await request('/api/admin/feedback/' + encodeURIComponent(item.id),
        { reply: reply.value.trim(), closed: state.value === 'closed', updated_at: item.updated_at }, 'PATCH');
      dialog.close();
      statusLine(result, '反馈已更新。');
      await list.load();
    }, { cancel: () => dialog.close() });
    content.append(editor);
    dialog.showModal();
  }
  await list.load(1);
}

function money(fen) {
  return '¥' + (fen / 100).toFixed(2);
}

function parseCurrency(text) {
  if (!/^\d{1,8}(\.\d{1,2})?$/.test(text)) throw new Error('金额最多保留两位小数。');
  const [yuan, cents = ''] = text.split('.');
  return Number(yuan) * 100 + Number(cents.padEnd(2, '0'));
}

function balanceLine(data) {
  return '当前余额 ' + data.balance + ' 积分 · 已预留 ' + data.held + ' · 可用 ' + data.available;
}

function creditHistory(host, entries) {
  host.replaceChildren();
  for (const entry of entries) {
    row(host, (entry.delta > 0 ? '+' : '') + entry.delta + ' 积分',
      [entry.reason, new Date(entry.created_at * 1000).toLocaleString()].join(' · '));
  }
  if (!entries.length) host.append(element('p', '暂无积分流水。'));
}

function costRow(host, job, refresh) {
  const status = job.amount_fen !== null ? '已核实 ' + money(job.amount_fen)
    : job.provider_cost_pending ? '待核账' : '尚无供应商计费记录';
  const usage = job.provider_usage ? Object.entries(job.provider_usage).map(([key, value]) => key + ' ' + value).join('，')
    : '暂无供应商用量';
  const item = row(host, job.title, [job.owner || '历史任务', job.model, videoOptionsLabel(job), status, usage].filter(Boolean).join(' · '));
  item.append(element('p', '上游单号 ' + (job.task_id || '—') + ' · 任务编号 ' + job.id));
  if (job.points != null) {
    const states = { pending: '待结算', settled: '已结算', released: '已释放' };
    item.append(element('p', (job.points_account_type === 'internal' ? '内部用量 ' : '用户积分 ')
      + job.points + ' · ' + states[job.points_state]));
  }

  if (job.closure_evidence) item.append(element('p', '任务终止依据 ' + job.closure_evidence));
  if (!superAdmin || !job.task_id && !['failed', 'cancelled', 'expired'].includes(job.state)) return;
  const details = element('details');
  details.append(element('summary', job.evidence ? '查看或更正费用凭证' : '登记费用凭证'));
  item.append(details);
  let revision = job.revision;
  const record = form(details, async () => {
    const payload = values(record);
    const amount_fen = parseCurrency(payload.amount);
    const result = await request('/api/admin/billing/' + encodeURIComponent(job.id),
      { amount_fen, evidence: payload.evidence, revision }, 'PUT');
    revision = result.revision;
    await refresh();
  }, '确认并登记');
  input(record, '核实金额（元）', 'amount', {
    required: true, maxLength: 11, value: job.amount_fen === null ? '' : (job.amount_fen / 100).toFixed(2),
  });
  input(record, '账单明细号或零费用依据', 'evidence', { required: true, maxLength: 240, value: job.evidence || '' });
  if (job.evidence) {
    const history = element('div');
    details.append(action('查看凭证版本', async () => {
      const { items } = await api('/api/admin/billing/' + encodeURIComponent(job.id) + '/evidence');
      history.replaceChildren();
      for (const entry of items) row(history, '版本 ' + entry.revision + ' · ' + money(entry.amount_fen), entry.evidence);
    }), history);
  }
}

async function billing(host, url) {
  const nav = node('nav', undefined, 'tabs secondary-tabs');
  nav.setAttribute('aria-label', '计费分区');
  host.append(nav);
  const points = card('账号积分', host);
  points.hidden = !superAdmin;
  const pointsBalance = element('p', '选择账号查看积分余额和流水。');
  const ledger = element('div');
  let pending = null;
  const adjustment = form(points, async () => {
    const payload = values(adjustment);
    const key = JSON.stringify(payload);
    if (!pending || pending.key !== key) pending = { key, id: crypto.randomUUID().replaceAll('-', '') };
    const reply = await request('/api/admin/credits/' + encodeURIComponent(payload.owner), {
      delta: payload.delta, reason: payload.reason, request_id: pending.id,
    });
    pending = null;
    adjustment.elements.delta.value = '';
    adjustment.elements.reason.value = '';
    await loadCredits();
    return { message: '调整已登记，余额 ' + reply.balance + ' 积分' };
  }, '登记积分调整');
  const findCreditOwner = input(adjustment, '搜索账号', 'find_owner', { type: 'search', maxLength: 120 });
  const account = input(adjustment, '账号', 'owner', { options: [['', '选择账号']], required: true });
  input(adjustment, '调整积分（正数增加，负数减少）', 'delta', { type: 'number', min: -1000000, max: 1000000, required: true });
  input(adjustment, '调整原因', 'reason', { required: true, maxLength: 160 });
  points.append(pointsBalance, ledger);
  async function loadCredits() {
    const owner = account.value;
    if (!owner) {
      pointsBalance.textContent = '选择账号查看积分余额和流水。';
      ledger.replaceChildren();
      return;
    }
    const data = await api('/api/admin/credits/' + encodeURIComponent(owner));
    if (account.value !== owner) return;
    pointsBalance.textContent = balanceLine(data);
    creditHistory(ledger, data.entries);
  }
  account.onchange = () => loadCredits().catch(error => message(adminMessage, error.message, true));

  const costs = card('供应商费用核账', host);
  const options = element('form', undefined, 'inline');
  const findBillOwner = input(options, '搜索账号', 'find_bill_owner', { type: 'search', maxLength: 120 });
  const filter = input(options, '按账号筛选', 'billOwner', { options: [['', '全部账号']] });
  const state = input(options, '核账状态', 'billState', { options: [
    ['', '全部状态'], ['pending', '待核账'], ['confirmed', '已核实'], ['zero', '已核实零费用'], ['unsubmitted', '尚无计费记录'],
  ] });
  const query = input(options, '任务名称、单号或凭证', 'billQuery', { maxLength: 160 });
  options.append(element('button', '查询'));
  const summary = node('div', undefined, 'billing-metrics');
  const output = element('div');
  costs.append(options, summary, output);
  const selectedOwner = url.searchParams.get('owner') || '';
  await Promise.all([mountAccountPicker(findBillOwner, filter, selectedOwner),
    superAdmin ? mountAccountPicker(findCreditOwner, account, selectedOwner) : Promise.resolve()]);
  let filters = { owner: filter.value, state: '', q: '' };
  let costRequest = 0;
  async function loadCosts(offset = 0) {
    const current = ++costRequest;
    const data = await api('/api/admin/billing?' + new URLSearchParams({ ...filters, offset }));
    if (current !== costRequest) return;
    const total = data.totals;
    summary.replaceChildren(metrics([
      ['任务数', count(total.tasks), 'violet'], ['待核账', count(total.pending), 'amber'],
      ['已确认供应商费用', total.confirmed ? money(total.confirmed_fen) : '—', 'blue'],
      ['外部结算积分', count(total.charged_points), 'green'],
    ]), element('p', count(total.with_usage) + ' 条有用量 · 内部记账 ' + count(total.internal_points) + ' 积分'));
    if (!offset) output.replaceChildren();
    output.querySelector('[data-load-more]')?.remove();
    for (const job of data.items) costRow(output, job, loadCosts);
    if (!offset && !data.items.length) output.append(element('p', '暂无任务费用记录。'));
    if (data.next_offset !== null) {
      const more = action('加载更多', () => loadCosts(data.next_offset));
      more.dataset.loadMore = 'true';
      output.append(more);
    }
  }
  options.onsubmit = event => {
    event.preventDefault();
    filters = { owner: filter.value, state: state.value, q: query.value.trim() };
    loadCosts().catch(error => message(adminMessage, error.message, true));
  };
  if (!superAdmin) {
    nav.hidden = true;
    await loadCosts();
    return;
  }
  const importPanel = element('details');
  importPanel.append(element('summary', '导入供应商账单'));
  const importStatus = element('div');
  importStatus.setAttribute('role', 'status');
  let reviewedCsv = '';
  const confirmImport = action('确认登记全部可匹配明细', async () => {
    if (csvInput.value.trim() !== reviewedCsv) throw new Error('内容已更新，请先重新预览。');
    const report = await request('/api/admin/billing/import', { csv: reviewedCsv, apply: true });
    reviewedCsv = '';
    confirmImport.disabled = true;
    confirmImport.hidden = true;
    importStatus.replaceChildren(element('p', '本次新增 ' + report.written + ' 条凭证。'));
    await loadCosts();
  });
  confirmImport.disabled = true;
  const previewImport = form(importPanel, async () => {
    reviewedCsv = '';
    confirmImport.disabled = true;
    importStatus.replaceChildren();
    const csv = csvInput.value.trim();
    const report = await request('/api/admin/billing/import', { csv, apply: false });
    const states = { new: '可登记', unchanged: '已登记', conflict: '与已登记凭证冲突',
      duplicate: '表内重复', unmatched: '找不到同渠道原单' };
    const list = element('ul');
    for (const item of report.items) {
      list.append(element('li', '第 ' + item.line + ' 行 · ' + item.provider + ' · ' + item.task_id
        + ' · ' + money(item.amount_fen) + ' · ' + states[item.status]));
    }
    importStatus.replaceChildren(list);
    if (report.allowed && csvInput.value.trim() === csv) {
      reviewedCsv = csv;
      confirmImport.hidden = false;
      confirmImport.disabled = !report.items.some(item => item.status === 'new');
    }
  }, '预览匹配结果');
  const csvInput = input(previewImport, '复制 CSV 明细（金额单位为分）', 'csv', {
    rows: 5, required: true, maxLength: 28000, placeholder: 'provider,task_id,amount_fen,evidence',
  });
  csvInput.addEventListener('input', () => {
    reviewedCsv = '';
    confirmImport.disabled = true;
  });
  importPanel.append(importStatus, confirmImport);
  costs.insertBefore(importPanel, options);
  const holds = card('超时积分预留', host);
  const tabs = [['供应商核账', costs, loadCosts], ['账号积分', points, loadCredits],
    ['超时积分预留', holds, () => holdReview(holds)]];
  const visited = new Set();
  const controls = tabs.map(([label]) => button(label));
  function select(index) {
    tabs.forEach(([, pane], i) => {
      pane.hidden = i !== index;
      if (i === index) controls[i].setAttribute('aria-current', 'page');
      else controls[i].removeAttribute('aria-current');
    });
    if (visited.has(index)) return Promise.resolve();
    visited.add(index);
    return tabs[index][2]().catch(error => {
      visited.delete(index);
      throw error;
    });
  }
  nav.append(...controls);
  controls.forEach((control, index) => {
    control.onclick = () => select(index).catch(error => message(adminMessage, error.message, true));
  });
  await select(account.value ? 1 : 0);
}

async function holdReview(host, offset = 0) {
  const result = await api('/api/admin/billing/holds?' + new URLSearchParams({ offset }));
  host.replaceChildren(element('h2', '超时积分预留'));
  if (superAdmin) host.append(url('/api/admin/billing/holds.csv', '下载待复核 CSV'));
  if (!result.items.length) host.append(element('p', '当前无超过 6 小时的待核对积分预留。'));
  for (const job of result.items) {
    const item = row(host, job.username + ' · ' + job.points + ' 积分',
      [job.state, new Date(job.held_since * 1000).toLocaleString('zh-CN'), job.reviewer_name || '未分派'].join(' · '));
    item.append(url('/admin?job=' + encodeURIComponent(job.job_id), '核对任务 ' + job.job_id));
    if (!superAdmin) continue;
    const editor = form(item, async () => {
      await request('/api/admin/billing/holds/' + job.job_id,
        { reviewer: editor.elements.reviewer.value, updated_at: job.updated_at }, 'PUT');
      await holdReview(host, offset);
    }, '保存复核人员');
    input(editor, '复核人员', 'reviewer', { options: [['', '未分派'], ...result.reviewers.map(item => [item.id, item.username])],
      value: job.reviewer || '' });
  }
  if (offset) host.append(action('上一页', () => holdReview(host, Math.max(0, offset - 50))));
  if (result.next_offset != null) host.append(action('下一页', () => holdReview(host, result.next_offset)));
}

async function pointRates(host) {
  const rates = await api('/api/admin/billing/rules');
  const rateCard = card('模型积分定价', host);
  rateCard.append(element('p', '分辨率费率留空时使用默认每秒积分。音频按生成时长计算，参考视频时长经核验后向上取整到秒。'));
  for (const rate of rates.items) {
    const item = row(rateCard, rate.model, '规则版本 ' + rate.revision);
    let revision = rate.revision;
    const edit = form(item, async () => {
      const { points_per_second, enabled, audio_per_second, reference_per_second, ...overrides } = values(edit);
      const resolutions = Object.fromEntries(Object.entries(overrides).filter(([, value]) => Number.isInteger(value)));
      const result = await request('/api/admin/billing/rules/' + encodeURIComponent(rate.model),
        { points_per_second, enabled, revision, pricing: { resolutions, audio_per_second, reference_per_second } }, 'PUT');
      revision = result.revision;
      item.querySelector('p').textContent = '规则版本 ' + revision;
      window.dispatchEvent(new Event('workspace-config-change'));
    });
    edit.classList.add('two');
    input(edit, '每秒积分', 'points_per_second', { type: 'number', min: 0, max: 100000, required: true,
      value: rate.points_per_second });
    input(edit, '启用积分规则', 'enabled', { type: 'checkbox', value: rate.enabled });
    for (const resolution of ['480p', '720p', '1080p', '4k']) {
      input(edit, resolutionLabel(resolution) + ' 每秒积分', resolution, { type: 'number', min: 0, max: 100000,
        value: rate.pricing.resolutions?.[resolution] ?? '' });
    }
    input(edit, '音频附加积分 / 秒', 'audio_per_second', { type: 'number', min: 0, max: 100000, required: true,
      value: rate.pricing.audio_per_second ?? 0 });
    input(edit, '参考视频积分 / 秒', 'reference_per_second', { type: 'number', min: 0, max: 100000, required: true,
      value: rate.pricing.reference_per_second ?? 0 });
  }
}

async function pointOrders(host) {
  const [packages, orders] = await Promise.all([api('/api/admin/point-packages'), api('/api/admin/point-orders')]);
  const packageCard = card('积分套餐', host);
  let current = null;
  const editor = form(packageCard, async () => {
    const payload = values(editor);
    await request('/api/admin/point-packages', {
      ...payload, id: current?.id, revision: current?.revision || 0, amount_fen: parseCurrency(payload.price),
    }, 'PUT');
    invalidateAccount('account-wallet');
    await refreshTab('orders');
  }, '保存套餐');
  input(editor, '套餐名称', 'title', { maxLength: 60, required: true });
  input(editor, '发放积分', 'points', { type: 'number', min: 1, max: 1000000, required: true });
  input(editor, '套餐金额（元）', 'price', { required: true, maxLength: 11 });
  input(editor, '向用户开放', 'enabled', { type: 'checkbox' });
  editor.append(action('新建套餐', () => {
    current = null;
    editor.reset();
  }));
  for (const item of packages.items) {
    row(packageCard, item.title, [item.points + ' 积分', money(item.amount_fen), item.enabled ? '已开放' : '未开放'].join(' · '))
      .append(action('编辑套餐', () => {
        current = item;
        setFields(editor, { ...item, price: (item.amount_fen / 100).toFixed(2) });
      }));
  }
  const ordersCard = card('积分订单核对', host);
  ordersCard.append(element('p', '按实收金额和独立收款流水号核对，确认后发放订单中的积分。'));
  const list = element('div');
  ordersCard.append(list);
  function renderOrders(payload) {
    list.querySelector('[data-load-more]')?.remove();
    if (!payload.items.length && !list.childElementCount) list.append(element('p', '暂无积分订单。'));
    for (const item of payload.items) {
      const status = { pending: '待核款', paid: '已到账', cancelled: '已取消' };
      const detail = row(list, item.package_title,
        [item.username, item.points + ' 积分', money(item.amount_fen),
          item.reversed_at ? '已冲正' : item.overdue ? '已过付款期限' : status[item.state], item.id].join(' · '));
      if (item.receipt) detail.append(element('p', '核款流水 ' + item.receipt));
      if (item.reversed_at) detail.append(element('p', '冲正凭证 ' + item.reverse_evidence));
      if (item.state === 'paid' && !item.reversed_at) {
        const reversal = element('details');
        reversal.append(element('summary', '登记错账或退款后的积分冲正'));
        const reverse = form(reversal, async () => {
          if (!confirm('按原订单扣回 ' + item.points + ' 积分？')) return;
          await request('/api/admin/point-orders/' + encodeURIComponent(item.id) + '/reverse', values(reverse));
          invalidateAccount('account-wallet');
          await refreshTab('orders');
        }, '确认冲正积分');
        input(reverse, '已核实的错账或退款凭证', 'evidence', { required: true, minLength: 8, maxLength: 240 });
        detail.append(reversal);
      }
      if (item.state !== 'pending') continue;
      const check = form(detail, async () => {
        const { receipt, amount, late_review } = values(check);
        await request('/api/admin/point-orders/' + encodeURIComponent(item.id) + '/confirm',
          { receipt, amount_fen: parseCurrency(amount), late_review });
        invalidateAccount('account-wallet');
        await refreshTab('orders');
      }, '确认到账并发放');
      check.classList.add('two');
      input(check, '实收金额（元）', 'amount', { required: true, maxLength: 11 });
      input(check, '收款流水号', 'receipt', { required: true, maxLength: 120 });
      if (item.overdue) input(check, '迟到付款核实依据', 'late_review', { required: true, minLength: 8, maxLength: 240 });
    }
    if (payload.next_offset !== null) {
      const more = action('更多订单', async () => {
        renderOrders(await api('/api/admin/point-orders?offset=' + payload.next_offset));
      });
      more.dataset.loadMore = 'true';
      list.append(more);
    }
  }
  renderOrders(orders);
}

function showOperation(item, { dialog, title, content }, date) {
  title.textContent = item.action_label;
  content.replaceChildren(node('p', (item.username || '系统') + ' · ' + date, 'audit-byline'));
  if (item.subject_name) content.append(node('p', item.subject_name, 'audit-subject'));
  if (item.summary) content.append(node('p', item.summary));
  if (item.target) {
    const related = node('section', undefined, 'drawer-section audit-reference');
    const heading = node('h3', item.target_label || '关联编号');
    const value = node('code', item.target, 'mono');
    const copy = button('复制', 'quiet');
    const feedback = node('span', '', 'audit-copy-result');
    feedback.role = 'status';
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(item.target);
        feedback.textContent = '已复制';
      } catch {
        const range = document.createRange();
        range.selectNodeContents(value);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        feedback.textContent = '已选中，可手动复制';
      }
    };
    related.append(heading, value, copy, feedback);
    content.append(related);
  }
  const raw = node('details', undefined, 'drawer-section audit-raw');
  raw.append(node('summary', '技术详情'), node('p', '动作代码'), node('code', item.action, 'mono'));
  if (item.detail) {
    let detail = item.detail;
    try { detail = JSON.stringify(JSON.parse(detail), null, 2); } catch { /* Historical logs may use plain text. */ }
    raw.append(node('p', '原始记录'), node('pre', detail));
  }
  content.append(raw);
  dialog.showModal();
}

async function operations(host, url) {
  const { panel } = section('操作日志');
  host.append(panel);
  const search = node('form', undefined, 'filter-bar');
  const query = labelled(search, '搜索日志', 'q', { type: 'search', maxLength: 120, placeholder: '账号、操作、任务标题或编号' });
  const kind = labelled(search, '日志分类', 'kind', { options: [
    ['', '全部日志'], ['requests', '异常请求'], ['accounts', '账号与权限'], ['settings', '后台配置'],
    ['billing', '积分与费用'], ['tasks', '任务与素材'], ['communications', '公告与反馈'],
  ] });
  const filters = url.searchParams;
  query.value = filters.get('q') || '';
  kind.value = filters.get('kind') || '';
  const submit = button('查询', 'secondary');
  submit.type = 'submit';
  const reset = button('重置', 'quiet');
  const actions = node('div', undefined, 'actions filter-actions');
  actions.append(submit, reset);
  search.append(actions);
  const { body, wrap } = table(['时间', '操作账号', '操作', '说明', '详情']);
  wrap.classList.add('mobile-records', 'audit-records');
  const footer = node('div', undefined, 'table-footer');
  const result = node('p');
  result.role = 'status';
  const more = button('加载更多');
  more.hidden = true;
  footer.append(result, more);
  panel.append(search, wrap, footer);
  const details = drawer(host);
  const dateFormat = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  let version = 0;
  let cursor = null;
  async function load(before = null) {
    const current = ++version;
    const args = new URLSearchParams({ q: query.value.trim(), kind: kind.value });
    if (before !== null) args.set('before', before);
    result.textContent = '正在读取…';
    more.disabled = true;
    let response;
    try {
      response = await api('/api/admin/operations?' + args);
    } catch (error) {
      if (current === version) statusLine(result, error.message, true);
      return;
    } finally {
      if (current === version) more.disabled = false;
    }
    if (current !== version) return;
    if (before === null) body.replaceChildren();
    for (const item of response.items) {
      const date = dateFormat.format(item.created_at * 1000);
      const label = item.action_label || '其他操作';
      const view = button('查看详情', 'quiet');
      view.setAttribute('aria-label', '查看详情 · ' + label + (item.subject_name ? ' · ' + item.subject_name : ''));
      view.onclick = () => showOperation({ ...item, action_label: label }, details, date);
      const description = node('div', undefined, 'audit-description');
      if (item.subject_name) description.append(node('strong', item.subject_name));
      if (item.summary || !item.subject_name) description.append(node('span', item.summary || '—'));
      rowCells(body, [date, item.username || '系统',
        pill(label, item.action === 'request' ? 'amber' : 'neutral'), description, view]);
    }
    if (!before && !response.items.length) empty(body, 5, '没有符合当前条件的日志。');
    cursor = response.next_before;
    more.hidden = cursor === null;
    statusLine(result, response.items.length ? '已加载 ' + count(body.rows.length) + ' 条' : '没有更多日志');
  }
  search.onsubmit = event => { event.preventDefault(); void load(); };
  kind.onchange = () => load();
  reset.onclick = () => { search.reset(); void load(); };
  more.onclick = () => load(cursor);
  await load();
}

const tabs = {
  overview, routing, settings, jobs, templates, assets, users, announcements, feedback: feedbackInbox,
  operations, billing, pricing: pointRates, orders: pointOrders,
};
const cachedTabs = new Map();
let activeEntry = null;
const accountLoads = new Map();
let accountMounted = false;
let accountContext = '';

function identifyTab(url) {
  const route = managementRoute(url, actor);
  if (!route || route.name === 'account' || actor?.role !== 'admin') return null;
  const search = ['jobs', 'billing', 'operations'].includes(route.name) ? url.search : '';
  return { ...route, key: route.name + search };
}

function mountTab(route, url, replace = false) {
  const { key, name } = route;
  if (!replace && cachedTabs.has(key)) return cachedTabs.get(key);
  const panel = node('div', undefined, 'admin-tab');
  panel.hidden = true;
  const entry = { key, name, url, panel, loaded: false };
  entry.pending = Promise.resolve().then(() => tabs[name](panel, url)).then(() => {
    entry.loaded = true;
    if (!panel.isConnected) runtime.append(panel);
  }).catch(error => {
    if (cachedTabs.get(key) === entry) cachedTabs.delete(key);
    throw error;
  });
  if (!replace) {
    cachedTabs.set(key, entry);
    // Deep-linked searches can create extra panels. Keep the visited ordinary tabs.
    const searchEntries = [...cachedTabs.values()].filter(item => item.key.includes('?') && item.loaded && item !== activeEntry);
    if (searchEntries.length > 12) {
      const oldest = searchEntries[0];
      cachedTabs.delete(oldest.key);
      oldest.panel.remove();
    }
  }
  return entry;
}

function invalidateTabs(name) {
  for (const [key, entry] of cachedTabs) {
    if (entry.name !== name || entry === activeEntry) continue;
    cachedTabs.delete(key);
    entry.pending.then(() => entry.panel.remove(), () => {});
  }
}

async function refreshTab(name) {
  invalidateTabs(name);
  const previous = activeEntry;
  if (previous?.name !== name) return;
  if (!previous.loaded) {
    await showAdmin(previous.url);
    return;
  }
  if (previous.refreshing) return;
  previous.refreshing = true;
  const replacement = mountTab(previous, previous.url, true);
  byId('admin-refresh').disabled = true;
  try {
    await replacement.pending;
    cachedTabs.set(previous.key, replacement);
    previous.panel.remove();
    if (activeEntry === previous) {
      activeEntry = replacement;
      replacement.panel.hidden = false;
      message(adminMessage);
    }
  } catch (error) {
    if (activeEntry === previous) message(adminMessage, error.message, true);
  } finally {
    previous.refreshing = false;
    if (activeEntry === previous || activeEntry === replacement) byId('admin-refresh').disabled = false;
  }
}

function setActor(user) {
  actor = user;
  superAdmin = Boolean(user.is_super_admin);
}

export function prefetchManagement(user, url) {
  setActor(user);
  const route = identifyTab(url);
  if (route) return mountTab(route, url).pending.catch(() => {});
}

export function hideManagement() {
  if (activeEntry) {
    for (const dialog of activeEntry.panel.querySelectorAll('dialog[open]')) dialog.close();
    for (const video of activeEntry.panel.querySelectorAll('video')) video.pause();
    activeEntry.panel.hidden = true;
    activeEntry = null;
  }
}

async function showAdmin(url) {
  const route = identifyTab(url);
  const entry = mountTab(route, url);
  if (activeEntry !== entry) hideManagement();
  activeEntry = entry;
  const [title, subtitle] = tabHeadings[entry.name];
  byId('admin-title').textContent = route.group === 'users' ? route.title : title;
  byId('admin-subtitle').textContent = subtitle;
  message(adminMessage, entry.loaded ? '' : '正在读取…');
  byId('admin-refresh').disabled = false;
  byId('admin-refresh').onclick = () => {
    if (activeEntry.panel.dataset.dirty === 'true' && !confirm('刷新会丢弃本页未保存的修改。确定刷新？')) return;
    return refreshTab(activeEntry.name);
  };
  byId('admin-nav').hidden = route.group !== 'settings';
  byId('user-admin-nav').hidden = route.group !== 'users';
  for (const link of byId('admin-page').querySelectorAll('nav [data-tab]')) {
    if (link.dataset.tab === entry.name) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  runtime.setAttribute('aria-busy', String(!entry.loaded));
  if (entry.loaded) entry.panel.hidden = false;
  try {
    await entry.pending;
    if (activeEntry !== entry) return;
    entry.panel.hidden = false;
    message(adminMessage);
  } catch (error) {
    if (activeEntry === entry) message(adminMessage, error.message, true);
  } finally {
    if (activeEntry === entry) runtime.removeAttribute('aria-busy');
  }
}

const accountPanels = {
  'account-wallet': () => loadOwnWallet(actor),
  'account-feedback': async () => {
    const feedback = await api('/api/feedback');
    const list = byId('my-feedback');
    list.replaceChildren();
    for (const item of feedback.items) row(list, item.state === 'closed' ? '已处理' : '等待处理',
      [item.message, item.reply].filter(Boolean).join('\n'));
    if (!feedback.items.length) list.append(element('p', '暂无反馈记录。'));
  },
  'account-notices': async () => {
    const notices = await api('/api/notices');
    const list = byId('notices');
    list.replaceChildren();
    for (const item of notices.items) row(list, item.title, item.body);
    if (!notices.items.length) list.append(element('p', '暂无公告。'));
  },
};

function invalidateAccount(id) {
  accountLoads.delete(id);
}

function loadAccountPanel(id) {
  if (!accountPanels[id]) return Promise.resolve();
  if (!accountLoads.has(id)) {
    accountLoads.set(id, accountPanels[id]().catch(error => {
      accountLoads.delete(id);
      throw error;
    }));
  }
  return accountLoads.get(id);
}

function bindAccount(user) {
  byId('account-name').textContent = user.username + ' · ' + (user.role === 'admin' ? '管理员' : '用户');
  const password = byId('password-form');
  password.onsubmit = async event => {
    event.preventDefault();
    const button = password.querySelector('button');
    if (button.disabled) return;
    button.disabled = true;
    try {
      await request('/api/account/password', values(password));
      password.reset();
      message(password.querySelector('.message'), '密码已更新，其他会话已退出。');
    } catch (error) {
      message(password.querySelector('.message'), error.message, true);
    } finally {
      button.disabled = false;
    }
  };
  const feedback = byId('feedback-form');
  feedback.onsubmit = async event => {
    event.preventDefault();
    const button = feedback.querySelector('button');
    if (button.disabled) return;
    button.disabled = true;
    try {
      await request('/api/feedback', values(feedback));
      feedback.reset();
      invalidateAccount('account-feedback');
      await loadAccountPanel('account-feedback');
      message(feedback.querySelector('.message'), '反馈已提交。');
    } catch (error) {
      message(feedback.querySelector('.message'), error.message, true);
    } finally {
      button.disabled = false;
    }
  };
}

function showAccount(user, url) {
  if (!accountMounted) {
    bindAccount(user);
    accountMounted = true;
  }
  const sections = [...byId('account-page').querySelectorAll('[data-account-panel]')];
  const current = sections.find(section => '#' + section.id === url.hash) || sections[0];
  sections.forEach(section => { section.hidden = section !== current; });
  for (const link of byId('account-page').querySelectorAll('.account-tabs a')) {
    if (link.hash === '#' + current.id) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  if (current.id === 'account-feedback' && accountContext !== url.search) {
    accountContext = url.search;
    const feedback = byId('feedback-form');
    for (const name of ['job_id', 'request_id']) {
      const value = url.searchParams.get(name) || '';
      if (/^[a-f0-9]{32}$/.test(value)) feedback.elements[name].value = value;
    }
  }
  const status = byId('account-message');
  const refresh = byId('account-refresh');
  refresh.hidden = !accountPanels[current.id];
  function load() {
    const selected = () => location.pathname === '/account' && location.hash === url.hash;
    const pending = !accountLoads.has(current.id) && Boolean(accountPanels[current.id]);
    message(status, pending ? '正在读取…' : '');
    refresh.disabled = pending;
    return loadAccountPanel(current.id).then(() => {
      if (selected()) message(status);
    }).catch(error => {
      if (selected()) message(status, error.message, true);
    }).finally(() => {
      if (selected()) refresh.disabled = false;
    });
  }
  refresh.onclick = () => {
    invalidateAccount(current.id);
    return load();
  };
  return load();
}

export function activateManagement(user, url) {
  setActor(user);
  const account = url.pathname === '/account';
  byId('account-page').hidden = !account;
  byId('admin-page').hidden = account || user.role !== 'admin';
  if (account) {
    hideManagement();
    return showAccount(user, url);
  }
  if (user.role === 'admin') return showAdmin(url);
}

window.addEventListener('workspace-wallet-change', () => invalidateAccount('account-wallet'));
window.addEventListener('beforeunload', event => {
  if ([...cachedTabs.values()].some(entry => entry.panel.dataset.dirty === 'true')) {
    event.preventDefault();
    event.returnValue = '';
  }
});

async function loadOwnWallet(user) {
  const [points, packages, orders] = await Promise.all([
    api('/api/account/credits'), api('/api/account/point-packages'), api('/api/account/point-orders'),
  ]);
  byId('account-credit-balance').textContent = balanceLine(points);
  creditHistory(byId('account-credit-records'), points.entries);
  const catalog = byId('account-packages');
  const history = byId('account-orders');
  catalog.replaceChildren();
  history.replaceChildren();
  const status = byId('account-purchase-message');
  if (!packages.items.length) catalog.append(element('p', '暂无开放的积分套餐。'));
  for (const item of packages.items) {
    const shelf = row(catalog, item.title, money(item.amount_fen) + ' · ' + item.points + ' 积分');
    const storageKey = ['jinyan-point-order', user.id, item.id, item.revision].join(':');
    let key = null;
    shelf.append(action('创建积分订单', async () => {
      try { key ||= sessionStorage.getItem(storageKey); } catch {}
      key ||= crypto.randomUUID().replaceAll('-', '');
      try { sessionStorage.setItem(storageKey, key); } catch {}
      const order = await request('/api/account/point-orders', {
        request_id: key, package_id: item.id, revision: item.revision,
      });
      try { sessionStorage.removeItem(storageKey); } catch {}
      message(status, '订单 ' + order.id + ' 已创建，请联系管理员核对线下付款。');
      await loadOwnWallet(user);
    }));
  }
  const states = { pending: '待核款', paid: '已到账', cancelled: '已取消' };
  if (!orders.items.length) history.append(element('p', '暂无积分订单。'));
  for (const order of orders.items) {
    const details = row(history, order.package_title,
      [order.reversed_at ? '已冲正' : order.overdue ? '已过付款期限，请联系管理员' : states[order.state],
        money(order.amount_fen), order.points + ' 积分', order.id].join(' · '));
    if (order.state === 'pending') details.append(action('取消订单', async () => {
      await request('/api/account/point-orders/' + encodeURIComponent(order.id) + '/cancel', {});
      message(status, '订单已取消。');
      await loadOwnWallet(user);
    }));
  }
}
