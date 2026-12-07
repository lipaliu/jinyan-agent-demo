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

const state = {
  benchmark: BENCHMARKS[0],
  hasVideo: true,
  garmentIdx: 0,
  customGarmentName: '',
  bodyPresetId: BODY_PRESETS[0].id,
  body: { ...BODY_PRESETS[0] },
  charId: CHARACTERS[0].id,
  sceneEnabled: false,
  scenes: [...INITIAL_SCENES],
  sceneId: INITIAL_SCENES[0].id,
  poseMode: 'none', // 'none' | 'static' | 'dynamic'
  poseCategory: '全部',
  poseId: POSE_ATLAS[0].id,
  startPoseId: 'pa-walk',
  endPoseId: 'pa-lookback',
  activeSlot: 'start',
  isPlaying: true,
  accIds: new Set(),
  runs: []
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

// 01 Video
function renderVideo() {
  const bm = state.benchmark;
  document.getElementById('videoEmpty').style.display = state.hasVideo ? 'none' : 'block';
  document.getElementById('videoFilled').style.display = state.hasVideo ? 'block' : 'none';
  document.getElementById('videoPicker').classList.toggle('filled', state.hasVideo);
  document.getElementById('videoTitle').textContent = bm.title;
  document.getElementById('videoTypeTag').textContent = bm.type === 'transition' ? '含转场 · 自动拆段' : '单人氛围感';
  document.getElementById('videoMeta').textContent = `${bm.duration} · ${bm.platform}对标`;
  document.getElementById('transitionHint').style.display = bm.type === 'transition' ? 'block' : 'none';
}

// 02 Garment + Compact Body Drawer
function renderGarment() {
  const g = GARMENTS[state.garmentIdx];
  document.getElementById('garmentTitle').textContent = state.customGarmentName || g.name;
  const parts = state.customGarmentName
    ? ['上装单品（已去头去发）', '下装单品（平铺拆解）', '细节纹理保留']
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
    sel.innerHTML = CHARACTERS.map((c) => `<option value="${c.id}">人物库：${c.name}</option>`).join('');
  }
  const c = CHARACTERS.find((item) => item.id === state.charId) || CHARACTERS[0];
  document.getElementById('charTitle').textContent = c.name;
  document.getElementById('charDesc').textContent = c.desc;
}

// Optional 1: Scene Library
function renderScenes() {
  const wrap = document.getElementById('sceneLibraryWrap');
  wrap.style.display = state.sceneEnabled ? 'block' : 'none';
  document.getElementById('sceneStateText').textContent = state.sceneEnabled
    ? `已选：${getScene().name}`
    : '保留原视频场景';

  const grid = document.getElementById('sceneLibraryGrid');
  grid.innerHTML = state.scenes.map((s) => `
    <div class="lib-card ${s.id === state.sceneId ? 'selected' : ''}" data-scene="${s.id}">
      <div class="lib-swatch" style="background:${s.gradient}"></div>
      <strong>${s.name}</strong>
      <small>${s.angles} · ${s.lighting}</small>
    </div>
  `).join('');

  grid.querySelectorAll('[data-scene]').forEach((el) => {
    el.addEventListener('click', () => {
      state.sceneId = el.dataset.scene;
      renderScenes();
      renderPoseAtlas();
    });
  });
}

// Optional 2: PoseAtlas (Non-mandatory, scene-aware recommendations, all selectable)
function renderPoseAtlas() {
  const isNone = state.poseMode === 'none';
  const isDyn = state.poseMode === 'dynamic';

  document.getElementById('posePickerArea').style.display = isNone ? 'none' : 'block';
  document.getElementById('dynamicBar').style.display = isDyn ? 'flex' : 'none';

  document.querySelectorAll('#poseModeTabs .seg-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.mode === state.poseMode);
  });

  const sp = getPose(state.startPoseId);
  const ep = getPose(state.endPoseId);
  const cur = getPose(state.poseId);

  document.getElementById('poseStateText').textContent = isNone
    ? '可选 · 跟随原视频动作'
    : isDyn
      ? `动态：${sp.name} → ${ep.name}`
      : `参考姿：${cur.code} ${cur.name}`;

  document.getElementById('poseSceneHint').textContent = state.sceneEnabled
    ? `结合当前场地「${getScene().name}」标注推荐 · 全部姿势均可任选`
    : '全部姿势均可任选（开启场景设置后可按场地自动标推荐）';

  document.getElementById('slotStartLbl').textContent = `${sp.code} ${sp.name}`;
  document.getElementById('slotEndLbl').textContent = `${ep.code} ${ep.name}`;
  document.getElementById('slotStartBtn').classList.toggle('active', state.activeSlot === 'start');
  document.getElementById('slotEndBtn').classList.toggle('active', state.activeSlot === 'end');
  document.getElementById('playPauseBtn').textContent = state.isPlaying ? '⏸ 暂停' : '▶ 播放';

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
    const isSel = !isDyn && state.poseId === p.id;
    const isStart = isDyn && state.startPoseId === p.id;
    const isEnd = isDyn && state.endPoseId === p.id;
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
      if (state.poseMode === 'dynamic') {
        if (state.activeSlot === 'start') state.startPoseId = id;
        else state.endPoseId = id;
        poseMannequin.setDynamicKeyframes(getPose(state.startPoseId).pose, getPose(state.endPoseId).pose);
      } else {
        state.poseId = id;
        poseMannequin.setPose(getPose(id).pose);
      }
      renderPoseAtlas();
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

// Runs strip
function renderRuns() {
  document.getElementById('runCount').textContent = String(state.runs.length);
  const strip = document.getElementById('runsStrip');
  strip.innerHTML = state.runs.map((r) => `
    <div class="run-item">
      <div>
        <strong>${r.title}</strong>
        <span class="field-hint" style="margin-left:8px;">${r.status}</span>
      </div>
      <div class="run-progress">
        <div class="run-progress-fill" style="width:${r.progress}%"></div>
      </div>
    </div>
  `).join('');
}

function submitGeneration() {
  const g = state.customGarmentName || GARMENTS[state.garmentIdx].name;
  const poseText = state.poseMode === 'none'
    ? '跟随原视频动作'
    : state.poseMode === 'dynamic'
      ? `动态 ${getPose(state.startPoseId).code}→${getPose(state.endPoseId).code}`
      : `参考姿 ${getPose(state.poseId).code}`;
  const sceneText = state.sceneEnabled ? getScene().name : '保留原场景';

  const run = {
    title: `${state.benchmark.title} · ${g} · ${sceneText} (${poseText})`,
    status: '正在拆解搭配图并合衣...',
    progress: 18
  };
  state.runs.unshift(run);
  renderRuns();

  const steps = [
    { p: 52, s: '正在挂载人物三视图与姿态...' },
    { p: 84, s: '正在渲染无声成片...' },
    { p: 100, s: '已完成 · 可下载或对比' }
  ];
  steps.forEach((st, idx) => {
    setTimeout(() => {
      run.progress = st.p;
      run.status = st.s;
      renderRuns();
    }, (idx + 1) * 900);
  });
}

// Bindings
function bindEvents() {
  document.getElementById('videoFileInput').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    state.benchmark = { ...BENCHMARKS[0], title: f.name, platform: '本地视频' };
    state.hasVideo = true;
    renderVideo();
  });

  document.getElementById('importUrlBtn').addEventListener('click', () => {
    const v = document.getElementById('videoUrlInput').value.trim();
    if (!v) return;
    state.benchmark = v.includes('转场') || v.includes('变装') ? BENCHMARKS[4] : BENCHMARKS[0];
    state.hasVideo = true;
    renderVideo();
  });

  document.getElementById('demoAtmosBtn').addEventListener('click', () => {
    state.benchmark = BENCHMARKS[0];
    state.hasVideo = true;
    renderVideo();
  });

  document.getElementById('demoTransBtn').addEventListener('click', () => {
    state.benchmark = BENCHMARKS[4];
    state.hasVideo = true;
    renderVideo();
  });

  document.getElementById('cycleGarmentBtn').addEventListener('click', () => {
    state.customGarmentName = '';
    state.garmentIdx = (state.garmentIdx + 1) % GARMENTS.length;
    renderGarment();
  });

  document.getElementById('garmentFileInput').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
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

  document.getElementById('charSelect').addEventListener('change', (e) => {
    state.charId = e.target.value;
    renderCharacter();
  });

  document.getElementById('chkEnableScene').addEventListener('change', (e) => {
    state.sceneEnabled = e.target.checked;
    renderScenes();
    renderPoseAtlas();
  });

  document.getElementById('addSceneFile').addEventListener('change', (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    const newSc = {
      id: `sc-new-${Date.now()}`,
      name: f.name.replace(/\.[^.]+$/, ''),
      angles: '已去路人入库',
      lighting: '新入库空镜',
      gradient: 'linear-gradient(135deg, #2d3748 0%, #718096 100%)'
    };
    state.scenes.unshift(newSc);
    state.sceneId = newSc.id;
    state.sceneEnabled = true;
    document.getElementById('chkEnableScene').checked = true;
    renderScenes();
    renderPoseAtlas();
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
    });
  });

  document.getElementById('slotStartBtn').addEventListener('click', () => {
    state.activeSlot = 'start';
    renderPoseAtlas();
  });
  document.getElementById('slotEndBtn').addEventListener('click', () => {
    state.activeSlot = 'end';
    renderPoseAtlas();
  });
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

  document.getElementById('submitBtn').addEventListener('click', submitGeneration);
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
