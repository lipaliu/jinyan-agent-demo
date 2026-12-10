import { el, fetchAtlasImage } from './generation.js';

const atlasOrigin = 'https://hruiccc.github.io/RuiC-PoseAtlas/';
const portraitOrigin = 'https://ai-portrait-gallery.pages.dev/';
const atlasRequests = new Map();
const indexCacheKey = 'jinyan.atlas.index.v1.';
const indexCacheAge = 7 * 86400000;
const thumbnailCache = 'jinyan.atlas.thumbnails.v1';
const thumbnailLimit = 64;
let writes = Promise.resolve();

async function cachedThumbnail(url) {
  if (!globalThis.caches || !url.startsWith(atlasOrigin)) return null;
  try {
    const cache = await caches.open(thumbnailCache);
    const response = await cache.match(url);
    if (response && Date.now() - Number(response.headers.get('x-jinyan-cached-at')) < indexCacheAge) {
      return URL.createObjectURL(await response.blob());
    }
  } catch { /* A restricted browser can still use upstream images. */ }
  return null;
}

function keepThumbnail(url) {
  if (!globalThis.caches || !url.startsWith(atlasOrigin)) return;
  writes = writes.catch(() => {}).then(async () => {
    const cache = await caches.open(thumbnailCache);
    const item = await cache.match(url);
    if (item && Date.now() - Number(item.headers.get('x-jinyan-cached-at')) < indexCacheAge) return;
    if (item) await cache.delete(url);
    const response = await fetch(url, { credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(5000) });
    const type = response.headers.get('content-type')?.split(';')[0];
    if (!response.ok || !['image/jpeg', 'image/png', 'image/webp'].includes(type)) return;
    const blob = await response.blob();
    if (blob.size > 512 * 1024) return;
    for (const key of (await cache.keys()).slice(0, -(thumbnailLimit - 1))) await cache.delete(key);
    await cache.put(url, new Response(blob, { headers: { 'content-type': type, 'x-jinyan-cached-at': Date.now() } }));
  }).catch(() => {});
}
const kinds = {
  pose: { index: 'poses', page: '' },
  costume: { index: 'costumes', page: 'costume.html', action: '用作穿搭参考' },
  portrait: { index: 'faces', page: 'face.html', action: '带入人物描述' },
};
const poseSlots = { start: '起始', end: '结束' };
const colors = {
  black: '黑色', white: '白色', ivory: '象牙白', cream: '奶油色', beige: '米色', brown: '棕色',
  grey: '灰色', red: '红色', burgundy: '酒红', pink: '粉色', lavender: '薰衣草紫', purple: '紫色',
  blue: '蓝色', navy: '藏蓝', mint: '薄荷绿', green: '绿色', olive: '橄榄绿', khaki: '卡其色',
  yellow: '黄色', orange: '橙色', gold: '金色', silver: '银色',
};
const zh = (entry) => entry.names?.zh || colors[entry.key] || entry.key;

function pictureUrl(path) {
  const url = new URL(path, atlasOrigin);
  if (!url.href.startsWith(atlasOrigin) || !/\.(png|jpe?g|webp)$/.test(url.pathname)) {
    throw new Error('图鉴包含无效的图片地址。');
  }
  return url.href;
}

function filter(key, label, entries) {
  return { key, label, names: new Map(entries.map((entry) => [entry.key, zh(entry)])) };
}

function readIndex(kind, source) {
  if (kind === 'pose') {
    const angle = filter('angle', '视角', source.angles);
    const series = filter('series', '系列', source.series);
    const category = filter('category', '分类', source.categories);
    const items = source.poses.map((entry) => ({
      id: entry.id,
      title: entry.names.zh,
      tags: [series.names.get(entry.series), category.names.get(entry.category)],
      filters: { series: entry.series, category: entry.category },
      search: [entry.id, entry.no, ...Object.values(entry.names), entry.category, series.names.get(entry.series)],
      images: entry.variants.map((view) => ({
        angle: view.angle, label: angle.names.get(view.angle), thumb: pictureUrl(view.thumb), full: pictureUrl(view.full),
      })),
    }));
    return { filters: [series, category, angle], items };
  }
  if (kind === 'costume') {
    const season = filter('season', '系列', source.categories);
    const group = filter('group', '品类', source.groups);
    const color = filter('color', '色系', source.colors);
    const items = source.costumes.map((entry) => {
      const tags = [season.names.get(entry.cat), group.names.get(entry.group), color.names.get(entry.color)];
      return {
        id: entry.id,
        title: tags.slice(1).reverse().join(' · ') + ' · ' + entry.id,
        tags,
        filters: { season: entry.cat, group: entry.group, color: entry.color },
        search: [entry.id, ...tags, ...entry.tags],
        images: [{ thumb: pictureUrl(entry.thumb), full: pictureUrl(entry.image) }],
      };
    });
    return { filters: [season, group, color], items };
  }
  const section = filter('section', '分区', source.sections);
  const hair = filter('hair', '发型', source.hairs);
  const items = source.images.map((entry) => {
    if (!/^[a-f0-9]{11}$/.test(entry.id)) throw new Error('图鉴包含无效的人像编号。');
    const tags = [section.names.get(entry.sec), hair.names.get(entry.hair)];
    return {
      id: entry.id,
      title: tags.join(' · '),
      tags: [entry.style || entry.id],
      description: [tags[1] ? '发型：' + tags[1] : '', entry.style?.trim()].filter(Boolean).join('，') || '自然发型',
      filters: { section: entry.sec, hair: entry.hair },
      search: [entry.id, entry.style, ...tags, entry.hair],
      images: [{ thumb: pictureUrl(entry.thumb), full: new URL('img/full/' + entry.id + '.png', portraitOrigin).href }],
    };
  });
  return { filters: [section, hair], items };
}

function sourceUrl(kind) {
  const url = new URL(kinds[kind].page, atlasOrigin);
  url.searchParams.set('lang', 'zh');
  return url.href;
}

function loadIndex(kind) {
  if (!atlasRequests.has(kind)) {
    const indexUrl = new URL(`data/${kinds[kind].index}.json`, atlasOrigin);
    const pending = readAtlasSource(kind, indexUrl)
      .then(({ index, cached }) => {
        index.cached = cached;
        index.imageCount = index.items.reduce((count, item) => count + item.images.length, 0);
        return index;
      })
      .catch((error) => {
        if (atlasRequests.get(kind) === pending) atlasRequests.delete(kind);
        throw error;
      });
    atlasRequests.set(kind, pending);
  }
  return atlasRequests.get(kind);
}

async function readAtlasSource(kind, indexUrl) {
  const key = indexCacheKey + kind;
  try {
    const response = await fetch(indexUrl, { signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error('图鉴请求失败。');
    const source = await response.text();
    if (source.length > 2 * 1024 * 1024) throw new Error('图鉴索引过大。');
    const index = readIndex(kind, JSON.parse(source));
    try {
      localStorage.setItem(key, JSON.stringify({ source, savedAt: Date.now() }));
    } catch { /* Browsing can continue without local storage. */ }
    return { index, cached: false };
  } catch (error) {
    try {
      const record = JSON.parse(localStorage.getItem(key));
      if (record && Date.now() - record.savedAt < indexCacheAge) {
        return { index: readIndex(kind, JSON.parse(record.source)), cached: true };
      }
    } catch { /* An invalid cache cannot replace the upstream index. */ }
    throw error;
  }
}

export function mountAtlas(root, onUse, { pageSize = 48, poseSelection } = {}) {
  root.append(document.getElementById('atlasBrowserTemplate').content.cloneNode(true));
  const parts = Object.fromEntries([...root.querySelectorAll('[data-atlas-part]')].map((node) => {
    node.id = root.id + node.dataset.atlasPart;
    return [node.dataset.atlasPart, node];
  }));
  const { Dialog: dialog, FullImage: full, Use: use, AlternateUse: alternateUse, Status: status,
    UseStatus: useStatus, Search: search, Filters: filters, Grid: grid, Flat: flat } = parts;
  dialog.setAttribute('aria-labelledby', parts.ItemTitle.id);
  let kind;
  let model;
  let page = 0;
  let selection;
  let transfer;
  let loadId = 0;

  function thumbnailStatus(container, image) {
    const hint = el('span', 'atlas-thumb-status', '缩略图加载中');
    hint.setAttribute('aria-hidden', 'true');
    let currentUrl;
    image.addEventListener('load', () => {
      hint.hidden = true;
      if (image.src.startsWith('blob:')) URL.revokeObjectURL(image.src);
      else if (currentUrl) keepThumbnail(currentUrl);
    });
    image.addEventListener('error', async () => {
      hint.hidden = false;
      const failed = currentUrl;
      const offline = image.src.startsWith('blob:') ? null : await cachedThumbnail(failed || '');
      if (failed !== currentUrl) {
        if (offline) URL.revokeObjectURL(offline);
        return;
      }
      if (offline) image.src = offline;
      else hint.textContent = '缩略图加载失败，可打开预览或上传本机图片';
    });
    container.classList.add('atlas-thumb-frame');
    container.append(image, hint);
    return url => {
      if (currentUrl === url) return;
      currentUrl = url;
      hint.hidden = false;
      hint.textContent = '缩略图加载中';
      image.src = url;
    };
  }

  function updatePoseCard(card, current) {
    const url = card.dataset.poseUrl;
    for (const button of card.querySelectorAll('[data-slot]')) {
      button.setAttribute('aria-pressed', String(current[button.dataset.slot] === url));
    }
    const thumbnail = card.querySelector('.atlas-pose-thumbnail');
    thumbnail.setAttribute('aria-label', '设为' + poseSlots[current.activeSlot] + '姿势 · ' + card.dataset.poseTitle);
  }

  function usePose(item, image, slot) {
    onUse({ kind: 'pose', slot, title: item.title + ' · ' + image.label, thumb: image.thumb, full: image.full });
  }

  function poseCard(item, image, singleView) {
    const card = el('article', 'atlas-card atlas-pose-card');
    const thumbnail = el('button', 'atlas-pose-thumbnail');
    thumbnail.type = 'button';
    const thumb = el('img');
    thumb.alt = '';
    thumb.loading = 'lazy';
    thumb.decoding = 'async';
    const loadThumbnail = thumbnailStatus(thumbnail, thumb);
    const angle = el('select', 'select atlas-pose-angle');
    angle.setAttribute('aria-label', '姿势视角 · ' + item.title);
    const views = singleView ? [image] : item.images;
    views.forEach((view, index) => angle.add(new Option(view.label, String(index))));
    angle.disabled = views.length < 2;
    const controls = el('div', 'atlas-pose-actions');
    const activeView = () => views[Number(angle.value)];
    for (const [slot, label] of Object.entries(poseSlots)) {
      const button = el('button', 'btn-secondary', '设为' + label);
      button.type = 'button';
      button.dataset.slot = slot;
      button.addEventListener('click', () => usePose(item, activeView(), slot));
      controls.append(button);
    }
    const inspect = el('button', 'btn-secondary', '预览');
    inspect.type = 'button';
    inspect.addEventListener('click', () => preview(item, activeView()));
    controls.append(inspect);
    card.append(thumbnail, el('strong', '', item.title), angle, controls);
    const showView = () => {
      const view = activeView();
      card.dataset.poseUrl = view.full;
      card.dataset.poseTitle = item.title + ' · ' + view.label;
      loadThumbnail(view.thumb);
      updatePoseCard(card, poseSelection());
    };
    const current = poseSelection();
    const selectedView = views.find((view) => view.full === current[current.activeSlot])
      || views.find((view) => view.full === current.start || view.full === current.end);
    angle.value = String(views.indexOf(selectedView || image));
    angle.addEventListener('change', showView);
    thumbnail.addEventListener('click', () => usePose(item, activeView(), poseSelection().activeSlot));
    showView();
    return card;
  }

  function render() {
    if (!model) return;
    const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const values = new Map([...filters.querySelectorAll('select')].map((input) => [input.name, input.value]));
    const angle = values.get('angle');
    values.delete('angle');
    const matching = model.items.filter((item) => [...values].every(([key, value]) => !value || item.filters[key] === value)
      && terms.every((term) => item.search.some((value) => value?.toLowerCase().includes(term))));
    const rows = matching.flatMap((item) => {
      const pictures = angle ? item.images.filter((image) => image.angle === angle) : item.images;
      return (kind === 'pose' && !flat.checked ? pictures.slice(0, 1) : pictures).map((image) => ({ item, image }));
    });
    const pages = Math.ceil(rows.length / pageSize);
    status.textContent = kind === 'pose'
      ? `显示 ${rows.length.toLocaleString()} ${flat.checked ? '张' : '组'} · 全库 ${model.items.length} 组 / ${model.imageCount.toLocaleString()} 张`
      : `显示 ${rows.length.toLocaleString()} / ${model.items.length.toLocaleString()} ${kind === 'costume' ? '套' : '张'}`;
    if (model.cached) status.textContent += ' · 正在使用本机缓存索引';
    const cards = rows.slice(page * pageSize, (page + 1) * pageSize).map(({ item, image }) => {
      if (kind === 'pose') return poseCard(item, image, flat.checked || Boolean(angle));
      const card = el('button', 'atlas-card');
      card.type = 'button';
      const thumb = el('img');
      thumb.alt = '';
      thumb.loading = 'lazy';
      thumb.decoding = 'async';
      const frame = el('span', 'atlas-generic-thumb');
      thumbnailStatus(frame, thumb)(image.thumb);
      card.append(frame, el('strong', '', item.title), el('small', '', item.tags.join(' · ')));
      card.addEventListener('click', () => preview(item, image));
      return card;
    });
    grid.replaceChildren(...(cards.length ? cards : [el('p', 'empty-state', '没有匹配的参考图。')]));
    parts.Pagination.hidden = pages < 2;
    parts.Previous.disabled = page === 0;
    parts.Next.disabled = page + 1 >= pages;
    parts.PageText.textContent = `第 ${page + 1} / ${pages} 页`;
  }

  function preview(item, image) {
    const slot = kind === 'pose' ? poseSelection().activeSlot : null;
    const title = slot ? item.title + ' · ' + image.label : item.title;
    selection = { item, image, kind, slot, title };
    parts.ItemTitle.textContent = title;
    parts.ItemInfo.textContent = [item.id, ...item.tags.filter((tag) => tag !== item.id)].join(' · ');
    const alternateSlot = slot === 'start' ? 'end' : 'start';
    use.textContent = slot ? '设为' + poseSlots[slot] + '姿势' : kinds[kind].action;
    use.disabled = false;
    alternateUse.hidden = !slot;
    if (slot) {
      alternateUse.textContent = '设为' + poseSlots[alternateSlot] + '姿势';
      alternateUse.dataset.slot = alternateSlot;
    }
    useStatus.textContent = '';
    useStatus.classList.remove('warn');
    full.alt = title;
    full.hidden = false;
    parts.ImageError.hidden = true;
    full.src = image.full;
    dialog.showModal();
  }

  function closePreview() {
    if (!dialog.open) return;
    transfer?.abort();
    transfer = null;
    selection = null;
    dialog.close();
    full.removeAttribute('src');
  }

  const savedFilters = new Map();
  let pendingKind;

  async function open(requested, reset = false) {
    const next = Object.hasOwn(kinds, requested) ? requested : 'pose';
    if (kind === next && (model || pendingKind === next) && !reset) return;
    if (model) {
      savedFilters.set(kind, {
        page, query: search.value, flat: flat.checked,
        values: Object.fromEntries([...filters.querySelectorAll('select')].map(select => [select.name, select.value])),
      });
    }
    closePreview();
    const request = ++loadId;
    const selection = savedFilters.get(next);
    pendingKind = kind = next;
    model = null;
    page = selection?.page || 0;
    search.value = selection?.query || '';
    flat.checked = Boolean(selection?.flat);
    parts.FlatOption.hidden = kind !== 'pose';
    grid.dataset.kind = kind;
    filters.replaceChildren();
    grid.replaceChildren();
    parts.Pagination.hidden = true;
    parts.Retry.hidden = true;
    parts.SourcePage.href = sourceUrl(kind);
    root.closest('[data-view]').querySelectorAll('[data-atlas-kind]').forEach((tab) => {
      if (tab.dataset.atlasKind === kind) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    });
    status.textContent = '正在加载图鉴…';
    if (reset) atlasRequests.delete(next);
    try {
      const index = await loadIndex(next);
      if (request !== loadId) return;
      model = index;
      parts.Retry.hidden = !model.cached;
      filters.replaceChildren(...model.filters.map(({ key, label, names }) => {
        const control = el('label', '', label);
        const select = el('select', 'select');
        select.name = key;
        select.add(new Option('全部', ''));
        for (const [value, title] of names) select.add(new Option(title, value));
        const previous = selection?.values[key];
        if (previous && names.some(([value]) => value === previous)) select.value = previous;
        control.append(select);
        return control;
      }));
      render();
    } catch {
      if (request !== loadId) return;
      status.textContent = '暂时无法连接 RuiC-PoseAtlas。可先回到复刻页面上传自己的参考图。';
      parts.Retry.hidden = false;
    } finally {
      if (request === loadId) pendingKind = null;
    }
  }

  function resetPage() {
    page = 0;
    render();
  }

  function changePage(step) {
    page += step;
    render();
    grid.scrollIntoView({ block: 'start' });
  }

  search.addEventListener('input', resetPage);
  filters.addEventListener('change', resetPage);
  flat.addEventListener('change', resetPage);
  parts.Previous.addEventListener('click', () => changePage(-1));
  parts.Next.addEventListener('click', () => changePage(1));
  parts.Retry.addEventListener('click', () => open(kind, true));
  window.addEventListener('pose-reference-change', () => {
    if (kind !== 'pose') return;
    const current = poseSelection();
    for (const card of grid.querySelectorAll('.atlas-pose-card')) updatePoseCard(card, current);
  });
  full.addEventListener('error', () => {
    full.hidden = true;
    parts.ImageError.hidden = false;
  });
  parts.Close.addEventListener('click', closePreview);
  dialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    closePreview();
  });
  dialog.addEventListener('click', (event) => {
    if (event.target !== dialog) return;
    const { left, top, right, bottom } = dialog.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) closePreview();
  });
  alternateUse.addEventListener('click', () => {
    if (selection?.kind !== 'pose') return;
    usePose(selection.item, selection.image, alternateUse.dataset.slot);
    closePreview();
  });
  use.addEventListener('click', async () => {
    if (!selection) return;
    const { item, image, kind: selectedKind, slot, title } = selection;
    if (selectedKind === 'pose') {
      usePose(item, image, slot);
      closePreview();
      return;
    }
    const controller = new AbortController();
    transfer = controller;
    use.disabled = true;
    useStatus.textContent = selectedKind === 'portrait' ? '正在带入人物描述…' : '正在带入参考图…';
    useStatus.classList.remove('warn');
    try {
      const file = selectedKind === 'costume' ? await fetchAtlasImage(image.full, controller.signal) : undefined;
      if (controller.signal.aborted) return;
      onUse({ kind: selectedKind, id: item.id, title, thumb: image.thumb, file, description: item.description });
      closePreview();
    } catch (error) {
      if (!controller.signal.aborted) {
        useStatus.textContent = error instanceof TypeError || error.name === 'TimeoutError'
          ? '原图加载失败，请检查网络后重试。' : error.message;
        useStatus.classList.add('warn');
      }
    } finally {
      if (transfer === controller) {
        transfer = null;
        use.disabled = false;
      }
    }
  });

  return { open, close: closePreview };
}
