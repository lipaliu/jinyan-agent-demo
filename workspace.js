import { BENCHMARKS, CHARACTERS, INITIAL_SCENES } from './data.js';
import { atlasPoseAction, selectAtlasReference, selectCharacter, selectScene, useTemplate } from './app.js';
import { mountAtlas } from './atlas.js';
import { api, el } from './generation.js';

const byId = (id) => document.getElementById(id);
const panels = new Map([...document.querySelectorAll('[data-view]')].map((panel) => [panel.dataset.view, panel]));
const names = new Map([
  ['/', '爆款复刻'], ['/trending', '爆款库'], ['/atlas', '参考图库'], ['/history', '任务记录'], ['/scenes', '场景库'], ['/people', '我的人物'],
]);
const atlas = mountAtlas(byId('atlas'), (reference) => {
  const field = selectAtlasReference(reference);
  go('/');
  byId(field).scrollIntoView({ block: 'center' });
}, { poseAction: atlasPoseAction });
const poseDetails = byId('poseDetails');
const inlineAtlas = mountAtlas(byId('inlinePoseAtlas'), (reference) => {
  selectAtlasReference(reference);
  byId('posePickerArea').scrollIntoView({ block: 'nearest' });
}, { pageSize: 12, poseAction: atlasPoseAction });
poseDetails.addEventListener('toggle', () => {
  if (poseDetails.open) inlineAtlas.open('pose');
  else inlineAtlas.close();
});
let ownedScenes = [];
let scenesLoading = false;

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
    panels.get(path).focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  if (path === '/scenes') loadScenes();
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

function includesQuery(values, query) {
  return values.some((value) => value?.toLowerCase().includes(query));
}

function makeCard({ title, tags, description, extra, gradient, image, action, onUse }) {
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
    preview.setAttribute('aria-hidden', 'true');
    card.append(preview);
  }
  const content = el('div', 'catalog-text');
  content.append(el('div', 'catalog-tags', tags), el('h2', '', title), el('p', '', description));
  if (extra) content.append(el('p', 'field-hint', extra));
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
  const cards = BENCHMARKS.filter((item) => (!filter || item.type === filter)
    && includesQuery([item.title, item.camera, item.lighting], query)).map((item) => makeCard({
    title: item.title,
    tags: item.type === 'transition' ? '转场变装' : '氛围感',
    description: item.camera,
    extra: item.lighting,
    gradient: item.gradient,
    action: '使用模板',
    onUse: () => {
      useTemplate(item);
      go('/');
    },
  }));
  byId('trendGrid').replaceChildren(...(cards.length ? cards : [el('p', 'empty-state', '没有符合条件的模板')]));
}

function renderSceneLibrary() {
  const filter = byId('sceneFilter').value;
  const query = byId('sceneSearch').value.trim().toLowerCase();
  const scenes = [
    ...(filter === 'preset' ? [] : ownedScenes),
    ...(filter === 'owned' ? [] : INITIAL_SCENES),
  ];
  const cards = scenes.filter((item) => includesQuery([item.name, item.lighting], query)).map((item) => makeCard({
    title: item.name,
    tags: item.image_url ? '我的场景' : '场景描述',
    description: item.image_url ? '参考图' : item.lighting,
    gradient: item.gradient,
    image: item.image_url,
    action: '用于复刻',
    onUse: () => {
      selectScene(item);
      go('/');
    },
  }));
  byId('sceneGrid').replaceChildren(...(cards.length ? cards : [el('p', 'empty-state', '没有符合条件的场景')]));
}

async function loadScenes() {
  if (scenesLoading) return;
  scenesLoading = true;
  try {
    ownedScenes = (await api('/api/scenes')).items;
    byId('sceneMessage').textContent = '';
  } catch (error) {
    byId('sceneMessage').textContent = error.message;
  } finally {
    scenesLoading = false;
    renderSceneLibrary();
  }
}

byId('librarySceneFile').addEventListener('change', async (event) => {
  const picker = event.currentTarget;
  const file = picker.files[0];
  if (!file) return;
  picker.disabled = true;
  const message = byId('sceneMessage');
  message.textContent = '正在校验并保存场景图…';
  const input = new FormData();
  input.append('file', file);
  try {
    const scene = await api('/api/scenes', { method: 'POST', body: input });
    ownedScenes = [scene, ...ownedScenes.filter((item) => item.id !== scene.id)];
    byId('sceneFilter').value = 'owned';
    byId('sceneSearch').value = '';
    message.textContent = '已保存到我的场景。';
    renderSceneLibrary();
  } catch (error) {
    message.textContent = error.message;
  } finally {
    picker.disabled = false;
    picker.value = '';
  }
});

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
byId('sceneFilter').addEventListener('change', renderSceneLibrary);
byId('sceneSearch').addEventListener('input', renderSceneLibrary);

document.addEventListener('click', (event) => {
  if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest('a[data-route]');
  if (!link) return;
  event.preventDefault();
  go(link.getAttribute('href'));
});
window.addEventListener('popstate', () => openView(currentPath()));
renderTemplates();
renderSceneLibrary();
openView(currentPath(), false);
