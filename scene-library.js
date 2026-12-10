import { INITIAL_SCENES } from './data.js';
import { api, el } from './generation.js';

const byId = (id) => document.getElementById(id);
const compareName = new Intl.Collator('zh-CN', { numeric: true }).compare;
const formatDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium' });
const layoutKey = 'jinyan.scene-library.layout';

export function mountSceneLibrary(onUse) {
  const grid = byId('sceneGrid');
  const search = byId('sceneSearch');
  const searchScope = byId('sceneSearchScope');
  const sort = byId('sceneSort');
  const message = byId('sceneMessage');
  const preview = byId('scenePreviewDialog');
  const previewImage = byId('scenePreviewImage');
  const previewPicture = byId('scenePreviewPicture');
  const previewError = byId('scenePreviewError');
  const editor = byId('sceneEditForm');
  const folderDialog = byId('sceneFolderDialog');
  const folderForm = byId('sceneFolderForm');
  const saveScene = editor.querySelector('button[type="submit"]');
  const createFolder = folderForm.querySelector('button[type="submit"]');
  const scopeButtons = [...document.querySelectorAll('[data-scene-scope]')];
  const layoutButtons = [...document.querySelectorAll('[data-scene-layout]')];
  let items = [];
  let folders = new Map();
  let scope = 'owned';
  let folderId = null;
  let activeScene = null;
  let loading = false;
  let loaded = false;
  let layout = 'grid';
  try { if (localStorage.getItem(layoutKey) === 'list') layout = 'list'; } catch { /* Storage can be unavailable. */ }

  function pathTo(id) {
    const path = [];
    for (let folder = folders.get(id); folder; folder = folders.get(folder.parent_id)) path.unshift(folder);
    return path;
  }

  function folderName(id) {
    return pathTo(id).map((folder) => folder.name).join(' / ') || '根目录';
  }

  function notice(text, error = false) {
    message.textContent = text;
    message.classList.toggle('warn', error);
  }

  function enterFolder(id) {
    folderId = id;
    search.value = '';
    render();
  }

  function renderBreadcrumb() {
    const path = [{ id: null, name: '场景库' }, ...pathTo(folderId)];
    if (scope === 'preset') path.push({ id: null, name: '示例场景' });
    byId('sceneBreadcrumb').replaceChildren(...path.map((folder, index) => {
      if (index === path.length - 1) {
        const label = el('span', '', folder.name);
        label.setAttribute('aria-current', 'location');
        return label;
      }
      const link = el('button', 'link-btn', folder.name);
      link.type = 'button';
      link.addEventListener('click', () => enterFolder(folder.id));
      return link;
    }));
  }

  function folderCard(folder) {
    const card = el('button', 'scene-directory');
    card.type = 'button';
    card.setAttribute('aria-label', '打开文件夹 ' + folder.name);
    const icon = el('span', 'scene-folder-icon');
    icon.setAttribute('aria-hidden', 'true');
    card.append(icon, el('span', '', folder.name));
    card.addEventListener('click', () => enterFolder(folder.id));
    return card;
  }

  function sceneCard(scene, showPath) {
    const card = el('button', 'scene-card');
    card.type = 'button';
    card.setAttribute('aria-label', '预览 ' + scene.name);
    const cover = el('span', 'scene-cover');
    if (scene.image_url) {
      const image = el('img');
      image.src = scene.image_url;
      image.alt = '';
      image.loading = 'lazy';
      image.decoding = 'async';
      cover.append(image);
    } else {
      cover.style.background = scene.gradient;
    }
    const caption = el('span', 'scene-caption');
    const title = el('strong', '', scene.name);
    title.title = scene.name;
    caption.append(title);
    const detail = scene.image_url ? (scene.description || (showPath ? folderName(scene.folder_id) : '')) : scene.lighting;
    if (detail) {
      const description = el('small', '', detail);
      description.title = detail;
      caption.append(description);
    }
    card.append(cover, caption);
    card.addEventListener('click', () => {
      showScene(scene);
      preview.showModal();
    });
    return card;
  }

  function render() {
    const query = search.value.trim().toLowerCase();
    const presetsOnly = scope === 'preset';
    const acrossFolders = Boolean(query) && searchScope.value === 'all';
    const matches = (...fields) => !query || fields.some((value) => value?.toLowerCase().includes(query));
    const activeFolders = presetsOnly ? [] : [...folders.values()].filter((folder) =>
      (acrossFolders || folder.parent_id === folderId) && matches(folder.name));
    const available = presetsOnly ? [] : items.filter((item) =>
      (scope !== 'owned' || item.editable) &&
      (acrossFolders || item.folder_id === folderId) && matches(item.name, item.description));
    const presets = (presetsOnly || (scope === 'all' && (!folderId || acrossFolders)))
      ? INITIAL_SCENES.filter((item) => matches(item.name, item.lighting)) : [];
    activeFolders.sort((a, b) => compareName(a.name, b.name));
    const scenes = [...available, ...presets];
    if (sort.value === 'name') scenes.sort((a, b) => compareName(a.name, b.name));
    else scenes.sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
    scopeButtons.forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.sceneScope === scope)));
    layoutButtons.forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.sceneLayout === layout)));
    byId('sceneLibraryActions').hidden = presetsOnly;
    searchScope.disabled = presetsOnly;
    renderBreadcrumb();
    const count = byId('sceneCount');
    count.textContent = loading && !loaded ? '' : (activeFolders.length ? activeFolders.length + ' 个文件夹 · ' : '') + scenes.length + ' 项场景';
    grid.dataset.layout = layout;
    const cards = [...activeFolders.map(folderCard), ...scenes.map((item) => sceneCard(item, acrossFolders))];
    const empty = loading && !loaded ? '正在加载场景库…' : query ? '没有匹配的场景或文件夹。' : '这个目录还没有场景图。';
    const placeholder = el('div', 'empty-state scene-empty');
    placeholder.append(el('p', '', empty));
    if (!loading && !query && !presetsOnly) {
      const browse = el('button', 'btn-secondary', '浏览示例');
      const upload = el('button', 'btn-submit', '上传场景');
      browse.type = upload.type = 'button';
      browse.onclick = () => scopeButtons.find(button => button.dataset.sceneScope === 'preset').click();
      upload.onclick = () => byId('librarySceneFile').click();
      placeholder.append(browse, upload);
    }
    grid.replaceChildren(...(cards.length ? cards : [placeholder]));
  }

  async function open() {
    if (loading) return;
    loading = true;
    render();
    try {
      const data = await api('/api/scenes');
      items = data.items;
      folders = new Map(data.folders.map((folder) => [folder.id, folder]));
      loaded = true;
      if (message.classList.contains('warn')) notice('');
    } catch (error) {
      notice(error.message, true);
    } finally {
      loading = false;
      render();
    }
  }

  function requestJSON(route, method, body) {
    return api(route, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  }

  function showScene(scene) {
    activeScene = scene;
    byId('scenePreviewTitle').textContent = scene.name;
    byId('scenePreviewDescription').textContent = scene.description || scene.lighting || '';
    byId('scenePreviewMeta').textContent = scene.image_url
      ? [scene.width && scene.height ? scene.width + ' × ' + scene.height : '', folderName(scene.folder_id),
        scene.created_at ? formatDate.format(new Date(scene.created_at * 1000)) : ''].filter(Boolean).join(' · ')
      : '示例场景';
    previewPicture.hidden = !scene.image_url;
    previewImage.alt = scene.name;
    previewImage.hidden = false;
    previewError.hidden = true;
    if (scene.image_url) previewImage.src = scene.image_url;
    byId('sceneEdit').hidden = !scene.editable;
    byId('scenePreviewDetails').hidden = false;
    editor.hidden = true;
  }

  previewImage.addEventListener('error', () => {
    previewImage.hidden = true;
    previewError.hidden = false;
  });
  preview.addEventListener('close', () => {
    if (!preview.open) {
      activeScene = null;
      previewImage.removeAttribute('src');
    }
  });
  preview.addEventListener('click', (event) => {
    if (event.target !== preview) return;
    const { left, right, top, bottom } = preview.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) preview.close();
  });
  byId('sceneUse').addEventListener('click', () => {
    const scene = activeScene;
    preview.close();
    onUse(scene);
  });
  byId('sceneEdit').addEventListener('click', () => {
    byId('sceneEditName').value = activeScene.name;
    byId('sceneEditDescription').value = activeScene.description;
    const options = [...folders.keys()].map((id) => new Option(folderName(id), id));
    options.sort((a, b) => compareName(a.text, b.text));
    byId('sceneEditFolder').replaceChildren(new Option('根目录', ''), ...options);
    byId('sceneEditFolder').value = activeScene.folder_id || '';
    byId('sceneEditMessage').textContent = '';
    byId('scenePreviewDetails').hidden = true;
    editor.hidden = false;
    byId('sceneEditName').focus();
  });
  byId('sceneCancelEdit').addEventListener('click', () => showScene(activeScene));
  editor.addEventListener('submit', async (event) => {
    event.preventDefault();
    const scene = activeScene;
    if (!scene || saveScene.disabled) return;
    saveScene.disabled = true;
    byId('sceneEditMessage').textContent = '';
    try {
      const updated = await requestJSON('/api/scenes/' + scene.id, 'PUT', {
        name: byId('sceneEditName').value,
        description: byId('sceneEditDescription').value,
        folder_id: byId('sceneEditFolder').value || null,
        revision: scene.revision,
      });
      items = items.map((item) => item.id === updated.id ? updated : item);
      render();
      if (preview.open && activeScene?.id === updated.id) showScene(updated);
    } catch (error) {
      byId('sceneEditMessage').textContent = error.message;
    } finally {
      saveScene.disabled = false;
    }
  });

  byId('sceneNewFolder').addEventListener('click', () => {
    folderForm.reset();
    byId('sceneFolderMessage').textContent = '';
    folderDialog.showModal();
  });
  byId('sceneCancelFolder').addEventListener('click', () => folderDialog.close());
  folderForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (createFolder.disabled) return;
    createFolder.disabled = true;
    byId('sceneFolderMessage').textContent = '';
    try {
      const folder = await requestJSON('/api/scenes/folders', 'POST', {
        name: byId('sceneFolderName').value, parent_id: folderId,
      });
      folders.set(folder.id, folder);
      folderDialog.close();
      enterFolder(folder.id);
    } catch (error) {
      byId('sceneFolderMessage').textContent = error.message;
    } finally {
      createFolder.disabled = false;
    }
  });

  byId('librarySceneFile').addEventListener('change', async (event) => {
    const picker = event.currentTarget;
    const files = [...picker.files];
    if (!files.length) return;
    if (files.length > 15) {
      notice('每次最多上传 15 张场景图。', true);
      picker.value = '';
      return;
    }
    const destination = folderId;
    const failures = [];
    const uploaded = [];
    picker.disabled = true;
    for (const [index, file] of files.entries()) {
      notice('正在上传 ' + (index + 1) + ' / ' + files.length + '…');
      const body = new FormData();
      body.append('file', file);
      if (destination) body.append('folder_id', destination);
      try {
        uploaded.push(await api('/api/scenes', { method: 'POST', body }));
      } catch (error) {
        failures.push(file.name + '（' + error.message + '）');
      }
    }
    picker.value = '';
    picker.disabled = false;
    items = [...uploaded.reverse(), ...items.filter((item) => uploaded.every((asset) => asset.id !== item.id))];
    if (destination === folderId) search.value = '';
    notice('已保存 ' + uploaded.length + ' 张。' + (failures.length ? '上传失败：' + failures.join('、') : ''), Boolean(failures.length));
    render();
  });

  scopeButtons.forEach((button) => button.addEventListener('click', () => {
    scope = button.dataset.sceneScope;
    enterFolder(null);
  }));
  layoutButtons.forEach((button) => button.addEventListener('click', () => {
    layout = button.dataset.sceneLayout;
    try { localStorage.setItem(layoutKey, layout); } catch { /* Keep the choice for this page. */ }
    render();
  }));
  search.addEventListener('input', render);
  searchScope.addEventListener('change', render);
  sort.addEventListener('change', render);

  return { open, close: () => {
    if (preview.open) preview.close();
    if (folderDialog.open) folderDialog.close();
  } };
}
