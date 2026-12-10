import { api, el } from './generation.js';

export const node = (tag, text, className = '') => el(tag, className, text);
export const count = value => Number(value ?? 0).toLocaleString('zh-CN');
const clock = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
export const timestamp = value => value ? clock.format(value * 1000) : '—';
export const pill = (text, tone = 'neutral') => node('span', text, 'pill pill-' + tone);

export function button(text, tone = '') {
  const control = node('button', text, tone);
  control.type = 'button';
  return control;
}

export function labelled(form, label, name, config = {}) {
  const { options, multiline, ...attributes } = config;
  const wrapper = node('label', label);
  const control = document.createElement(options ? 'select' : multiline ? 'textarea' : 'input');
  for (const [key, value] of Object.entries({ name, ...attributes })) control[key] = value;
  if (options) for (const [key, text] of options) control.add(new Option(text, key));
  wrapper.append(control);
  form.append(wrapper);
  return control;
}

export function table(labels) {
  const wrap = node('div', undefined, 'table-scroll');
  const grid = node('table', undefined, 'admin-table');
  const heading = node('tr');
  for (const label of labels) {
    const cell = node('th', label);
    cell.scope = 'col';
    heading.append(cell);
  }
  grid.createTHead().append(heading);
  const body = grid.createTBody();
  wrap.append(grid);
  return { wrap, body };
}

export function rowCells(body, values) {
  const row = body.insertRow();
  const headings = body.parentElement.tHead.rows[0].cells;
  for (const [index, value] of values.entries()) {
    const cell = row.insertCell();
    if (headings[index]) cell.dataset.label = headings[index].textContent;
    cell.append(value instanceof Node ? value : String(value ?? '—'));
  }
  return row;
}

export function empty(body, columns, text) {
  const cell = body.insertRow().insertCell();
  cell.colSpan = columns;
  cell.className = 'table-message';
  cell.textContent = text;
}

export function statusLine(target, text = '', isError = false) {
  target.textContent = text;
  target.dataset.error = String(isError);
}

export function section(heading, description = '') {
  const panel = node('section', undefined, 'card admin-panel');
  const header = node('div', undefined, 'panel-header');
  const copy = node('div');
  copy.append(node('h2', heading));
  if (description) copy.append(node('p', description));
  header.append(copy);
  panel.append(header);
  return { panel, header };
}

export function metrics(values) {
  const grouping = node('div', undefined, 'metrics-grid');
  for (const [label, value, tone = 'neutral'] of values) {
    const tile = node('div', undefined, 'metric');
    tile.dataset.tone = tone;
    tile.append(node('span', label), node('strong', value));
    grouping.append(tile);
  }
  return grouping;
}

let drawerCount = 0;

export function drawer(host) {
  const dialog = node('dialog', undefined, 'admin-drawer');
  const panel = node('div', undefined, 'drawer-inner');
  const header = node('header', undefined, 'drawer-header');
  const title = node('h2');
  title.id = 'admin-drawer-title-' + ++drawerCount;
  dialog.setAttribute('aria-labelledby', title.id);
  const close = button('关闭', 'quiet');
  close.onclick = () => dialog.close();
  header.append(title, close);
  const content = node('div', undefined, 'drawer-body');
  panel.append(header, content);
  dialog.append(panel);
  host.append(dialog);
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  return { dialog, title, content };
}

export function submitForm(form, submitLabel, save, { cancel } = {}) {
  const actions = node('div', undefined, 'actions form-actions');
  const submit = button(submitLabel, 'primary');
  submit.type = 'submit';
  if (cancel) {
    const close = button('取消');
    close.onclick = cancel;
    actions.append(close);
  }
  actions.append(submit);
  const note = node('p', '', 'message');
  note.role = 'status';
  form.append(actions, note);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    statusLine(note);
    try {
      await save();
    } catch (error) {
      statusLine(note, error.message, true);
    } finally {
      submit.disabled = false;
    }
  });
  return note;
}

export function filteredTable(host, { labels, path, filters, render, summary, initial = {} }) {
  const toolbar = node('form', undefined, 'filter-bar');
  const fields = filters.map(([label, name, options]) => labelled(toolbar, label, name, options));
  for (const field of fields) if (field.name in initial) field.value = initial[field.name];
  const search = button('查询', 'secondary');
  search.type = 'submit';
  const reset = button('重置', 'quiet');
  const actions = node('div', undefined, 'actions filter-actions');
  actions.append(search, reset);
  toolbar.append(actions);

  const { body, wrap } = table(labels);
  const footer = node('div', undefined, 'table-footer');
  const counter = node('p');
  counter.role = 'status';
  const pagination = node('div', undefined, 'actions');
  const pageSize = labelled(pagination, '每页', 'page_size', { options: [['10', '10 条'], ['25', '25 条'], ['50', '50 条']] });
  pageSize.value = '25';
  const previous = button('上一页');
  const next = button('下一页');
  pagination.append(previous, next);
  footer.append(counter, pagination);
  host.append(toolbar, wrap, footer);

  let index = 1;
  let abort;
  let delay;
  async function load(page = index) {
    clearTimeout(delay);
    abort?.abort();
    const request = new AbortController();
    abort = request;
    const params = new URLSearchParams(fields.map(field => [field.name, field.value.trim()]));
    params.set('page', page);
    params.set('page_size', pageSize.value);
    counter.textContent = '正在读取…';
    wrap.setAttribute('aria-busy', 'true');
    previous.disabled = next.disabled = true;
    try {
      const result = await api(path + '?' + params, { signal: request.signal });
      if (request.signal.aborted) return;
      index = result.page;
      const pages = Math.max(1, Math.ceil(result.total / result.page_size));
      if (index > pages) return load(pages);
      summary?.(result);
      body.replaceChildren();
      for (const item of result.items) render(body, item);
      if (!result.items.length) empty(body, labels.length, '没有符合当前条件的记录。');
      counter.textContent = '共 ' + count(result.total) + ' 条 · 第 ' + index + ' / ' + pages + ' 页';
      previous.disabled = index <= 1;
      next.disabled = index >= pages;
    } catch (error) {
      if (request.signal.aborted) return;
      body.replaceChildren();
      empty(body, labels.length, error.message + ' 请重新查询。');
      counter.textContent = '读取失败';
    } finally {
      if (!request.signal.aborted) wrap.removeAttribute('aria-busy');
    }
  }
  toolbar.onsubmit = event => { event.preventDefault(); void load(1); };
  reset.onclick = () => { toolbar.reset(); void load(1); };
  for (const field of fields) {
    if (field.tagName === 'SELECT') field.onchange = () => load(1);
    if (field.type === 'search') field.oninput = () => { clearTimeout(delay); delay = setTimeout(() => load(1), 220); };
  }
  pageSize.onchange = () => load(1);
  previous.onclick = () => load(index - 1);
  next.onclick = () => load(index + 1);
  return { load };
}
