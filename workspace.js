import { BENCHMARKS, CHARACTERS } from './data.js';
import { atlasPoseSelection, selectAtlasReference, selectCharacter, selectScene, useSavedPortrait, useTemplate } from './app.js';
import { mountAtlas } from './atlas.js';
import { mountSceneLibrary } from './scene-library.js';
import { api, el, videoOptionsLabel, workspaceSession } from './generation.js';
import { isAdminPath, managementRoute, mountManagementNavigation, syncManagementNavigation } from './management-nav.js';
import { mountImageHistory } from './media-history.js';

mountImageHistory();

const byId = (id) => document.getElementById(id);
const panels = new Map([...document.querySelectorAll('[data-view]')].map((panel) => [panel.dataset.view, panel]));
const names = new Map([
  ['/', '爆款复刻'], ['/trending', '爆款库'], ['/atlas', '参考图库'], ['/history', '创作记录'], ['/scenes', '场景库'], ['/people', '我的人物'],
]);
const atlas = mountAtlas(byId('atlas'), (reference) => {
  const field = selectAtlasReference(reference);
  go('/');
  byId(field).scrollIntoView({ block: 'center' });
}, { poseSelection: atlasPoseSelection });
const poseDetails = byId('poseDetails');
const inlineAtlas = mountAtlas(byId('inlinePoseAtlas'), selectAtlasReference, { pageSize: 12, poseSelection: atlasPoseSelection });
poseDetails.addEventListener('toggle', () => {
  if (poseDetails.open) inlineAtlas.open('pose');
  else inlineAtlas.close();
});
let user;
let sessionError = '';
let managementModule;
let managementImport;
let templatesRequest;
let portraitsRequest;
let generationConfig;
let configuredTemplates = [];
const mobileMenu = byId('creative-menu');
function toggleMenu(open) {
  document.querySelector('.shell').classList.toggle('creative-nav-open', open);
  document.querySelector('.sidebar-backdrop').hidden = !open;
  mobileMenu.setAttribute('aria-expanded', String(open));
}
mobileMenu.onclick = () => toggleMenu(mobileMenu.getAttribute('aria-expanded') !== 'true');
document.querySelector('.sidebar-backdrop').onclick = () => {
  toggleMenu(false);
  mobileMenu.focus();
};
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && mobileMenu.getAttribute('aria-expanded') === 'true') {
    toggleMenu(false);
    mobileMenu.focus();
  }
});

function loadPublishedTemplates() {
  if (!user) return Promise.resolve();
  templatesRequest ||= api('/api/templates').then(({ items }) => {
    configuredTemplates = items.map(item => ({ ...item, type: 'configured' }));
    renderTemplates();
  }).catch(error => {
    templatesRequest = null;
    throw error;
  });
  return templatesRequest;
}

async function loadPortraits(refresh = false) {
  if (!user) return;
  if (refresh) portraitsRequest = null;
  portraitsRequest ||= api('/api/portraits').catch(error => {
    portraitsRequest = null;
    throw error;
  });
  const { items } = await portraitsRequest;
  const compatible = generationConfig?.generation_provider === 'ark';
  byId('portraitForm').hidden = !compatible;
  byId('personChannelHint').textContent = compatible
    ? '可选用风格描述，或保存已有授权的方舟人物 ID。'
    : '当前 ToAPIs 任务可用人物风格描述，或在复刻页填写授权图片直链和认证组 ID。';
  byId('savedPeople').replaceChildren(...items.map(item => {
    const card = makeCard({
      title: item.label, tags: '方舟授权素材', description: item.asset_id, action: '用于复刻',
      onUse: () => { if (useSavedPortrait(item)) go('/'); },
    });
    const use = card.querySelector('button');
    if (!compatible) {
      use.disabled = true;
      use.textContent = '仅适用于方舟';
    }
    const remove = el('button', 'btn-secondary', '移除记录');
    remove.type = 'button';
    remove.addEventListener('click', async () => {
      if (!confirm('移除这条保存的人物素材记录？')) return;
      remove.disabled = true;
      try {
        await api('/api/portraits/' + encodeURIComponent(item.id), { method: 'DELETE' });
        await loadPortraits(true);
      } catch (error) {
        byId('portraitMessage').textContent = error.message;
        remove.disabled = false;
      }
    });
    card.append(remove);
    return card;
  }));
}
const sceneLibrary = mountSceneLibrary((scene) => {
  selectScene(scene);
  go('/');
  byId('sceneDetails').scrollIntoView({ block: 'center' });
});

function routePath(url) {
  if (url.pathname === '/' && url.hash === '#runsStrip') return '/history';
  return url.pathname === '/index.html' ? '/' : url.pathname;
}

const sidebar = byId('creative-sidebar');
const managedNavigation = byId('managedNav');
const managementPane = byId('management-view');
const loading = byId('management-loading');
const scrollPositions = new Map();
let visibleRoute;
let viewVersion = 0;
let hoverTimer;
history.scrollRestoration = 'manual';

function management() {
  managementImport ||= import('./console.js').then(module => (managementModule = module)).catch(error => {
    managementImport = null;
    throw error;
  });
  return managementImport;
}

function syncNavigation(url, path) {
  const assets = ['/atlas', '/people', '/scenes'].includes(path);
  sidebar.querySelector('.asset-navigation').hidden = !assets;
  for (const link of sidebar.querySelectorAll('.nav a[data-route]')) {
    const active = link.hasAttribute('data-asset-group') ? assets : new URL(link.href).pathname === path;
    link.classList.toggle('active', active && !link.closest('.asset-navigation'));
    if (active) link.setAttribute('aria-current', link.hasAttribute('data-asset-group') ? 'true' : 'page');
    else link.removeAttribute('aria-current');
  }
  syncManagementNavigation(managedNavigation, url);
}

function showManagement(url, version) {
  loading.hidden = Boolean(user && managementModule);
  loading.textContent = sessionError || '正在打开…';
  if (!user) return;
  const show = module => {
    if (version !== viewVersion) return;
    loading.hidden = true;
    return module.activateManagement(user, url);
  };
  if (managementModule) return show(managementModule);
  return management().then(show).catch(error => {
    if (version !== viewVersion) return;
    loading.hidden = false;
    loading.textContent = error.message;
  });
}

function showCreative(path, url) {
  if (path === '/scenes') void sceneLibrary.activate();
  if (path === '/people') void loadPortraits().catch(error => { byId('portraitMessage').textContent = error.message; });
  if (path === '/trending') void loadPublishedTemplates().catch(() => {});
  if (path === '/atlas') void atlas.open(url.searchParams.get('kind'));
  if (path === '/') {
    if (url.hash === '#poseDetails') poseDetails.open = true;
    if (poseDetails.open) void inlineAtlas.open('pose');
  }
}

function openView(url, { focus = true, restore = false } = {}) {
  const version = ++viewVersion;
  const path = routePath(url);
  const route = managementRoute(url, user);
  const target = panels.get(path) || managementPane;
  const title = route?.title || names.get(path) || names.get('/');
  const previousPath = visibleRoute ? routePath(visibleRoute) : null;
  if (visibleRoute) scrollPositions.set(visibleRoute.href, window.scrollY);
  if (previousPath === '/atlas' && path !== '/atlas') atlas.close();
  if (previousPath === '/' && path !== '/') inlineAtlas.close();
  if (previousPath === '/scenes' && path !== '/scenes') sceneLibrary.close();
  if (previousPath !== path && panels.has(previousPath)) {
    const previous = panels.get(previousPath);
    for (const video of previous.querySelectorAll('video')) video.pause();
    for (const dialog of previous.querySelectorAll('dialog[open]')) dialog.close();
  }
  if (!route) managementModule?.hideManagement();
  visibleRoute = url;
  clearTimeout(hoverTimer);
  for (const panel of panels.values()) panel.hidden = panel !== target;
  managementPane.hidden = !route;
  syncNavigation(url, path);
  byId('viewTitle').textContent = title;
  document.title = title + ' · 金颜';
  toggleMenu(false);
  const rendered = route ? showManagement(url, version) : showCreative(path, url);
  window.dispatchEvent(new CustomEvent('workspace-view', { detail: path }));
  if (focus) target.focus({ preventScroll: true });
  const top = restore ? scrollPositions.get(url.href) || 0 : 0;
  window.scrollTo(0, top);
  if (top && rendered) Promise.resolve(rendered).then(() => {
    if (viewVersion === version) window.scrollTo(0, top);
  });
}

function go(href) {
  const target = new URL(href, location.href);
  if (location.href === target.href) {
    toggleMenu(false);
    return;
  }
  history.pushState(null, '', target);
  openView(target, { restore: true });
}

function destination(link) {
  const url = new URL(link.href, location.href);
  if (link.target || link.hasAttribute('download') || url.origin !== location.origin) return null;
  if (!link.hasAttribute('data-route') && link.getAttribute('href').startsWith('#') && !managementRoute(url)) return null;
  return panels.has(routePath(url)) || managementRoute(url) ? url : null;
}

window.addEventListener('workspace-navigate', event => go(event.detail));
window.addEventListener('generation-config', event => {
  const providerChanged = generationConfig?.generation_provider !== event.detail.generation_provider;
  generationConfig = event.detail;
  if (providerChanged && routePath(new URL(location.href)) === '/people') {
    void loadPortraits().catch(error => { byId('portraitMessage').textContent = error.message; });
  }
});
window.addEventListener('workspace-templates-change', () => { templatesRequest = null; });
window.addEventListener('workspace-scenes-change', sceneLibrary.invalidate);
window.addEventListener('white-model-reference', () => go('/'));

function warmDestination(url) {
  if (!user || !url || url.href === location.href) return;
  if (isAdminPath(url.pathname) && user.role === 'admin') {
    void management().then(module => module.prefetchManagement(user, url)).catch(() => {});
  } else if (url.pathname === '/trending') {
    void loadPublishedTemplates().catch(() => {});
  } else if (url.pathname === '/scenes') {
    void sceneLibrary.activate();
  } else if (url.pathname === '/account') {
    void management().catch(() => {});
  }
}

function scheduleWarm(event) {
  const link = event.target.closest('a[href]');
  if (!link || link.contains(event.relatedTarget)) return;
  clearTimeout(hoverTimer);
  hoverTimer = setTimeout(() => warmDestination(destination(link)), 180);
}
sidebar.addEventListener('pointerover', scheduleWarm);
sidebar.addEventListener('focusin', scheduleWarm);
sidebar.addEventListener('pointerout', event => {
  if (!event.target.closest('a')?.contains(event.relatedTarget)) clearTimeout(hoverTimer);
});
sidebar.addEventListener('focusout', () => clearTimeout(hoverTimer));

function includesQuery(values, query) {
  return values.some((value) => value?.toLowerCase().includes(query));
}

function makeCard({ title, tags, description, extra, gradient, image, action, onUse, details, example, shots }) {
  const card = el('article', 'catalog-card');
  if (image) {
    const preview = el('img', 'catalog-preview');
    preview.src = image;
    preview.alt = title;
    preview.loading = 'lazy';
    card.append(preview);
  } else if (gradient) {
    const preview = el('div', 'catalog-swatch');
    preview.style.background = gradient;
    if (shots?.length) {
      preview.classList.add('catalog-storyboard');
      const beats = el('ol');
      for (const shot of shots) beats.append(el('li', '', shot));
      preview.append(el('p', '', '镜头示意'), beats);
    } else preview.setAttribute('aria-hidden', 'true');
    card.append(preview);
  }
  const content = el('div', 'catalog-text');
  content.append(el('div', 'catalog-tags', tags), el('h2', '', title), el('p', '', description));
  if (extra) content.append(el('p', 'field-hint', extra));
  if (details) content.append(el('p', 'template-details', details));
  if (example) {
    const panel = el('details', 'template-example');
    const video = el('video');
    video.src = example;
    video.preload = 'none';
    video.controls = true;
    video.playsInline = true;
    video.addEventListener('error', () => { panel.querySelector('p').hidden = false; });
    const error = el('p', 'field-hint', '示例视频暂时无法播放。');
    error.hidden = true;
    panel.append(el('summary', 'link-btn', '观看参考示例'), video, error);
    content.append(panel);
  }
  const use = el('button', 'btn-secondary', action);
  use.type = 'button';
  use.addEventListener('click', onUse);
  content.append(use);
  card.append(content);
  return card;
}

function renderTemplates() {
  const filter = byId('trendFilter').value;
  const query = byId('trendSearch').value.trim().toLowerCase();
  const cards = [...configuredTemplates, ...BENCHMARKS].filter((item) => (!filter || item.type === filter)
    && includesQuery([item.title, item.camera, item.lighting, item.brief], query)).map((item) => makeCard({
    title: item.title,
    tags: item.type === 'configured' ? '工作台模板' : item.type === 'transition' ? '转场变装' : '氛围感',
    description: item.brief || item.camera,
    extra: item.lighting,
    gradient: item.gradient,
    details: item.type === 'configured'
      ? [item.model, videoOptionsLabel(item), item.audio ? '有声' : '无声'].join(' · ')
      : '带入 ' + Number.parseInt(item.duration, 10) + ' 秒、起始姿势和复刻要求',
    example: item.example_url,
    shots: item.shots,
    action: '使用模板',
    onUse: () => {
      useTemplate(item);
      go('/');
    },
  }));
  byId('trendGrid').replaceChildren(...(cards.length ? cards : [el('p', 'empty-state', '没有符合条件的模板')]));
}

byId('peopleGrid').replaceChildren(...CHARACTERS.map((item) => makeCard({
  title: item.name,
  tags: '人物风格',
  description: item.hairLocked,
  action: '用于复刻',
  onUse: () => {
    selectCharacter(item.id);
    go('/');
  },
})));
byId('trendFilter').addEventListener('change', renderTemplates);
byId('trendSearch').addEventListener('input', renderTemplates);

document.addEventListener('click', (event) => {
  if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest('a[href]');
  if (!link) return;
  const url = destination(link);
  if (!url || isAdminPath(url.pathname) && user?.role !== 'admin' || url.pathname === '/account' && !user) return;
  event.preventDefault();
  go(url);
});
window.addEventListener('popstate', () => openView(new URL(location.href), { restore: true }));
renderTemplates();
openView(new URL(location.href), { focus: false });
workspaceSession().then(session => {
  user = session.user;
  if (!user) return;
  mountManagementNavigation(managedNavigation, user, async () => {
    await api('/api/account/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    location.replace('/login');
  });
  byId('demoFooter').hidden = true;
  byId('portraitForm').hidden = generationConfig?.generation_provider !== 'ark';
  const url = new URL(location.href);
  syncNavigation(url, routePath(url));
  const route = managementRoute(url, user);
  if (route) {
    byId('viewTitle').textContent = route.title;
    document.title = route.title + ' · 金颜';
    return showManagement(url, viewVersion);
  }
  showCreative(routePath(url), url);
  const prewarm = () => { void management().catch(() => {}); };
  if ('requestIdleCallback' in window) window.requestIdleCallback(prewarm, { timeout: 900 });
  else setTimeout(prewarm, 300);
}).catch(error => {
  sessionError = error.message;
  if (managementRoute(new URL(location.href))) loading.textContent = sessionError;
  else byId('generationMessage').textContent = sessionError;
});

byId('portraitForm').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button');
  if (button.disabled) return;
  button.disabled = true;
  try {
    await api('/api/portraits', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.fromEntries(new FormData(form))) });
    form.reset();
    await loadPortraits(true);
    byId('portraitMessage').textContent = '已保存人物素材。';
  } catch (error) {
    byId('portraitMessage').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
