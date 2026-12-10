const sections = [
  ['settings', '后台配置', '☷'],
  ['billing', '积分与计费', '◇'],
  ['logs', '日志管理', '◷'],
  ['users', '用户管理', '♙'],
  ['announcements', '公告管理', '◈'],
  ['feedback', '反馈处理', '▤'],
];

export function mountManagementNavigation(container, user) {
  if (!user) return;
  const path = location.pathname === '/admin' ? '/admin/settings' : location.pathname;
  container.replaceChildren();
  if (user.role === 'admin') {
    const nav = document.createElement('nav');
    nav.className = 'management-links';
    nav.setAttribute('aria-label', '管理');
    for (const [section, label, symbol] of sections) {
      const link = document.createElement('a');
      link.href = '/admin/' + section;
      if (link.getAttribute('href') === path) link.setAttribute('aria-current', 'page');
      const icon = document.createElement('span');
      icon.className = 'management-icon';
      icon.setAttribute('aria-hidden', 'true');
      icon.textContent = symbol;
      link.append(icon, label);
      nav.append(link);
    }
    container.append(nav);
  }
  const account = document.createElement('a');
  account.href = '/account';
  account.className = 'management-account';
  if (path === '/account') account.setAttribute('aria-current', 'page');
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
  account.append(avatar, label);
  container.append(account);
  container.hidden = false;
}
