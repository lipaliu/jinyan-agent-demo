// 金颜 Agent — 业务预设数据与开源技术栈映射
// 数据全部基于《滑雪账号搭建与AI工作流优化》逐字稿与白板 5 步工作流整理

export const OPEN_SOURCE_STACK = [
  {
    stage: '② 身材建模（参数化人体）',
    name: 'Anny (Naver Labs Europe)',
    platform: 'GitHub / Hugging Face',
    repo: 'naver/anny',
    url: 'https://github.com/naver/anny',
    license: 'Apache-2.0 / MakeHuman CC0',
    why: '基于 MakeHuman 人类学数据，原生支持身高、体重、身型比例等直观语义滑块（替代难调的 SMPL PCA 参数），可结合 datar-psa/clad-body 计算 ISO 8559-1 精准腰臀比。',
    tag: '推荐主引擎'
  },
  {
    stage: '② 浏览器端 3D 实时捏脸/捏身材',
    name: 'BodyApps-Viz / CharacterCreator',
    platform: 'GitHub (Three.js + WebGL)',
    repo: 'OpnTec/bodyapps-viz & kblood/CharacterCreator',
    url: 'https://github.com/OpnTec/bodyapps-viz',
    license: 'MIT / Open Source',
    why: '前端 Three.js Morph Targets 实时滑块驱动 3D 人模变形，支持导出无头 GLB 灰模直接喂给后端试穿管线。',
    tag: '前端交互'
  },
  {
    stage: '② 衣服+无头身材融合 (VTON)',
    name: 'IDM-VTON / CatVTON / FitDiT',
    platform: 'Hugging Face Spaces & Models',
    repo: 'yisol/IDM-VTON · zhengchong/CatVTON · BoyuanJiang/FitDiT',
    url: 'https://huggingface.co/spaces/yisol/IDM-VTON',
    license: 'Open Weights',
    why: 'IDM-VTON 保留大牌雪服纹理/Logo 最强；CatVTON 仅需 <8GB 显存适合低成本批量日产 50 条；FitDiT (DiT 架构) 处理 S 型身材服装垂坠贴合度最佳。',
    tag: '虚拟试穿'
  },
  {
    stage: '①/② 动作与姿态控制 (Pose Atlas)',
    name: 'PoseAtlas & RuiC-PoseAtlas',
    platform: 'GitHub',
    repo: 'yang0/PoseAtlas · HRuiCcc/RuiC-PoseAtlas',
    url: 'https://github.com/yang0/PoseAtlas',
    license: 'Open Source',
    why: '提供数百套多角度无脸灰模姿态图集与结构化 Pose ID 导演提示词；搭配学术界解耦骨骼与体型的 ATLAS 模型，可在换身材/换衣服时不丢失对标动作神态。',
    tag: '动作骨骼'
  },
  {
    stage: '② 姿态+服装联合生成',
    name: 'Leffa (Attention Flow Fields)',
    platform: 'Hugging Face / GitHub',
    repo: 'franciszzj/Leffa',
    url: 'https://github.com/franciszzj/Leffa',
    license: 'Apache-2.0',
    why: '在注意力层学习流场，将虚拟试穿与姿态迁移统一到一个框架内，直接衔接 Pose Atlas 骨骼参考与无头上身穿搭图。',
    tag: '姿态+试穿'
  }
];

export const BENCHMARKS = [
  {
    id: 'bm-niseko-night',
    shots: ['交代雪夜', '中景慢推', '回眸收尾'],
    title: '二世谷雪夜氛围感·一镜到底',
    platform: '小红书',
    type: 'atmosphere',
    typeLabel: '单人氛围感 · 直通',
    duration: '12s',
    category: '颜值 / 恋爱氛围',
    camera: '中近景慢推 · 胶片颗粒',
    lighting: '冷蓝雪夜 + 便利店暖灯',
    suggestedPose: 'pa-lookback',
    note: '动作舒缓无复杂切镜，最适合批量起号，颗粒感可自然柔化磨皮。',
    gradient: 'linear-gradient(135deg, #162238 0%, #2b3f66 55%, #5b729c 100%)'
  },
  {
    id: 'bm-hemu-ski',
    shots: ['全身入镜', '沿滑行跟拍', '回眸定格'],
    title: '禾木修身双板·回眸微笑',
    platform: '抖音',
    type: 'atmosphere',
    typeLabel: '单人氛围感 · 直通',
    duration: '10s',
    category: '修身雪服 (30%配比)',
    camera: '全身跟拍 · 突出 S 型腰臀线',
    lighting: '雪地日光漫反射',
    suggestedPose: 'pa-skiboard',
    note: '强展示双板修身雪服与高可得性温柔笑容，精准锚定高净值滑雪客资。',
    gradient: 'linear-gradient(135deg, #1d3247 0%, #3d6280 55%, #9ec5df 100%)'
  },
  {
    id: 'bm-sunset-party',
    shots: ['落日逆光', '半身环绕', '举杯收尾'],
    title: '将军山夕阳派对·雪顶举杯',
    platform: '小红书',
    type: 'atmosphere',
    typeLabel: '单人氛围感 · 直通',
    duration: '14s',
    category: '陪滑服务 / 社交造梦',
    camera: '半身环绕 · 逆光发丝',
    lighting: '落日橘金逆光',
    suggestedPose: 'pa-toast',
    note: '将军山最具热度场景，拿啤酒/伏特加自带高级松弛感与“皇帝感”代入。',
    gradient: 'linear-gradient(135deg, #3c1f24 0%, #8f4735 55%, #d99352 100%)'
  },
  {
    id: 'bm-jet-dealer',
    shots: ['客舱近景', '俯拍发牌', '回到人物'],
    title: '私人飞机客舱·管家发牌',
    platform: '抖音',
    type: 'atmosphere',
    typeLabel: '单人氛围感 · 直通',
    duration: '11s',
    category: '跨赛道高净值陪玩',
    camera: '45° 俯拍 · 坐姿近景',
    lighting: '机舱暖黄氛围灯',
    suggestedPose: 'pa-seated',
    note: '微擦边但强绑定高净值服务场景（发牌/管家），比纯跳舞客资精准百倍。',
    gradient: 'linear-gradient(135deg, #27201b 0%, #5e4835 55%, #b59268 100%)'
  },
  {
    id: 'bm-transition-change',
    shots: ['展示第一套', '挥手遮挡', '切到第二套'],
    title: '雪场挥手一秒变装·双套换衣',
    platform: '抖音',
    type: 'transition',
    typeLabel: '转场 / 变装类 · 需拆解',
    duration: '15s',
    category: '高流量变装转场',
    camera: '遮挡转场 · 一镜切装',
    lighting: '室外雪景 → 室内暖光',
    suggestedPose: 'pa-walk',
    note: '⚠️ 白板标注特例：含中途换装转场，不能单次换脸直出，需自动拆分为前后两段独立生成再剪辑衔接。',
    gradient: 'linear-gradient(135deg, #3a1d3d 0%, #6e2d54 55%, #ba5d6f 100%)'
  }
];

export const BODY_PRESETS = [
  {
    id: 'hourglass',
    name: '沙漏 S 型',
    symbol: '⧗',
    desc: '金颜主力推荐 · 丰胸细腰翘臀，穿修身双板雪服最具视觉冲击力',
    height: 168,
    weight: 49,
    bust: 0.78,
    waist: 0.24,
    hip: 0.80,
    shoulder: 0.48
  },
  {
    id: 'pear',
    name: '梨形曲线',
    symbol: '🍐',
    desc: '白板标注预设 · 上身纤细温柔、腰臀比突出，适合紧身雪裤/半身裙',
    height: 165,
    weight: 50,
    bust: 0.48,
    waist: 0.28,
    hip: 0.88,
    shoulder: 0.36
  },
  {
    id: 'slender',
    name: '高挑超模',
    symbol: '✦',
    desc: '大长腿窄骨架，驾驭巴黎世家等宽松大牌单板雪服不显臃肿',
    height: 174,
    weight: 48,
    bust: 0.45,
    waist: 0.26,
    hip: 0.46,
    shoulder: 0.50
  },
  {
    id: 'curvy',
    name: '纯欲微肉',
    symbol: '✿',
    desc: '高可得性柔和曲线，强男性审美偏好，适合夜景氛围与室内场景',
    height: 163,
    weight: 54,
    bust: 0.86,
    waist: 0.42,
    hip: 0.84,
    shoulder: 0.46
  }
];

export const POSE_CATEGORIES = ['全部', '✨ 当前场地推荐', '氛围感', '滑雪雪场', '派对社交', '机舱/室内'];

export const POSE_ATLAS = [
  {
    id: 'pa-lookback',
    code: 'PA-014',
    name: '慵懒微倾回眸',
    category: '氛围感',
    recommendedScenes: ['sc-niseko-lawson', 'sc-niseko-parkhyatt', 'sc-hemu-conrad'],
    source: 'RuiC-PoseAtlas',
    angle: '3/4 侧身',
    prompt: 'three-quarter back view, subtle shoulder twist, gentle S-curve hip tilt, relaxed neck posture, cinematic candid stance',
    pose: {
      torsoTilt: 0.08,
      hipShift: 0.14,
      leftArm: [-0.22, 0.35],
      rightArm: [0.32, -0.18],
      leftLeg: [-0.08, 0.05],
      rightLeg: [0.14, -0.06],
      yawOffset: 0.42
    }
  },
  {
    id: 'pa-skiboard',
    code: 'PA-032',
    name: '扶雪板侧身 S 姿',
    category: '滑雪雪场',
    recommendedScenes: ['sc-hemu-conrad', 'sc-niseko-parkhyatt', 'sc-jiangjunshan'],
    source: 'PoseAtlas 3D',
    angle: '正面微侧',
    prompt: 'standing beside ski board, right hand resting at waist height, accentuated hourglass silhouette, weight shifted on left leg',
    pose: {
      torsoTilt: -0.06,
      hipShift: -0.18,
      leftArm: [-0.36, 0.22],
      rightArm: [0.68, 0.42],
      leftLeg: [-0.05, 0.02],
      rightLeg: [0.22, -0.12],
      yawOffset: -0.22
    }
  },
  {
    id: 'pa-goggles',
    code: 'PA-047',
    name: '抬手轻推雪镜',
    category: '滑雪雪场',
    recommendedScenes: ['sc-hemu-conrad', 'sc-niseko-parkhyatt', 'sc-niseko-lawson'],
    source: 'PoseAtlas 3D',
    angle: '正面半身',
    prompt: 'right hand lifted near brow adjusting ski goggles, left hip subtly popped out, playful approachable snow-resort stance',
    pose: {
      torsoTilt: 0.05,
      hipShift: -0.15,
      leftArm: [-0.42, 0.18],
      rightArm: [0.46, 1.05],
      leftLeg: [-0.10, 0.04],
      rightLeg: [0.16, -0.04],
      yawOffset: -0.10
    }
  },
  {
    id: 'pa-walk',
    code: 'PA-089',
    name: '雪地漫步抓拍',
    category: '氛围感',
    recommendedScenes: ['sc-niseko-lawson', 'sc-hemu-conrad'],
    source: 'RuiC-PoseAtlas',
    angle: '动态正面',
    prompt: 'natural walking stride towards camera, gentle arm swing, coat/suit flowing, effortless street-style motion',
    pose: {
      torsoTilt: 0.04,
      hipShift: 0.08,
      leftArm: [-0.45, 0.28],
      rightArm: [0.42, -0.25],
      leftLeg: [-0.22, 0.18],
      rightLeg: [0.24, -0.16],
      yawOffset: 0.12
    }
  },
  {
    id: 'pa-hands-pocket',
    code: 'PA-096',
    name: '插兜微倾甜笑',
    category: '氛围感',
    recommendedScenes: ['sc-niseko-lawson', 'sc-niseko-parkhyatt', 'sc-hemu-conrad'],
    source: 'RuiC-PoseAtlas',
    angle: '正面全身',
    prompt: 'both hands tucked casually into jacket pockets, shoulders slightly angled, soft weight shift on right leg, warm intimate vibe',
    pose: {
      torsoTilt: -0.04,
      hipShift: 0.12,
      leftArm: [-0.12, 0.36],
      rightArm: [0.12, 0.36],
      leftLeg: [-0.14, 0.08],
      rightLeg: [0.06, 0.0],
      yawOffset: -0.14
    }
  },
  {
    id: 'pa-toast',
    code: 'PA-112',
    name: '夕阳派对举杯',
    category: '派对社交',
    recommendedScenes: ['sc-jiangjunshan', 'sc-niseko-parkhyatt', 'sc-private-jet'],
    source: 'PoseAtlas 3D',
    angle: '半身微仰',
    prompt: 'right forearm raised holding glass near chest level, left hand on hip, playful relaxed posture, sunset backlit angle',
    pose: {
      torsoTilt: -0.05,
      hipShift: 0.15,
      leftArm: [-0.55, 0.65],
      rightArm: [0.82, 0.95],
      leftLeg: [-0.10, 0.04],
      rightLeg: [0.12, -0.04],
      yawOffset: -0.18
    }
  },
  {
    id: 'pa-sway',
    code: 'PA-128',
    name: '微醺轻晃节拍',
    category: '派对社交',
    recommendedScenes: ['sc-jiangjunshan', 'sc-niseko-lawson'],
    source: 'RuiC-PoseAtlas',
    angle: '3/4 动态',
    prompt: 'gentle rhythmic hip sway, both arms relaxed near waist and shoulder, party atmosphere, effortless elegance',
    pose: {
      torsoTilt: 0.11,
      hipShift: -0.20,
      leftArm: [-0.62, 0.45],
      rightArm: [0.52, 0.58],
      leftLeg: [-0.16, 0.10],
      rightLeg: [0.18, -0.08],
      yawOffset: 0.25
    }
  },
  {
    id: 'pa-seated',
    code: 'PA-205',
    name: '机舱坐姿执牌',
    category: '机舱/室内',
    recommendedScenes: ['sc-private-jet', 'sc-niseko-parkhyatt'],
    source: 'RuiC-PoseAtlas',
    angle: '45° 优雅坐姿',
    prompt: 'poised seated posture, subtle forward lean, hands poised in front holding cards, refined luxury hostess presence',
    pose: {
      torsoTilt: 0.10,
      hipShift: 0.04,
      leftArm: [-0.28, 0.72],
      rightArm: [0.28, 0.72],
      leftLeg: [-0.16, 0.42],
      rightLeg: [0.10, 0.48],
      yawOffset: 0.28
    }
  },
  {
    id: 'pa-deal-push',
    code: 'PA-219',
    name: '俯身优雅推牌',
    category: '机舱/室内',
    recommendedScenes: ['sc-private-jet'],
    source: 'PoseAtlas 3D',
    angle: '俯拍近景',
    prompt: 'graceful slight forward lean while sliding card across table with right hand, left hand resting delicately, luxury cabin lighting',
    pose: {
      torsoTilt: 0.14,
      hipShift: -0.06,
      leftArm: [-0.20, 0.55],
      rightArm: [0.58, 0.88],
      leftLeg: [-0.14, 0.40],
      rightLeg: [0.12, 0.44],
      yawOffset: 0.16
    }
  },
  {
    id: 'pa-back-curve',
    code: 'PA-241',
    name: '背影曲线停步',
    category: '滑雪雪场',
    recommendedScenes: ['sc-hemu-conrad', 'sc-niseko-lawson', 'sc-niseko-parkhyatt', 'sc-jiangjunshan'],
    source: 'RuiC-PoseAtlas',
    angle: '背面 3/4',
    prompt: 'full-body back three-quarter view highlighting hourglass ski-suit waist curve, looking softly over right shoulder',
    pose: {
      torsoTilt: 0.06,
      hipShift: 0.20,
      leftArm: [-0.26, 0.12],
      rightArm: [0.24, 0.28],
      leftLeg: [-0.12, 0.06],
      rightLeg: [0.14, -0.08],
      yawOffset: 2.55
    }
  }
];

export const DYNAMIC_MOTION_PRESETS = [
  {
    id: 'dm-walk-lookback',
    name: '雪夜漫步 → 停步回眸',
    tag: '二世谷爆款动势',
    recommendedScenes: ['sc-niseko-lawson', 'sc-hemu-conrad'],
    startPoseId: 'pa-walk',
    endPoseId: 'pa-lookback',
    duration: '6s 循环',
    desc: '自然向前漫步，镜头慢推至停步侧身回眸，最适配冷蓝雪夜恋爱氛围感。'
  },
  {
    id: 'dm-ski-goggles',
    name: '扶雪板 S 姿 → 轻推雪镜',
    tag: '禾木修身雪服',
    recommendedScenes: ['sc-hemu-conrad', 'sc-niseko-parkhyatt'],
    startPoseId: 'pa-skiboard',
    endPoseId: 'pa-goggles',
    duration: '5s 循环',
    desc: '先稳住沙漏曲线首帧，再抬手轻推雪镜露温柔笑容，首帧吸睛率拉满。'
  },
  {
    id: 'dm-party-toast',
    name: '派对微醺轻晃 → 举杯敬镜头',
    tag: '将军山夕阳派对',
    recommendedScenes: ['sc-jiangjunshan'],
    startPoseId: 'pa-sway',
    endPoseId: 'pa-toast',
    duration: '6s 循环',
    desc: '自带社交松弛感与第一视角“皇帝感”代入，适合配落日逆光。'
  },
  {
    id: 'dm-jet-deal',
    name: '机舱优雅坐姿 → 俯身推牌',
    tag: '私人飞机高净值',
    recommendedScenes: ['sc-private-jet'],
    startPoseId: 'pa-seated',
    endPoseId: 'pa-deal-push',
    duration: '5s 循环',
    desc: '从管家持牌起手过渡到俯身推牌动作，强绑定高净值陪玩服务场景。'
  },
  {
    id: 'dm-pocket-back',
    name: '插兜甜笑 → 转身背影曲线',
    tag: '身材展示专用',
    recommendedScenes: ['sc-niseko-lawson', 'sc-niseko-parkhyatt', 'sc-hemu-conrad', 'sc-jiangjunshan'],
    startPoseId: 'pa-hands-pocket',
    endPoseId: 'pa-back-curve',
    duration: '7s 循环',
    desc: '正面高可得性起手，缓慢转身展示修身双板雪服的腰臀比与背影 S 线。'
  }
];

export const GARMENTS = [
  {
    id: 'g-slim-ski',
    name: '修身双板滑雪穿搭组',
    parts: '修身夹克 + 高腰雪裤 + 速干内搭',
    style: '已拆解 3 件搭配图',
    colorPrimary: '#e8eef5',
    colorAccent: '#1c2430',
    source: '上传原图 → 自动拆解搭配图',
    hairOcclusionFixed: true,
    desc: '从原穿搭图自动去除人头、长发遮挡与杂乱背景，拆解为干净的上装/下装平铺搭配图。'
  },
  {
    id: 'g-oversize-snow',
    name: '廓形单板撞色穿搭组',
    parts: '机能滑雪外套 + 黑色修身裤',
    style: '已拆解 2 件搭配图',
    colorPrimary: '#23262e',
    colorAccent: '#d4af7a',
    source: '上传原图 → 自动拆解搭配图',
    hairOcclusionFixed: true,
    desc: '将小红书穿搭截图拆解为独立干净单品图，避免原图动作与头发干扰上身融合。'
  },
  {
    id: 'g-lace-snowpants',
    name: '修身针织内搭 + 白色雪裤',
    parts: '蕾丝修身内搭 + 高腰白色雪裤',
    style: '已拆解 2 件搭配图',
    colorPrimary: '#f6e7e9',
    colorAccent: '#b97a89',
    source: '上传原图 → 自动拆解搭配图',
    hairOcclusionFixed: true,
    desc: '室内/休息区穿搭，自动拆解上下装单品后直接贴合目标 S 型身材。'
  },
  {
    id: 'g-champagne-knit',
    name: '针织修身套裙穿搭组',
    parts: '短款修身针织上衣 + 包臀半身裙',
    style: '已拆解 2 件搭配图',
    colorPrimary: '#d8c3a5',
    colorAccent: '#6b533b',
    source: '上传原图 → 自动拆解搭配图',
    hairOcclusionFixed: true,
    desc: '自动把整套穿搭拆成标准干净搭配图，不限品牌，直接适配酒店/机舱等室内场景。'
  }
];

export const CHARACTERS = [
  {
    id: 'char-jinyan-soft',
    name: '金颜 · 齐刘海温柔纯欲',
    styleTag: '高可得性主力 IP',
    hairLocked: '空气齐刘海 · 柔顺长直发',
    views: ['正面特写', '45° 侧颜', '后脑发际'],
    accent: '#e3b5a4',
    desc: '参考李小璐式柔和网感，低攻击性、高私信率，适配二世谷/禾木男粉主力号。'
  },
  {
    id: 'char-heiress',
    name: '林雾 · 精致白富美千金',
    styleTag: '顶奢客资专供',
    hairLocked: '法式八字刘海 · 低马尾',
    views: ['正面特写', '45° 侧颜', '后脑发际'],
    accent: '#c9b8d9',
    desc: '强调良好家庭背景与同频审美，适配日本柏悦、私人飞机等 10 万+ 客单账号。'
  },
  {
    id: 'char-sweet-ski',
    name: '小满 · 甜美元气陪滑',
    styleTag: '大众高转小号',
    hairLocked: '微卷双麻花 · 滑雪适配',
    views: ['正面特写', '45° 侧颜', '后脑发际'],
    accent: '#9fc5e8',
    desc: '笑容极具感染力，戴雪镜与毛绒帽辨识度极高，适合将军山夕阳派对。'
  }
];

export const ACCESSORIES = [
  { id: 'acc-prada-board', name: 'Prada 碳纤雪板', category: '滑雪大牌', icon: '🎿' },
  { id: 'acc-goggles', name: '镀膜反光雪镜', category: '滑雪配件', icon: '🥽' },
  { id: 'acc-fur-hat', name: '白色毛绒护耳帽', category: '氛围头饰', icon: '🧢' },
  { id: 'acc-mini-bag', name: 'Chanel 链条迷你包', category: '高净值单品', icon: '👜' },
  { id: 'acc-vodka', name: '雪顶派对酒瓶/酒杯', category: '派对道具', icon: '🥂' },
  { id: 'acc-cards', name: '德州/掼蛋发牌器', category: '私人飞机道具', icon: '🃏' }
];

export const INITIAL_SCENES = [
  {
    id: 'sc-niseko-lawson',
    name: '二世谷 · 比罗夫罗森雪夜',
    region: '日本北海道 · ¥30,000/晚级客群',
    angles: '6 个干净空镜角度',
    lighting: '夜景蓝调 + 便利店暖光',
    cleanStatus: '已去路人 · 资产入库',
    gradient: 'linear-gradient(135deg, #0f1b2e 0%, #1e3b5c 52%, #3a608a 100%)'
  },
  {
    id: 'sc-niseko-parkhyatt',
    name: '二世谷 · 柏悦雪景露台',
    region: '日本北海道 · 顶奢酒店',
    angles: '4 个干净空镜角度',
    lighting: '清晨冷白雪光',
    cleanStatus: '已去杂物 · 资产入库',
    gradient: 'linear-gradient(135deg, #1b2838 0%, #4b6584 55%, #b8cadb 100%)'
  },
  {
    id: 'sc-hemu-conrad',
    name: '新疆禾木 · 康莱德雪地木屋',
    region: '新疆天花板 · ¥10,000/晚级',
    angles: '5 个干净空镜角度',
    lighting: '午后晴雪暖阳',
    cleanStatus: '已去路人 · 资产入库',
    gradient: 'linear-gradient(135deg, #2b2623 0%, #695443 50%, #d4c4b0 100%)'
  },
  {
    id: 'sc-jiangjunshan',
    name: '新疆将军山 · 山顶落日派对',
    region: '新疆热点 · 蹦迪社交场',
    angles: '4 个干净空镜角度',
    lighting: '落日粉紫+橘金',
    cleanStatus: '已净场 · 资产入库',
    gradient: 'linear-gradient(135deg, #2d1832 0%, #8c3d4b 52%, #e69d5c 100%)'
  },
  {
    id: 'sc-private-jet',
    name: '湾流 G650 · 私人飞机客舱',
    region: '超高端跨赛道场景',
    angles: '3 个干净空镜角度',
    lighting: '机舱米金柔光',
    cleanStatus: '已净场 · 资产入库',
    gradient: 'linear-gradient(135deg, #1e1915 0%, #524234 52%, #b09371 100%)'
  }
];
