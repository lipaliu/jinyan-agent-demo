function openStorage() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('jinyan-workspace', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('drafts');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error('草稿存储正在被其他页面占用。'));
  });
}

function readDraft(db, key) {
  return new Promise((resolve, reject) => {
    const request = db.transaction('drafts').objectStore('drafts').get(key);
    request.onsuccess = () => resolve(draftRecord(request.result));
    request.onerror = () => reject(request.error);
  });
}

function draftRecord(value) {
  if (value?.token) return value;
  return value ? { token: 'legacy', snapshot: value } : { token: null, snapshot: null };
}

function saveDraft(db, key, expectedToken, snapshot) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction('drafts', 'readwrite');
    const store = tx.objectStore('drafts');
    const request = store.get(key);
    let outcome;
    request.onsuccess = () => {
      const current = draftRecord(request.result);
      if (current.token !== expectedToken) {
        outcome = { conflict: current };
        return;
      }
      const record = { token: crypto.randomUUID(), savedAt: Date.now(), snapshot };
      store.put(record, key);
      outcome = { record };
    };
    tx.oncomplete = () => resolve(outcome);
    tx.onabort = () => reject(tx.error || new Error('无法保存草稿。'));
  });
}

export async function mountDraft(key, { snapshot, restore, status, clear, keep, load }) {
  let db;
  let token = null;
  try {
    db = await openStorage();
    const stored = await readDraft(db, key);
    token = stored.token;
    if (stored.snapshot && restore(stored.snapshot)) {
      status.textContent = '已恢复上次草稿';
    }
  } catch {
    status.textContent = '无法读取本机草稿，请保留原素材。';
  }

  let changed = false;
  let revision = 0;
  let savedRevision = 0;
  let timer;
  let writing = Promise.resolve(true);
  let clearing = false;
  let conflict = null;
  clear.hidden = !status.textContent.startsWith('已恢复');

  function showConflict(record) {
    conflict = record;
    keep.hidden = !record;
    load.hidden = !record;
    clear.hidden = Boolean(record);
    if (record) {
      const time = record.savedAt ? '（' + new Date(record.savedAt).toLocaleTimeString('zh-CN') + '）' : '';
      status.textContent = record.snapshot
        ? '另一标签页已保存草稿' + time + '，请选择保留哪份。'
        : '另一标签页已清除草稿，请选择是否保存本页内容。';
      load.textContent = record.snapshot ? '载入另一页草稿' : '载入空白工作台';
    }
  }

  function flush() {
    clearTimeout(timer);
    if (conflict) return Promise.resolve(false);
    if (!changed) return writing;
    changed = false;
    const version = revision;
    const data = snapshot();
    writing = writing.then(async () => {
      try {
        if (!db) throw new Error('存储不可用');
        if (conflict) return false;
        const result = await saveDraft(db, key, token, data);
        if (result.conflict) {
          showConflict(result.conflict);
          return false;
        }
        token = result.record.token;
        savedRevision = version;
        if (version === revision) status.textContent = '已保存到本机';
        return true;
      } catch {
        status.textContent = '草稿保存失败，离开后可能需要重新选择素材。';
        return false;
      }
    });
    return writing;
  }

  function schedule() {
    if (clearing) return;
    revision += 1;
    if (conflict) return;
    changed = true;
    clear.hidden = false;
    status.textContent = '正在保存草稿…';
    clearTimeout(timer);
    timer = setTimeout(flush, 350);
  }

  window.addEventListener('beforeunload', event => {
    if (!clearing && revision !== savedRevision) {
      event.preventDefault();
      event.returnValue = '';
    }
  });

  document.addEventListener('click', async event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href]');
    if (!link || link.hasAttribute('data-route') || link.target || link.origin !== location.origin || revision === savedRevision) return;
    event.preventDefault();
    let saved = await flush();
    while (changed) saved = await flush();
    if (saved || confirm('本机草稿尚未保存。确定离开此页面？')) {
      savedRevision = revision;
      location.assign(link.href);
    }
  });

  keep.addEventListener('click', () => {
    token = conflict.token;
    showConflict(null);
    schedule();
    void flush();
  });
  load.addEventListener('click', () => {
    clearing = true;
    clearTimeout(timer);
    location.reload();
  });
  clear.addEventListener('click', async () => {
    if (!confirm('清除本机保存的草稿和已选素材？')) return;
    clearing = true;
    clearTimeout(timer);
    changed = false;
    try {
      await writing;
      if (conflict) {
        clearing = false;
        return;
      }
      if (!db) throw new Error('存储不可用');
      const result = await saveDraft(db, key, token, null);
      if (result.conflict) {
        clearing = false;
        showConflict(result.conflict);
        return;
      }
      location.reload();
    } catch {
      clearing = false;
      status.textContent = '草稿清除失败，请重试。';
    }
  });
  return { schedule };
}
