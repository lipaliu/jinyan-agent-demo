import { api, el } from './generation.js';

const labels = { 'flat-lay': '衣服平铺', 'scene-cleanup': '场景去人', 'try-on': '体型试衣' };
const states = { queued: '等待', running: '处理中', succeeded: '已完成', failed: '失败', uncertain: '待核对' };

export function mountImageHistory() {
  const byId = id => document.getElementById(id);
  const panel = byId('imageHistory');
  const more = byId('imageHistoryMore');
  const status = byId('imageHistoryMessage');
  const items = byId('imageHistoryItems');
  let request = 0;
  let cursor = null;

  function render(task) {
    const row = el('article', 'run-item');
    row.append(el('strong', '', labels[task.operation]), el('p', 'field-hint',
      [states[task.state], task.source_name, new Date(task.created_at * 1000).toLocaleString('zh-CN')].filter(Boolean).join(' · ')));
    if (task.error) row.append(el('p', 'field-hint warn', task.error));
    if (task.result_url) {
      const image = el('img', 'history-image');
      image.loading = 'lazy';
      image.alt = labels[task.operation] + '结果';
      image.src = task.result_url;
      const download = el('a', 'link-btn', '下载图片');
      download.href = task.result_url;
      download.download = task.id + '.jpg';
      row.append(image, download);
    }
    return row;
  }

  async function load(reset = true) {
    const sequence = ++request;
    if (reset) {
      cursor = null;
      items.replaceChildren();
    }
    more.disabled = true;
    status.textContent = '正在读取图片任务…';
    try {
      const params = new URLSearchParams({ operation: byId('imageHistoryOperation').value, state: byId('imageHistoryState').value });
      if (cursor) params.set('before', cursor);
      const result = await api('/api/images/history?' + params);
      if (sequence !== request) return;
      items.append(...result.items.map(render));
      status.textContent = items.childElementCount ? '' : '暂无符合条件的图片任务。';
      cursor = result.next_cursor;
      more.hidden = !cursor;
    } catch (error) {
      if (sequence === request) status.textContent = error.message;
    } finally {
      if (sequence === request) more.disabled = false;
    }
  }
  panel.addEventListener('toggle', () => { if (panel.open) void load(); });
  byId('imageHistoryOperation').addEventListener('change', () => void load());
  byId('imageHistoryState').addEventListener('change', () => void load());
  byId('imageHistoryRefresh').onclick = () => void load();
  more.onclick = () => { if (cursor) void load(false); };
}
