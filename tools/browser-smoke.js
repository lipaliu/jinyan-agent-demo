async (page) => {
  const origin = new URL(page.url()).origin;
  const capture = new URL(page.url()).searchParams.has('capture');
  const reference = await page.request.get(origin + '/_fixture/reference.mp4');
  const errors = [];
  const check = (value, label) => { if (!value) throw new Error(label); };
  const listen = (tab) => tab.on('pageerror', error => errors.push(error.message));
  const status = (tab, text) => tab.getByText(text, {exact: true}).waitFor();
  const ready = (tab) => tab.waitForFunction(() => !document.getElementById('submitBtn').disabled);
  listen(page);
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + '/login');
  await page.getByLabel('账号', {exact: true}).fill('smoke-admin');
  await page.getByLabel('密码', {exact: true}).fill('Local-browser-fixture-123');
  await Promise.all([page.waitForURL(origin + '/'), page.getByRole('button', {name: '登录', exact: true}).click()]);
  await ready(page);
  const button = await page.locator('#submitBtn').boundingBox();
  check(button.y >= 0 && button.y + button.height <= 844, '手机生成按钮被遮挡');
  await page.locator('#submitBtn').click();
  check(await page.evaluate(() => document.activeElement.id) === 'videoPicker', '缺少视频时焦点未定位到选择区');
  check(reference.ok(), '离线验收参考文件不可用');
  await page.locator('#videoFileInput').setInputFiles({
    name: 'reference.mp4', mimeType: 'video/mp4', buffer: await reference.body(),
  });
  await page.locator('#modelSelect').selectOption('seedance-2.5');
  await page.locator('#durationSelect').selectOption('12');
  await page.locator('#resolutionSelect').selectOption('480p');
  await page.locator('#ratioSelect').selectOption('16:9');
  await page.locator('#jobTitle').fill('综合验收 · 横屏');
  await page.locator('#creativeBrief').fill('标签页一草稿');
  await status(page, '已保存到本机');
  if (capture) await page.screenshot({path: 'mobile-creation.png'});

  const other = await page.context().newPage();
  listen(other);
  await other.goto(origin + '/');
  await status(other, '已恢复上次草稿');
  check(await other.locator('#durationSelect').inputValue() === '12', '草稿时长未恢复');
  check(await other.locator('#ratioSelect').inputValue() === '16:9', '草稿画幅未恢复');
  await page.locator('#creativeBrief').fill('标签页一的新版本');
  await status(page, '已保存到本机');
  await other.locator('#creativeBrief').fill('保留标签页二');
  await other.getByRole('button', {name: '保存本页草稿'}).click();
  await status(other, '已保存到本机');

  let receipt;
  await other.route(origin + '/api/jobs', async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    const response = await route.fetch();
    const payload = await response.json();
    check(response.status() === 202, '模拟供应商验收任务未入队 ' + JSON.stringify(payload));
    receipt = payload;
    await route.abort();
  });
  await other.locator('#submitBtn').click();
  await other.getByRole('button', {name: '重查上次提交'}).waitFor();
  check(receipt?.id, '未取得模拟断网的原任务回执');
  await other.close();

  const recovered = await page.context().newPage();
  listen(recovered);
  await recovered.goto(origin + '/');
  let submissions = 0;
  recovered.on('request', request => {
    if (request.url() === origin + '/api/jobs' && request.method() === 'POST') submissions += 1;
  });
  await recovered.getByRole('button', {name: '重查上次提交'}).click();
  await recovered.waitForURL(origin + '/history?job=' + receipt.id);
  await recovered.getByRole('link', {name: '下载 MP4', exact: true}).waitFor({timeout: 25_000});
  check(submissions === 0, '恢复回执时重复发起了 POST');
  const job = await (await recovered.request.get(origin + '/api/jobs/' + receipt.id)).json();
  check(job.state === 'succeeded' && job.duration === 12 && job.resolution === '480p' && job.ratio === '16:9',
    '归档任务规格不匹配 ' + JSON.stringify(job));
  const download = await recovered.request.get(origin + job.download_url);
  check(download.ok() && (await download.body()).length > 1_000, '成片无法下载');
  check(job.result_metadata.width === 854 && job.result_metadata.height === 480, '实际成片尺寸缺失');
  if (capture) await recovered.screenshot({path: 'desktop-delivery.png'});

  await recovered.goto(origin + '/scenes');
  await recovered.getByRole('button', {name: '新建文件夹', exact: true}).click();
  const folder = recovered.locator('#sceneFolderDialog');
  await folder.getByLabel('文件夹名称').fill('验收场景');
  await folder.getByRole('button', {name: '创建', exact: true}).click();
  await recovered.getByRole('button', {name: '管理当前文件夹'}).click();
  await folder.getByLabel('文件夹名称').fill('验收场景改名');
  await folder.getByRole('button', {name: '保存', exact: true}).click();
  await recovered.locator('#sceneBreadcrumb').getByText('验收场景改名').waitFor();
  await recovered.getByRole('button', {name: '管理当前文件夹'}).click();
  await folder.getByRole('button', {name: '归档空文件夹'}).click();
  await recovered.getByRole('button', {name: '已归档文件夹'}).click();
  await folder.getByRole('button', {name: '恢复', exact: true}).click();
  await recovered.locator('#sceneBreadcrumb').getByText('验收场景改名').waitFor();
  await recovered.goto(origin + '/');
  await ready(recovered);
  const garment = await recovered.request.get(origin + '/_fixture/garment.jpg');
  await recovered.locator('#garmentFileInput').setInputFiles({
    name: 'garment.jpg', mimeType: 'image/jpeg', buffer: await garment.body(),
  });
  await recovered.getByRole('button', {name: '生成穿搭平铺图', exact: true}).click();
  await recovered.getByRole('button', {name: '确认生成', exact: true}).click();
  await recovered.getByRole('link', {name: '下载图片', exact: true}).waitFor({timeout: 15_000});
  await recovered.getByRole('button', {name: '关闭', exact: true}).click();
  await recovered.getByRole('button', {name: '生成穿搭平铺图', exact: true}).click();
  await recovered.getByRole('button', {name: '查看上次处理', exact: true}).click();
  await recovered.getByRole('link', {name: '下载图片', exact: true}).waitFor({timeout: 15_000});
  await recovered.goto(origin + '/admin/users');
  await recovered.getByRole('heading', {name: '用户与任务', exact: true}).waitFor();
  await recovered.goto(origin + '/admin/billing');
  await recovered.getByText('导入供应商账单', {exact: true}).click();
  await recovered.getByLabel('复制 CSV 明细（金额单位为分）').fill(
    'provider,task_id,amount_fen,evidence\n' + 'toapis,' + job.task_id + ',12,offline fixture',
  );
  await recovered.getByRole('button', {name: '预览匹配结果', exact: true}).click();
  await recovered.getByText(/第 2 行.*可登记/).waitFor();
  await recovered.getByRole('button', {name: '确认登记全部可匹配明细', exact: true}).click();
  await recovered.getByText('本次新增 1 条凭证。', {exact: true}).waitFor();
  await recovered.getByRole('searchbox', {name: '搜索账号', exact: true}).fill('zz-search-fixture');
  await recovered.locator('select[name="billOwner"] option').filter({hasText: /^zz-search-fixture$/})
    .waitFor({state: 'attached'});
  check(errors.length === 0, errors.join('; '));
  const report = {job: job.id, passed: ['mobile', 'draft-conflict', 'receipt-recovery', 'video-archive',
    'scene-folders', 'image-recovery', 'admin', 'invoice-import', 'account-search']};
  await recovered.evaluate(data => console.log(JSON.stringify(data)), report);
  return report;
}
