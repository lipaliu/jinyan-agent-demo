// 3D 参数化无头人模 + Pose Atlas 骨骼驱动渲染引擎
// 模拟 Anny (Naver) 人类学体型参数 + Three.js Morph Targets 实时变形 + RuiC-PoseAtlas 姿态驱动

export function computeIsoMeasurements(body) {
  const hM = body.height / 100;
  const bmi = body.weight / (hM * hM);
  const weightFactor = (body.weight - 48) * 0.55;
  const bust = Math.round(78 + body.bust * 16 + weightFactor * 0.65);
  const waist = Math.round(54 + body.waist * 16 + weightFactor * 0.72);
  const hip = Math.round(82 + body.hip * 18 + weightFactor * 0.8);
  const whr = (waist / hip).toFixed(2);
  return {
    bust,
    waist,
    hip,
    whr,
    bmi: bmi.toFixed(1)
  };
}

// 生成 PoseAtlas 卡片用的轻量骨骼缩略图 SVG
export function renderMiniPoseSvg(pose) {
  const tilt = pose.torsoTilt * 22;
  const hipX = 32 + pose.hipShift * 14;
  const neck = { x: 32 + tilt * 0.8, y: 16 };
  const waist = { x: 32 + tilt * 0.25 + pose.hipShift * 4, y: 34 };
  const pelvis = { x: hipX, y: 44 };

  const lSh = { x: neck.x - 10, y: 19 };
  const rSh = { x: neck.x + 10, y: 19 };
  const lEl = { x: lSh.x - 4 + pose.leftArm[0] * 12, y: lSh.y + 13 - Math.abs(pose.leftArm[1]) * 4 };
  const lHa = { x: lEl.x - 2 + pose.leftArm[0] * 8, y: lEl.y + 12 - pose.leftArm[1] * 14 };
  const rEl = { x: rSh.x + 4 + pose.rightArm[0] * 11, y: rSh.y + 13 - Math.abs(pose.rightArm[1]) * 5 };
  const rHa = { x: rEl.x + 2 + pose.rightArm[0] * 5, y: rEl.y + 12 - pose.rightArm[1] * 18 };

  const lHip = { x: pelvis.x - 6, y: 45 };
  const rHip = { x: pelvis.x + 6, y: 45 };
  const lKn = { x: lHip.x + pose.leftLeg[0] * 12, y: 60 - pose.leftLeg[1] * 7 };
  const lAn = { x: lKn.x + pose.leftLeg[0] * 6, y: 74 - pose.leftLeg[1] * 5 };
  const rKn = { x: rHip.x + pose.rightLeg[0] * 12, y: 60 - pose.rightLeg[1] * 7 };
  const rAn = { x: rKn.x + pose.rightLeg[0] * 6, y: 74 - pose.rightLeg[1] * 5 };

  const line = (a, b, c = '#7cc4fa') =>
    `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" stroke="${c}" stroke-width="2.2" stroke-linecap="round"/>`;
  const dot = (p, r = 2.1, c = '#d4af7a') =>
    `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${r}" fill="${c}"/>`;

  return `
    <svg viewBox="0 0 64 80" width="44" height="56" aria-hidden="true">
      <circle cx="${neck.x.toFixed(1)}" cy="8.5" r="4.5" fill="rgba(255,255,255,0.16)" stroke="rgba(255,255,255,0.4)" stroke-width="1"/>
      ${line(lSh, rSh, '#d4af7a')}
      ${line(neck, waist, '#d4af7a')}
      ${line(waist, pelvis, '#d4af7a')}
      ${line(lHip, rHip, '#d4af7a')}
      ${line(lSh, lEl)}${line(lEl, lHa)}
      ${line(rSh, rEl)}${line(rEl, rHa)}
      ${line(lHip, lKn)}${line(lKn, lAn)}
      ${line(rHip, rKn)}${line(rKn, rAn)}
      ${dot(lSh)}${dot(rSh)}${dot(waist)}${dot(lEl, 1.8)}${dot(rEl, 1.8)}${dot(lKn, 1.8)}${dot(rKn, 1.8)}
    </svg>
  `;
}

export class ParametricMannequinRenderer {
  constructor(canvas, onTimelineUpdate = null, { manual = false } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.manual = manual;
    this.visible = false;
    this.frame = null;
    this.settlingFrames = 0;
    this.onTimelineUpdate = onTimelineUpdate;
    this.yaw = -0.25;
    this.targetYaw = -0.25;
    this.dragging = false;
    this.lastX = 0;

    this.mode = 'dressed'; // 'dressed' | 'clay' | 'skeleton'
    this.headless = true;

    // Static vs Dynamic PoseAtlas playback state
    this.motionMode = 'static'; // 'static' | 'dynamic'
    this.isPlaying = false;
    this.playSpeed = 1.0;
    this.timelineT = 0; // 0..1
    this.timelineDir = 1;
    this.lastFrameTime = performance.now();

    this.currentBody = {
      height: 168,
      weight: 49,
      bust: 0.78,
      waist: 0.24,
      hip: 0.80,
      shoulder: 0.48
    };
    this.targetBody = { ...this.currentBody };

    this.currentPose = {
      torsoTilt: 0.08,
      hipShift: 0.14,
      leftArm: [-0.22, 0.35],
      rightArm: [0.32, -0.18],
      leftLeg: [-0.08, 0.05],
      rightLeg: [0.14, -0.06],
      yawOffset: 0.42
    };
    this.targetPose = { ...this.currentPose };
    this.startPose = { ...this.currentPose };
    this.endPose = { ...this.currentPose };

    this.garment = {
      colorPrimary: '#e8eef5',
      colorAccent: '#1c2430',
      name: 'Prada 修身双板雪服'
    };

    if (!manual) {
      this.bindEvents();
      new IntersectionObserver(([entry]) => {
        this.visible = entry.isIntersecting;
        if (this.visible) this.invalidate();
      }).observe(canvas);
      new ResizeObserver(() => this.invalidate()).observe(canvas);
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden) this.invalidate();
      });
    }
  }

  bindEvents() {
    this.canvas.addEventListener('pointerdown', (e) => {
      this.dragging = true;
      this.lastX = e.clientX;
      this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      if (!this.dragging) return;
      const dx = e.clientX - this.lastX;
      this.lastX = e.clientX;
      this.targetYaw += dx * 0.012;
      this.invalidate();
    });
    this.canvas.addEventListener('lostpointercapture', () => {
      this.dragging = false;
    });
  }

  setBody(body) {
    this.targetBody = { ...this.targetBody, ...body };
    this.invalidate();
  }

  clonePose(poseObj) {
    return {
      ...poseObj,
      leftArm: [...poseObj.leftArm],
      rightArm: [...poseObj.rightArm],
      leftLeg: [...poseObj.leftLeg],
      rightLeg: [...poseObj.rightLeg]
    };
  }

  setPose(poseObj) {
    this.targetPose = this.clonePose(poseObj);
    if (this.motionMode === 'static' && !this.dragging) {
      this.targetYaw = poseObj.yawOffset ?? -0.25;
    }
    this.invalidate();
  }

  setMotionMode(mode) {
    this.motionMode = mode;
    if (mode === 'dynamic') {
      this.timelineT = 0;
      this.timelineDir = 1;
      this.isPlaying = true;
    } else {
      this.isPlaying = false;
    }
    this.invalidate();
  }

  setDynamicKeyframes(startPoseObj, endPoseObj) {
    this.startPose = this.clonePose(startPoseObj);
    this.endPose = this.clonePose(endPoseObj);
    this.invalidate();
  }

  setPlaying(playing) {
    this.isPlaying = playing;
    this.invalidate();
  }

  setSpeed(speed) {
    this.playSpeed = speed;
  }

  setTimelineProgress(t) {
    this.timelineT = Math.max(0, Math.min(1, t));
    this.invalidate();
  }

  setGarment(garment) {
    this.garment = garment;
    this.invalidate();
  }

  setMode(mode) {
    this.mode = mode;
    this.invalidate();
  }

  setHeadless(headless) {
    this.headless = headless;
    this.invalidate();
  }

  setCameraPreset(angleRad) {
    this.targetYaw = angleRad;
    this.invalidate();
  }

  lerp(a, b, t) {
    return a + (b - a) * t;
  }

  easeInOutCubic(t) {
    return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  }

  stepInterpolation(now) {
    const dt = Math.min(0.05, (now - this.lastFrameTime) / 1000);
    this.lastFrameTime = now;

    // Advance dynamic timeline when playing
    if (this.motionMode === 'dynamic') {
      if (this.isPlaying) {
        this.timelineT += dt * 0.34 * this.playSpeed * this.timelineDir;
        if (this.timelineT >= 1) {
          this.timelineT = 1;
          this.timelineDir = -1;
        } else if (this.timelineT <= 0) {
          this.timelineT = 0;
          this.timelineDir = 1;
        }
        if (this.onTimelineUpdate) {
          this.onTimelineUpdate(this.timelineT);
        }
      }

      this.targetPose = this.poseAt(this.timelineT);
      if (this.isPlaying) this.targetPose.torsoTilt += Math.sin(now * 0.003) * 0.015;

      if (!this.dragging) {
        this.targetYaw = this.targetPose.yawOffset;
      }
    }

    const t = 0.16;
    this.yaw = this.lerp(this.yaw, this.targetYaw, t);
    for (const k of Object.keys(this.currentBody)) {
      this.currentBody[k] = this.lerp(this.currentBody[k], this.targetBody[k], t);
    }
    this.currentPose.torsoTilt = this.lerp(this.currentPose.torsoTilt, this.targetPose.torsoTilt, t);
    this.currentPose.hipShift = this.lerp(this.currentPose.hipShift, this.targetPose.hipShift, t);
    for (let i = 0; i < 2; i++) {
      this.currentPose.leftArm[i] = this.lerp(this.currentPose.leftArm[i], this.targetPose.leftArm[i], t);
      this.currentPose.rightArm[i] = this.lerp(this.currentPose.rightArm[i], this.targetPose.rightArm[i], t);
      this.currentPose.leftLeg[i] = this.lerp(this.currentPose.leftLeg[i], this.targetPose.leftLeg[i], t);
      this.currentPose.rightLeg[i] = this.lerp(this.currentPose.rightLeg[i], this.targetPose.rightLeg[i], t);
    }
  }

  poseAt(progress) {
    const { startPose: start, endPose: end } = this;
    const t = this.easeInOutCubic(progress);
    const limb = (key) => start[key].map((value, index) => this.lerp(value, end[key][index], t));
    return {
      torsoTilt: this.lerp(start.torsoTilt, end.torsoTilt, t),
      hipShift: this.lerp(start.hipShift, end.hipShift, t),
      leftArm: limb('leftArm'), rightArm: limb('rightArm'),
      leftLeg: limb('leftLeg'), rightLeg: limb('rightLeg'),
      yawOffset: this.lerp(start.yawOffset ?? 0, end.yawOffset ?? 0, t),
    };
  }

  renderExportFrame(progress) {
    this.currentBody = { ...this.targetBody };
    this.currentPose = this.poseAt(progress);
    this.yaw = this.currentPose.yawOffset;
    this.render(true);
  }

  project(x, y, z, cx, cy, scale) {
    const cosY = Math.cos(this.yaw);
    const sinY = Math.sin(this.yaw);
    const rx = x * cosY - z * sinY;
    const rz = x * sinY + z * cosY;
    const persp = 420 / (420 + rz);
    return {
      x: cx + rx * scale * persp,
      y: cy + y * scale * persp,
      z: rz,
      persp
    };
  }

  drawStudioFloor(ctx, w, h, groundY) {
    ctx.save();
    const grad = ctx.createRadialGradient(w / 2, groundY, 8, w / 2, groundY, 130);
    grad.addColorStop(0, 'rgba(212, 175, 122, 0.22)');
    grad.addColorStop(0.55, 'rgba(124, 196, 250, 0.08)');
    grad.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.ellipse(w / 2, groundY, 126, 22, 0, 0, Math.PI * 2);
    ctx.fill();

    // Subtle turntable rings
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.09)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.ellipse(w / 2, groundY, 94, 16, 0, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = 'rgba(212, 175, 122, 0.25)';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.ellipse(w / 2, groundY, 62, 10, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  // Draw a 3D shaded tapered capsule/limb
  drawLimb(ctx, p1, p2, r1, r2, fillStyle, strokeStyle) {
    const dx = p2.x - p1.x;
    const dy = p2.y - p1.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;

    ctx.beginPath();
    ctx.moveTo(p1.x + nx * r1, p1.y + ny * r1);
    ctx.lineTo(p2.x + nx * r2, p2.y + ny * r2);
    ctx.arc(p2.x, p2.y, r2, Math.atan2(ny, nx), Math.atan2(-ny, -nx), false);
    ctx.lineTo(p1.x - nx * r1, p1.y - ny * r1);
    ctx.arc(p1.x, p1.y, r1, Math.atan2(-ny, -nx), Math.atan2(ny, nx), false);
    ctx.closePath();

    ctx.fillStyle = fillStyle;
    ctx.fill();
    if (strokeStyle) {
      ctx.strokeStyle = strokeStyle;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
  }

  render(exportFrame = false) {
    const dpr = exportFrame ? 1 : window.devicePixelRatio || 1;
    const rect = this.canvas.getBoundingClientRect();
    const w = Math.max(80, Math.floor(rect.width || this.canvas.width || 120));
    const h = Math.max(120, Math.floor(rect.height || this.canvas.height || 160));

    if (this.canvas.width !== w * dpr || this.canvas.height !== h * dpr) {
      this.canvas.width = w * dpr;
      this.canvas.height = h * dpr;
    }

    const ctx = this.ctx;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    if (exportFrame) {
      ctx.fillStyle = '#20242c';
      ctx.fillRect(0, 0, w, h);
    }

    const b = this.currentBody;
    const p = this.currentPose;
    const fitScale = Math.min(w / 190, h / 340);
    const heightScale = 0.86 + ((b.height - 150) / 35) * 0.22;
    const weightScale = 0.84 + ((b.weight - 40) / 30) * 0.34;
    const cx = w / 2;
    const cy = h * 0.48;
    const scale = fitScale * heightScale;

    this.drawStudioFloor(ctx, w, h, cy + 158 * scale);

    // Compute anatomical torso cross-sections (y, rx, rz, zOffset, xShift)
    const shoulderW = (24 + b.shoulder * 10) * weightScale;
    const bustW = (21 + b.bust * 9) * weightScale;
    const bustD = (14 + b.bust * 11) * weightScale;
    const waistW = (13 + b.waist * 11) * weightScale;
    const waistD = (10 + b.waist * 8) * weightScale;
    const hipW = (22 + b.hip * 14) * weightScale;
    const hipD = (15 + b.hip * 11) * weightScale;
    const hipShiftX = p.hipShift * 18;
    const tiltX = p.torsoTilt * 20;

    const sections = [
      { y: -116, rx: 6.5 * weightScale, rz: 6.5 * weightScale, ox: tiltX * 0.9, oz: 0, part: 'neck' },
      { y: -102, rx: shoulderW, rz: 12 * weightScale, ox: tiltX * 0.85, oz: 0, part: 'top' },
      { y: -80, rx: bustW, rz: bustD, ox: tiltX * 0.65, oz: 4 + b.bust * 5, part: 'top', label: 'bust' },
      { y: -60, rx: waistW * 1.06, rz: waistD * 1.04, ox: tiltX * 0.45, oz: 1, part: 'top' },
      { y: -42, rx: waistW, rz: waistD, ox: tiltX * 0.2 + hipShiftX * 0.3, oz: 0, part: 'waist', label: 'waist' },
      { y: -20, rx: hipW * 0.94, rz: hipD * 0.92, ox: hipShiftX * 0.85, oz: -2 - b.hip * 2, part: 'bottom' },
      { y: 2, rx: hipW, rz: hipD, ox: hipShiftX, oz: -4 - b.hip * 4, part: 'bottom', label: 'hip' },
      { y: 20, rx: hipW * 0.86, rz: hipD * 0.82, ox: hipShiftX * 0.9, oz: -2, part: 'bottom' }
    ];

    // Palette based on mode
    const isClay = this.mode === 'clay';
    const isSkel = this.mode === 'skeleton';
    const topFill = isClay
      ? '#9aa3b2'
      : isSkel
        ? 'rgba(124, 196, 250, 0.22)'
        : this.garment.colorPrimary;
    const bottomFill = isClay
      ? '#8b95a5'
      : isSkel
        ? 'rgba(212, 175, 122, 0.22)'
        : this.garment.colorAccent;
    const skinFill = isClay
      ? '#a4adbc'
      : isSkel
        ? 'rgba(255,255,255,0.14)'
        : '#d9c6b8';

    // Limb joint 3D coordinates
    const lShoulder = { x: -shoulderW * 0.92 + tiltX * 0.85, y: -98, z: 0 };
    const rShoulder = { x: shoulderW * 0.92 + tiltX * 0.85, y: -98, z: 0 };
    const lElbow = {
      x: lShoulder.x - 14 + p.leftArm[0] * 36,
      y: lShoulder.y + 44 - Math.abs(p.leftArm[1]) * 12,
      z: p.leftArm[1] * 28
    };
    const lHand = {
      x: lElbow.x - 6 + p.leftArm[0] * 24,
      y: lElbow.y + 42 - p.leftArm[1] * 30,
      z: lElbow.z + p.leftArm[1] * 24
    };
    const rElbow = {
      x: rShoulder.x + 14 + p.rightArm[0] * 30,
      y: rShoulder.y + 44 - Math.abs(p.rightArm[1]) * 16,
      z: p.rightArm[1] * 28
    };
    const rHand = {
      x: rElbow.x + 6 + p.rightArm[0] * 14,
      y: rElbow.y + 40 - p.rightArm[1] * 56,
      z: rElbow.z + p.rightArm[1] * 26
    };

    const lHip = { x: -hipW * 0.44 + hipShiftX, y: 12, z: 0 };
    const rHip = { x: hipW * 0.44 + hipShiftX, y: 12, z: 0 };
    const lKnee = {
      x: lHip.x + p.leftLeg[0] * 34,
      y: 82 - p.leftLeg[1] * 22,
      z: p.leftLeg[1] * 42
    };
    const lAnkle = {
      x: lKnee.x + p.leftLeg[0] * 16,
      y: 152 - p.leftLeg[1] * 18,
      z: lKnee.z - p.leftLeg[1] * 14
    };
    const rKnee = {
      x: rHip.x + p.rightLeg[0] * 34,
      y: 82 - p.rightLeg[1] * 22,
      z: p.rightLeg[1] * 42
    };
    const rAnkle = {
      x: rKnee.x + p.rightLeg[0] * 16,
      y: 152 - p.rightLeg[1] * 18,
      z: rKnee.z - p.rightLeg[1] * 14
    };

    // Helper to project a 3D point
    const P = (pt) => this.project(pt.x, pt.y, pt.z, cx, cy, scale);

    // Draw legs first (depth sorted)
    const thighR = (10.5 + b.hip * 4.2) * weightScale * scale;
    const kneeR = (7.2 + b.hip * 1.5) * weightScale * scale;
    const ankleR = 4.8 * weightScale * scale;
    const legStroke = isSkel ? 'rgba(212,175,122,0.55)' : 'rgba(255,255,255,0.12)';

    const legs = [
      { hip: P(lHip), knee: P(lKnee), ankle: P(lAnkle) },
      { hip: P(rHip), knee: P(rKnee), ankle: P(rAnkle) }
    ].sort((a, bLeg) => bLeg.knee.z - a.knee.z);

    for (const leg of legs) {
      this.drawLimb(ctx, leg.hip, leg.knee, thighR, kneeR, bottomFill, legStroke);
      this.drawLimb(ctx, leg.knee, leg.ankle, kneeR * 0.95, ankleR, bottomFill, legStroke);
    }

    // Draw back arm if behind torso
    const armR = (6.2 + b.shoulder * 1.6) * weightScale * scale;
    const wristR = 4.0 * weightScale * scale;
    const armStroke = isSkel ? 'rgba(124,196,250,0.55)' : 'rgba(255,255,255,0.12)';
    const arms = [
      { sh: P(lShoulder), el: P(lElbow), ha: P(lHand), side: 'L' },
      { sh: P(rShoulder), el: P(rElbow), ha: P(rHand), side: 'R' }
    ];

    for (const arm of arms) {
      if (arm.el.z > 2) {
        this.drawLimb(ctx, arm.sh, arm.el, armR, armR * 0.82, topFill, armStroke);
        this.drawLimb(ctx, arm.el, arm.ha, armR * 0.8, wristR, skinFill, armStroke);
      }
    }

    // Draw 3D lofted torso rings (quads between consecutive rings)
    const ringSteps = 20;
    const projectedRings = sections.map((sec) => {
      const pts = [];
      for (let i = 0; i < ringSteps; i++) {
        const theta = (i / ringSteps) * Math.PI * 2;
        const x = sec.ox + Math.cos(theta) * sec.rx;
        const z = sec.oz + Math.sin(theta) * sec.rz;
        pts.push(this.project(x, sec.y, z, cx, cy, scale));
      }
      return { sec, pts };
    });

    const quads = [];
    for (let s = 0; s < projectedRings.length - 1; s++) {
      const rA = projectedRings[s];
      const rB = projectedRings[s + 1];
      for (let i = 0; i < ringSteps; i++) {
        const next = (i + 1) % ringSteps;
        const p0 = rA.pts[i];
        const p1 = rA.pts[next];
        const p2 = rB.pts[next];
        const p3 = rB.pts[i];
        const avgZ = (p0.z + p1.z + p2.z + p3.z) / 4;
        const normalX = Math.cos(((i + 0.5) / ringSteps) * Math.PI * 2 + this.yaw);
        quads.push({
          pts: [p0, p1, p2, p3],
          avgZ,
          shade: 0.55 + Math.max(-0.3, Math.min(0.45, -normalX * 0.45)),
          part: rA.sec.part
        });
      }
    }

    quads.sort((a, q) => q.avgZ - a.avgZ);

    for (const q of quads) {
      ctx.beginPath();
      ctx.moveTo(q.pts[0].x, q.pts[0].y);
      ctx.lineTo(q.pts[1].x, q.pts[1].y);
      ctx.lineTo(q.pts[2].x, q.pts[2].y);
      ctx.lineTo(q.pts[3].x, q.pts[3].y);
      ctx.closePath();

      if (isSkel) {
        ctx.fillStyle = q.part === 'bottom' ? 'rgba(212,175,122,0.18)' : 'rgba(124,196,250,0.18)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(255,255,255,0.14)';
        ctx.lineWidth = 0.6;
        ctx.stroke();
      } else {
        const baseColor = q.part === 'neck' ? skinFill : q.part === 'bottom' ? bottomFill : topFill;
        ctx.fillStyle = baseColor;
        ctx.fill();
        // Studio directional shading overlay
        const alpha = q.shade < 0.55 ? (0.55 - q.shade) * 0.65 : (q.shade - 0.55) * 0.42;
        ctx.fillStyle = q.shade < 0.55 ? `rgba(0,0,0,${alpha})` : `rgba(255,255,255,${alpha})`;
        ctx.fill();
      }
    }

    // Draw front arm(s)
    for (const arm of arms) {
      if (arm.el.z <= 2) {
        this.drawLimb(ctx, arm.sh, arm.el, armR, armR * 0.82, topFill, armStroke);
        this.drawLimb(ctx, arm.el, arm.ha, armR * 0.8, wristR, skinFill, armStroke);
      }
    }

    // Neck cap (headless mannequin cut) OR subtle faceless sphere when headless=false
    const neckCenter = P({ x: tiltX * 0.9, y: -116, z: 0 });
    if (this.headless) {
      ctx.beginPath();
      ctx.ellipse(neckCenter.x, neckCenter.y, 7.5 * weightScale * scale, 3.2 * scale, 0, 0, Math.PI * 2);
      ctx.fillStyle = '#8e789f';
      ctx.fill();
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 1;
      ctx.stroke();
    } else {
      const headCenter = P({ x: tiltX * 0.95, y: -134, z: 0 });
      ctx.beginPath();
      ctx.ellipse(headCenter.x, headCenter.y, 12 * scale, 15.5 * scale, 0, 0, Math.PI * 2);
      ctx.fillStyle = isSkel ? 'rgba(255,255,255,0.18)' : '#aeb6c4';
      ctx.fill();
      ctx.strokeStyle = 'rgba(255,255,255,0.28)';
      ctx.stroke();
    }

    // Skeleton + ISO Measurement Rings overlay
    if (isSkel) {
      const joints = [
        P({ x: tiltX * 0.9, y: -102, z: 0 }),
        P({ x: tiltX * 0.25 + hipShiftX * 0.3, y: -42, z: 0 }),
        P({ x: hipShiftX, y: 8, z: 0 }),
        P(lShoulder), P(lElbow), P(lHand),
        P(rShoulder), P(rElbow), P(rHand),
        P(lHip), P(lKnee), P(lAnkle),
        P(rHip), P(rKnee), P(rAnkle)
      ];
      const bones = [
        [0, 1], [1, 2],
        [0, 3], [3, 4], [4, 5],
        [0, 6], [6, 7], [7, 8],
        [2, 9], [9, 10], [10, 11],
        [2, 12], [12, 13], [13, 14]
      ];
      ctx.strokeStyle = '#7cc4fa';
      ctx.lineWidth = 2;
      for (const [a, bIdx] of bones) {
        ctx.beginPath();
        ctx.moveTo(joints[a].x, joints[a].y);
        ctx.lineTo(joints[bIdx].x, joints[bIdx].y);
        ctx.stroke();
      }
      for (const j of joints) {
        ctx.beginPath();
        ctx.arc(j.x, j.y, 3.5, 0, Math.PI * 2);
        ctx.fillStyle = '#d4af7a';
        ctx.fill();
      }

      // Highlight Bust / Waist / Hip rings
      const iso = computeIsoMeasurements(b);
      const ringLabels = [
        { idx: 2, text: `胸围 ${iso.bust}cm`, color: '#7cc4fa' },
        { idx: 4, text: `腰围 ${iso.waist}cm`, color: '#d4af7a' },
        { idx: 6, text: `臀围 ${iso.hip}cm`, color: '#4ade80' }
      ];
      for (const rl of ringLabels) {
        const ring = projectedRings[rl.idx].pts;
        ctx.beginPath();
        ctx.moveTo(ring[0].x, ring[0].y);
        for (let i = 1; i < ring.length; i++) ctx.lineTo(ring[i].x, ring[i].y);
        ctx.closePath();
        ctx.strokeStyle = rl.color;
        ctx.lineWidth = 1.6;
        ctx.stroke();

        const rightMost = ring.reduce((m, pt) => (pt.x > m.x ? pt : m), ring[0]);
        ctx.font = '600 10px -apple-system, sans-serif';
        ctx.fillStyle = rl.color;
        ctx.fillText(rl.text, rightMost.x + 8, rightMost.y + 3);
      }
    }

    // Bottom drag hint (only when wide enough)
    if (!exportFrame && w >= 165) {
      ctx.font = '10px -apple-system, sans-serif';
      ctx.fillStyle = 'rgba(81, 67, 94, 0.55)';
      ctx.fillText('拖拽 360° 旋转预览', 12, h - 10);
    }

    ctx.restore();
  }

  invalidate() {
    if (this.manual) return;
    this.settlingFrames = 36;
    if (!this.visible || document.hidden || this.frame !== null) return;
    this.lastFrameTime = performance.now();
    const tick = (now) => {
      this.frame = null;
      if (!this.visible || document.hidden) return;
      this.stepInterpolation(now);
      this.render();
      this.settlingFrames = Math.max(0, this.settlingFrames - 1);
      if (this.settlingFrames || (this.motionMode === 'dynamic' && this.isPlaying)) {
        this.frame = requestAnimationFrame(tick);
      }
    };
    this.frame = requestAnimationFrame(tick);
  }
}
