export function snapshotDraft(controls, fields, state, scene) {
  return {
    values: Object.fromEntries(controls.map(id => {
      const field = document.getElementById(id);
      return [id, field.type === 'checkbox' ? field.checked : field.value];
    })),
    selection: Object.fromEntries(fields.map(key => [key, state[key]])),
    poses: Object.fromEntries(Object.entries(state.poseImages).map(([key, value]) => {
      if (!value) return [key, null];
      const { previewUrl, ...source } = value;
      return [key, source];
    })),
    scene,
    accessories: [...state.accIds],
    preview: state.videoReference?.white_job_id || state.videoReference?.upload_id ? state.previewUrl : null,
  };
}

export const historyTextFields = { garment: 65, character: 65, scene: 65, pose: 90, pose_guidance: 320 };

export async function originalImage(reference, label) {
  if (!reference?.upload_id) return null;
  const response = await fetch('/api/assets/' + encodeURIComponent(reference.upload_id) + '/content');
  if (!response.ok) throw new Error(label + '已不可用，请在复刻面板重新选择。');
  return new File([await response.blob()], label, { type: response.headers.get('Content-Type').split(';')[0] });
}
