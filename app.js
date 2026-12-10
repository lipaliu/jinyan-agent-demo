import {
  BENCHMARKS,
  BODY_PRESETS,
  POSE_CATEGORIES,
  POSE_ATLAS,
  GARMENTS,
  CHARACTERS,
  ACCESSORIES,
  INITIAL_SCENES
} from './data.js';
import {
  ParametricMannequinRenderer,
  renderMiniPoseSvg
} from './mannequin3d.js';
import { api, mountGeneration } from './generation.js';

const SHARE_HOST = /(^|\.)(douyin\.com|iesdouyin\.com|xiaohongshu\.com|xhslink\.(com|cn)|kuaishou\.com|gifshow\.com)$/i;
const UNSUPPORTED_SHARE_HOST = /(^|\.)(tiktok\.com|bilibili\.com)$/i;
const portraitFields = {
  character: 'characterAssetInput',
  character_side: 'characterSideInput',
  character_three_quarter: 'characterThreeQuarterInput',
};

const state = {
  benchmark: BENCHMARKS[0],
  hasVideo: false,
  videoReference: null,
  previewUrl: null,
  template: null,
  garmentFile: null,
  atlasGarment: null,
  garmentIdx: 0,
  customGarmentName: '',
  bodyPresetId: BODY_PRESETS[0].id,
  body: { ...BODY_PRESETS[0] },
  charId: CHARACTERS[0].id,
  atlasPortrait: null,
  sceneEnabled: false,
  scenes: [...INITIAL_SCENES],
  sceneId: INITIAL_SCENES[0].id,
  poseMode: 'none', // 'none' | 'static' | 'dynamic'
  poseCategory: '全部',
  poseId: POSE_ATLAS[0].id,
  poseImages: { start: null, end: null },
  startPoseId: 'pa-walk',
  endPoseId: 'pa-lookback',
  activeSlot: 'start',
  isPlaying: true,
  accIds: new Set()
};

// Light Mira-themed mannequin canvases (body preview + PoseAtlas preview)
const bodyMannequin = new ParametricMannequinRenderer(
  document.getElementById('miniMannequinCanvas')
);
bodyMannequin.setMode('clay');

const poseMannequin = new ParametricMannequinRenderer(
  document.getElementById('posePreviewCanvas'),
  (t) => {
    const sl = document.getElementById('timelineSlider');
    if (sl) sl.value = Math.round(t * 100);
  }
);
poseMannequin.setMode('clay');

const getPose = (id) => POSE_ATLAS.find((p) => p.id === id) || POSE_ATLAS[0];
const getScene = () => state.scenes.find((s) => s.id === state.sceneId) || state.scenes[0];

function renderAtlasThumb(id, reference) {
  const thumb = document.getElementById(id);
  thumb.hidden = !reference;
  if (reference) thumb.src = reference.thumb;
  else thumb.removeAttribute('src');
}

// 01 Video
function renderVideo() {
  const bm = state.benchmark;
  document.getElementById('videoEmpty').style.display = state.hasVideo ? 'none' : 'block';
  document.getElementById('videoFilled').style.display = state.hasVideo ? 'block' : 'none';
  document.getElementById('videoPicker').classList.toggle('filled', state.hasVideo);
  document.getElementById('videoTitle').textContent = bm.title;
  document.getElementById('videoTypeTag').textContent = bm.type === 'transition' ? '转场变装' : '单人氛围感';
  document.getElementById('videoMeta').textContent = bm.platform;
  document.getElementById('transitionHint').style.display = state.template?.type === 'transition' ? 'block' : 'none';
  document.getElementById('clearVideo').hidden = !state.videoReference;
}

// 02 Garment + Compact Body Drawer
function renderGarment() {
  const g = GARMENTS[state.garmentIdx];
  document.getElementById('garmentEditButtons').hidden = !state.garmentFile;
  document.getElementById('garmentTitle').textContent = state.customGarmentName || g.name;
  document.getElementById('garmentSource').textContent = state.atlasGarment ? '衣装图鉴' : state.garmentFile ? '已选参考图' : '示例描述';
  renderAtlasThumb('garmentAtlasThumb', state.atlasGarment);
  const parts = state.garmentFile
    ? ['提交时上传原图']
    : g.parts.split('+').map((s) => s.trim());
  document.getElementById('garmentParts').innerHTML = parts
    .map((p) => `<span class="part-chip">${p}</span>`)
    .join('');
}

function renderBodyDrawer() {
  const preset = BODY_PRESETS.find((p) => p.id === state.bodyPresetId);
  document.getElementById('bodySummaryText').textContent =
    `${preset ? preset.name : '自定义'} · ${state.body.height}cm / ${state.body.weight}kg`;
  document.getElementById('lblHeight').textContent = `${state.body.height} cm`;
  document.getElementById('lblWeight').textContent = `${state.body.weight} kg`;

  const pills = document.getElementById('bodyPresetPills');
  pills.innerHTML = BODY_PRESETS.map((p) => `
    <button type="button" class="pill-btn ${state.bodyPresetId === p.id ? 'active' : ''}" data-preset="${p.id}">
      ${p.name}
    </button>
  `).join('');

  pills.querySelectorAll('[data-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const p = BODY_PRESETS.find((item) => item.id === btn.dataset.preset);
      if (!p) return;
      state.bodyPresetId = p.id;
      state.body = { ...p };
      document.getElementById('slHeight').value = p.height;
      document.getElementById('slWeight').value = p.weight;
      bodyMannequin.setBody(state.body);
      poseMannequin.setBody(state.body);
      renderBodyDrawer();
    });
  });
}

// 03 Character
function renderCharacter() {
  const sel = document.getElementById('charSelect');
  if (!sel.options.length) {
    sel.innerHTML = CHARACTERS.map((c) => `<option value="${c.id}">风格：${c.name}</option>`).join('');
  }
  const c = CHARACTERS.find((item) => item.id === state.charId) || CHARACTERS[0];
  document.getElementById('charTitle').textContent = state.atlasPortrait?.title || c.name;
  document.getElementById('charDesc').textContent = state.atlasPortrait ? state.atlasPortrait.id : c.hairLocked;
  document.getElementById('charSource').textContent = state.atlasPortrait ? '图鉴风格' : '人物描述';
  document.getElementById('clearAtlasPortrait').hidden = !state.atlasPortrait;
  sel.hidden = Boolean(state.atlasPortrait);
  document.getElementById('atlasCharacterDescription').hidden = !state.atlasPortrait;
  renderAtlasThumb('portraitAtlasThumb', state.atlasPortrait);
}

// Optional 1: Scene Library
export function selectScene(scene) {
  if (!state.scenes.some((item) => item.id === scene.id)) state.scenes.unshift(scene);
  state.sceneId = scene.id;
  state.sceneEnabled = true;
  document.getElementById('chkEnableScene').checked = true;
  document.getElementById('sceneDetails').open = true;
  renderScenes();
  renderPoseAtlas();
}

function renderScenes() {
  const wrap = document.getElementById('sceneLibraryWrap');
  const scene = getScene();
  document.getElementById('cleanSceneButton').hidden = !(scene?.file || scene?.image_url);
  wrap.style.display = state.sceneEnabled ? 'block' : 'none';
  document.getElementById('sceneStateText').textContent = state.sceneEnabled
    ? '已选 · ' + getScene().name
    : '保留原视频场景';

  const grid = document.getElementById('sceneLibraryGrid');
  grid.replaceChildren(...state.scenes.map((scene) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'lib-card' + (scene.id === state.sceneId ? ' selected' : '');
    button.setAttribute('aria-pressed', String(scene.id === state.sceneId));
    const swatch = document.createElement(scene.image_url ? 'img' : 'div');
    swatch.className = 'lib-swatch';
    if (scene.image_url) {
      swatch.src = scene.image_url;
      swatch.alt = '';
    } else {
      swatch.style.background = scene.gradient;
    }
    const name = document.createElement('strong');
    name.textContent = scene.name;
    const hint = document.createElement('small');
    hint.textContent = scene.image_url ? '已保存参考图' : scene.lighting;
    button.append(swatch, name, hint);
    button.addEventListener('click', () => selectScene(scene));
    return button;
  }));
}

const poseEndpoints = [...document.querySelectorAll('[data-pose-endpoint]')];
const poseSlotName = { start: '起始姿势', end: '结束姿势' };
const currentPoseSlot = () => state.poseMode === 'dynamic' ? state.activeSlot : 'start';
export function atlasPoseSelection() {
  return {
    activeSlot: currentPoseSlot(),
    start: state.poseMode !== 'none' ? state.poseImages.start?.full : null,
    end: state.poseMode === 'dynamic' ? state.poseImages.end?.full : null,
  };
}

function setPoseImage(slot, reference) {
  const previous = state.poseImages[slot];
  if (previous?.file) URL.revokeObjectURL(previous.previewUrl);
  state.poseImages[slot] = reference ? {
    ...reference,
    previewUrl: reference.file ? URL.createObjectURL(reference.file) : reference.thumb,
  } : null;
  const status = document.getElementById('poseImageStatus');
  status.textContent = '';
  status.classList.remove('warn');
  renderPoseAtlas();
  window.dispatchEvent(new Event('pose-reference-change'));
}

// Optional pose reference
function renderPoseAtlas() {
  const isNone = state.poseMode === 'none';
  const isDyn = state.poseMode === 'dynamic';
  const hasImage = Boolean(state.poseImages.start || (isDyn && state.poseImages.end));
  const builtin = document.getElementById('builtinPosePicker');
  document.getElementById('posePickerArea').hidden = isNone;
  builtin.hidden = isNone;
  document.getElementById('dynamicBar').hidden = !isDyn || hasImage;
  document.getElementById('posePreviewCanvas').hidden = hasImage;
  poseMannequin.setPlaying(isDyn && builtin.open && !hasImage && state.isPlaying);

  document.querySelectorAll('#poseModeTabs .seg-btn').forEach((btn) => {
    const active = btn.dataset.mode === state.poseMode;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', String(active));
  });

  const builtinPoses = { start: getPose(isDyn ? state.startPoseId : state.poseId), end: getPose(state.endPoseId) };
  const start = state.poseImages.start?.title || builtinPoses.start.name;
  const end = state.poseImages.end?.title || builtinPoses.end.name;
  document.getElementById('poseStateText').textContent = isNone ? '可选 · 跟随原视频动作' : isDyn ? `${start} → ${end}` : start;
  const activeSlot = currentPoseSlot();
  document.getElementById('poseTargetHint').textContent = '点缩略图设为' + poseSlotName[activeSlot] + '。';
  document.getElementById('pickPoseImage').textContent = '上传' + poseSlotName[activeSlot] + '图';
  for (const endpoint of poseEndpoints) {
    const slot = endpoint.dataset.poseEndpoint;
    endpoint.hidden = slot === 'end' && !isDyn;
    const reference = state.poseImages[slot];
    const image = endpoint.querySelector('img');
    const sketch = endpoint.querySelector('.pose-target-sketch');
    image.hidden = !reference;
    sketch.hidden = Boolean(reference);
    if (reference) {
      if (image.getAttribute('src') !== reference.previewUrl) image.src = reference.previewUrl;
    } else {
      image.removeAttribute('src');
      if (sketch.dataset.pose !== builtinPoses[slot].id) {
        sketch.innerHTML = renderMiniPoseSvg(builtinPoses[slot].pose);
        sketch.dataset.pose = builtinPoses[slot].id;
      }
    }
    endpoint.querySelector('.pose-target').setAttribute('aria-pressed', String(slot === activeSlot));
    endpoint.querySelector('.pose-target-name').textContent = reference?.title || builtinPoses[slot].name;
    endpoint.querySelector('.pose-clear').hidden = !reference;
  }
  document.getElementById('poseSceneHint').textContent = state.sceneEnabled
    ? `结合当前场地「${getScene().name}」标注推荐 · 全部姿势均可任选`
    : '全部姿势均可任选（开启场景设置后可按场地自动标推荐）';

  document.getElementById('playPauseBtn').textContent = state.isPlaying ? '⏸ 暂停' : '▶ 播放';

  if (isNone || !builtin.open) return;

  // Category filter pills
  const filterRow = document.getElementById('poseFilterPills');
  filterRow.innerHTML = POSE_CATEGORIES.map((cat) => `
    <button type="button" class="pill-btn ${state.poseCategory === cat ? 'active' : ''}" data-cat="${cat}">${cat}</button>
  `).join('');
  filterRow.querySelectorAll('[data-cat]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.poseCategory = btn.dataset.cat;
      renderPoseAtlas();
    });
  });

  // Pose cards
  const filtered = state.poseCategory === '全部'
    ? POSE_ATLAS
    : state.poseCategory === '✨ 当前场地推荐'
      ? POSE_ATLAS.filter((p) => p.recommendedScenes?.includes(state.sceneId))
      : POSE_ATLAS.filter((p) => p.category === state.poseCategory);

  const list = filtered.length ? filtered : POSE_ATLAS;
  const grid = document.getElementById('poseCardsGrid');

  grid.innerHTML = list.map((p) => {
    const isSel = !isDyn && !state.poseImages.start && state.poseId === p.id;
    const isStart = isDyn && !state.poseImages.start && state.startPoseId === p.id;
    const isEnd = isDyn && !state.poseImages.end && state.endPoseId === p.id;
    const isRec = p.recommendedScenes?.includes(state.sceneId);
    const cls = ['pose-card', isSel ? 'active' : '', isStart ? 'is-start' : '', isEnd ? 'is-end' : ''].join(' ');
    return `
      <button type="button" class="${cls}" data-pose="${p.id}">
        ${isRec ? '<span class="pose-badge">推荐</span>' : ''}
        ${isStart ? '<span class="pose-slot-badge start">起</span>' : ''}
        ${isEnd ? '<span class="pose-slot-badge end">止</span>' : ''}
        <div>${renderMiniPoseSvg(p.pose)}</div>
        <div class="name">${p.name}</div>
        <div class="sub">${p.code} · ${p.angle}</div>
      </button>
    `;
  }).join('');

  grid.querySelectorAll('[data-pose]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.dataset.pose;
      const slot = currentPoseSlot();
      if (state.poseMode === 'dynamic') {
        if (slot === 'start') state.startPoseId = id;
        else state.endPoseId = id;
        poseMannequin.setDynamicKeyframes(getPose(state.startPoseId).pose, getPose(state.endPoseId).pose);
      } else {
        state.poseId = id;
        poseMannequin.setPose(getPose(id).pose);
      }
      setPoseImage(slot, null);
    });
  });
}

// Optional 3: Accessories
function renderAccessories() {
  const row = document.getElementById('accRow');
  row.innerHTML = ACCESSORIES.map((a) => `
    <button type="button" class="acc-btn ${state.accIds.has(a.id) ? 'active' : ''}" data-acc="${a.id}">
      ${a.icon} ${a.name}
    </button>
  `).join('');

  document.getElementById('accStateText').textContent = state.accIds.size
    ? `已选 ${state.accIds.size} 项`
    : '可选';

  row.querySelectorAll('[data-acc]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.dataset.acc;
      if (state.accIds.has(id)) state.accIds.delete(id);
      else state.accIds.add(id);
      renderAccessories();
    });
  });
}

export function selectCharacter(id) {
  state.atlasPortrait = null;
  state.charId = id;
  document.getElementById('charSelect').value = id;
  renderCharacter();
}

export function selectAtlasReference(reference) {
  if (reference.kind === 'pose') {
    document.getElementById('poseDetails').open = true;
    const slot = reference.slot;
    if (slot === 'end' && state.poseMode !== 'dynamic') {
      document.querySelector('#poseModeTabs [data-mode="dynamic"]').click();
    } else if (state.poseMode === 'none') {
      document.querySelector('#poseModeTabs [data-mode="static"]').click();
    }
    state.activeSlot = slot;
    setPoseImage(slot, reference);
    return 'poseDetails';
  }
  if (reference.kind === 'costume') {
    state.atlasGarment = reference;
    state.garmentFile = reference.file;
    state.customGarmentName = reference.title;
    document.getElementById('garmentFileInput').value = '';
    renderGarment();
    return 'clothingPicker';
  }
  state.atlasPortrait = reference;
  document.getElementById('atlasCharacterDescription').value = Array.from(reference.description).slice(0, 65).join('');
  renderCharacter();
  return 'personPicker';
}

export function useTemplate(template) {
  state.template = template;
  document.getElementById('appliedTemplate').hidden = !template;
  document.getElementById('appliedTemplateName').textContent = template ? '已应用模板 · ' + template.title : '';
  document.getElementById('jobTitle').placeholder = template?.title || '默认使用参考视频名';
  if (template) {
    document.getElementById('creativeBrief').value = template.camera + '，' + template.lighting;
    const duration = Number.parseInt(template.duration, 10);
    document.getElementById('durationSelect').value = duration >= 13 ? '15' : '10';
    state.poseId = template.suggestedPose;
    document.querySelector('#poseModeTabs [data-mode="static"]').click();
  }
  renderVideo();
}

function generationForm() {
  const sourceInput = document.getElementById('videoUrlInput');
  const address = sourceInput.value.trim();
  if (address && address !== (state.videoReference?.url || state.videoReference?.asset_id || state.videoReference?.share_url)) {
    if (!applyVideoAddress(address)) throw new Error('请粘贴一条支持的分享链接，或使用视频直链、方舟素材 ID。');
  }
  const garment = GARMENTS[state.garmentIdx];
  const character = CHARACTERS.find((item) => item.id === state.charId) || CHARACTERS[0];
  const characterReferences = Object.fromEntries(Object.entries(portraitFields)
    .map(([role, id]) => [role, document.getElementById(id).value.trim()]).filter(([, value]) => value));
  if (Object.keys(characterReferences).length && !characterReferences.character) {
    document.getElementById('characterAssets').open = true;
    throw new Error('添加其他视角前，请先填写主要人像素材 ID。');
  }
  const characterDescription = characterReferences.character ? '' : state.atlasPortrait
    ? document.getElementById('atlasCharacterDescription').value.trim()
    : character.name + '，' + character.hairLocked;
  if (!characterDescription && !characterReferences.character) throw new Error('请补充人物描述或填写方舟人像素材 ID。');
  const scene = state.sceneEnabled ? getScene() : null;
  const poseImage = state.poseMode !== 'none' ? state.poseImages.start : null;
  const endPoseImage = state.poseMode === 'dynamic' ? state.poseImages.end : null;
  let pose = '';
  if (state.poseMode === 'static' && !poseImage) pose = getPose(state.poseId).name;
  if (state.poseMode === 'dynamic') {
    const start = getPose(state.startPoseId).name;
    const end = getPose(state.endPoseId).name;
    pose = poseImage || endPoseImage
      ? [!poseImage && '起始姿势为' + start, !endPoseImage && '结束姿势为' + end].filter(Boolean).join('，')
      : start + '过渡到' + end;
  }
  return {
    spec: {
      title: (document.getElementById('jobTitle').value.trim() || state.template?.title || state.benchmark.title).slice(0, 160),
      brief: document.getElementById('creativeBrief').value.trim(),
      model: document.getElementById('modelSelect').value,
      duration: Number(document.getElementById('durationSelect').value),
      audio: !document.getElementById('chkSilent').checked,
      grain: document.getElementById('chkGrain').checked,
      lock_hair: document.getElementById('chkLockHair').checked,
      garment: state.garmentFile ? '使用上传图片中的搭配' : garment.parts,
      character: characterDescription,
      scene: scene?.file || scene?.image_url ? '使用上传的场景参考图' : scene ? scene.name + '，' + scene.lighting : '',
      pose,
      body: { height: state.body.height, weight: state.body.weight },
      accessories: ACCESSORIES.filter((item) => state.accIds.has(item.id)).map((item) => item.name),
    },
    video: state.videoReference,
    garment: state.garmentFile,
    poseImage,
    endPoseImage,
    scene: scene?.file,
    sceneId: scene?.image_url ? scene.id : null,
    characterReferences,
  };
}

function pickVideo(reference, title, message, remotePreview) {
  const preview = document.getElementById('referencePreview');
  preview.pause();
  preview.removeAttribute('src');
  if (state.previewUrl?.startsWith('blob:')) URL.revokeObjectURL(state.previewUrl);
  state.previewUrl = reference?.file ? URL.createObjectURL(reference.file) : remotePreview || null;
  if (state.previewUrl) preview.src = state.previewUrl;
  preview.load();
  preview.hidden = !state.previewUrl;
  state.benchmark = { ...BENCHMARKS[0], title, platform: message };
  state.hasVideo = Boolean(reference);
  state.videoReference = reference;
  renderVideo();
}

function sharedAddress(value) {
  const matches = new Set();
  for (const raw of value.match(/https?:\/\/[^\s<>"，。！？【】（）]+/g) || []) {
    try {
      const url = new URL(raw.replace(/[),.!?，。】）]+$/, ''));
      if (SHARE_HOST.test(url.hostname.replace(/\.$/, ''))) {
        url.protocol = 'https:';
        matches.add(url.href.split('#', 1)[0]);
      }
    } catch { /* A malformed link is handled by the input validation. */ }
  }
  return matches.size === 1 ? [...matches][0] : '';
}

function applyVideoAddress(value) {
  const shareUrl = sharedAddress(value);
  if (shareUrl) {
    document.getElementById('videoFileInput').value = '';
    document.getElementById('videoUrlInput').value = shareUrl;
    pickVideo({ share_url: shareUrl }, '平台参考视频', '分享链接 · 提交时解析');
    return true;
  }
  const asset = /^asset:\/\/[a-z0-9][a-z0-9_-]{2,123}$/i.test(value);
  if (!asset) {
    try {
      const url = new URL(value);
      const host = url.hostname.replace(/\.$/, '');
      if (url.protocol !== 'https:' || SHARE_HOST.test(host) || UNSUPPORTED_SHARE_HOST.test(host)) {
        return false;
      }
    } catch {
      return false;
    }
  }
  document.getElementById('videoFileInput').value = '';
  pickVideo(asset ? { asset_id: value } : { url: value },
    asset ? '方舟视频素材' : '视频文件直链', '已选参考 · 提交时由方舟读取');
  return true;
}

function createWhiteModel(body, start, end = start) {
  const canvas = document.createElement('canvas');
  canvas.width = 720;
  canvas.height = 1280;
  const renderer = new ParametricMannequinRenderer(canvas, null, { manual: true });
  renderer.setMode('clay');
  renderer.setHeadless(false);
  renderer.setBody(body);
  renderer.setDynamicKeyframes(start, end);
  return renderer;
}

function captureWhiteModel(renderer, progress) {
  renderer.renderExportFrame(progress);
  return new Promise((resolve, reject) => renderer.canvas.toBlob((frame) => {
    if (frame) resolve(frame);
    else reject(new Error('浏览器无法渲染白模帧。'));
  }, 'image/png'));
}

async function exportPoseMotion(start, end, body, report) {
  const renderer = createWhiteModel(body, start, end);
  const frames = [];
  const total = 84;
  for (let index = 0; index < total; index += 1) {
    const progress = Math.max(0, Math.min(1, (index - 5) / (total - 11)));
    frames.push(await captureWhiteModel(renderer, progress));
    if (index % 12 === 0) report(`正在绘制动作 ${Math.round((index + 1) * 100 / total)}%`);
  }
  report('正在编码 MP4…');
  const response = await fetch('/api/poses/video', {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' },
    body: new Blob(frames), signal: AbortSignal.timeout(45000),
  });
  if (!response.ok || !response.headers.get('Content-Type')?.startsWith('video/mp4')) {
    const error = await response.json().catch(() => null);
    throw new Error(error?.error || '动作视频导出失败，请重试。');
  }
  return response.blob();
}

function bindImagePreparation() {
  const dialog = document.getElementById('imagePreparationDialog');
  const status = document.getElementById('imagePreparationStatus');
  const preview = document.getElementById('imagePreparationPreview');
  const run = document.getElementById('runImagePreparation');
  const use = document.getElementById('usePreparedImage');
  const download = document.getElementById('downloadPreparedImage');
  const labels = { 'flat-lay': '穿搭平铺图', 'try-on': '体型试衣图', 'scene-cleanup': '无人空镜' };
  let selection;
  let result;
  let previewUrl;
  let activeRequest;
  const reset = () => {
    activeRequest?.abort();
    activeRequest = null;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    result = null;
    preview.removeAttribute('src');
    download.removeAttribute('href');
    preview.hidden = use.hidden = download.hidden = true;
    run.disabled = false;
    status.textContent = '';
    status.classList.remove('warn');
  };
  const report = (text, warning = false) => {
    status.textContent = text;
    status.classList.toggle('warn', warning);
  };
  for (const button of document.querySelectorAll('[data-image-edit]')) {
    button.addEventListener('click', () => {
      const action = button.dataset.imageEdit;
      const scene = action === 'scene-cleanup' ? getScene() : null;
      const file = scene?.file || (!scene && state.garmentFile);
      if (!file && !scene?.image_url) return;
      reset();
      selection = { action, file, scene, body: { ...state.body } };
      document.getElementById('imagePreparationTitle').textContent = labels[action];
      const fitting = action === 'try-on' ? `按 ${state.body.height} cm、${state.body.weight} kg 的白模渲染。` : '';
      document.getElementById('imagePreparationNote').textContent = `${fitting}确认后会调用一次 Seedream。可预览结果，再决定是否用于复刻。`;
      dialog.showModal();
    });
  }
  dialog.addEventListener('close', reset);
  run.addEventListener('click', async () => {
    const selected = selection;
    const controller = new AbortController();
    activeRequest = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]);
    run.disabled = true;
    report('正在处理参考图…');
    try {
      const form = new FormData();
      if (selected.file) form.append('file', selected.file);
      else {
        const original = await fetch(selected.scene.image_url, { signal });
        if (!original.ok) throw new Error('读取原场景图失败，请重新上传。');
        form.append('file', await original.blob(), '场景原图');
      }
      if (selected.action === 'try-on') {
        const neutral = { torsoTilt: 0, hipShift: 0, leftArm: [-0.2, 0], rightArm: [0.2, 0], leftLeg: [-0.08, 0], rightLeg: [0.08, 0], yawOffset: 0 };
        form.append('body', await captureWhiteModel(createWhiteModel(selected.body, neutral), 0), '体型白模.png');
        form.append('height', selected.body.height);
        form.append('weight', selected.body.weight);
      }
      const response = await fetch(`/api/images/prepare/${selected.action}`, { method: 'POST', body: form, signal });
      if (!response.ok || !response.headers.get('Content-Type')?.startsWith('image/jpeg')) {
        throw new Error((await response.json().catch(() => null))?.error || '参考图处理失败。');
      }
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      const name = labels[selected.action] + '.jpg';
      result = new File([blob], name, { type: 'image/jpeg' });
      previewUrl = URL.createObjectURL(result);
      preview.src = download.href = previewUrl;
      download.download = name;
      preview.hidden = use.hidden = download.hidden = false;
      report('参考图已生成。');
    } catch (error) {
      if (!controller.signal.aborted) {
        report(error.name === 'TimeoutError' ? '处理等待超时。请先核对方舟任务和费用。' : error.message, true);
        run.disabled = false;
      }
    } finally {
      if (activeRequest === controller) activeRequest = null;
    }
  });
  use.addEventListener('click', () => {
    if (!result) return;
    if (selection.scene) {
      selectScene({ ...selection.scene, id: 'local-' + crypto.randomUUID(), image_url: null,
        name: '无人空镜 · ' + selection.scene.name, file: result, lighting: '已处理场景图 · 提交时上传' });
    } else {
      document.getElementById('garmentFileInput').value = '';
      state.atlasGarment = null;
      state.garmentFile = result;
      state.customGarmentName = result.name;
      renderGarment();
    }
    dialog.close();
  });
}

function bindEvents() {
  bindImagePreparation();
  const videoFile = document.getElementById('videoFileInput');
  const videoUrl = document.getElementById('videoUrlInput');
  const importButton = document.getElementById('importUrlBtn');
  const importMessage = document.getElementById('videoImportMessage');
  let pendingImport;
  const reportImport = (message, warning = false) => {
    importMessage.textContent = message;
    importMessage.hidden = !message;
    importMessage.classList.toggle('warn', warning);
  };
  const invalidateImport = () => {
    pendingImport?.abort();
    pendingImport = null;
    importButton.disabled = false;
    reportImport('');
  };
  videoUrl.addEventListener('input', invalidateImport);
  videoFile.addEventListener('change', (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    invalidateImport();
    videoUrl.value = '';
    pickVideo({ file }, file.name, '本地文件 · 提交时上传');
  });
  importButton.addEventListener('click', async () => {
    const value = videoUrl.value.trim();
    if (!sharedAddress(value)) {
      const applied = applyVideoAddress(value);
      reportImport(applied ? '' : '请粘贴一条抖音、小红书或快手分享链接，或上传视频。', !applied);
      return;
    }
    const controller = new AbortController();
    pendingImport = controller;
    importButton.disabled = true;
    reportImport('正在解析分享链接…');
    try {
      const result = await api('/api/links/resolve', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: value }), signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      videoFile.value = '';
      videoUrl.value = result.share_url;
      pickVideo({ share_url: result.share_url }, '平台参考视频', '已解析 · 提交时会检查链接有效期', result.url);
      reportImport('已加入参考视频');
    } catch (error) {
      if (!controller.signal.aborted) reportImport(error.message, true);
    } finally {
      if (pendingImport === controller) {
        pendingImport = null;
        importButton.disabled = false;
      }
    }
  });
  document.getElementById('clearVideo').addEventListener('click', () => {
    invalidateImport();
    videoFile.value = '';
    videoUrl.value = '';
    pickVideo(null, '', '');
  });
  for (const id of Object.values(portraitFields)) {
    document.getElementById(id).addEventListener('input', () => {
      const count = Object.values(portraitFields).filter((field) => document.getElementById(field).value.trim()).length;
      document.getElementById('characterAssetCount').textContent = count ? `已填 ${count} 个视角` : '可选';
    });
  }
  const exportButton = document.getElementById('exportPoseVideo');
  const exportStatus = document.getElementById('poseExportStatus');
  const exportPreview = document.getElementById('poseExportPreview');
  const exportDownload = document.getElementById('poseExportDownload');
  let exportedMotion;
  const reportExport = (message, warning = false) => {
    exportStatus.hidden = !message;
    exportStatus.textContent = message;
    exportStatus.classList.toggle('warn', warning);
  };
  exportButton.addEventListener('click', async () => {
    if (state.poseMode !== 'dynamic' || state.poseImages.start || state.poseImages.end) return;
    const start = getPose(state.startPoseId);
    const end = getPose(state.endPoseId);
    exportButton.disabled = true;
    try {
      reportExport('正在绘制动作…');
      const blob = await exportPoseMotion(start.pose, end.pose, { ...state.body }, reportExport);
      const name = `白模动作-${start.name}-${end.name}.mp4`;
      exportedMotion = new File([blob], name, { type: 'video/mp4' });
      if (exportPreview.src.startsWith('blob:')) URL.revokeObjectURL(exportPreview.src);
      exportPreview.src = URL.createObjectURL(exportedMotion);
      exportDownload.href = exportPreview.src;
      exportDownload.download = name;
      document.getElementById('poseExportResult').hidden = false;
      reportExport(`${start.name} → ${end.name} · 3.5 秒`);
    } catch (error) {
      reportExport(error.name === 'TimeoutError' ? '导出超时，请重试。' : error.message, true);
    } finally {
      exportButton.disabled = false;
    }
  });
  document.getElementById('usePoseVideo').addEventListener('click', () => {
    if (!exportedMotion) return;
    invalidateImport();
    videoUrl.value = '';
    videoFile.value = '';
    pickVideo({ file: exportedMotion }, exportedMotion.name, '白模动作 · 提交时上传');
    reportExport('白模 MP4 已设为参考视频。');
  });
  document.getElementById('clearTemplate').addEventListener('click', () => {
    const brief = document.getElementById('creativeBrief');
    if (state.template && brief.value === state.template.camera + '，' + state.template.lighting) brief.value = '';
    useTemplate(null);
  });
  for (const [id, sample] of [['demoAtmosBtn', BENCHMARKS[0]], ['demoTransBtn', BENCHMARKS[4]]]) {
    document.getElementById(id).addEventListener('click', () => useTemplate(sample));
  }
  window.addEventListener('workspace-view', (event) => {
    if (event.detail !== '/') document.getElementById('referencePreview').pause();
  });

  document.getElementById('cycleGarmentBtn').addEventListener('click', () => {
    document.getElementById('garmentFileInput').value = '';
    state.atlasGarment = null;
    state.garmentFile = null;
    state.customGarmentName = '';
    state.garmentIdx = (state.garmentIdx + 1) % GARMENTS.length;
    renderGarment();
  });

  document.getElementById('garmentFileInput').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    state.atlasGarment = null;
    state.garmentFile = f;
    state.customGarmentName = f.name;
    renderGarment();
  });

  document.getElementById('slHeight').addEventListener('input', (e) => {
    state.bodyPresetId = null;
    state.body.height = Number(e.target.value);
    bodyMannequin.setBody(state.body);
    poseMannequin.setBody(state.body);
    renderBodyDrawer();
  });

  document.getElementById('slWeight').addEventListener('input', (e) => {
    state.bodyPresetId = null;
    state.body.weight = Number(e.target.value);
    bodyMannequin.setBody(state.body);
    poseMannequin.setBody(state.body);
    renderBodyDrawer();
  });

  const clearAtlasPortrait = document.getElementById('clearAtlasPortrait');
  document.getElementById('charSelect').addEventListener('change', (e) => selectCharacter(e.target.value));
  clearAtlasPortrait.addEventListener('click', () => {
    selectCharacter(state.charId);
    document.getElementById('charSelect').focus();
  });

  document.getElementById('chkEnableScene').addEventListener('change', (e) => {
    state.sceneEnabled = e.target.checked;
    renderScenes();
    renderPoseAtlas();
  });

  document.getElementById('addSceneFile').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    selectScene({
      id: 'local-' + crypto.randomUUID(),
      name: f.name.replace(/\.[^.]+$/, ''),
      file: f,
      lighting: '本地图片 · 提交时上传',
      gradient: 'linear-gradient(135deg, #2d3748 0%, #718096 100%)',
    });
    e.target.value = '';
  });

  document.querySelectorAll('#poseModeTabs .seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.poseMode = btn.dataset.mode;
      poseMannequin.setMotionMode(state.poseMode === 'dynamic' ? 'dynamic' : 'static');
      if (state.poseMode === 'dynamic') {
        state.isPlaying = true;
        poseMannequin.setDynamicKeyframes(getPose(state.startPoseId).pose, getPose(state.endPoseId).pose);
      } else if (state.poseMode === 'static') {
        poseMannequin.setPose(getPose(state.poseId).pose);
      }
      renderPoseAtlas();
      window.dispatchEvent(new Event('pose-reference-change'));
    });
  });

  const poseImageFile = document.getElementById('poseImageFile');
  const pickPoseImage = document.getElementById('pickPoseImage');
  pickPoseImage.addEventListener('click', () => poseImageFile.click());
  poseImageFile.addEventListener('change', () => {
    const file = poseImageFile.files[0];
    poseImageFile.value = '';
    if (!file) return;
    if (!file.size || file.size > 8 * 1024 * 1024 || !/^image\/(png|jpeg|webp)$/.test(file.type)) {
      const status = document.getElementById('poseImageStatus');
      status.textContent = '请选择不超过 8 MiB 的 PNG、JPEG 或 WebP 图片。';
      status.classList.add('warn');
      return;
    }
    setPoseImage(currentPoseSlot(), { file, title: file.name });
  });

  for (const endpoint of poseEndpoints) {
    const slot = endpoint.dataset.poseEndpoint;
    const target = endpoint.querySelector('.pose-target');
    target.addEventListener('click', () => {
      state.activeSlot = slot;
      renderPoseAtlas();
      window.dispatchEvent(new Event('pose-reference-change'));
    });
    endpoint.querySelector('.pose-clear').addEventListener('click', () => {
      setPoseImage(slot, null);
      target.focus();
    });
  }
  document.getElementById('builtinPosePicker').addEventListener('toggle', renderPoseAtlas);
  document.getElementById('playPauseBtn').addEventListener('click', () => {
    state.isPlaying = !state.isPlaying;
    poseMannequin.setPlaying(state.isPlaying);
    renderPoseAtlas();
  });
  document.getElementById('timelineSlider').addEventListener('input', (e) => {
    state.isPlaying = false;
    poseMannequin.setPlaying(false);
    poseMannequin.setTimelineProgress(Number(e.target.value) / 100);
    renderPoseAtlas();
  });

}

// Init
bodyMannequin.setBody(state.body);
poseMannequin.setBody(state.body);
renderVideo();
renderGarment();
renderBodyDrawer();
renderCharacter();
renderScenes();
renderPoseAtlas();
renderAccessories();
bindEvents();
mountGeneration(generationForm);
