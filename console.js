import { api, el } from './generation.js';
import { mountManagementNavigation } from './management-nav.js';

const byId = id => document.getElementById(id);
const runtime = byId('admin-content');
const adminMessage = byId('admin-message');
const models = ['seedance-2.0', 'seedance-2.5'];
const statusOptions = [['', '全部状态'], ['active', '处理中'], ['success', '已完成'],
  ['attention', '待核查'], ['cancelled', '已取消']];
const adminPages = {
  '/admin': ['overview', '后台配置'],
  '/admin/settings': ['overview', '后台配置'],
  '/admin/billing': ['billing', '积分与计费'],
  '/admin/logs': ['operations', '日志管理'],
  '/admin/users': ['users', '用户管理'],
  '/admin/announcements': ['announcements', '公告管理'],
  '/admin/feedback': ['feedback', '反馈处理'],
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
      submit.disabled = false;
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
  for (const key of ['required', 'maxLength', 'min', 'max', 'autocomplete']) {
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
      message(adminMessage, error.message, true);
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
  const info = [job.owner, job.model, job.label, job.task_id || '尚无方舟单号', job.error,
    job.usage ? '方舟已返回用量 ' + Object.entries(job.usage).map(([key,value]) => key + ' ' + value).join('，')
      : '暂无方舟用量记录'].filter(Boolean).join('\n');
  const item = row(host, job.title, info);
  const actions = element('div', undefined, 'actions');
  const base = '/api/jobs/' + encodeURIComponent(job.id);
  actions.append(element('small', '任务编号 ' + job.id), element('small', '提交请求 ' + job.request_id));
  if (job.video_url) {
    const details = element('details');
    const video = element('video');
    video.preload = 'none'; video.controls = true; video.playsInline = true;
    details.append(element('summary', '预览'), video);
    details.addEventListener('toggle', () => {
      if (details.open) video.src = job.video_url;
      else {
        video.pause();
        video.removeAttribute('src');
        video.load();
      }
    });
    actions.append(details, url(job.download_url, '下载'));
  }
  if (job.state === 'queued') {
    actions.append(action('取消等待', async () => {
      if (!confirm('取消该待提交任务？')) return;
      await request(base + '/cancel', {});
      showTab('jobs');
    }));
  }
  if (['query_failed', 'archive_failed'].includes(job.state)) {
    actions.append(action('按原单号恢复', async () => {
      await request(base + '/resume', {});
      showTab('jobs');
    }));
  }
  if (job.state === 'submit_unknown') {
    const receipt = element('input');
    receipt.placeholder = '原方舟任务单号';
    receipt.setAttribute('aria-label', '原方舟任务单号');
    receipt.maxLength = 124;
    actions.append(receipt, action('核对原单号', async () => {
      await request(base + '/reconcile', { task_id: receipt.value.trim() });
      showTab('jobs');
    }));
  }
  item.append(actions);
}

async function overview(host) {
  const state = await api('/api/admin/overview');
  const summary = card('服务状态', host);
  const badges = element('div', undefined, 'stats');
  const labels = { ark: '方舟', tos: 'TOS', links: '链接解析凭据', worker: '任务进程', database: '数据库' };
  for (const [key, ok] of Object.entries(state.services)) {
    badges.append(element('span', labels[key] + ' · ' + (ok === null ? '未知' : ok ? '就绪' : '未就绪')));
  }
  summary.append(badges, element('p', '剩余磁盘 ' + (state.disk.free / 2**30).toFixed(1) + ' GiB'));
  if (state.tos) summary.append(element('p', ['当前私有桶', state.tos.bucket, state.tos.region].filter(Boolean).join(' · ')));
  summary.append(element('p', '任务状态 ' + Object.entries(state.jobs).map(([key, value]) => key + ' ' + value).join('，')));
  summary.append(element('p', '已有方舟单号 ' + state.usage.receipts + '，其中有用量凭证 ' + state.usage.with_usage));
  const services = element('div', undefined, 'grid');
  host.append(services);

  for (const [service, title] of [['ark', '方舟连接'], ['tos', 'TOS 对象存储'], ['links', '公开链接解析']]) {
    const box = card(title, services);
    box.append(element('p', state.persisted.includes(service) ? '凭据已保存。提交新值可替换。' : '可使用工作台专用凭据。'));
    const path = '/api/admin/connection/' + service;
    const connection = form(box, async () => {
      const result = await request(path, { ...values(connection), save: true });
      for (const field of connection.querySelectorAll('input[type=password]')) field.value = '';
      return result;
    }, '验证并保存');
    if (service === 'tos') {
      input(connection, '私有 Bucket', 'bucket', { required: true, maxLength: 63 });
      input(connection, '地域', 'region', { options: [['cn-beijing', '华北 2 北京'], ['cn-shanghai', '华东 2 上海']] });
      input(connection, 'Access Key ID', 'access', { type: 'password', required: true, autocomplete: 'new-password' });
      input(connection, 'Secret Access Key', 'secret', { type: 'password', required: true, autocomplete: 'new-password' });
      input(connection, '临时会话 Token（选填）', 'token', { type: 'password', autocomplete: 'new-password' });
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

async function settings(host) {
  let state = (await api('/api/admin/overview')).settings;
  const box = card('模型、生成默认值与任务调度', host);
  const config = form(box, async () => {
    const payload = values(config);
    payload.models = models.filter(model => payload[model]);
    models.forEach(model => delete payload[model]);
    payload.default_duration = Number(payload.default_duration);
    const saved = await request('/api/admin/settings', { ...payload, revision: state.revision }, 'PUT');
    state = saved;
    return { message: '已保存配置版本 ' + saved.revision };
  });
  for (const model of models) {
    input(config, '开放 ' + model, model, { type: 'checkbox', value: state.models.includes(model) });
  }
  input(config, '默认模型', 'default_model', { options: models, value: state.default_model });
  input(config, '默认时长', 'default_duration', { options: [5, 10, 15].map(value => [value, value + ' 秒']), value: state.default_duration });
  input(config, '默认生成音频', 'default_audio', { type: 'checkbox', value: state.default_audio });
  input(config, '工作台创作规范（追加到任务提示词）', 'prompt', { rows: 4, maxLength: 3000, value: state.prompt });
  for (const [label, name, min, max] of [
    ['查询间隔（秒）', 'poll_seconds', 3, 120], ['查询和归档重试上限', 'retry_limit', 1, 12],
    ['上游等待上限（分钟，0 表示不限）', 'provider_wait_minutes', 0, 1440],
    ['全站上游任务并发', 'max_active', 1, 40], ['单账号上游任务并发', 'max_active_per_user', 1, 40],
    ['单账号等待队列上限', 'max_queued_per_user', 1, 200], ['参考视频签名时效（秒）', 'tos_expires', 3600, 604800],
  ]) {
    input(config, label, name, { type: 'number', min, max, value: state[name], required: true });
  }
  input(config, '暂停接收和提交新任务', 'paused', { type: 'checkbox', value: state.paused });
  input(config, '开放作品分享链接解析', 'links_enabled', { type: 'checkbox', value: state.links_enabled });
  const preview = element('pre');
  preview.hidden = true;
  config.append(action('预览生成提示词', async () => {
    const draft = values(config);
    const result = await request('/api/admin/settings/preview', {
      model: draft.default_model, duration: Number(draft.default_duration),
      audio: draft.default_audio, prompt: draft.prompt,
    });
    preview.textContent = [result.model, result.ratio, result.resolution, result.duration + ' 秒', '', result.prompt].join('\n');
    preview.hidden = false;
  }), preview);
  box.append(element('p', '新任务记录提交时的创作规范和查询参数。暂停接单时，已受理任务继续查询和归档。'));
}

async function jobs(host) {
  const box = card('全部任务', host);
  const filters = element('form', undefined, 'inline');
  const query = input(filters, '任务名称或单号', 'q');
  const status = input(filters, '任务状态', 'status', { options: statusOptions });
  const users = (await api('/api/admin/users')).items;
  const owner = input(filters, '账号', 'owner', { options: [['', '全部账号'], ...users.map(user => [user.id, user.username])] });
  filters.append(element('button', '查询'));
  const output = element('div');
  box.append(filters, output);
  async function load(offset = 0) {
    const data = await api('/api/admin/jobs?' + new URLSearchParams({
      q: query.value, status: status.value, owner: owner.value, offset,
    }));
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
  await load();
}

async function templates(host) {
  const box = card('复刻模板', host);
  const template = form(box, async () => {
    const body = values(template);
    await request('/api/admin/templates', { ...body, duration: Number(body.duration) }, 'PUT');
    await showTab('templates');
  });
  const id = document.createElement('input');
  id.type = 'hidden'; id.name = 'id'; template.append(id);
  input(template, '模板名称', 'title', { required: true, maxLength: 60 });
  input(template, '复刻要求', 'brief', { required: true, rows: 3, maxLength: 120 });
  input(template, '模型', 'model', { options: models, value: 'seedance-2.5' });
  input(template, '时长', 'duration', { options: [5, 10, 15].map(value => [value, value + ' 秒']), value: 10 });
  input(template, '生成音频', 'audio', { type: 'checkbox' });
  input(template, '在爆款库发布', 'enabled', { type: 'checkbox', value: true });
  template.append(action('新建模板', () => { template.reset(); id.value = ''; }));
  for (const item of (await api('/api/admin/templates')).items) {
    row(box, item.title, item.enabled ? '已发布' : '草稿').append(action('编辑', () => setFields(template, item)));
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
        showTab('assets');
      }),
    );
  }
  if (!payload.scenes.length) scene.append(element('p', '场景素材可从创作端上传。'));
  const people = card('已记录的方舟人物素材', host);
  for (const item of payload.portraits) {
    row(people, item.label, item.username + ' · ' + item.asset_id).append(action('移除记录', async () => {
      if (!confirm('移除金颜里的素材引用记录？')) return;
      await api('/api/admin/portraits/' + encodeURIComponent(item.id), { method: 'DELETE' });
      showTab('assets');
    }));
  }
  if (!payload.portraits.length) people.append(element('p', '用户可在「我的人物」保存方舟已授权的素材 ID。'));
}

async function users(host) {
  const box = card('用户与管理员', host);
  const add = form(box, async () => {
    await request('/api/admin/users', values(add));
    await showTab('users');
  }, '新增账号');
  input(add, '账号名', 'username', { required: true, maxLength: 32 });
  input(add, '初始密码', 'password', { type: 'password', required: true, maxLength: 128, autocomplete: 'new-password' });
  const roles = [['user', '用户'], ['admin', '管理员']];
  input(add, '角色', 'role', { options: roles });
  for (const user of (await api('/api/admin/users')).items) {
    const item = row(box, user.username);
    const edit = form(item, async () => {
      const { password, ...payload } = values(edit);
      if (password) payload.password = password;
      await request('/api/admin/users/' + encodeURIComponent(user.id), payload, 'PATCH');
      await showTab('users');
    });
    edit.classList.add('two');
    input(edit, '角色', 'role', { options: roles, value: user.role });
    input(edit, '启用账号', 'enabled', { type: 'checkbox', value: user.enabled });
    input(edit, '重置密码（选填）', 'password', { type: 'password', maxLength: 128, autocomplete: 'new-password' });
  }
}

async function announcements(host) {
  const notices = await api('/api/admin/notices');
  const box = card('发布与编辑公告', host);
  const notice = form(box, async () => {
    await request('/api/admin/notices', values(notice), 'PUT');
    await showTab('announcements');
  });
  const id = document.createElement('input'); id.type = 'hidden'; id.name = 'id'; notice.append(id);
  input(notice, '公告标题', 'title', { required: true, maxLength: 80 });
  input(notice, '正文', 'body', { required: true, rows: 4, maxLength: 3000 });
  input(notice, '发布', 'published', { type: 'checkbox' });
  notice.append(action('新建公告', () => { notice.reset(); id.value = ''; }));
  for (const item of notices.items) {
    row(box, item.title, item.published ? '已发布' : '草稿').append(action('编辑', () => setFields(notice, item)));
  }
}

async function feedbackInbox(host) {
  const feedback = await api('/api/admin/feedback');
  const inbox = card('用户反馈', host);
  for (const item of feedback.items) {
    const entry = row(inbox, item.username, [item.message, item.job_id, item.request_id].filter(Boolean).join('\n'));
    const reply = form(entry, async () => {
      await request('/api/admin/feedback/' + encodeURIComponent(item.id), values(reply), 'PATCH');
      await showTab('feedback');
    }, '保存回复');
    input(reply, '回复', 'reply', { rows: 3, maxLength: 2000, value: item.reply });
    input(reply, '标记已处理', 'closed', { type: 'checkbox', value: item.state === 'closed' });
  }
  if (!feedback.items.length) inbox.append(element('p', '暂无用户反馈。'));
}

function money(fen) {
  return '¥' + (fen / 100).toFixed(2);
}

function creditHistory(host, entries) {
  host.replaceChildren();
  for (const entry of entries) {
    row(host, (entry.delta > 0 ? '+' : '') + entry.delta + ' 积分',
      [entry.reason, new Date(entry.created_at * 1000).toLocaleString()].join(' · '));
  }
  if (!entries.length) host.append(element('p', '暂无积分流水。'));
}

function costRow(host, job) {
  const status = job.amount_fen !== null ? '已核实 ' + money(job.amount_fen)
    : job.task_id || job.state === 'submit_unknown' ? '待核账' : '尚无方舟计费记录';
  const usage = job.provider_usage ? Object.entries(job.provider_usage).map(([key, value]) => key + ' ' + value).join('，')
    : '暂无供应商用量';
  const item = row(host, job.title, [job.owner || '历史任务', job.model, status, usage].join(' · '));
  item.append(element('p', '方舟单号 ' + (job.task_id || '—') + ' · 任务编号 ' + job.id));

  if (!job.task_id && !['failed', 'cancelled', 'expired'].includes(job.state)) return;
  const details = element('details');
  details.append(element('summary', job.evidence ? '查看或更正费用凭证' : '登记费用凭证'));
  item.append(details);
  let revision = job.revision;
  const record = form(details, async () => {
    const payload = values(record);
    if (!/^\d{1,8}(\.\d{1,2})?$/.test(payload.amount)) throw new Error('金额最多保留两位小数。');
    const [yuan, cents = ''] = payload.amount.split('.');
    const amount_fen = Number(yuan) * 100 + Number(cents.padEnd(2, '0'));
    const result = await request('/api/admin/billing/' + encodeURIComponent(job.id),
      { amount_fen, evidence: payload.evidence, revision }, 'PUT');
    revision = result.revision;
    await showTab('billing');
  }, '确认并登记');
  input(record, '核实金额（元）', 'amount', {
    required: true, maxLength: 11, value: job.amount_fen === null ? '' : (job.amount_fen / 100).toFixed(2),
  });
  input(record, '账单明细号或零费用依据', 'evidence', { required: true, maxLength: 240, value: job.evidence || '' });
}

async function billing(host) {
  const { items: users } = await api('/api/admin/users');
  const accounts = users.map(user => [user.id, user.username]);
  const points = card('账号积分', host);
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
  const account = input(adjustment, '账号', 'owner', { options: [['', '选择账号'], ...accounts], required: true });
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
    pointsBalance.textContent = '当前余额 ' + data.balance + ' 积分';
    creditHistory(ledger, data.entries);
  }
  account.onchange = () => loadCredits().catch(error => message(adminMessage, error.message, true));

  const costs = card('供应商费用核账', host);
  const options = element('form', undefined, 'inline');
  const filter = input(options, '按账号筛选', 'billOwner', { options: [['', '全部账号'], ...accounts] });
  options.append(element('button', '查询'));
  const summary = element('p');
  const output = element('div');
  costs.append(options, summary, output);
  async function loadCosts(offset = 0) {
    const owner = filter.value;
    const data = await api('/api/admin/billing?' + new URLSearchParams({ owner, offset }));
    if (filter.value !== owner) return;
    const total = data.totals;
    summary.textContent = [total.tasks + ' 笔任务', total.with_usage + ' 笔有用量', total.pending + ' 笔待核账',
      total.confirmed ? total.confirmed + ' 笔已确认，共 ' + money(total.confirmed_fen) : '暂无已确认金额'].join(' · ');
    if (!offset) output.replaceChildren();
    output.querySelector('[data-load-more]')?.remove();
    for (const job of data.items) costRow(output, job);
    if (!offset && !data.items.length) output.append(element('p', '暂无任务费用记录。'));
    if (data.next_offset !== null) {
      const more = action('加载更多', () => loadCosts(data.next_offset));
      more.dataset.loadMore = 'true';
      output.append(more);
    }
  }
  options.onsubmit = event => {
    event.preventDefault();
    loadCosts().catch(error => message(adminMessage, error.message, true));
  };
  await loadCosts();
}

async function operations(host) {
  const box = card('操作记录和请求编号', host);
  const search = element('form', undefined, 'inline');
  const query = input(search, '动作、任务或请求编号', 'q');
  search.append(element('button', '查询'));
  const output = element('div');
  box.append(search, output);
  async function load() {
    const response = await api('/api/admin/operations?' + new URLSearchParams({ q: query.value }));
    output.replaceChildren();
    for (const item of response.items) {
      const timestamp = new Date(item.created_at * 1000).toLocaleString();
      row(output, [timestamp, item.username || '系统', item.action].join(' · '), [item.target, item.detail].join(' '));
    }
    if (!response.items.length) output.append(element('p', '没有匹配记录。'));
  }
  search.onsubmit = event => {
    event.preventDefault();
    load().catch(error => message(adminMessage, error.message, true));
  };
  await load();
}

const tabs = { overview, settings, jobs, templates, assets, users, announcements, feedback: feedbackInbox, operations, billing };
let requestVersion = 0;
async function showTab(name) {
  const current = ++requestVersion;
  const tab = tabs[name] || overview;
  const panel = document.createElement('div');
  message(adminMessage, '正在读取…');
  for (const button of document.querySelectorAll('[data-tab]')) {
    if (button.dataset.tab === name) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  try {
    await tab(panel);
    if (current !== requestVersion) return;
    runtime.replaceChildren(...panel.childNodes);
    message(adminMessage);
  } catch (error) {
    if (current === requestVersion) message(adminMessage, error.message, true);
  }
}

async function loadAccount(user) {
  byId('account-page').hidden = false;
  byId('account-name').textContent = user.username + ' · ' + (user.role === 'admin' ? '管理员' : '用户');
  const points = await api('/api/account/credits');
  byId('account-credit-balance').textContent = '当前余额 ' + points.balance + ' 积分';
  creditHistory(byId('account-credit-records'), points.entries);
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
  async function refresh() {
    const [notices, feedback] = await Promise.all([api('/api/notices'), api('/api/feedback')]);
    byId('notices').replaceChildren();
    byId('my-feedback').replaceChildren();
    for (const item of notices.items) row(byId('notices'), item.title, item.body);
    if (!notices.items.length) byId('notices').append(element('p', '暂无公告。'));
    for (const item of feedback.items) row(byId('my-feedback'), item.state === 'closed' ? '已处理' : '等待处理',
      [item.message, item.reply].filter(Boolean).join('\n'));
  }
  const feedback = byId('feedback-form');
  feedback.onsubmit = async event => {
    event.preventDefault();
    const button = feedback.querySelector('button');
    if (button.disabled) return;
    button.disabled = true;
    try {
      await request('/api/feedback', values(feedback));
      feedback.reset();
      await refresh();
      message(feedback.querySelector('.message'), '反馈已提交。');
    } catch (error) {
      message(feedback.querySelector('.message'), error.message, true);
    } finally {
      button.disabled = false;
    }
  };
  await refresh();
}

async function start() {
  const { user } = await api('/api/account/session');
  if (location.pathname === '/login') {
    byId('login-page').hidden = false;
    const login = byId('login-form');
    login.onsubmit = async event => {
      event.preventDefault();
      const button = login.querySelector('button');
      if (button.disabled) return;
      button.disabled = true;
      const inputs = new FormData(login);
      try {
        await request('/api/account/login', { username: inputs.get('username').trim(), password: inputs.get('password') });
        location.replace('/');
      } catch (error) {
        message(byId('login-message'), error.message, true);
        button.disabled = false;
      }
    };
    return;
  }
  if (!user) {
    location.replace('/login');
    return;
  }
  byId('console-layout').classList.add('has-sidebar');
  byId('console-sidebar').hidden = false;
  byId('login-brand').hidden = true;
  mountManagementNavigation(byId('console-managed-nav'), user);
  byId('logout').onclick = async () => {
    await request('/api/account/logout', {});
    location.replace('/login');
  };
  if (Object.hasOwn(adminPages, location.pathname)) {
    const [defaultTab, title] = adminPages[location.pathname];
    const settingsPage = defaultTab === 'overview';
    document.title = title + ' · 金颜';
    byId('admin-title').textContent = title;
    byId('admin-page').hidden = false;
    byId('admin-nav').hidden = !settingsPage;
    for (const button of document.querySelectorAll('[data-tab]')) {
      button.onclick = () => {
        location.hash = button.dataset.tab;
      };
    }
    const currentTab = () => {
      const key = location.hash.slice(1);
      const available = ['overview', 'settings', 'jobs', 'templates', 'assets'];
      if (location.pathname === '/admin') {
        if (key === 'community') return showTab('announcements');
        if (Object.hasOwn(tabs, key)) return showTab(key);
      }
      return showTab(settingsPage && available.includes(key) ? key : defaultTab);
    };
    addEventListener('hashchange', currentTab);
    await currentTab();
  } else {
    await loadAccount(user);
  }
}
start().catch(error => message(document.querySelector('main .message:not([hidden])'), error.message, true));
