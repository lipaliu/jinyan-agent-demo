const settingsSections = [
  ['overview', '配置总览'], ['routing', '模型路由'], ['generation', '生成效果'],
  ['system', '素材与系统'], ['jobs', '全部任务'], ['templates', '复刻模板'],
];
const groups = [
  ['settings', '后台配置', '☷', settingsSections.map(([tab, label]) => ['/admin/settings#' + tab, label])],
  ['billing', '积分与计费', '◇', [
    ['/admin/billing', '消费统计'], ['/admin/billing#pricing', '计费规则', true], ['/admin/billing#orders', '套餐与订单', true],
  ]],
  ['logs', '日志管理', '◷', [['/admin/logs', '操作日志'], ['/admin/logs?kind=requests', '异常请求']]],
  ['users', '用户管理', '♙'],
  ['announcements', '公告管理', '◈'],
  ['feedback', '反馈处理', '▤'],
];
const adminPaths = new Set(['/admin', ...groups.map(([section]) => '/admin/' + section)]);
export const isAdminPath = path => adminPaths.has(path);

export function managementRoute(url, user) {
  if (url.pathname === '/account') return { name: 'account', title: '账户与安全' };
  if (!isAdminPath(url.pathname)) return null;
  const group = url.pathname === '/admin' ? 'settings' : url.pathname.split('/').at(-1);
  const hash = url.hash.slice(1);
  if (group === 'settings') {
    if (url.pathname === '/admin' && ['billing', 'operations', 'users', 'announcements', 'community', 'feedback'].includes(hash)) {
      const redirects = { operations: 'logs', community: 'announcements' };
      const alias = new URL('/admin/' + (redirects[hash] || hash) + url.search, url);
      return managementRoute(alias, user);
    }
    const alternate = { settings: 'generation', assets: 'system' };
    const key = alternate[hash] || hash;
    const [tab, title] = settingsSections.find(([name]) => name === key) || settingsSections[0];
    return { group, name: { generation: 'settings', system: 'assets' }[tab] || tab, title };
  }
  if (group === 'billing') {
    const canManage = !user || user.is_super_admin;
    if (canManage && hash === 'pricing') return { group, name: 'pricing', title: '计费规则' };
    if (canManage && hash === 'orders') return { group, name: 'orders', title: '套餐与订单' };
    return { group, name: 'billing', title: '消费统计' };
  }
  if (group === 'users') {
    const names = { tasks: 'jobs', audit: 'operations' };
    return { group, name: Object.hasOwn(names, hash) ? names[hash] : 'users', title: '用户与任务' };
  }
  const title = groups.find(([name]) => name === group)[1];
  return { group, name: group === 'logs' ? 'operations' : group, title };
}

function menuLink(href, text, symbol) {
  const link = document.createElement('a');
  link.href = href;
  if (symbol) {
    const icon = document.createElement('span');
    icon.className = 'management-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = symbol;
    link.append(icon);
  }
  link.append(text);
  return link;
}

export function mountManagementNavigation(container, user, onLogout) {
  container.replaceChildren();
  if (user.role === 'admin') {
    const nav = document.createElement('nav');
    nav.className = 'management-links';
    nav.setAttribute('aria-label', '管理导航');
    const label = document.createElement('p');
    label.className = 'nav-label';
    label.textContent = '管理';
    nav.append(label);
    for (const [section, text, icon, children] of groups) {
      const item = document.createElement('div');
      item.dataset.managementGroup = section;
      item.append(menuLink('/admin/' + section, text, icon));
      if (children) {
        const subnav = document.createElement('div');
        subnav.className = 'management-subnav';
        subnav.hidden = true;
        for (const [path, title, restricted] of children) {
          if (!restricted || user.is_super_admin) subnav.append(menuLink(path, title));
        }
        item.append(subnav);
      }
      nav.append(item);
    }
    container.append(nav);
  }

  const account = document.createElement('details');
  account.className = 'management-account-menu';
  const trigger = document.createElement('summary');
  trigger.className = 'management-account';
  const avatar = document.createElement('span');
  avatar.className = 'management-avatar';
  avatar.setAttribute('aria-hidden', 'true');
  avatar.textContent = Array.from(user.username)[0].toUpperCase();
  const label = document.createElement('span');
  const name = document.createElement('strong');
  name.textContent = user.username;
  const hint = document.createElement('small');
  hint.textContent = '账户与安全';
  label.append(name, hint);
  trigger.append(avatar, label);
  const menu = document.createElement('div');
  menu.className = 'management-account-links';
  const signOut = document.createElement('button');
  signOut.type = 'button';
  signOut.textContent = '退出登录';
  const status = document.createElement('small');
  status.setAttribute('role', 'status');
  signOut.onclick = async () => {
    signOut.disabled = true;
    try { await onLogout(); }
    catch (error) { status.textContent = error.message; signOut.disabled = false; }
  };
  menu.append(menuLink('/account#account-wallet', '积分与创作权益'), menuLink('/account', '账户设置'),
    menuLink('/account#account-feedback', '公告与反馈'), signOut, status);
  account.append(trigger, menu);
  container.append(account);
  container.hidden = false;
  document.addEventListener('click', event => {
    if (!account.contains(event.target)) account.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && account.open) {
      account.open = false;
      trigger.focus();
    }
  });
}

export function syncManagementNavigation(container, url) {
  const route = managementRoute(url);
  for (const section of container.querySelectorAll('[data-management-group]')) {
    const current = section.dataset.managementGroup === route?.group;
    const link = section.firstElementChild;
    const nested = section.querySelector('.management-subnav');
    if (current) link.setAttribute('aria-current', nested ? 'true' : 'page');
    else link.removeAttribute('aria-current');
    if (!nested) continue;
    nested.hidden = !current;
    for (const child of nested.querySelectorAll('a')) {
      const target = new URL(child.href);
      const sameView = current && managementRoute(target).name === route.name
        && (route.group !== 'logs' || (target.searchParams.get('kind') || '') === (url.searchParams.get('kind') || ''));
      if (sameView) child.setAttribute('aria-current', 'page');
      else child.removeAttribute('aria-current');
    }
  }
  const menu = container.querySelector('.management-account-menu');
  if (menu) {
    menu.open = false;
    const trigger = menu.querySelector('summary');
    if (url.pathname === '/account') trigger.setAttribute('aria-current', 'true');
    else trigger.removeAttribute('aria-current');
  }
}
