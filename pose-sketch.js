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
