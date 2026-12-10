function openStorage() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('jinyan-workspace', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('drafts');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error('草稿存储正在被其他页面占用。'));
  });
}

function storageAction(db, mode, operation) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction('drafts', mode);
    const request = operation(tx.objectStore('drafts'));
    tx.oncomplete = () => resolve(request.result);
    tx.onabort = tx.onerror = () => reject(tx.error || request.error);
  });
}

export async function mountDraft(key, { snapshot, restore, status, clear }) {
  let db;
  try {
    db = await openStorage();
    const stored = await storageAction(db, 'readonly', store => store.get(key));
    if (stored && restore(stored)) {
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
  clear.hidden = !status.textContent.startsWith('已恢复');

  function flush() {
    clearTimeout(timer);
    if (!changed) return writing;
    changed = false;
    const version = revision;
    const data = snapshot();
    writing = writing.then(async () => {
      try {
        if (!db) throw new Error('存储不可用');
        await storageAction(db, 'readwrite', store => store.put(data, key));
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

  clear.addEventListener('click', async () => {
    if (!confirm('清除本机保存的草稿和已选素材？')) return;
    clearing = true;
    clearTimeout(timer);
    changed = false;
    try {
      await writing;
      if (db) await storageAction(db, 'readwrite', store => store.delete(key));
      location.reload();
    } catch {
      clearing = false;
      status.textContent = '草稿清除失败，请重试。';
    }
  });
  return { schedule };
}
