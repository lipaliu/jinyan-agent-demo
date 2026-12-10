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
import { renderMiniPoseSvg } from './pose-sketch.js';
import { LazyMannequin, loadMannequin } from './lazy-mannequin.js';
import { api, applyVideoOptions, mountGeneration, readVideoOptions } from './generation.js';
import { bindWhiteModel } from './white-model.js';
import { mountDraft } from './draft.js';
import { historyTextFields, originalImage, snapshotDraft } from './creation-state.js';

const SHARE_HOST = /(^|\.)(douyin\.com|iesdouyin\.com|xiaohongshu\.com|xhslink\.(com|cn)|kuaishou\.com|gifshow\.com)$/i;
const UNSUPPORTED_SHARE_HOST = /(^|\.)(tiktok\.com|bilibili\.com)$/i;
const portraitFields = {
  character: 'characterAssetInput',
  character_side: 'characterSideInput',
  character_three_quarter: 'characterThreeQuarterInput',
};
let generationConfig;
let draft;
let touched = false;
let restoredInvalidModel = false;
const draftChanged = () => { touched = true; draft?.schedule(); };

const state = {
  benchmark: BENCHMARKS[0],
  hasVideo: false,
  videoReference: null,
  previewUrl: null,
  template: null,
  garmentFile: null,
  fittingProfile: null,
  atlasGarment: null,
  garmentIdx: 0,
  customGarmentName: '',
  bodyPresetId: BODY_PRESETS[0].id,
  body: { ...BODY_PRESETS[0] },
  charId: CHARACTERS[0].id,
  atlasPortrait: null,
  historyText: null,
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
const bodyMannequin = new LazyMannequin(
  document.getElementById('miniMannequinCanvas')
);
bodyMannequin.setMode('clay');

const poseMannequin = new LazyMannequin(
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
// Reference video
function renderVideo() {
  const bm = state.benchmark;
  const hasPreview = Boolean(state.previewUrl);
  const picker = document.getElementById('videoPicker');
  picker.hidden = hasPreview;
  picker.classList.toggle('filled', state.hasVideo);
  document.getElementById('replaceVideo').hidden = !hasPreview;
  document.getElementById('videoEmpty').style.display = state.hasVideo ? 'none' : 'block';
  document.getElementById('videoFilled').style.display = state.hasVideo ? 'block' : 'none';
  document.getElementById('videoTitle').textContent = bm.title;
  document.getElementById('videoTypeTag').textContent = bm.type === 'transition' ? '转场变装' : '单人氛围感';
  document.getElementById('videoMeta').textContent = bm.platform;
  document.getElementById('transitionHint').style.display = state.template?.type === 'transition' ? 'block' : 'none';
  document.getElementById('clearVideo').hidden = !state.videoReference;
}

function videoChanged() {
  const validation = document.getElementById('videoValidation');
  validation.hidden = true;
  window.dispatchEvent(new Event('generation-input'));
  draftChanged();
}

// 02 Garment + Compact Body Drawer
function fittingMatchesBody() {
  return state.fittingProfile && bodyInputs.every(({ dataset: { bodyField } }) =>
    state.fittingProfile[bodyField] === state.body[bodyField]);
}

function renderGarmentSource() {
  let source = state.atlasGarment ? '衣装图鉴' : state.garmentFile ? '已选参考图' : '示例描述';
  if (state.fittingProfile) source = fittingMatchesBody() ? '体型试衣图' : '试衣图 · 原体型';
  document.getElementById('garmentSource').textContent = source;
}

function renderGarment() {
  const g = GARMENTS[state.garmentIdx];
  document.getElementById('garmentEditButtons').hidden = !state.garmentFile;
  document.getElementById('garmentTitle').textContent = state.customGarmentName || g.name;
  renderGarmentSource();
  renderAtlasThumb('garmentAtlasThumb', state.atlasGarment);
  const parts = state.garmentFile
    ? ['提交时上传原图']
    : g.parts.split('+').map((s) => s.trim());
  document.getElementById('garmentParts').innerHTML = parts
    .map((p) => `<span class="part-chip">${p}</span>`)
    .join('');
}

const bodyInputs = [...document.querySelectorAll('[data-body-field]')];
const bodyUnits = { height: ' cm', weight: ' kg' };

function bodyProfile() {
  const profile = Object.fromEntries(bodyInputs.map(({ dataset: { bodyField } }) => [bodyField, state.body[bodyField]]));
  if (state.bodyPresetId) profile.preset_id = state.bodyPresetId;
  return profile;
}

function renderBodyDrawer() {
  const preset = BODY_PRESETS.find((p) => p.id === state.bodyPresetId);
  document.getElementById('bodySummaryText').textContent =
    `${preset ? preset.name : '自定义'} · ${state.body.height}cm / ${state.body.weight}kg`;
  for (const input of bodyInputs) {
    const key = input.dataset.bodyField;
    const displayValue = bodyUnits[key] ? state.body[key] : Math.round(state.body[key] * 100);
    if (Number(input.value) !== displayValue) input.value = displayValue;
    document.querySelector(`[data-body-value="${key}"]`).textContent = displayValue + (bodyUnits[key] ?? '');
  }
  for (const button of document.querySelectorAll('#bodyPresetPills [data-preset]')) {
    const active = button.dataset.preset === state.bodyPresetId;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', active);
  }
}

function updateBody() {
    bodyMannequin.setBody(state.body);
    poseMannequin.setBody(state.body);
    renderBodyDrawer();
    if (state.fittingProfile) renderGarmentSource();
}

function bindBodyDrawer() {

  const pills = document.getElementById('bodyPresetPills');
  pills.innerHTML = BODY_PRESETS.map((p) => `
    <button type="button" class="pill-btn" data-preset="${p.id}">
      ${p.name}
    </button>
  `).join('');

  pills.querySelectorAll('[data-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const p = BODY_PRESETS.find((item) => item.id === btn.dataset.preset);
      if (!p) return;
      state.bodyPresetId = p.id;
      state.body = { ...p };
      updateBody();
      draftChanged();
    });
  });
  for (const input of bodyInputs) {
    input.addEventListener('input', () => {
      const key = input.dataset.bodyField;
      state.body[key] = bodyUnits[key] ? input.valueAsNumber : input.valueAsNumber / 100;
      state.bodyPresetId = null;
      updateBody();
      draftChanged();
    });
  }
  updateBody();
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
  const index = state.scenes.findIndex((item) => item.id === scene.id);
  if (index < 0) state.scenes.unshift(scene);
  else state.scenes[index] = scene;
  state.sceneId = scene.id;
  state.sceneEnabled = true;
  document.getElementById('chkEnableScene').checked = true;
  document.getElementById('sceneDetails').open = true;
  renderScenes();
  renderPoseAtlas();
  draftChanged();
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
      swatch.src = scene.thumbnail_url || scene.image_url;
      swatch.loading = 'lazy';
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
  draftChanged();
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
  document.getElementById('poseTargetHint').textContent = '点缩略图预览，再选择起始或结束姿势。';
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
      draftChanged();
    });
  });
}

export function selectCharacter(id) {
  state.atlasPortrait = null;
  state.charId = id;
  document.getElementById('charSelect').value = id;
  renderCharacter();
  draftChanged();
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
    state.fittingProfile = null;
    state.customGarmentName = reference.title;
    document.getElementById('garmentFileInput').value = '';
    renderGarment();
    draftChanged();
    return 'clothingPicker';
  }
  state.atlasPortrait = reference;
  document.getElementById('atlasCharacterDescription').value = Array.from(reference.description).slice(0, 65).join('');
  renderCharacter();
  draftChanged();
  return 'personPicker';
}

export function useSavedPortrait(asset) {
  if (generationConfig?.generation_provider === 'toapis') return false;
  state.atlasPortrait = null;
  document.getElementById('characterAssetInput').value = 'asset://' + asset.asset_id;
  renderCharacter();
  draftChanged();
  return true;
}

export function useTemplate(template) {
  state.template = template;
  document.getElementById('appliedTemplate').hidden = !template;
  document.getElementById('appliedTemplateName').textContent = template ? '已应用模板 · ' + template.title : '';
  document.getElementById('jobTitle').placeholder = template?.title || '默认使用参考视频名';
  if (template) {
    if (template.brief) {
      document.getElementById('creativeBrief').value = template.brief;
      const current = readVideoOptions();
      applyVideoOptions(generationConfig, {
        model: template.model, duration: template.duration,
        resolution: template.resolution || current.resolution, ratio: template.ratio || current.ratio,
      });
      document.getElementById('chkSilent').checked = !template.audio;
      renderVideo();
      draftChanged();
      window.dispatchEvent(new Event('generation-controls'));
      return;
    }
    document.getElementById('creativeBrief').value = template.camera + '，' + template.lighting;
    applyVideoOptions(generationConfig, { ...readVideoOptions(), duration: Number.parseInt(template.duration, 10) });
    state.poseId = template.suggestedPose;
    document.querySelector('#poseModeTabs [data-mode="static"]').click();
  }
  renderVideo();
  draftChanged();
  window.dispatchEvent(new Event('generation-controls'));
}

function selectedVideo() {
  const sourceInput = document.getElementById('videoUrlInput');
  const relay = document.documentElement.dataset.videoProvider === 'toapis';
  const address = sourceInput.value.trim();
  if (address && address !== (state.videoReference?.url || state.videoReference?.asset_id || state.videoReference?.share_url)) {
    if (!applyVideoAddress(address)) throw new Error(relay ? '请输入 ToAPIs 可用的 HTTPS 视频直链，或上传视频。'
      : '请输入 HTTPS 视频直链、方舟素材 ID，或上传视频。');
  }
  return state.videoReference;
}

function generationForm() {
  const video = selectedVideo();
  const garment = GARMENTS[state.garmentIdx];
  const character = CHARACTERS.find((item) => item.id === state.charId) || CHARACTERS[0];
  const relay = document.documentElement.dataset.videoProvider === 'toapis';
  const characterUrl = relay ? document.getElementById('relayCharacterUrl').value.trim() : '';
  const characterGroup = relay ? document.getElementById('relayCharacterGroup').value.trim() : '';
  const characterReferences = relay ? {} : Object.fromEntries(Object.entries(portraitFields)
    .map(([role, id]) => [role, document.getElementById(id).value.trim()]).filter(([, value]) => value));
  if (Object.keys(characterReferences).length && !characterReferences.character) {
    document.getElementById('characterAssets').open = true;
    throw new Error('添加其他视角前，请先填写主要人像素材 ID。');
  }
  const characterDescription = characterReferences.character || (characterUrl && characterGroup) ? '' : state.atlasPortrait
    ? document.getElementById('atlasCharacterDescription').value.trim()
    : character.name + '，' + character.hairLocked;
  if (!characterDescription && !state.historyText?.character && !characterReferences.character && !characterUrl && !characterGroup) {
    throw new Error(relay ? '请补充人物描述或填写已授权的 ToAPIs 人像。' : '请补充人物描述或填写方舟人像素材 ID。');
  }
  const scene = state.sceneEnabled ? getScene() : null;
  const poseImage = state.poseMode !== 'none' ? state.poseImages.start : null;
  const endPoseImage = state.poseMode === 'dynamic' ? state.poseImages.end : null;
  let pose = '';
  let poseGuidance = '';
  if (state.poseMode === 'static' && !poseImage) {
    const opening = getPose(state.poseId);
    pose = opening.name;
    poseGuidance = opening.prompt || '';
  }
  if (state.poseMode === 'dynamic') {
    const start = getPose(state.startPoseId);
    const end = getPose(state.endPoseId);
    pose = poseImage || endPoseImage
      ? [!poseImage && '起始姿势为' + start.name, !endPoseImage && '结束姿势为' + end.name].filter(Boolean).join('，')
      : start.name + '过渡到' + end.name;
    poseGuidance = [!poseImage && start.prompt && '开场 ' + start.prompt,
      !endPoseImage && end.prompt && '结束 ' + end.prompt].filter(Boolean).join('，');
  }
  return {
    spec: {
      title: (document.getElementById('jobTitle').value.trim() || state.template?.title || state.benchmark.title).slice(0, 160),
      brief: document.getElementById('creativeBrief').value.trim(),
      ...readVideoOptions(),
      audio: !document.getElementById('chkSilent').checked,
      grain: document.getElementById('chkGrain').checked,
      lock_hair: document.getElementById('chkLockHair').checked,
      garment: state.garmentFile ? '使用上传图片中的搭配' : garment.parts,
      ...(fittingMatchesBody() && { garment_fitting: true }),
      character: characterDescription,
      scene: scene?.file || scene?.image_url ? '使用上传的场景参考图' : scene ? scene.name + '，' + scene.lighting : '',
      pose,
      ...(poseGuidance && { pose_guidance: poseGuidance.slice(0, 320) }),
      body: bodyProfile(),
      accessories: ACCESSORIES.filter((item) => state.accIds.has(item.id)).map((item) => item.name),
      ...state.historyText,
    },
    video,
    garment: state.garmentFile,
    poseImage,
    endPoseImage,
    scene: scene?.file,
    sceneId: scene?.image_url ? scene.id : null,
    characterReferences,
    characterUrl,
    characterGroup,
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
  videoChanged();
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
    if (!generationConfig?.share_links_ready) return false;
    document.getElementById('videoFileInput').value = '';
    document.getElementById('videoUrlInput').value = shareUrl;
    pickVideo({ share_url: shareUrl }, '平台参考视频', '分享链接 · 提交时解析');
    return true;
  }
  const asset = /^asset:\/\/[a-z0-9][a-z0-9_-]{2,123}$/i.test(value);
  if (asset && document.documentElement.dataset.videoProvider === 'toapis') return false;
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
    asset ? '方舟视频素材' : '视频文件直链', '已选参考 · 提交时读取');
  return true;
}

async function createWhiteModel(body, start, end = start) {
  const { ParametricMannequinRenderer } = await loadMannequin();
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

function bindImagePreparation() {
  const dialog = document.getElementById('imagePreparationDialog');
  const status = document.getElementById('imagePreparationStatus');
  const preview = document.getElementById('imagePreparationPreview');
  const run = document.getElementById('runImagePreparation');
  const resume = document.getElementById('resumeImagePreparation');
  const use = document.getElementById('usePreparedImage');
  const download = document.getElementById('downloadPreparedImage');
  const labels = { 'flat-lay': '穿搭平铺图', 'try-on': '体型试衣图', 'scene-cleanup': '无人空镜' };
  let selection;
  let result;
  let previewUrl;
  let activeRequest;
  let lastJob;
  const reset = () => {
    activeRequest?.abort();
    activeRequest = null;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    result = null;
    lastJob = null;
    preview.removeAttribute('src');
    download.removeAttribute('href');
    preview.hidden = use.hidden = download.hidden = true;
    resume.hidden = true;
    run.disabled = false;
    status.textContent = '';
    status.classList.remove('warn');
  };
  const report = (text, warning = false) => {
    status.textContent = text;
    status.classList.toggle('warn', warning);
  };
  async function waitForImage(job, selected, signal) {
    while (job.state === 'queued' || job.state === 'running') {
      report(job.state === 'queued' ? '已入队，可关闭此窗口，稍后查看处理结果。' : 'Seedream 正在处理参考图…');
      await new Promise(resolve => setTimeout(resolve, 2000));
      signal.throwIfAborted();
      job = await api('/api/images/jobs/' + job.id, { signal });
    }
    if (!job.result_url) throw new Error(job.error || '图片任务没有可用结果。');
    const response = await fetch(job.result_url, { signal });
    if (!response.ok) throw new Error('归档图片暂时无法读取。');
    const blob = await response.blob();
    signal.throwIfAborted();
    const name = labels[selected.action] + '.jpg';
    result = new File([blob], name, { type: 'image/jpeg' });
    selected.resultProfile = job.profile;
    previewUrl = URL.createObjectURL(result);
    preview.src = download.href = previewUrl;
    download.download = name;
    preview.hidden = use.hidden = download.hidden = false;
    report('参考图已生成。');
  }
  for (const button of document.querySelectorAll('[data-image-edit]')) {
    button.addEventListener('click', async () => {
      const action = button.dataset.imageEdit;
      const scene = action === 'scene-cleanup' ? getScene() : null;
      const file = scene?.file || (!scene && state.garmentFile);
      if (!file && !scene?.image_url) return;
      reset();
      selection = { action, file, scene, body: bodyProfile() };
      document.getElementById('imagePreparationTitle').textContent = labels[action];
      const fitting = action === 'try-on' ? `按 ${state.body.height} cm、${state.body.weight} kg 的白模渲染。` : '';
      document.getElementById('imagePreparationNote').textContent = `${fitting}确认后会调用一次 Seedream。可预览结果，再决定是否用于复刻。`;
      dialog.showModal();
      const selected = selection;
      try {
        const data = await api('/api/images/jobs?operation=' + action);
        if (dialog.open && selection === selected && !activeRequest && data.job) {
          lastJob = data.job;
          resume.hidden = false;
          if (['queued', 'running'].includes(lastJob.state)) {
            run.disabled = true;
            report('已有一次处理正在进行，可查看进度。');
          }
        }
      } catch { /* A new request remains available if the recent job cannot be read. */ }
    });
  }
  dialog.addEventListener('close', reset);
  resume.addEventListener('click', async () => {
    if (!lastJob || activeRequest) return;
    const controller = new AbortController();
    activeRequest = controller;
    resume.disabled = true;
    run.disabled = true;
    try {
      await waitForImage(lastJob, selection, AbortSignal.any([controller.signal, AbortSignal.timeout(90000)]));
    } catch (error) {
      if (!controller.signal.aborted) {
        report(error.name === 'TimeoutError' ? '任务仍可在后台处理，请稍后继续查看。' : error.message, true);
        run.disabled = error.name === 'TimeoutError';
      }
    } finally {
      resume.disabled = false;
      if (activeRequest === controller) activeRequest = null;
    }
  });
  run.addEventListener('click', async () => {
    const selected = selection;
    const controller = new AbortController();
    activeRequest = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(90000)]);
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
        form.append('body', await captureWhiteModel(await createWhiteModel(selected.body, neutral), 0), '体型白模.png');
        form.append('profile', JSON.stringify(selected.body));
      }
      form.append('request_id', selected.requestId ||= crypto.randomUUID());
      lastJob = await api(`/api/images/prepare/${selected.action}?async=1`, { method: 'POST', body: form, signal });
      resume.hidden = false;
      await waitForImage(lastJob, selected, signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        report(signal.aborted ? '处理等待超时，可稍后继续查看同一任务。' : error.message, true);
        run.disabled = Boolean(lastJob) && signal.aborted;
        if (lastJob && !signal.aborted) selected.requestId = null;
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
      state.fittingProfile = selection.action === 'try-on' ? selection.resultProfile || selection.body : null;
      state.customGarmentName = result.name;
      renderGarment();
      draftChanged();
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
  const videoPreview = document.getElementById('referencePreview');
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
  function watchingSharePreview() {
    return state.videoReference?.share_url && state.previewUrl &&
      videoPreview.currentSrc === new URL(state.previewUrl, location.href).href;
  }
  videoPreview.addEventListener('loadedmetadata', () => {
    if (watchingSharePreview()) reportImport('链接已解析，已读取预览信息。提交时会再次检查链接。');
  });
  videoPreview.addEventListener('error', () => {
    if (watchingSharePreview()) reportImport('已解析到视频，浏览器无法预览。可重新解析，或改用本地文件。', true);
  });
  videoUrl.addEventListener('input', () => {
    invalidateImport();
    videoChanged();
  });
  document.getElementById('videoPicker').addEventListener('keydown', event => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    videoFile.click();
  });
  document.getElementById('replaceVideo').addEventListener('click', () => videoFile.click());
  videoFile.addEventListener('change', (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    invalidateImport();
    videoUrl.value = '';
    pickVideo({ file }, file.name, '本地文件 · 提交时上传');
  });
  importButton.addEventListener('click', async () => {
    const value = videoUrl.value.trim();
    const relay = generationConfig?.generation_provider === 'toapis';
    if (sharedAddress(value) && !generationConfig?.share_links_ready) {
      reportImport('分享链接解析暂不可用，请上传视频或使用 HTTPS 视频文件直链。', true);
      return;
    }
    if (!sharedAddress(value)) {
      const applied = applyVideoAddress(value);
      reportImport(applied ? '' : relay ? '请输入 HTTPS 视频文件直链，或上传视频。'
        : '请输入 HTTPS 视频文件直链、方舟素材 ID，或上传视频。', !applied);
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
  bindWhiteModel(() => ({ video: selectedVideo(), title: state.benchmark.title }), (job) => {
    invalidateImport();
    videoUrl.value = '';
    videoFile.value = '';
    pickVideo({ white_job_id: job.id }, job.title, 'RunningHub 白模 · 已选参考', job.video_url);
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
    state.fittingProfile = null;
    state.customGarmentName = '';
    state.garmentIdx = (state.garmentIdx + 1) % GARMENTS.length;
    renderGarment();
    draftChanged();
  });

  document.getElementById('garmentFileInput').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    state.atlasGarment = null;
    state.garmentFile = f;
    state.fittingProfile = null;
    state.customGarmentName = f.name;
    renderGarment();
    draftChanged();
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
    draftChanged();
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
      draftChanged();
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

const draftControls = ['videoUrlInput', 'jobTitle', 'creativeBrief', 'modelSelect', 'durationSelect',
  'resolutionSelect', 'ratioSelect', 'chkSilent', 'chkGrain', 'chkLockHair', 'atlasCharacterDescription', 'relayCharacterUrl', 'relayCharacterGroup', ...Object.values(portraitFields)];
const draftFields = ['benchmark', 'videoReference', 'template', 'garmentFile', 'fittingProfile', 'atlasGarment',
  'garmentIdx', 'customGarmentName', 'bodyPresetId', 'body', 'charId', 'atlasPortrait', 'sceneEnabled',
  'poseMode', 'poseId', 'startPoseId', 'endPoseId', 'activeSlot', 'historyText'];

function collectDraft() {
  return snapshotDraft(draftControls, draftFields, state, getScene());
}

function showHistoryText() {
  const details = document.getElementById('historyText');
  details.hidden = !state.historyText;
  for (const field of Object.keys(historyTextFields)) details.querySelector('[name="' + field + '"]').value = state.historyText?.[field] || '';
}

async function editOriginal(spec) {
  if (touched && !confirm('将原任务参数载入当前草稿？')) return;
  const ref = spec.references;
  const [garment, sceneFile, start, end] = await Promise.all([
    originalImage(ref.garment, '原穿搭参考'), originalImage(ref.scene, '原场景参考'),
    originalImage(ref.pose, '原起始姿势'), originalImage(ref.pose_end, '原结束姿势'),
  ]);
  const scene = sceneFile ? { id: crypto.randomUUID(), name: sceneFile.name, lighting: '', file: sceneFile } : null;
  const video = ref.video;
  const record = {
    values: {
      videoUrlInput: video.share_url || video.url || video.asset_id || '', jobTitle: spec.title,
      creativeBrief: spec.brief || '', modelSelect: spec.model, durationSelect: String(spec.duration),
      resolutionSelect: spec.resolution || '720p', ratioSelect: spec.ratio || '9:16',
      chkSilent: !spec.audio, chkGrain: spec.grain, chkLockHair: spec.lock_hair,
      relayCharacterUrl: ref.character?.real_avatar_group_id ? ref.character.url : '',
      relayCharacterGroup: ref.character?.real_avatar_group_id || '',
      ...Object.fromEntries(Object.entries(portraitFields).map(([role, id]) => [id, ref[role]?.asset_id || ''])),
    },
    selection: {
      benchmark: { ...BENCHMARKS[0], title: spec.title, platform: '原任务参考' },
      videoReference: video, template: null, garmentFile: garment, fittingProfile: spec.garment_fitting ? spec.body : null,
      atlasGarment: null, customGarmentName: garment?.name || '', charId: CHARACTERS[0].id, atlasPortrait: null,
      body: { ...BODY_PRESETS[0], ...spec.body }, bodyPresetId: spec.body?.preset_id || null,
      sceneEnabled: Boolean(sceneFile), poseMode: end ? 'dynamic' : start ? 'static' : 'none',
      historyText: Object.fromEntries(Object.keys(historyTextFields).map(key => [key, spec[key] || ''])),
    },
    scene,
    poses: { start: start ? { file: start, title: start.name } : null, end: end ? { file: end, title: end.name } : null },
    accessories: ACCESSORIES.filter(item => (spec.accessories || []).includes(item.name)).map(item => item.id),
    preview: video.upload_id ? '/api/assets/' + encodeURIComponent(video.upload_id) + '/content'
      : video.white_job_id ? '/api/jobs/' + encodeURIComponent(video.white_job_id) + '/video' : video.url || null,
  };
  restoreDraft(record, true);
  draftChanged();
  void checkRestoredDraft();
  window.dispatchEvent(new CustomEvent('workspace-navigate', { detail: '/' }));
}

function restoreDraft(record, replace = false) {
  if ((!replace && touched) || !record?.values || !record.selection) return false;
  const { values, selection, scene, poses, preview, accessories } = record;
  restoredInvalidModel = Boolean(values.modelSelect && values.modelSelect !== generationConfig?.default_model
    && !generationConfig?.models.includes(values.modelSelect));
  useTemplate(selection.template || null);
  for (const key of draftFields) if (key in selection) state[key] = selection[key];
  if (scene) {
    if (!state.scenes.some(item => item.id === scene.id)) state.scenes.unshift(scene);
    state.sceneId = scene.id;
  }
  state.accIds = new Set(accessories);
  state.poseImages = { start: null, end: null };
  if (poses?.start) setPoseImage('start', poses.start);
  if (poses?.end) setPoseImage('end', poses.end);
  applyVideoOptions(generationConfig, {
    model: values.modelSelect, duration: values.durationSelect, resolution: values.resolutionSelect, ratio: values.ratioSelect,
  });
  for (const id of draftControls) {
    const field = document.getElementById(id);
    if (!(id in values)) continue;
    if (field.type === 'checkbox') field.checked = Boolean(values[id]);
    else if (field.tagName !== 'SELECT' || [...field.options].some(option => option.value === values[id] && !option.disabled)) field.value = values[id];
  }
  if (state.videoReference) {
    pickVideo(state.videoReference, state.benchmark.title, state.benchmark.platform, preview);
    state.benchmark = selection.benchmark;
  }
  document.getElementById('charSelect').value = state.charId;
  document.getElementById('chkEnableScene').checked = state.sceneEnabled;
  document.querySelector('#poseModeTabs [data-mode="' + state.poseMode + '"]')?.click();
  updateBody();
  renderVideo();
  renderGarment();
  renderCharacter();
  renderScenes();
  renderPoseAtlas();
  renderAccessories();
  showHistoryText();
  return true;
}

async function checkRestoredDraft() {
  const selected = getScene();
  const video = state.videoReference;
  const issues = [];
  function noLongerAvailable(error) {
    return error.status === 403 || error.status === 404;
  }
  if (restoredInvalidModel) issues.push('原模型已停用，已使用当前可用模型。');
  if (video?.asset_id && generationConfig.generation_provider === 'toapis') {
    issues.push('原方舟视频素材与当前渠道不兼容，请重新选视频。');
  }
  if (video?.share_url && !generationConfig.share_links_ready) {
    issues.push('分享链接解析当前未启用，可上传原视频。');
  }
  const checks = [];
  if (selected?.image_url) {
    checks.push(api('/api/scenes/' + encodeURIComponent(selected.id)).catch(error => {
      if (noLongerAvailable(error) && getScene()?.id === selected.id) issues.push('原场景已不可用，请重新选择。');
    }));
  }
  if (video?.white_job_id) {
    checks.push(api('/api/jobs/' + encodeURIComponent(video.white_job_id)).then(job => {
      if (!job.video_url && state.videoReference === video) issues.push('原白模尚无可用成片，请重新选择。');
    }).catch(error => {
      if (noLongerAvailable(error) && state.videoReference === video) issues.push('原白模已不可用，请重新选择。');
    }));
  }
  const refs = {};
  if (video && !video.file) refs.video = video;
  for (const [role, id] of Object.entries(portraitFields)) {
    const asset = document.getElementById(id).value.trim();
    if (asset && generationConfig.generation_provider === 'ark') refs[role] = { asset_id: asset };
  }
  const realUrl = document.getElementById('relayCharacterUrl').value.trim();
  const group = document.getElementById('relayCharacterGroup').value.trim();
  if (realUrl && group && generationConfig.generation_provider === 'toapis') refs.character = { url: realUrl, real_avatar_group_id: group };
  if (Object.keys(refs).length) {
    checks.push(api('/api/references/validate', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: readVideoOptions().model, references: refs }) }).catch(error => {
      if ([400, 403, 404, 409].includes(error.status)) issues.push(error.message);
    }));
  }
  await Promise.all(checks);
  const note = document.getElementById('draftIssues');
  note.hidden = !issues.length;
  note.textContent = issues.join(' ');
}

// Init
renderVideo();
renderGarment();
bindBodyDrawer();
renderCharacter();
renderScenes();
renderPoseAtlas();
renderAccessories();
bindEvents();
document.getElementById('workView').addEventListener('input', event => {
  if (draftControls.includes(event.target.id) || event.target.hasAttribute('data-body-field')) draftChanged();
});
document.getElementById('historyText').addEventListener('input', event => {
  if (event.target.name in historyTextFields && state.historyText) {
    state.historyText[event.target.name] = event.target.value.trim();
    draftChanged();
  }
});
document.getElementById('clearHistoryText').onclick = () => {
  state.historyText = null;
  showHistoryText();
  draftChanged();
};
const submitArea = document.querySelector('.generation-bar');
new ResizeObserver(() => {
  document.documentElement.style.setProperty('--generation-height', submitArea.offsetHeight + 'px');
}).observe(submitArea);
mountGeneration(generationForm, {
  hasVideo: () => Boolean(state.videoReference || document.getElementById('videoUrlInput').value.trim()),
  onConfig: config => { generationConfig = config; },
  editOriginal,
  onReady: async session => {
    draft = await mountDraft(session.user?.id || 'local-demo', {
      snapshot: collectDraft, restore: restoreDraft, status: document.getElementById('draftStatus'),
      clear: document.getElementById('clearDraft'),
      keep: document.getElementById('keepDraft'),
      load: document.getElementById('loadDraft'),
    });
    if (touched && !document.getElementById('draftStatus').textContent.startsWith('已恢复')) draft.schedule();
    if (generationConfig && document.getElementById('draftStatus').textContent.startsWith('已恢复')) {
      void checkRestoredDraft();
    }
  },
});
