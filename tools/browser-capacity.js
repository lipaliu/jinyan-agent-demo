async (page) => {
  const origin = new URL(page.url()).origin;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('https://video.douyinvod.com/**', route => route.abort());
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  await page.goto(origin + '/');
  await page.locator('#submitBtn:not([disabled])').waitFor();
  await page.locator('#videoUrlInput').fill('https://video.douyinvod.com/jinyan-offline.mp4?fixture=' + Date.now());
  const reply = page.waitForResponse(response => response.url().endsWith('/api/references/check') && response.request().method() === 'POST');
  await page.locator('#checkVideoReference').click();
  const queued = await reply;
  assert(queued.status() === 202, '慢直链未返回排队回执');
  const { id } = await queued.json();
  await page.getByText('已排队，可继续编辑其他参数。', { exact: true }).waitFor();
  await page.locator('#jobTitle').fill('预检期间可编辑');
  const start = Date.now();
  assert((await page.request.get(origin + '/api/health')).ok() && Date.now() - start < 2000, '预检期间健康接口阻塞');
  await page.getByText(/已核验.*h264/).waitFor({ timeout: 15000 });
  assert((await (await page.request.get(origin + '/api/references/check/' + id)).json()).state === 'succeeded',
    '预检结果没有保存');
  await page.goto(origin + '/admin/settings');
  await page.getByRole('heading', { name: '预检与转码队列', exact: true }).waitFor();
  await page.getByRole('row', { name: /^直链预检/ }).waitFor();
  await page.getByRole('row', { name: /^兼容预览转码/ }).waitFor();
  await page.getByText('队列历史趋势', { exact: true }).click();
  await page.getByText(/按 5 分钟 汇总/).waitFor();
  await page.getByRole('combobox', { name: '时间范围', exact: true }).selectOption('7d');
  await page.getByText(/按 1 小时 汇总/).waitFor();
  await page.getByRole('combobox', { name: '处理队列', exact: true }).selectOption('preview');
  await page.getByRole('columnheader', { name: '平均执行（秒）', exact: true }).waitFor();
  await page.getByRole('button', { name: '生成配置', exact: true }).click();
  await page.getByRole('heading', { name: '供应商实测与调度', exact: true }).waitFor();
  const quota = page.getByLabel('兼容预览存储配额（MiB）', { exact: true });
  await quota.fill('64');
  await page.getByLabel('预览每账号软配额（MiB）', { exact: true }).fill('16');
  await page.getByLabel('预检最长等待告警（秒）', { exact: true }).fill('20');
  await page.getByLabel('转码最长执行告警（秒）', { exact: true }).fill('60');
  const saved = page.waitForResponse(response => response.url().endsWith('/api/admin/settings') && response.request().method() === 'PUT');
  await page.getByRole('button', { name: '保存生成配置', exact: true }).click();
  const settings = await (await saved).json();
  assert(settings.preview_cache_mib === 64 && settings.preview_owner_soft_mib === 16, '预览配额没有保存');
  assert(settings.preflight_queue_seconds === 20 && settings.preview_running_seconds === 60, '队列告警配置没有保存');
  await page.getByRole('button', { name: '刷新供应商实测', exact: true }).click();
  const relay = page.locator('details').filter({ has: page.getByText(/^ToAPIs · 生效并发/) });
  await relay.locator('summary').click();
  await relay.getByText('完整时序样本不足 10 单，保留现有策略。', { exact: true }).waitFor();
  await relay.getByText(/失败 0 单 · 超时 0 单/).waitFor();
  await relay.getByRole('heading', { name: '按模型和清晰度拆分的样本', exact: true }).waitFor();
  await relay.getByRole('row').filter({ hasText: 'Seedance 2.5' }).filter({ hasText: '480p' }).waitFor();
  await relay.getByLabel('渠道在途上限').fill('2');
  const limit = page.waitForResponse(response => response.url().endsWith('/api/admin/provider-capacity/toapis')
    && response.request().method() === 'PUT');
  await relay.getByRole('button', { name: '保存ToAPIs策略', exact: true }).click();
  assert((await limit).ok(), '渠道策略没有保存');
  await page.getByText(/^ToAPIs · 生效并发 2 ·/).waitFor();
  assert(!errors.length, errors.join('; '));
  return { passed: ['queued-direct-video', 'responsive-http', 'preview-storage-quota', 'provider-policy-ui',
    'owner-soft-quota-ui', 'background-queue-alert-settings', 'provider-failure-telemetry-ui',
    'queue-history-range', 'model-resolution-capacity-cohorts'] };
}
