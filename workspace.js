import { BENCHMARKS, CHARACTERS } from './data.js';
import { atlasPoseSelection, selectAtlasReference, selectCharacter, selectScene, useSavedPortrait, useTemplate } from './app.js';
import { mountAtlas } from './atlas.js';
import { mountSceneLibrary } from './scene-library.js';
import { api, el, videoOptionsLabel } from './generation.js';
import { mountManagementNavigation } from './management-nav.js';
import { mountImageHistory } from './media-history.js';

mountImageHistory();

const byId = (id) => document.getElementById(id);
const panels = new Map([...document.querySelectorAll('[data-view]')].map((panel) => [panel.dataset.view, panel]));
const names = new Map([
  ['/', '爆款复刻'], ['/trending', '爆款库'], ['/atlas', '参考图库'], ['/history', '任务记录'], ['/scenes', '场景库'], ['/people', '我的人物'],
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
let managed = false;
let generationConfig;
let configuredTemplates = [];
const mobileMenu = byId('creative-menu');
function toggleMenu(open) {
  document.querySelector('.shell').classList.toggle('creative-nav-open', open);
  mobileMenu.setAttribute('aria-expanded', String(open));
}
mobileMenu.onclick = () => toggleMenu(mobileMenu.getAttribute('aria-expanded') !== 'true');
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && mobileMenu.getAttribute('aria-expanded') === 'true') {
    toggleMenu(false);
    mobileMenu.focus();
  }
});

async function loadPublishedTemplates() {
  if (!managed) return;
  configuredTemplates = (await api('/api/templates')).items.map(item => ({ ...item, type: 'configured' }));
  renderTemplates();
}

async function loadPortraits() {
  if (!managed) return;
  const { items } = await api('/api/portraits');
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
        await loadPortraits();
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

function currentPath() {
  if (location.pathname === '/' && location.hash === '#runsStrip') return '/history';
  return panels.has(location.pathname) ? location.pathname : '/';
}

function openView(path, focus = true) {
  if (path !== '/atlas') atlas.close();
  if (path !== '/') inlineAtlas.close();
  for (const [route, panel] of panels) panel.hidden = route !== path;
  for (const link of document.querySelectorAll('.nav [data-route]')) {
    const active = link.getAttribute('href') === path;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  byId('viewTitle').textContent = names.get(path);
  document.title = names.get(path) + ' · 金颜';
  if (focus) {
    toggleMenu(false);
    panels.get(path).focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  if (path === '/scenes') sceneLibrary.open();
  else sceneLibrary.close();
  if (path === '/people') loadPortraits().catch(error => { byId('portraitMessage').textContent = error.message; });
  if (path === '/trending') loadPublishedTemplates().catch(() => {});
  if (path === '/atlas') atlas.open(new URLSearchParams(location.search).get('kind'));
  if (path === '/') {
    if (location.hash === '#poseDetails') poseDetails.open = true;
    if (poseDetails.open) inlineAtlas.open('pose');
  }
  window.dispatchEvent(new CustomEvent('workspace-view', { detail: path }));
}

function go(href) {
  const target = new URL(href, location.href);
  if (location.href !== target.href) history.pushState(null, '', target);
  openView(target.pathname);
}

window.addEventListener('workspace-navigate', event => go(event.detail));
window.addEventListener('generation-config', event => {
  generationConfig = event.detail;
  if (currentPath() === '/people') loadPortraits().catch(error => { byId('portraitMessage').textContent = error.message; });
});
window.addEventListener('white-model-reference', () => go('/'));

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
  const link = event.target.closest('a[data-route]');
  if (!link) return;
  event.preventDefault();
  go(link.getAttribute('href'));
});
window.addEventListener('popstate', () => openView(currentPath()));
renderTemplates();
openView(currentPath(), false);
api('/api/account/session').then(session => {
  managed = Boolean(session.user);
  if (!managed) return;
  mountManagementNavigation(byId('managedNav'), session.user);
  byId('demoFooter').hidden = true;
  byId('portraitForm').hidden = generationConfig?.generation_provider !== 'ark';
  if (currentPath() === '/people') return loadPortraits();
  if (currentPath() === '/trending') return loadPublishedTemplates();
}).catch(error => { byId('generationMessage').textContent = error.message; });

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
    await loadPortraits();
    byId('portraitMessage').textContent = '已保存人物素材。';
  } catch (error) {
    byId('portraitMessage').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
