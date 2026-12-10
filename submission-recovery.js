const lifetime = 24 * 60 * 60 * 1000;

export function retainSubmission(key, payload) {
  try {
    const storageKey = key + ':' + payload.request_id;
    if (!localStorage.getItem(storageKey)) {
      localStorage.setItem(storageKey, JSON.stringify({ payload, savedAt: Date.now() }));
    }
  } catch { /* The session or the page can still keep the request. */ }
}

export function findSubmission(key) {
  try {
    const keys = Object.keys(localStorage).filter(item => item.startsWith(key + ':'));
    let newest;
    for (const item of keys) {
      const record = JSON.parse(localStorage.getItem(item));
      if (!record?.payload?.request_id || !(Date.now() - record.savedAt < lifetime)) {
        localStorage.removeItem(item);
      } else if (!newest || record.savedAt > newest.savedAt) {
        newest = record;
      }
    }
    return newest?.payload || null;
  } catch {
    return null;
  }
}

export function forgetSubmission(key, requestId) {
  if (!requestId) return;
  try {
    localStorage.removeItem(key + ':' + requestId);
  } catch { /* Storage can be unavailable. */ }
}
