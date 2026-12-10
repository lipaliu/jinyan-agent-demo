import { api } from './generation.js';
import { button, count, drawer, filteredTable, labelled, metrics, node, pill, rowCells, section, statusLine, submitForm, timestamp } from './admin-ui.js';

const roleOptions = [['user', '用户'], ['admin', '管理员'], ['super_admin', '超级管理员']];
const typeOptions = [['internal', '内部统计'], ['external', '积分扣费']];
const roleNames = Object.fromEntries(roleOptions);
const typeNames = Object.fromEntries(typeOptions);
const roleOf = user => user.is_super_admin ? 'super_admin' : user.role;
const base = '/api/admin/users';

export async function mountAccountPicker(search, select, initial) {
  const blank = select.options[0].text;
  const feedback = node('span', '', 'field-hint');
  feedback.id = 'account-picker-' + search.name + '-status';
  feedback.role = 'status';
  search.setAttribute('aria-describedby', feedback.id);
  search.parentElement.after(feedback);
  let timer;
  let version = 0;
  async function load(selectedId = select.value) {
    const request = ++version;
    const current = select.selectedOptions[0];
    try {
      const params = new URLSearchParams({ q: search.value.trim(), page_size: '30' });
      const data = await api(base + '?' + params);
      const matches = new Map(data.items.map(user => [user.id, user.username]));
      if (selectedId && !matches.has(selectedId)) {
        if (current?.value === selectedId) matches.set(selectedId, current.text);
        else {
          const user = await api(base + '/' + encodeURIComponent(selectedId));
          matches.set(user.id, user.username);
        }
      }
      if (request !== version) return;
      select.replaceChildren(new Option(blank, ''), ...[...matches].map(([id, text]) => new Option(text, id)));
      if (matches.has(selectedId)) select.value = selectedId;
      feedback.textContent = data.total > data.items.length ? '可输入更完整的账号名称。'
        : data.items.length ? '' : '没有匹配的账号。';
    } catch (error) {
      if (request === version) feedback.textContent = error.message;
    }
  }
  search.addEventListener('input', () => {
    clearTimeout(timer);
    version += 1;
    timer = setTimeout(load, 200);
  });
  await load(initial);
}

const send = (path, method, body) => api(path, {
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

function accountName(user, me) {
  const name = node('div', undefined, 'account-cell');
  const avatar = node('span', user.username.slice(0, 1).toUpperCase(), 'user-avatar');
  avatar.dataset.role = roleOf(user);
  avatar.setAttribute('aria-hidden', 'true');
  name.append(avatar, node('strong', user.username));
  if (user.id === me) name.append(pill('当前账号'));
  return name;
}

function linksToAccount(user, superAdmin) {
  const links = node('div', undefined, 'actions detail-links');
  for (const [text, url] of [
    ['任务记录', '/admin/settings?owner=' + user.id + '#jobs'],
    ...(superAdmin ? [['积分流水', '/admin/billing?owner=' + user.id]] : []),
    ['操作日志', '/admin/logs?q=' + user.id + '&kind=accounts'],
  ]) {
    const link = node('a', text, 'button-link');
    link.href = url;
    links.append(link);
  }
  return links;
}

function grantManagement(host, path) {
  const details = node('details', undefined, 'drawer-section');
  details.append(node('summary', '供应商素材授权'));
  const output = node('div', undefined, 'grant-list');
  const form = node('form', undefined, 'fields fields-compact');
  const provider = labelled(form, '渠道', 'provider', { options: [['ark', '方舟素材 ID'], ['toapis', 'ToAPIs 真人认证组']] });
  const reference = labelled(form, '授权编号', 'reference', { required: true, maxLength: 124 });
  async function refresh() {
    const { items } = await api(path);
    output.replaceChildren();
    if (!items.length) output.append(node('p', '暂无授权编号。'));
    for (const grant of items) {
      const row = node('div', undefined, 'actions grant-row');
      const remove = button('撤销', 'quiet');
      remove.onclick = async () => {
        remove.disabled = true;
        try {
          await send(path, 'PUT', { ...grant, enabled: false });
          await refresh();
        } catch (error) {
          statusLine(note, error.message, true);
        } finally {
          remove.disabled = false;
        }
      };
      row.append(node('span', (grant.provider === 'ark' ? '方舟' : 'ToAPIs') + ' · ' + grant.reference, 'mono'), remove);
      output.append(row);
    }
  }
  const note = submitForm(form, '添加授权', async () => {
    await send(path, 'PUT', { provider: provider.value, reference: reference.value.trim(), enabled: true });
    reference.value = '';
    await refresh();
  });
  details.addEventListener('toggle', () => {
    if (details.open) refresh().catch(error => statusLine(note, error.message, true));
  });
  details.append(output, form);
  host.append(details);
}

export async function mountUserDirectory(host, actor) {
  const superAdmin = Boolean(actor.is_super_admin);
  const dashboard = node('div', undefined, 'directory-metrics');
  const { panel, header } = section('账号列表', superAdmin ? '管理账号角色、计费类型和登录状态。' : '可创建内部用户并管理普通用户的登录状态。');
  panel.classList.add('directory-panel');
  const add = button('＋ 新建账号', 'primary');
  header.append(add);
  const notice = node('p', '', 'message panel-message');
  notice.role = 'status';
  panel.append(notice);
  host.append(dashboard, panel);
  const { dialog, title, content } = drawer(host);
  let view = 0;

  const list = filteredTable(panel, {
    labels: ['账号', '角色', '计费类型', '状态', '最近登录', '操作'],
    path: base,
    filters: [
      ['搜索账号', 'q', { type: 'search', placeholder: '输入账号名或编号', maxLength: 120 }],
      ['角色', 'role', { options: [['', '全部角色'], ...roleOptions] }],
      ['计费类型', 'account_type', { options: [['', '全部类型'], ...typeOptions] }],
      ['状态', 'status', { options: [['', '全部状态'], ['enabled', '已启用'], ['disabled', '已停用']] }],
    ],
    summary({ summary }) {
      dashboard.replaceChildren(metrics([
        ['全部账号', count(summary.total), 'violet'], ['已启用', count(summary.enabled), 'green'],
        ['管理账号', count(summary.admins), 'blue'], ['积分扣费账号', count(summary.external), 'amber'],
      ]));
    },
    render(body, user) {
      const role = roleOf(user);
      const details = button('查看详情', 'quiet detail-action');
      details.onclick = () => openAccount(user.id, user.username);
      rowCells(body, [
        accountName(user, actor.id), pill(roleNames[role], role === 'super_admin' ? 'violet' : role === 'admin' ? 'blue' : 'neutral'),
        typeNames[user.account_type], pill(user.enabled ? '已启用' : '已停用', user.enabled ? 'green' : 'amber'),
        timestamp(user.last_login_at), details,
      ]);
    },
  });

  function open(name) {
    view += 1;
    title.textContent = name;
    content.replaceChildren();
    if (!dialog.open) dialog.showModal();
    return view;
  }

  dialog.addEventListener('close', () => {
    if (!dialog.open) {
      view += 1;
      content.replaceChildren();
    }
  });

  async function saveNotice(text) {
    statusLine(notice, text);
    await list.load();
  }

  function showCreate() {
    open('新建账号');
    const form = node('form', undefined, 'fields');
    const username = labelled(form, '账号名', 'username', { required: true, minLength: 3, maxLength: 32, autocomplete: 'off', pattern: '[A-Za-z0-9_.\\-]{3,32}' });
    const password = labelled(form, '初始密码', 'password', { type: 'password', required: true, minLength: 10, maxLength: 128, autocomplete: 'new-password' });
    const role = labelled(form, '角色', 'role', { options: superAdmin ? roleOptions : roleOptions.slice(0, 1) });
    const type = superAdmin ? labelled(form, '账号计费类型', 'account_type', { options: typeOptions }) : null;
    content.append(form);
    submitForm(form, '创建账号', async () => {
      const current = view;
      await send(base, 'POST', { username: username.value.trim(), password: password.value, role: role.value, account_type: type?.value || 'internal' });
      if (view === current) dialog.close();
      await saveNotice('账号已创建。');
    }, { cancel: () => dialog.close() });
    username.focus();
  }
  add.onclick = showCreate;

  function profile(user) {
    const data = node('dl', undefined, 'detail-grid');
    for (const [label, value] of [
      ['角色', roleNames[roleOf(user)]], ['计费类型', typeNames[user.account_type]],
      ['账号状态', user.enabled ? '已启用' : '已停用'], ['创建时间', timestamp(user.created_at)],
      ['最近登录', timestamp(user.last_login_at)], ['有效会话', count(user.sessions)],
      ['已提交任务', count(user.usage.tasks)], ['已完成任务', count(user.usage.completed)],
      ['账号编号', user.id],
    ]) {
      const group = node('div');
      group.append(node('dt', label), node('dd', value));
      data.append(group);
    }
    return data;
  }

  async function openAccount(id, name, confirmation = '') {
    const current = open(name);
    const loading = node('p', '正在加载账号资料…', 'message');
    loading.role = 'status';
    content.append(loading);
    const path = base + '/' + id;
    let user;
    try {
      user = await api(path);
      if (view !== current || !dialog.open) return;
    } catch (error) {
      if (view === current) statusLine(loading, error.message, true);
      return;
    }
    content.replaceChildren();
    if (confirmation) {
      const status = node('p', confirmation, 'message');
      status.role = 'status';
      content.append(status);
    }
    content.append(profile(user), linksToAccount(user, superAdmin));
    if (user.id !== actor.id && (superAdmin || user.role === 'user')) editable(user, path);
    if (superAdmin) grantManagement(content, path + '/provider-assets');
  }

  function editable(user, path) {
    const settings = node('section', undefined, 'drawer-section');
    settings.append(node('h3', '账号设置'));
    const form = node('form', undefined, 'fields');
    const role = labelled(form, '角色', 'role', { options: superAdmin ? roleOptions : roleOptions.slice(0, 1) });
    role.value = roleOf(user);
    const type = superAdmin ? labelled(form, '账号计费类型', 'account_type', { options: typeOptions }) : null;
    if (type) type.value = user.account_type;
    const state = labelled(form, '账号状态', 'enabled', { options: [['yes', '已启用'], ['no', '已停用']] });
    state.value = user.enabled ? 'yes' : 'no';
    const impact = node('p', '停用此账号会退出其所有会话。', 'alert-line');
    impact.hidden = true;
    form.append(impact);
    settings.append(form);
    content.append(settings);
    submitForm(form, '保存设置', async () => {
      const current = view;
      await send(path, 'PATCH', { role: role.value, account_type: type?.value, enabled: state.value === 'yes', revision: user.revision });
      if (view === current) dialog.close();
      await saveNotice('账号设置已更新。');
    });
    state.onchange = () => {
      impact.hidden = !user.enabled || state.value !== 'no';
      form.querySelector('[type="submit"]').textContent = impact.hidden ? '保存设置' : '停用账号';
    };

    const security = node('details', undefined, 'drawer-section');
    security.append(node('summary', '密码与会话'));
    const reset = node('form', undefined, 'fields');
    const password = labelled(reset, '新密码', 'password', { type: 'password', required: true, minLength: 10, maxLength: 128, autocomplete: 'new-password' });
    submitForm(reset, '重置密码并退出会话', async () => {
      const current = view;
      await send(path, 'PATCH', { role: roleOf(user), enabled: Boolean(user.enabled), password: password.value, revision: user.revision });
      if (view === current) dialog.close();
      await saveNotice('密码已重置，原会话已退出。');
    });
    const revoke = button('退出该账号的所有会话', 'secondary');
    const revokeMessage = node('p', '', 'message');
    revokeMessage.role = 'status';
    revoke.onclick = async () => {
      const current = view;
      revoke.disabled = true;
      try {
        const result = await send(path + '/revoke-sessions', 'POST', {});
        if (view === current && dialog.open) await openAccount(user.id, user.username, '已退出 ' + count(result.revoked) + ' 个会话。');
      } catch (error) {
        statusLine(revokeMessage, error.message, true);
      } finally {
        revoke.disabled = false;
      }
    };
    security.append(reset, revoke, revokeMessage);
    content.append(security);
  }
  await list.load(1);
}
