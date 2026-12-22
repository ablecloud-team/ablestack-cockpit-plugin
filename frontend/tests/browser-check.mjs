// Real browser checks with fixture collector responses. No host/VM commands are executed.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { execFileSync } from 'node:child_process';
import { bundleModule } from './helpers/bundle.mjs';

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)));
const captures = process.env.REACT_SCREENSHOTS || '/private/tmp/ablestack-react-screenshots';
await mkdir(captures, { recursive: true });
const preview = await bundleModule("export { getPreviewCubeApiResponse } from './src/services/api/preview.ts';");
const paths = ['/api/v1/cube/deploy/status', '/api/v1/cube/license', '/api/v1/cube/gluecluster/status',
  '/api/v1/cube/scvm/status', '/api/v1/cube/ccvm/status', '/api/v1/cube/infrastructure/status',
  '/api/v1/cube/gfs/resource/status', '/api/v1/cube/gfs/disk/status'];
const catalog = JSON.parse(execFileSync('python3', ['-c', "import sys,json;sys.path.insert(0,'python/react_bridge');from glue_catalog import catalog;print(json.dumps(catalog()))"], { cwd: root }));
const server = createServer(async (request, response) => {
  const filename = path.resolve(root, '.' + new URL(request.url, 'http://localhost').pathname);
  if (!filename.startsWith(root + path.sep)) { response.writeHead(403).end(); return; }
  try {
    const types = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css', '.woff2': 'font/woff2' };
    response.writeHead(200, { 'Content-Type': types[path.extname(filename)] || 'application/octet-stream' });
    response.end(await readFile(filename));
  } catch { response.writeHead(404).end(); }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const assertReadable = async (locator, description) => {
  const contrasts = await locator.evaluateAll((nodes) => nodes.map((node) => {
    const rgba = (value) => (value.match(/[\d.]+/g) || []).map(Number);
    let background = [255, 255, 255];
    const ancestors = [];
    for (let parent = node; parent; parent = parent.parentElement) ancestors.unshift(parent);
    for (const parent of ancestors) {
      const color = rgba(getComputedStyle(parent).backgroundColor);
      const alpha = color[3] ?? 1;
      background = background.map((channel, index) => color[index] * alpha + channel * (1 - alpha));
    }
    const luminance = (color) => color.slice(0, 3).map((value) => {
      const channel = value / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    }).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
    const foreground = luminance(rgba(getComputedStyle(node).color));
    const behind = luminance(background);
    return (Math.max(foreground, behind) + 0.05) / (Math.min(foreground, behind) + 0.05);
  }));
  assert.ok(contrasts.length > 0, description + ': text is present');
  assert.ok(contrasts.every((contrast) => contrast >= 4.5), description + ': contrast ' + contrasts.join(', '));
};
let browser;
const externalCenterOnly = process.argv.includes('--external-cloud-center');
const monitoringOnly = process.argv.includes('--monitoring');

async function checkMonitoringFlows(page, profile) {
  const hasScvm = ['ablestack-hci', 'ablestack-hci-filesystem'].includes(profile.type);
  const healthPath = '/api/v1/cube/cluster/health?option=' + encodeURIComponent(hasScvm ? 'host,scvm,ccvm' : 'host,ccvm');
  const configPath = '/api/v1/cube/ccvm/monitoring/config';
  const overview = page.locator('.ct-deploy-details');
  const summary = overview.locator('summary').filter({hasText: 'ABLESTACK 클러스터 요약'});
  const confirmation = page.getByRole('dialog', {name: '모니터링센터 다시 구성 확인', exact: true});
  const wizard = page.getByRole('dialog', {name: 'Wall 모니터링 구성 마법사', exact: true});
  const deploymentRequests = () => page.evaluate(({healthPath, configPath}) => window.__requests
    .map(item => item.request).filter(request => [healthPath, configPath].includes(request.path)), {healthPath, configPath});
  const openReconfigure = async () => {
    await summary.waitFor();
    if (!await overview.evaluate(node => node.open)) await summary.click();
    await overview.getByRole('button', {name: '관리 도구', exact: true}).click();
    await page.getByRole('menuitem', {name: '모니터링센터 다시 구성', exact: true}).click();
  };

  await openReconfigure();
  await confirmation.getByRole('heading', {name: /기존 모니터링 수집 데이터가 초기화/}).waitFor();
  assert.equal(await wizard.count(), 0);
  await confirmation.getByRole('button', {name: '취소', exact: true}).click();
  await confirmation.waitFor({state: 'hidden'});
  assert.equal(await wizard.count(), 0);
  await openReconfigure();
  await confirmation.getByRole('button', {name: '확인', exact: true}).click();
  await confirmation.waitFor({state: 'hidden'});
  await wizard.waitFor();
  assert.deepEqual(await deploymentRequests(), [], 'accepting the warning opens the wizard without starting deployment');
  await wizard.getByRole('button', {name: 'Close', exact: true}).click();
  await page.getByRole('dialog', {name: 'Wall 모니터링센터 VM 구성 취소', exact: true})
    .getByRole('button', {name: '예', exact: true}).click();
  await wizard.waitFor({state: 'hidden'});

  await page.evaluate(({healthPath, configPath}) => {
    window.__responses['/api/v1/cube/deploy/status'].data.raw.wall_monitoring_status = 'false';
    window.__responses[healthPath] = {code: 200};
    window.__responses[configPath] = {code: 200};
  }, {healthPath, configPath});
  await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
  await overview.locator('.ct-deploy-ribbon__actions--primary')
    .getByRole('button', {name: '모니터링센터 구성', exact: true}).click();
  const next = wizard.getByRole('button', {name: '다음', exact: true});
  await next.click();
  assert.equal(await confirmation.count(), 0, 'initial installation opens the wizard directly');
  await wizard.locator('.pf-v6-c-alert__title').filter({hasText: '모니터링 대상 IP를 자동으로 적용했습니다.'}).waitFor();
  assert.equal(await wizard.locator('#monitoring-ccvm-ip').inputValue(), profile.ccvm.ip);
  await next.click();
  await next.click();
  await wizard.getByRole('button', {name: '구성', exact: true}).click();
  await page.getByRole('dialog', {name: '모니터링센터 대시보드 구성 진행', exact: true})
    .getByRole('button', {name: '실행', exact: true}).click();
  await wizard.getByText('Wall 모니터링센터 구성이 완료되었습니다.', {exact: true}).waitFor();
  const completed = await deploymentRequests();
  assert.deepEqual(completed.map(request => [request.method, request.path]), [['GET', healthPath], ['POST', configPath]]);
  assert.deepEqual(completed[1].body, {
    action: 'configure',
    ccvm: [profile.ccvm.ip],
    cube: profile.hosts.map(host => host.ablecube),
    scvm: hasScvm ? profile.hosts.map(host => host.scvmMngt) : [],
    smtp: {enabled: false},
  });
  const done = wizard.locator('.ct-monitoring-center-wizard__footer')
    .getByRole('button', {name: '완료', exact: true});
  await done.click();
  await done.click();
  await wizard.waitFor({state: 'hidden'});

  if (['ablestack-hci', 'ablestack-vm'].includes(profile.type)) {
    await page.evaluate(() => {
      const status = window.__responses['/api/v1/cube/deploy/status'].data;
      status.raw.wall_monitoring_status = 'true';
      status.cloud_center = {mode: 'external', url: 'https://mold.example.test:18443', registered: true};
      window.__responses['/api/v1/cube/monitoring/shared'] = {code: 200, val: {
        version: 1, name: 'fixture', wall: 'https://mold.example.test:18081', cube: ['10.10.12.1'], scvm: [],
      }};
    });
    await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
    await openReconfigure();
    await page.getByRole('dialog', {name: '모니터링센터 구성', exact: true})
      .getByRole('link', {name: '수집 대상 프로필 다운로드', exact: true}).waitFor();
    assert.equal(await confirmation.count(), 0);
    assert.equal(await wizard.count(), 0);
    assert.deepEqual(await deploymentRequests(), completed, 'shared reconfiguration does not run local Wall deployment');
  }
}

try {
  console.log('Launching Chrome for the local React page');
  browser = await chromium.launch({ headless: true,
    ignoreDefaultArgs: ['--hide-scrollbars'],
    timeout: 20000,
    executablePath: process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
  for (const [product, expectedCards] of [['hci', 4], ['filesystem', 6], ['ablestack-vm', 4], ['standalone', 1], ['scvm', 1]]) {
    const supportsExistingCenter = product === 'hci' || product === 'ablestack-vm';
    if (externalCenterOnly && !supportsExistingCenter) continue;
    if (monitoringOnly && product === 'scvm') continue;
    console.log(product + ': checking dashboard');
    globalThis.window = { location: { search: `?preview=1&product=${product}` } };
    const responses = Object.fromEntries(paths.map((path) => [path, preview.getPreviewCubeApiResponse(path)]));
    responses['/api/v1/cube/_tasks'] = { code: 200, jobs: [] };
    responses['/api/v1/cube/system/context'] = { code: 200, role: product === 'scvm' ? 'scvm' : 'host', hostname: product === 'scvm' ? 'scvm1' : 'ablecube1' };
    responses['/api/v1/cube/glue/catalog'] = { code: 200, services: catalog };
    responses['/api/v1/cube/deploy/jobs'] = { code: 200, jobs: [] };
    responses['/api/v1/cube/deploy/run'] = {code: 202, job_id: 'fixture-scvm-defaults', status: 'queued'};
    responses['/api/v1/version'] = { code: 200, os_version: 'ABLESTACK Europa v4.10.0', kernel_version:'5.14.0-741.24.1',
      mold_version: '4.23.0.0-Mold.Europa.202611251209' };
    responses['/api/v1/cube/system/config'] = { code: 200, val: { bootstrap: { ccvm: 'true', scvm: 'true' }, ui: { scvm_lun_passthrough: false } } };
    for (const suffix of ['/api/v1/cube/nics?action=detail', '/api/v1/cube/disk?action=list', '/api/v1/cube/disk?action=gfs', '/api/v1/cube/cluster/config']) {
      responses[suffix] = preview.getPreviewCubeApiResponse(suffix);
    }
    responses['/api/v1/cube/url?option=storageCenter'] = preview.getPreviewCubeApiResponse('/api/v1/cube/url?option=storageCenter');
    const nicInventory = responses['/api/v1/cube/nics?action=detail'];
    nicInventory.ethernets.find(({DEVICE}) => DEVICE === 'eno2').STATE = 'disconnected';
    nicInventory.bridges.find(({DEVICE}) => DEVICE === 'br-storage').STATE = 'disconnected';
    responses['/api/v1/cube/disk?action=list'] = {code: 200, val: {
      raidcontrollers: [{Slot: '0000:5e:00.0', Class: 'RAID bus controller', Vendor: 'Fixture'}],
      blockdevices: [
        {name: 'sda', kname: 'sda', path: '/dev/disk/by-path/pci-os-disk', type: 'disk', size: '240G', children: [
          {name: 'sda1', path: '/dev/sda1', type: 'part'},
          {name: 'sda2', path: '/dev/sda2', type: 'part', children: [{name: 'system-root', path: '/dev/mapper/system-root', type: 'lvm'}]},
        ]},
        {name: 'sdb', kname: 'sdb', path: '/dev/disk/by-path/pci-data-disk', type: 'disk', size: '900G', vendor: 'ATA', model: 'Fixture SSD'},
        {name: 'nvme0n1', kname: 'nvme0n1', path: '/dev/nvme0n1', type: 'disk', size: '1.8T', model: 'Fixture NVMe'},
        {name: 'orphan-lv', path: '/dev/mapper/orphan-lv', type: 'lvm'},
      ],
    }};
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', (error) => { errors.push(error.message); console.error(product + ' runtime:', error.stack); });
    await page.route('**/base1/cockpit.js', (route) => route.fulfill({ contentType: 'application/javascript', body: `
      window.__responses = ${JSON.stringify(responses)};
      window.__requests = [];
      window.__permission = { allowed: true, callbacks: [], addEventListener(_, fn) { this.callbacks.push(fn); }, removeEventListener() {} };
      window.cockpit = {
        permission() { return window.__permission; }, gettext(text) { return text; },
        spawn(argv, options) {
          if (argv[0] === 'hostname') return Promise.resolve('ablecube1');
          let resolve;
          const process = new Promise((done) => resolve = done);
          process.input = function (payload) {
            const request = JSON.parse(payload);
            if (argv[1]?.endsWith('/capture_report_job.py')) {
              window.__captureReportRequest = request;
              const folder = request.output_directory + '/run-123/';
              resolve(JSON.stringify({report: {
                path: folder + 'fixture-report.pptx', filename: 'fixture-report.pptx', size: 4, partial: true,
                word: {path: folder + 'fixture-report.docx', filename: 'fixture-report.docx', size: 4},
              }}));
              return;
            }
            window.__requests.push({ argv, options, request });
            let response = window.__responses[request.path];
            if (request.path.endsWith('/cancel') && request.method === 'POST') {
              const id = request.path.split('/').at(-2);
              const task = window.__responses['/api/v1/cube/_tasks'].jobs.find(task => task.job_id === id);
              task.status = 'cancelling'; task.message = '작업 중단을 요청했습니다.';
              window.__responses['/api/v1/cube/_tasks/' + id] = {code:200, job:{...task}};
              response = {code:200, job:{...task}};
            }
            if (request.path === '/api/v1/cube/license' && request.body.action === 'register') response = { code: 200, val: 'registered' };
            if (request.path === '/api/v1/cube/gluecluster/update' && request.body.source === 'manual') {
              const status = window.__responses['/api/v1/cube/gluecluster/status'];
              status.ui_maintenance_active = request.body.action === 'set_noout';
              status.maintenance_status = status.ui_maintenance_active;
              response = {code: 200};
            }
            if (window.__ccvmLifecycleFixture && request.path === '/api/v1/cube/ccvm/lifecycle' &&
                ['start', 'stop'].includes(request.body.action)) {
              const running = request.body.action === 'start';
              Object.assign(window.__responses['/api/v1/cube/infrastructure/status'].val, {
                health: running ? 'ok' : 'warn', resource_started: running,
                ccvm_role: running ? 'Started' : 'Stopped', ccvm_running_node: running ? 'ablecube1' : '',
              });
              response = {code: 200};
            }
            if (request.path === '/api/v1/cube/system/config' && request.method === 'POST') response = { code: 200 };
            if (window.__externalCenterFixture && request.path === '/api/v1/cube/cloud-center/config') {
              const status = window.__responses['/api/v1/cube/deploy/status'].data;
              if (request.body.action === 'set-external') {
                status.cloud_center = {mode:'external', url:request.body.url, name:request.body.name, registered:false};
                Object.assign(status, {stage:'external_cloud_center_register', message_key:'external_cloud_center_registration_required',
                  available_actions:['register_external_cloud_center','open_cloud_center','open_monitoring_center']});
                for (const name of ['cloud_vm','mold']) status.polling[name].enabled = false;
                if (status.os_type === 'ablestack-hci') status.polling.cloud_cluster.enabled = false;
                window.__responses['/api/v1/cube/url?option=cloudCenter'] = {code:200,val:{cloudCenter:status.cloud_center.url}};
                window.__responses['/api/v1/cube/url?option=wallCenter'] = {
                  code:200,val:{wallCenter:'https://' + new URL(status.cloud_center.url).hostname + ':18081'}};
              } else if (request.body.action === 'confirm-registration') {
                status.cloud_center.registered = request.body.confirmed;
                Object.assign(status, {stage:'ready',message_key:'ready',available_actions:['open_cloud_center','open_monitoring_center']});
              }
              response = {code:200,val:status.cloud_center};
            }
            if (request.path === '/api/v1/cube/local/manage') response = {code: 200, val: 'fixture local storage configured'};
            if (request.path === '/api/v1/cube/scvm/reconfigure-plan') {
              response = window.__storageReconfigurePlan;
            }
            if (request.path === '/api/v1/cube/glue/service') response = { code: 200, val: request.body.action === 'list' ? [{ name: 'fixture', status: 'running' }] : [] };
            resolve(JSON.stringify(response || { code: 500, bridge_error: true, message: 'Unknown test route: ' + request.path }));
          };
          return process;
        }, file(filename, options) { return { read() {
          if (filename.endsWith('.pptx') && options?.binary) return Promise.resolve(new Uint8Array([80, 75, 3, 4]));
          if (filename.endsWith('.docx') && options?.binary) {
            if (window.__failWordRead) {
              window.__failWordRead = false;
              return Promise.reject(new Error('fixture Word read failure'));
            }
            return Promise.resolve(new Uint8Array([80, 75, 3, 4]));
          }
          return Promise.resolve(filename.endsWith('cluster.json') ? JSON.stringify({ clusterConfig: { type: 'ablestack-hci', hosts: [{index: '1', hostname: 'ablecube1', ablecube: '10.10.1.1', scvmMngt: '10.10.1.11', ablecubePn: '100.100.1.1', scvm: '100.100.1.11', scvmCn: '100.200.1.11'}], ccvm: {ip:'10.10.1.10'}, mngtNic: {cidr:'24',gw:'10.10.1.254',dns:'8.8.8.8'} } }) : 'fixture');
        }, close() {} }; }
      };` }));
    if (product === 'hci') {
      await page.goto(origin + '/react.html#bookmark');
      await page.waitForURL(origin + '/index.html#bookmark');
    }
    await page.goto(origin + '/index.html');
    if (monitoringOnly) {
      await checkMonitoringFlows(page, responses['/api/v1/cube/cluster/config']);
      assert.deepEqual(errors, [], 'monitoring flows have no runtime exceptions');
      console.log(product + ': initial monitoring deployment and reconfiguration confirmation passed');
      await page.close();
      continue;
    }
    await page.waitForFunction((count) => document.querySelectorAll('.ct-status-card').length === count, expectedCards);
    assert.ok(await page.locator('.ct-status-card').evaluateAll((cards) => cards.every((card) => {
      const items = [...card.querySelectorAll('.ct-status-card__info-grid > .ct-status-card__info-item')];
      return items.length > 0 && items.every((item) => getComputedStyle(item).borderTopWidth === '1px');
    })), 'each status card groups information into bordered boxes');
    if (product === 'hci') {
      const overview = page.locator('.ct-deploy-details');
      if (!await overview.evaluate(node => node.open)) await overview.locator('summary').click();
      await overview.getByRole('button',{name:'관리 도구',exact:true}).click();
      await page.getByRole('menuitem',{name:'외부 GFS2 스토리지 추가',exact:true}).click();
      await page.getByRole('dialog',{name:'외부 GFS2 스토리지 추가 마법사',exact:true}).waitFor();
      await page.reload();
      await page.waitForFunction(count => document.querySelectorAll('.ct-status-card').length === count, expectedCards);

      const storageCard = page.locator('.ct-status-card').filter({hasText:'스토리지센터 클러스터 상태'});
      await storageCard.getByText('풀별 용량', {exact:true}).waitFor();
      const singleHeight = (await storageCard.boundingBox()).height;
      await page.evaluate(() => {
        const responses = window.__responses;
        responses['/api/v1/cube/deploy/status'].data.raw.gfs_configure = 'true';
        const gfs = responses['/api/v1/cube/gfs/resource/status'].val;
        gfs.nodes_info = ['ablecube1','ablecube2','ablecube3'].map(name => ({name, online:'true'}));
        gfs.resources.gfs_mount_resources = gfs.resources.gfs_mount_resources.filter(row => row.node_name !== 'ablecube3');
        const disks = responses['/api/v1/cube/gfs/disk/status'].val.blockdevices;
        Object.assign(disks.find(disk => disk.mountpoint === '/mnt/glue-gfs-1'),
          {used:'88.14 GiB', available:'83.75 TiB', usage_percentage:'0.10%'});
        disks.push(...Array.from({length:8}, (_,index) => ({...disks[0], mountpoint:`/mnt/fixture-gfs-${index + 3}`})));
      });
      await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
      const hci = storageCard.getByRole('button',{name:/HCI 스토리지.*정상/});
      const gfs = storageCard.getByRole('button',{name:/VM 스토리지.*경고/});
      await hci.waitFor();
      await gfs.waitFor();
      if (!await overview.evaluate(node => node.open)) await overview.locator('summary').click();
      await overview.getByText('ABLESTACK-HCI + ABLESTACK-VM',{exact:true}).waitFor();
      assert.equal(await page.locator('.ct-status-card').count(), expectedCards);
      const hciHeight = (await storageCard.boundingBox()).height;
      assert.ok(Math.abs(singleHeight - hciHeight) < 2, 'hybrid summary preserves the HCI card height');
      await gfs.click();
      const gfsRegion = storageCard.getByRole('region',{name:'VM 스토리지 상세'});
      await gfsRegion.getByText('스토리지 용량',{exact:true}).waitFor();
      await gfsRegion.getByRole('button',{name:'/mnt/glue-gfs-1',exact:true}).waitFor();
      assert.equal(await gfsRegion.locator('.ct-status-card__info-item').filter({hasText:'GFS2 마운트 장치 상태'})
        .getByText('경고',{exact:true}).count(), 1);
      const storageDetails = gfsRegion.locator('details').filter({hasText:'스토리지 클러스터 상세'});
      const detailsToggle = storageDetails.getByText('스토리지 클러스터 상세',{exact:true});
      const detailLabels = ['펜스 장치 상세', '잠금 장치 상세', 'GFS2 마운트 장치 상세'];
      assert.ok(await storageDetails.evaluate(node => node === node.parentElement.lastElementChild));
      for (const label of detailLabels) assert.equal(await storageDetails.getByText(label,{exact:true}).isVisible(),false);
      await detailsToggle.click();
      for (const label of detailLabels) await storageDetails.getByText(label,{exact:true}).waitFor();
      assert.equal((await storageCard.boundingBox()).height, hciHeight, 'opening GFS2 details does not resize the card');
      await detailsToggle.press('Enter');
      assert.equal(await storageDetails.evaluate(node => node.open),false);
      assert.equal(await gfsRegion.getByText('GFS2 마운트 장치 상태',{exact:true}).isVisible(),true);
      assert.equal(await gfsRegion.getByText('10개',{exact:true}).count(),1);
      assert.equal(await hci.getAttribute('aria-pressed'),'false');
      assert.equal(await gfs.getAttribute('aria-pressed'),'true');
      assert.equal(await storageCard.getByText('풀별 용량',{exact:true}).isVisible(),false);
      assert.ok(await gfsRegion.evaluate(node => node.scrollHeight > node.clientHeight));
      assert.equal((await storageCard.boundingBox()).height, hciHeight, 'switching views does not resize the card');
      await gfsRegion.getByRole('button',{name:'/mnt/glue-gfs-1',exact:true}).click();
      const mountInfo = page.getByRole('dialog',{name:'GFS 디스크 정보',exact:true});
      await mountInfo.getByText('88.14 GiB 사용 중 / 83.75 TiB 남음 / 사용률 0.10 %',{exact:true}).waitFor();
      await page.keyboard.press('Escape');
      await hci.click();
      await storageCard.getByText('풀별 용량',{exact:true}).waitFor();
      console.log('hci: hybrid product type and independent Glue/GFS2 health with fixed card size passed');
      await page.reload();
      await page.waitForFunction(count => document.querySelectorAll('.ct-status-card').length === count, expectedCards);
    }
    if (supportsExistingCenter) {
      const url = 'https://mold.example.test:18443';
      await page.evaluate((vm) => {
        window.__externalCenterFixture = true;
        const status = window.__responses['/api/v1/cube/deploy/status'].data;
        Object.assign(status, {stage:'cloud_vm_deploy', message_key:'cloud_vm_not_deployed',available_actions:['deploy_cloud_vm']});
        if (!vm) Object.assign(status.raw, {scvm_status:'running',scvm_group_ready:true,scvm_bootstrap_status:'true',sc_status:'HEALTH_OK'});
        Object.assign(status.raw, {ccvm_status:'not deployed',ccvm_bootstrap_status:'false',wall_monitoring_status:'false'});
        window.__centerPopupUrls = [];
        window.open = (url) => { window.__centerPopupUrls.push(url); return {opener:null}; };
      }, product === 'ablestack-vm');
      await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
      await page.locator('.ct-deploy-ribbon__actions--primary').getByRole('button',{name:'클라우드센터 가상머신 배포',exact:true}).click();
      const wizard = page.getByRole('dialog',{name:'클라우드센터 가상머신 배포 마법사'});
      await wizard.getByRole('button',{name:'기존 클라우드센터 연결',exact:true}).click();
      const settings = page.getByRole('dialog',{name:'기존 클라우드센터 연결',exact:true});
      await settings.getByLabel('기존 클라우드센터 HTTPS 주소').fill(url);
      await settings.getByLabel('운영 클러스터 이름').fill('Mold 운영 HCI');
      await settings.getByRole('button',{name:'기존 클라우드센터 연결',exact:true}).click();
      await settings.waitFor({state:'hidden'});
      const cards = page.locator('.ct-status-card').filter({hasText:'Mold 운영 HCI'});
      await cards.nth(1).waitFor();
      assert.equal(await cards.count(),2);
      assert.equal(await cards.locator('.ct-status-card__dropdown').count(),0);
      assert.equal(await cards.getByText('이 항목의 상태 조회와 제어는 운영 클러스터에서 진행합니다.',{exact:true}).count(),
        product === 'hci' ? 2 : 1);
      if (product === 'ablestack-vm') {
        const host = cards.filter({hasText: '호스트 클러스터 상태'});
        await host.getByText('노드 구성', {exact:true}).waitFor();
        await host.getByText('클러스터 상세', {exact:true}).click();
        await host.getByText('호스트 펜싱 장치', {exact:true}).waitFor();
        assert.equal(await host.getByText('CCVM 실행', {exact:true}).count(), 0);
        assert.equal(await page.getByText('GFS 디스크 상태', {exact:true}).count(), 1);
      }
      assert.equal(await page.getByRole('button',{name:'백업·복원',exact:true}).count(),0);
      await page.getByRole('button',{name:'클라우드센터',exact:true}).click();
      await page.waitForFunction((url) => window.__centerPopupUrls.includes(url),new URL(url).href);
      await page.locator('.ct-deploy-ribbon__actions--primary').getByRole('button',{name:'기존 Mold에 클러스터 등록',exact:true}).click();
      const registration = page.getByRole('dialog',{name:'기존 Mold에 클러스터 등록',exact:true});
      assert.equal(await registration.getByRole('link',{name:'기존 클라우드센터 열기'}).getAttribute('href'),new URL(url).href);
      const confirm = registration.getByRole('button',{name:'등록 완료',exact:true});
      assert.equal(await confirm.isDisabled(),true);
      await registration.getByRole('checkbox',{name:'기존 Mold에서 이 클러스터의 등록을 확인했습니다.'}).check();
      await confirm.click();
      await registration.waitFor({state:'hidden'});
      const summary = page.getByText('ABLESTACK 클러스터 요약',{exact:true});
      await summary.waitFor();
      const monitoring = page.locator('.ct-deploy-ribbon__actions--connection').getByRole('button',{name:'모니터링센터',exact:true});
      if (!await monitoring.isVisible()) await summary.click();
      await monitoring.click();
      await page.waitForFunction(() => window.__centerPopupUrls.includes('https://mold.example.test:18081/'));
      assert.equal(await cards.getByText('Mold 등록',{exact:true}).count(),0);
      assert.equal(await cards.getByText('운영자가 등록을 확인했습니다.',{exact:true}).count(),0);
      assert.equal(await page.evaluate(() => window.__requests.some(({request})=>request.method==='POST' &&
        (request.path.includes('/ccvm/') || request.path.startsWith('/api/v1/mold/')))),false);
      assert.deepEqual(errors, [], 'external Mold has no runtime exceptions');
      console.log(product + ': existing Mold selection, status, shortcut, and registration passed');
      if (externalCenterOnly) {
        await page.close();
        continue;
      }
      await page.reload();
    }
    if (product === 'filesystem' || product === 'ablestack-vm') {
      const mounts = page.locator('.ct-status-card__mount-capacity-list');
      await mounts.getByText('스토리지 용량', { exact: true }).waitFor();
      assert.equal(await mounts.evaluate((list) => list.closest('.ct-status-card__info-item') !== null), false);
    }
    if (product === 'hci') {
      const cloudVm = page.locator('.ct-status-card').filter({ hasText: '클라우드센터 가상머신 상태' });
      const diskRows = cloudVm.locator('.ct-status-card__progress');
      await diskRows.getByText('12G 사용 / 138G 가능 / 전체 150G (8%)', { exact: true }).waitFor();
      assert.deepEqual(await diskRows.locator('.ct-status-card__info-label').allTextContents(),
        ['ROOT 디스크 사용량', 'NFS 디스크 사용량', 'Wall 디스크 사용량']);
      const storageVm = page.locator('.ct-status-card').filter({ hasText: '스토리지센터 가상머신 상태' });
      await storageVm.getByText('ROOT 디스크 사용량', { exact: true }).waitFor();
    }
    assert.equal(await page.getByRole('button', { name: '카드 메뉴 열기' }).count(), product === 'scvm' ? 0 : expectedCards, 'host status card operation menus are available');
    await page.getByRole('button', { name: '라이선스 관리', exact: true }).click();
    await page.getByText('라이선스가 등록되어 있습니다.', { exact: true }).waitFor();
    await page.locator('input[type=file]').setInputFiles({ name: 'license.dat', mimeType: 'text/plain', buffer: Buffer.from('fixture license') });
    await page.getByRole('button', { name: '실행', exact: true }).click();
    const licenseDialog = page.getByRole('dialog', { name: '라이선스 관리', exact: true });
    await licenseDialog.getByText('라이선스가 성공적으로 등록되었습니다.', { exact: true }).waitFor();
    assert.equal(await licenseDialog.getByRole('button', { name: '실행', exact: true }).count(), 0);
    assert.equal(await licenseDialog.getByRole('button', { name: '취소', exact: true }).count(), 0);
    await licenseDialog.getByRole('button', { name: '완료', exact: true }).click();
    await licenseDialog.waitFor({ state: 'hidden' });
    if (product !== 'scvm') {
      await page.getByRole('heading', {name: /^ABLESTACK Cube /}).waitFor();
      const overview = page.locator('.ct-deploy-details');
      const overviewToggle = overview.locator('summary');
      const menuTrigger = overview.getByRole('button', {name: '관리 도구', exact: true});
      const managementMenu = page.locator('.ct-deploy-management-menu');
      const securityPatch = managementMenu.getByRole('menuitem', {name: '취약점 조치', exact: true});
      const ensureOverviewOpen = async () => {
        if (!await overview.evaluate((node) => node.open)) await overviewToggle.click();
      };
      await overviewToggle.filter({hasText: 'ABLESTACK 클러스터 요약'}).waitFor();
      await ensureOverviewOpen();
      await overview.getByRole('heading', {name: 'ABLESTACK 개요', exact: true}).waitFor();
      assert.equal(await overview.locator('.ct-deploy-ribbon__title-row').count(), 0);
      assert.equal(await overview.locator('.ct-deploy-ribbon__copy p').count(), 0);
      await overview.getByRole('heading', {name: '관리 페이지 바로가기', exact: true}).waitFor();
      const shortcuts = overview.locator('.ct-deploy-ribbon__actions--connection');
      assert.deepEqual(await shortcuts.getByRole('button').allTextContents(),
        ['hci', 'filesystem'].includes(product) ? ['스토리지센터', '클라우드센터', '모니터링센터'] :
          ['클라우드센터', '모니터링센터']);
      assert.ok(await shortcuts.getByRole('button').evaluateAll((buttons) => buttons.every((button) => {
        const bounds = button.getBoundingClientRect();
        const text = button.querySelector('.pf-v6-c-button__text').getBoundingClientRect();
        return Math.abs((bounds.top + bounds.bottom - text.top - text.bottom) / 2) < 1;
      })), 'shortcut labels are vertically centered');
      const clusterStatus = overview.locator('.ct-deploy-ribbon__cluster-status');
      if (product === 'ablestack-vm') {
        const storage = clusterStatus.locator('div').filter({has: page.getByText('스토리지 클러스터 상태',{exact:true})});
        await storage.getByText('정상',{exact:true}).waitFor();
      }
      assert.deepEqual(await clusterStatus.locator('dd').allTextContents(),
        ['hci', 'filesystem'].includes(product) ? ['정상', '정상', '실행 중', '실행 중'] :
          product === 'standalone' ? ['실행 중'] : ['정상', '정상', '실행 중']);
      assert.equal(await overview.locator('.ct-deploy-ribbon__stage-list').count(), 0);
      assert.equal(await overview.getByText('실행 가능한 작업', {exact: true}).count(), 0);
      assert.equal(await page.getByLabel('배포·운영 작업', {exact: true}).count(), 0);
      await menuTrigger.click();
      await securityPatch.waitFor();
      for (const name of ['설정파일 다운로드', '구축 결과 보고서 생성', '보안 증적 다운로드', 'ABLESTACK 업데이트']) {
        assert.equal(await managementMenu.getByRole('menuitem', {name, exact: true}).count(), 1);
      }
      const hasSystemManagement = ['hci', 'filesystem'].includes(product);
      const hasHostCluster = product !== 'standalone';
      const glueUpdate = managementMenu.getByRole('menuitem', {name: '전체 호스트 Glue 설정 업데이트', exact: true});
      const sshPort = managementMenu.getByRole('menuitem', {name: 'SSH 포트 변경', exact: true});
      const monitoringUpdate = managementMenu.getByRole('menuitem', {name: '모니터링센터 수집 정보 업데이트', exact: true});
      const monitoringReconfigure = managementMenu.getByRole('menuitem', {name: '모니터링센터 다시 구성', exact: true});
      const shutdown = managementMenu.getByRole('menuitem', {name: '전체 시스템 자동 종료', exact: true});
      const removeHost = managementMenu.getByRole('menuitem', {name: 'Cube 호스트 제거', exact: true});
      assert.deepEqual(await managementMenu.getByRole('heading').allTextContents(), [
        '설정·라이선스', '보안', '업데이트',
        ...(product === 'hci' ? ['스토리지'] : []),
        '모니터링',
        ...(hasSystemManagement ? ['시스템 관리'] : []),
      ]);
      assert.equal(await glueUpdate.count(), hasSystemManagement ? 1 : 0);
      assert.equal(await sshPort.count(), hasHostCluster ? 1 : 0);
      assert.equal(await monitoringUpdate.count(), hasHostCluster ? 1 : 0);
      assert.equal(await monitoringReconfigure.count(), 1);
      if (hasSystemManagement) {
        await page.evaluate(() => {
          window.__responses['/api/v1/cube/gfs/manage'] = {
            code: 200, val: [{ hostname: 'ablecube2', ablecube: '10.10.12.2' }],
          };
        });
        const requestOffset = await page.evaluate(() => window.__requests.length);
        await assertReadable(managementMenu.getByRole('heading'), 'management category labels');
        await shutdown.click();
        const shutdownDialog = page.getByRole('dialog', {name: '전체 시스템 종료 절차 실행', exact: true});
        const execute = shutdownDialog.getByRole('button', {name: '실행', exact: true});
        assert.ok(await execute.isDisabled());
        await shutdownDialog.getByRole('checkbox', {name: '볼륨 마운트 해제 확인'}).check();
        assert.ok(await execute.isEnabled());
        await shutdownDialog.getByRole('button', {name: '취소', exact: true}).click();
        await shutdownDialog.waitFor({state: 'hidden'});
        await managementMenu.waitFor({state: 'hidden'});

        await menuTrigger.click();
        await removeHost.click();
        const removeDialog = page.getByRole('dialog', {name: 'Cube 호스트 제거', exact: true});
        await removeDialog.getByRole('combobox', {name: '호스트'}).selectOption({label: 'ablecube2 (10.10.12.2)'});
        const remove = removeDialog.getByRole('button', {name: '호스트 제거', exact: true});
        assert.ok(await remove.isDisabled());
        await removeDialog.getByRole('checkbox').check();
        assert.ok(await remove.isEnabled());
        await removeDialog.getByRole('button', {name: '취소', exact: true}).click();
        await removeDialog.waitFor({state: 'hidden'});
        await managementMenu.waitFor({state: 'hidden'});

        const storageCard = page.locator('.ct-status-card').filter({hasText: '스토리지센터 클러스터 상태'});
        const capacity = storageCard.locator('.ct-status-card__capacity');
        await capacity.getByText('물리 전체 용량 20.5 TiB', {exact: true}).waitFor();
        const replicaTotal = capacity.locator('.ct-status-card__capacity-item').filter({hasText: '전체 용량 (Replica 2)'});
        await replicaTotal.getByText('10.25 TiB', {exact: true}).waitFor();
        await capacity.getByText('사용 중인 용량', {exact: true}).waitFor();
        await capacity.getByText('사용 가능 용량', {exact: true}).waitFor();
        await storageCard.getByText('풀별 용량', {exact: true}).click();
        const poolTable = storageCard.getByRole('table', {name: '풀별 용량'});
        await poolTable.getByRole('row').filter({hasText: 'rbd'}).getByText('Replica 2', {exact: true}).waitFor();
        await poolTable.getByRole('row').filter({hasText: '.mgr'}).getByText('Replica 3', {exact: true}).waitFor();
        await storageCard.getByText('풀별 용량', {exact: true}).click();
        await storageCard.getByRole('button', {name: '카드 메뉴 열기'}).click();
        const storageMenu = page.locator('.ct-status-card__dropdown').filter({hasText: 'WWN 목록 조회'});
        await storageMenu.getByText('WWN 목록 조회', {exact: true}).waitFor();
        assert.equal(await storageMenu.getByText('시스템 관리', {exact: true}).count(), 0);
        assert.equal(await storageMenu.getByText('전체 호스트 Glue 설정 업데이트', {exact: true}).count(), 0);
        await page.keyboard.press('Escape');
        await storageMenu.waitFor({state: 'hidden'});
        const writes = await page.evaluate(offset => window.__requests.slice(offset)
          .map(({request}) => request).filter(request => request.method === 'POST'), requestOffset);
        assert.ok(writes.some(request => request.path === '/api/v1/cube/gfs/manage' && request.body.action === 'check-host'));
        assert.ok(writes.every(request => request.path === '/api/v1/cube/gfs/manage' && request.body.action === 'check-host'),
          'opening and cancelling system actions only reads the host list');
      } else {
        assert.equal(await shutdown.count(), 0);
        assert.equal(await removeHost.count(), 0);
        await page.keyboard.press('Escape');
        await managementMenu.waitFor({state: 'hidden'});
      }
      if (hasHostCluster) {
        const hostCard = page.locator('.ct-status-card').filter({hasText: '호스트 클러스터 상태'});
        await hostCard.getByText('Host Cluster', {exact: true}).waitFor();
        await hostCard.getByText('호스트 클러스터 상태가 정상입니다.', {exact: true}).waitFor();
        const hostSummary = hostCard.locator('.ct-status-card__host-summary').first();
        assert.deepEqual(await hostSummary.locator('.ct-status-card__info-label').allTextContents(),
          ['클러스터 상태', '온라인 노드', 'CCVM 상태']);
        await hostSummary.getByText('3 / 3', {exact: true}).waitFor();
        await hostSummary.getByText('실행 중', {exact: true}).waitFor();
        const nodes = hostCard.getByRole('table', {name: '노드 구성'});
        await nodes.getByText('ablecube3', {exact: true}).waitFor();
        assert.deepEqual(await nodes.getByRole('columnheader').allTextContents(), ['호스트명', '클러스터 IP', '상태', '역할']);
        const firstNodeIp = product === 'ablestack-vm' ? '10.10.31.1' : '100.100.12.1';
        assert.deepEqual(await nodes.getByRole('row').filter({hasText: 'ablecube1'}).getByRole('cell').allTextContents(),
          ['ablecube1', firstNodeIp, '온라인', 'CCVM 실행']);
        await nodes.getByRole('row').filter({hasText: 'ablecube2'}).getByText('클러스터 마스터(DC)', {exact: true}).waitFor();

        const hostDetails = hostCard.locator('.ct-status-card__host-details');
        assert.equal(await hostDetails.evaluate(element => element.open), false);
        const detailsToggle = hostDetails.locator('summary');
        await detailsToggle.click();
        assert.deepEqual(await hostDetails.locator('.ct-status-card__info-label').allInnerTexts(),
          ['클러스터 리소스 관리 (Pacemaker)', '클러스터 통신 (Corosync)', '장애 호스트 격리 (펜싱)']);
        assert.equal(await hostDetails.getByText('등록된 펜싱 장치 없음', {exact: true}).count(), 0);
        if (product === 'ablestack-vm') {
          await hostDetails.getByText('활성화', {exact: true}).waitFor();
          await hostDetails.getByRole('heading', {name: '호스트 펜싱 장치', exact: true}).waitFor();
          const fencing = hostDetails.getByRole('table', {name: '호스트 펜싱 장치', exact: true});
          assert.deepEqual(await fencing.getByRole('columnheader').allTextContents(), ['펜싱 장치', '에이전트', '실행 호스트', '상태']);
          assert.deepEqual(await fencing.getByRole('row').filter({hasText: 'fence-ablecube1'}).getByRole('cell').allTextContents(),
            ['fence-ablecube1', 'fence_ipmilan', 'ablecube2', '실행 중']);
        } else {
          await hostDetails.getByText('비활성화', {exact: true}).waitFor();
          assert.equal(await hostDetails.getByRole('table', {name: '호스트 펜싱 장치', exact: true}).count(), 0);
        }
        await detailsToggle.click();

        if (product === 'hci') {
          const endpoint = '/api/v1/cube/infrastructure/status';
          const initial = responses[endpoint];
          const fixtureNodes = Array.from({length: 10}, (_, index) => ({
            name: `ablecube${index + 1}`, hostname: `ablecube${index + 1}`,
            ip: `100.100.12.${index + 1}`, online: true,
          }));
          const setNodeCount = async (count) => {
            const selected = fixtureNodes.slice(0, count);
            const val = {...initial.val, nodes: selected, online_nodes: selected.map(({name}) => name)};
            await page.evaluate(({endpoint, val}) => { window.__responses[endpoint] = {code: 200, val}; }, {endpoint, val});
            await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
            await hostSummary.getByText(`${count} / ${count}`, {exact: true}).waitFor();
          };
          const viewport = page.viewportSize();
          await page.setViewportSize({width: 2234, height: 1050});
          const nodeTableContainer = nodes.locator('..');
          const waitForBottom = () => page.waitForFunction(() => {
            const element = document.querySelector('.ct-status-card__host-table--scrollable');
            return element.scrollHeight - element.clientHeight - element.scrollTop <= 1;
          });
          const readWindow = () => nodeTableContainer.evaluate(element => {
            const table = element.querySelector('table');
            const header = table.tHead.getBoundingClientRect();
            const bottom = element.getBoundingClientRect().top + element.clientTop + element.clientHeight;
            const fullyVisibleRows = Array.from(table.tBodies[0].rows).filter(row => {
              const rect = row.getBoundingClientRect();
              return rect.top >= header.bottom - 1 && rect.bottom <= bottom + 1;
            });
            const card = element.closest('.ct-status-card');
            return {
              visible: fullyVisibleRows.map(row => row.cells[0].textContent),
              scroll: element.scrollHeight - element.clientHeight,
              header: header.top,
              details: card.querySelector('.ct-status-card__host-details').getBoundingClientRect().top,
              footer: card.querySelector('.ct-status-card__footer').getBoundingClientRect().top,
            };
          });

          await setNodeCount(5);
          const fiveNodes = await readWindow();
          assert.equal(fiveNodes.visible.length, 5);
          assert.equal(fiveNodes.scroll, 0);
          for (const count of [6, 10]) {
            await setNodeCount(count);
            await nodeTableContainer.hover();
            const top = await readWindow();
            assert.deepEqual(top.visible, fixtureNodes.slice(0, 5).map(({name}) => name));
            assert.ok(top.scroll > 0);
            await page.mouse.wheel(0, 1000);
            await waitForBottom();
            const end = await readWindow();
            assert.equal(end.visible.at(-1), `ablecube${count}`);
            assert.ok(Math.abs(end.header - top.header) <= 1);
            assert.equal(end.details, top.details);
            assert.equal(end.footer, top.footer);
          }

          await page.setViewportSize({width: 430, height: 900});
          await nodeTableContainer.evaluate(element => { element.scrollTop = 0; });
          await nodes.getByRole('columnheader', {name: '호스트명'}).waitFor();
          await nodeTableContainer.focus();
          await page.keyboard.press('End');
          await waitForBottom();
          assert.equal((await readWindow()).visible.at(-1), 'ablecube10');

          await page.setViewportSize({width: 2234, height: 1050});
          await detailsToggle.click();
          await page.evaluate(() => document.documentElement.classList.add('pf-v6-theme-dark'));
          await nodeTableContainer.evaluate(element => { element.scrollTop = 0; });
          await hostCard.screenshot({path: path.join(captures, 'host-nodes-scroll-top.png')});
          await nodeTableContainer.evaluate(element => { element.scrollTop = element.scrollHeight; });
          await hostCard.screenshot({path: path.join(captures, 'host-nodes-scroll-bottom.png')});
          await page.evaluate(() => document.documentElement.classList.remove('pf-v6-theme-dark'));

          await page.evaluate(({endpoint, initial}) => { window.__responses[endpoint] = initial; }, {endpoint, initial});
          await page.setViewportSize(viewport);
          await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
          await hostSummary.getByText('3 / 3', {exact: true}).waitFor();
          await ensureOverviewOpen();
        }

        await hostCard.getByRole('button', {name: '카드 메뉴 열기'}).click();
        const hostMenu = page.locator('.ct-status-card__dropdown').filter({hasText: '클라우드센터 클러스터 클린업'});
        await hostMenu.waitFor();
        assert.equal(await hostMenu.getByText(/SSH (포트|Port) 변경|모니터링센터 수집 정보 업데이트/).count(), 0);
        if (product === 'hci') {
          await page.evaluate(() => { window.__ccvmLifecycleFixture = true; });
          const start = hostMenu.getByRole('menuitem', {name: '클라우드센터VM 시작', exact: true});
          const stop = hostMenu.getByRole('menuitem', {name: '클라우드센터VM 정지', exact: true});
          assert.equal(await start.isDisabled(), true);
          await stop.click();
          const stopDialog = page.getByRole('dialog', {name: '클라우드센터VM 정지', exact: true});
          await stopDialog.getByRole('button', {name: '실행', exact: true}).click();
          await stopDialog.getByRole('button', {name: '완료', exact: true}).click();
          await hostCard.getByText('호스트 클러스터 상태가 경고입니다.', {exact: true}).waitFor();
          await hostSummary.locator('.ct-card-dot-status--red').getByText('정지', {exact: true}).waitFor();
          await hostCard.getByRole('button', {name: '카드 메뉴 열기'}).click();
          assert.equal(await start.isEnabled(), true);
          assert.equal(await stop.isDisabled(), true);
          await start.click();
          const startDialog = page.getByRole('dialog', {name: '클라우드센터VM 시작', exact: true});
          await startDialog.getByRole('button', {name: '실행', exact: true}).click();
          await startDialog.getByRole('button', {name: '완료', exact: true}).click();
          await hostCard.getByText('호스트 클러스터 상태가 정상입니다.', {exact: true}).waitFor();
          const actions = await page.evaluate(() => {
            delete window.__ccvmLifecycleFixture;
            return window.__requests.filter(({request}) => request.path === '/api/v1/cube/ccvm/lifecycle')
              .map(({request}) => request.body.action);
          });
          assert.deepEqual(actions, ['stop', 'start']);
        } else {
          await page.keyboard.press('Escape');
          await hostMenu.waitFor({state: 'hidden'});
        }
      }
      if (product === 'hci') {
        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: '구축 결과 보고서 생성', exact: true}).click();
        const captureReport = page.getByRole('dialog', {name: '구축 결과 보고서 생성', exact: true});
        const reportType = captureReport.locator('#capture-report-type');
        const reportHostCount = captureReport.locator('#capture-report-host-count');
        const firstCubeAddress = captureReport.locator('#capture-report-cube-1-address');
        const cubePasswordMode = captureReport.getByRole('combobox', {name: 'Cube 비밀번호 입력 방식'});
        const reportAdvanced = captureReport.locator('.ct-capture-report__advanced');
        const advancedToggle = reportAdvanced.locator(':scope > summary');
        const reportPassword = (target) => captureReport.locator('#capture-report-' + target + '-password');
        await page.waitForFunction(() => document.querySelector('#capture-report-cube-1-address')?.value === '10.10.12.1' &&
          document.querySelector('#capture-report-glue-address')?.value === '10.10.12.10');
        assert.equal(await reportAdvanced.evaluate((node) => node.open), false);
        assert.equal(await captureReport.locator('#capture-report-directory').isVisible(), false);
        assert.equal(await captureReport.locator('#capture-report-common-username').isVisible(), false);
        assert.equal(await reportHostCount.inputValue(), '3');
        assert.equal(await reportHostCount.evaluate(input => input.readOnly), true);
        assert.equal(await cubePasswordMode.inputValue(), 'shared');
        assert.equal(await reportPassword('common').isVisible(), true);
        assert.equal(await reportPassword('cube-1').count(), 0);
        for (const index of [1, 2, 3]) {
          const address = captureReport.locator('#capture-report-cube-' + index + '-address');
          assert.equal(await address.inputValue(), '10.10.12.' + index);
          assert.equal(await address.evaluate(input => input.readOnly), true);
        }
        assert.equal(await captureReport.locator('#capture-report-mold-address').inputValue(), '10.10.31.10');
        assert.equal(await captureReport.locator('#capture-report-wall-address').inputValue(), '10.10.31.10');
        for (const center of ['glue', 'mold', 'wall']) {
          assert.equal(await captureReport.locator('#capture-report-' + center + '-username').inputValue(), 'ablestack');
        }
        await page.screenshot({path: path.join(captures, 'capture-report-basic.png')});
        for (const target of ['common', 'glue', 'mold', 'wall']) await reportPassword(target).fill('fixture-' + target);
        await captureReport.getByRole('button', {name: '보고서 생성', exact: true}).click();
        await captureReport.getByRole('link', {name: 'PPTX 다운로드', exact: true}).waitFor();
        await captureReport.getByRole('link', {name: 'Word 다운로드', exact: true}).waitFor();
        const basicRequest = await page.evaluate(() => window.__captureReportRequest);
        assert.equal(basicRequest.output_directory, '/var/lib/ablestack/reports');
        assert.equal(basicRequest.config.operator, undefined);
        assert.equal(basicRequest.config.hosts.length, 3);
        assert.equal(basicRequest.config.hosts[0].ip, '10.10.12.1');
        assert.deepEqual(basicRequest.config.hosts.map(host => host.account), ['cockpit', 'cockpit', 'cockpit']);
        assert.equal(basicRequest.config.accounts.cockpit.password, 'fixture-common');
        assert.equal(basicRequest.config.services.glue.ip, '10.10.12.10');
        assert.equal(basicRequest.config.services.glue.port, 18443);
        assert.equal(basicRequest.config.services.mold.ip, '10.10.31.10');
        assert.equal(basicRequest.config.services.wall.ip, '10.10.31.10');
        await captureReport.getByRole('button', {name: '닫기', exact: true}).click();
        await captureReport.waitFor({state: 'hidden'});

        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: '구축 결과 보고서 생성', exact: true}).click();
        await page.waitForFunction(() => document.querySelector('#capture-report-cube-1-address')?.value === '10.10.12.1');
        await cubePasswordMode.selectOption('individual');
        assert.equal(await reportAdvanced.evaluate((node) => node.open), false);
        assert.equal(await reportPassword('common').count(), 0);
        for (const index of [1, 2, 3]) await reportPassword('cube-' + index).fill('fixture-host-' + index);
        await advancedToggle.click();
        await page.screenshot({path: path.join(captures, 'capture-report-advanced.png')});
        assert.equal(await reportHostCount.inputValue(), '3');
        const reportTls = captureReport.locator('#capture-report-common-tls');
        assert.equal(await reportTls.isChecked(), true);
        await reportTls.uncheck();
        assert.equal(await reportType.locator('option[value="standalone"]').isDisabled(), true);
        await reportType.selectOption('vm');
        assert.equal(await reportHostCount.inputValue(), '3');
        assert.equal(await firstCubeAddress.inputValue(), '10.10.12.1');
        assert.equal(await captureReport.locator('#capture-report-glue-address').count(), 0);
        await captureReport.locator('summary').filter({hasText: /^Cube 접속 설정$/}).click();
        await captureReport.locator('#capture-report-project').fill('Fixture Site');
        await captureReport.locator('#capture-report-operator').fill('Fixture Operator');
        await captureReport.locator('#capture-report-directory').fill('/var/tmp/fixture report');
        await captureReport.locator('#capture-report-master').selectOption('1');
        await captureReport.locator('summary').filter({hasText: /^ablecube2$/}).click();
        assert.equal(await captureReport.locator('#capture-report-cube-2-tls').isChecked(), false);
        await captureReport.locator('#capture-report-cube-2-tls').check();
        await captureReport.locator('#capture-report-mold-address').fill('192.0.2.32');
        await captureReport.locator('#capture-report-mold-password').fill('fixture-mold');
        await captureReport.locator('#capture-report-wall-address').fill('192.0.2.33');
        await captureReport.locator('#capture-report-wall-username').fill('wall-operator');
        await captureReport.locator('summary').filter({hasText: /^센터 접속 설정$/}).click();
        await captureReport.locator('summary').filter({hasText: /^Wall$/}).click();
        assert.equal(await captureReport.locator('#capture-report-wall-address').inputValue(), '192.0.2.33');
        await captureReport.locator('#capture-report-wall-use-password-env').check();
        assert.equal(await captureReport.locator('#capture-report-wall-password').count(), 0);
        await captureReport.locator('#capture-report-wall-password-env').fill('FIXTURE_WALL_PASSWORD');
        await page.evaluate(() => { window.__failWordRead = true; });
        await captureReport.getByRole('button', {name: '보고서 생성', exact: true}).click();
        await captureReport.getByRole('heading', {name: /일부 화면 캡처에 실패했습니다/}).waitFor();
        const retryReportFile = captureReport.getByRole('button', {name: '파일 다시 읽기', exact: true});
        await retryReportFile.waitFor();
        assert.equal(await captureReport.getByRole('link', {name: 'Word 다운로드', exact: true}).count(), 0);
        const captureRequest = await page.evaluate(() => window.__captureReportRequest);
        assert.equal(captureRequest.output_directory, '/var/tmp/fixture report');
        assert.equal(captureRequest.config.deployment_type, 'vm');
        assert.equal(captureRequest.config.master_host, 'ablecube2');
        assert.equal(captureRequest.config.operator, 'Fixture Operator');
        assert.equal(captureRequest.config.accounts.cockpit_1.password, 'fixture-host-1');
        assert.equal(captureRequest.config.accounts.cockpit_2.password, 'fixture-host-2');
        assert.equal(captureRequest.config.accounts.cockpit_3.password, 'fixture-host-3');
        assert.deepEqual(captureRequest.config.accounts.wall, {username: 'wall-operator', password_env: 'FIXTURE_WALL_PASSWORD'});
        assert.deepEqual(captureRequest.config.hosts.map(host => host.allow_untrusted_tls), [false, true, false]);
        assert.deepEqual(captureRequest.config.hosts.map(host => host.ip), ['10.10.12.1', '10.10.12.2', '10.10.12.3']);
        assert.equal(captureRequest.config.services.mold.ip, '192.0.2.32');
        assert.equal(captureRequest.config.services.wall.ip, '192.0.2.33');
        assert.equal(captureRequest.config.services.wall.settle_seconds, 4);
        assert.equal(captureRequest.config.services.glue, undefined);
        const [pptx] = await Promise.all([
          page.waitForEvent('download'),
          captureReport.getByRole('link', {name: 'PPTX 다운로드', exact: true}).click(),
        ]);
        assert.equal(pptx.suggestedFilename(), 'fixture-report.pptx');
        await retryReportFile.click();
        const [docx] = await Promise.all([
          page.waitForEvent('download'),
          captureReport.getByRole('link', {name: 'Word 다운로드', exact: true}).click(),
        ]);
        assert.equal(docx.suggestedFilename(), 'fixture-report.docx');
        await captureReport.getByRole('button', {name: '닫기', exact: true}).click();
        await captureReport.waitFor({state: 'hidden'});

        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: '구축 결과 보고서 생성', exact: true}).click();
        await advancedToggle.click();
        await captureReport.locator('#capture-report-source').selectOption('existing');
        assert.equal(await reportType.count(), 0);
        assert.equal(await captureReport.getByRole('heading', {name: '센터 접속 정보'}).count(), 0);
        await captureReport.locator('#capture-report-site-path').fill('/var/tmp/site fixture/site.json');
        await captureReport.locator('#capture-report-operator').fill('Override Operator');
        await captureReport.getByRole('button', {name: '보고서 생성', exact: true}).click();
        await captureReport.getByRole('link', {name: 'PPTX 다운로드', exact: true}).waitFor();
        assert.deepEqual(await page.evaluate(() => window.__captureReportRequest), {
          output_directory: '/var/lib/ablestack/reports',
          config_path: '/var/tmp/site fixture/site.json',
          operator: 'Override Operator',
        });
        await captureReport.getByRole('button', {name: '닫기', exact: true}).click();
        await captureReport.waitFor({state: 'hidden'});

        await page.evaluate(() => {
          window.__responses['/api/v1/cube/security/evidence'] = {
            code: 200, val: {filename: 'fixture-evidence.zip', download_available: true},
          };
          window.__responses['/api/v1/cube/security/evidence/download'] = {
            content: 'UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA==',
          };
          window.__responses['/api/v1/cube/version/update'] = {code: 200, val: {text: ''}};
        });
        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: '설정파일 다운로드', exact: true}).click();
        const configDownload = page.getByRole('dialog', {name: '설정파일 다운로드', exact: true});
        await configDownload.locator('a[download="cluster.json"]').waitFor();
        assert.equal(await configDownload.getByText(/보안 증적/).count(), 0, 'evidence has a single download entry');
        await configDownload.getByRole('button', {name: '닫기', exact: true}).click();
        await configDownload.waitFor({state: 'hidden'});

        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: '보안 증적 다운로드', exact: true}).click();
        const evidenceDownload = page.getByRole('dialog', {name: '보안 증적 다운로드', exact: true});
        const [archive] = await Promise.all([
          page.waitForEvent('download'),
          evidenceDownload.getByRole('button', {name: '다운로드', exact: true}).click(),
        ]);
        assert.equal(archive.suggestedFilename(), 'fixture-evidence.zip');
        await evidenceDownload.getByRole('button', {name: '닫기', exact: true}).click();
        await evidenceDownload.waitFor({state: 'hidden'});

        await menuTrigger.click();
        await managementMenu.getByRole('menuitem', {name: 'ABLESTACK 업데이트', exact: true}).click();
        const update = page.getByRole('dialog', {name: 'ABLESTACK 업데이트', exact: true});
        await update.getByRole('button', {name: '취소', exact: true}).click();
        await update.waitFor({state: 'hidden'});

        const checks = [
          [glueUpdate, '전체 호스트 Glue 설정 업데이트', '/api/v1/cube/glue/config/update', '전체 호스트 Glue 설정 업데이트가 완료되었습니다.', {action: 'update'}],
          [sshPort, 'SSH 포트 변경', '/api/v1/cube/security/patch', 'SSH 포트를 10022(으)로 변경했습니다.',
            {targets: ['all'], ssh_user: 'root', ssh_port: 22, dry_run: false, add_host: false, port_change: true, new_port: 10022}],
          [monitoringUpdate, '모니터링센터 수집 정보 업데이트', '/api/v1/cube/ccvm/monitoring/config', '모니터링센터 수집 정보 업데이트가 완료되었습니다.', {action: 'update'}],
        ];
        for (const [menuItem, title, requestPath, success, body] of checks) {
          const requestOffset = await page.evaluate(requestPath => {
            window.__responses[requestPath] = {code: 200};
            return window.__requests.length;
          }, requestPath);
          await ensureOverviewOpen();
          await menuTrigger.click();
          await menuItem.click();
          const dialog = page.getByRole('dialog', {name: title, exact: true});
          const execute = dialog.getByRole('button', {name: '실행', exact: true});
          await execute.waitFor();
          assert.equal(await page.evaluate(({requestOffset, requestPath}) => window.__requests.slice(requestOffset)
            .filter(({request}) => request.path === requestPath).length, {requestOffset, requestPath}), 0);
          if (menuItem === sshPort) {
            assert.ok(await execute.isDisabled());
            await dialog.getByRole('spinbutton', {name: '현재 SSH 포트'}).fill('22');
            await dialog.getByRole('spinbutton', {name: '변경할 SSH 포트'}).fill('10022');
            await dialog.getByRole('checkbox', {name: 'SSH 포트 확인'}).check();
          }
          await execute.click();
          await dialog.getByText(success, {exact: true}).waitFor();
          await dialog.getByRole('button', {name: '완료', exact: true}).click();
          await dialog.waitFor({state: 'hidden'});
          assert.deepEqual(await page.evaluate(({requestOffset, requestPath}) => window.__requests.slice(requestOffset)
            .map(({request}) => request).filter(request => request.method === 'POST' && request.path === requestPath)
            .map(request => request.body), {requestOffset, requestPath}), [body]);
        }
      }
      for (const missing of ['wall_monitoring_status', 'ccvm_bootstrap_status']) {
        await page.evaluate(missing=>{
          const status=window.__responses['/api/v1/cube/deploy/status'];
          status.data.raw[missing]='false';
          // Keep the old API action to verify the screen also checks completion itself.
          if (!status.data.available_actions.includes('run_security_patch')) status.data.available_actions.push('run_security_patch');
        },missing);
        await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
        await overviewToggle.filter({hasText: '구성 및 배포 단계'}).waitFor();
        await overview.getByText('ABLESTACK 설치 및 구성 단계', {exact: true}).waitFor();
        await overview.getByText('배포·구성 상태', {exact: true}).waitFor();
        await menuTrigger.click();
        await managementMenu.waitFor();
        assert.equal(await securityPatch.count(), 0, 'security action waits for both configuration flags');
        await page.keyboard.press('Escape');
        await managementMenu.waitFor({state: 'hidden'});
        if (product === 'hci' && missing === 'wall_monitoring_status') {
          await page.locator('.ct-status-card__footer').getByText('클라우드센터 가상머신이 실행 중입니다.', {exact: true}).waitFor();
          const current = page.locator('.ct-deploy-ribbon__stage--current').filter({hasText: '모니터링센터 구성'});
          await current.waitFor();
          const completed = page.locator('.ct-deploy-ribbon__stage--done');
          assert.equal(await completed.count(), 7);
          const requestOffset = await page.evaluate(() => window.__requests.length);
          for (const stage of await completed.all()) {
            const label = await stage.locator('strong').innerText();
            await stage.click();
            const dialog = page.getByRole('dialog', {name: label + ' 완료', exact: true});
            await dialog.getByText('이 단계는 이미 완료되었습니다.', {exact: true}).waitFor();
            await dialog.getByRole('button', {name: '확인', exact: true}).click();
            await dialog.waitFor({state: 'hidden'});
          }
          assert.ok(await page.evaluate(offset => window.__requests.slice(offset).every(call => call.request.method === 'GET'), requestOffset), 'opening completed stages does not change configuration');
          assert.equal(page.context().pages().length, 1, 'completed stages do not open a management console');

          await current.click();
          const wizard = page.getByRole('dialog', {name: 'Wall 모니터링 구성 마법사', exact: true});
          await wizard.getByRole('button', {name: 'Close', exact: true}).click();
          await page.getByRole('dialog', {name: 'Wall 모니터링센터 VM 구성 취소', exact: true})
            .getByRole('button', {name: '예', exact: true}).click();
          await wizard.waitFor({state: 'hidden'});
        }
        await page.evaluate(missing=>{window.__responses['/api/v1/cube/deploy/status'].data.raw[missing]='true';},missing);
        await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
        await overviewToggle.filter({hasText: 'ABLESTACK 클러스터 요약'}).waitFor();
        await ensureOverviewOpen();
        await menuTrigger.click();
        await securityPatch.waitFor();
        await page.keyboard.press('Escape');
        await managementMenu.waitFor({state:'hidden'});
      }
      if (product === 'hci') {
        await page.evaluate(() => {
          const raw = window.__responses['/api/v1/cube/deploy/status'].data.raw;
          Object.assign(raw, {sc_status: 'HEALTH_WARN', cc_status: 'HEALTH_ERR', scvm_status: 'shut off'});
          window.__responses['/api/v1/cube/gluecluster/status'].cluster_status = 'HEALTH_WARN';
          window.__responses['/api/v1/cube/infrastructure/status'].val.health = 'err';
          window.__responses['/api/v1/cube/scvm/status'].data.scvm_status = 'shut off';
        });
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
        await overviewToggle.filter({hasText: 'ABLESTACK 클러스터 요약'}).waitFor();
        await ensureOverviewOpen();
        await clusterStatus.locator('.ct-card-dot-status--red').getByText('정지', {exact: true}).waitFor();
        const scvmCard = page.locator('.ct-status-card').filter({hasText: '스토리지센터 가상머신 상태'});
        await scvmCard.locator('.ct-card-dot-status--red').getByText('정지', {exact: true}).waitFor();
        assert.deepEqual(await clusterStatus.locator('dd').allTextContents(), ['경고', '오류', '정지', '실행 중']);
        const cardFooters = page.locator('.ct-status-card__footer');
        for (const message of [
          '스토리지센터 클러스터 상태가 경고입니다.',
          '호스트 클러스터 상태가 오류입니다.',
          '스토리지센터 가상머신이 정지 상태입니다.',
          '클라우드센터 가상머신이 실행 중입니다.',
        ]) {
          await cardFooters.getByText(message, {exact: true}).waitFor();
        }
        const glueCard = page.locator('.ct-status-card').filter({hasText: '스토리지센터 클러스터 상태'});
        const glueStatus = glueCard.locator('.ct-health-status .ct-card-dot-status--orange');
        await glueStatus.filter({hasText: '경고'}).waitFor();
        const toggleMaintenance = async (actionLabel) => {
          await glueCard.getByRole('button', {name: '카드 메뉴 열기'}).click();
          await page.getByRole('menuitem', {name: '유지보수 모드 ' + actionLabel, exact: true}).click();
          const modal = page.getByRole('dialog', {name: '스토리지 클러스터 유지보수 모드 변경', exact: true});
          await modal.getByRole('button', {name: '변경', exact: true}).click();
          await modal.getByRole('button', {name: '완료', exact: true}).click();
        };
        await toggleMaintenance('설정');
        await glueStatus.filter({hasText: '유지보수 모드'}).waitFor();
        await clusterStatus.getByText('유지보수 모드', {exact: true}).waitFor();
        await glueCard.getByRole('button', {name: '스토리지 클러스터 Health 상세 보기'}).waitFor();
        await glueCard.locator('.ct-status-card__footer').getByText('스토리지센터 클러스터 상태가 유지보수 모드입니다.').waitFor();
        await toggleMaintenance('해제');
        await glueStatus.filter({hasText: '경고'}).waitFor();
        await clusterStatus.getByText('경고', {exact: true}).waitFor();

        const ccvmCard = page.locator('.ct-status-card').filter({hasText: '클라우드센터 가상머신 상태'});
        const ccvmSummary = clusterStatus.locator('div').filter({hasText: '클라우드센터 가상머신 상태'});
        for (const [state, label, footer, color] of [
          ['shut off', '정지', '정지 상태입니다.', 'red'],
          ['in shutdown', '종료 중', '종료 중입니다.', 'orange'],
          ['paused', '일시 정지', '일시 정지 상태입니다.', 'orange'],
          ['pmsuspended', '절전 상태', '절전 상태입니다.', 'orange'],
          ['idle', '유휴 상태', '유휴 상태입니다.', 'orange'],
          ['crashed', '비정상 종료', '비정상 종료 상태입니다.', 'orange'],
        ]) {
          await page.evaluate(value => {
            window.__responses['/api/v1/cube/ccvm/status'].data.State = value;
          }, state);
          await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
          await ensureOverviewOpen();
          await ccvmSummary.locator(`.ct-card-dot-status--${color}`).getByText(label, {exact: true}).waitFor();
          await ccvmCard.locator(`.ct-card-dot-status--${color}`).getByText(label, {exact: true}).waitFor();
          await ccvmCard.locator('.ct-status-card__footer').getByText('클라우드센터 가상머신이 ' + footer, {exact: true}).waitFor();
        }
        await page.evaluate(() => {
          const raw = window.__responses['/api/v1/cube/deploy/status'].data.raw;
          Object.assign(raw, {sc_status: 'HEALTH_OK', cc_status: 'HEALTH_OK', scvm_status: 'running'});
          window.__responses['/api/v1/cube/gluecluster/status'].cluster_status = 'HEALTH_OK';
          window.__responses['/api/v1/cube/infrastructure/status'].val.health = 'ok';
          window.__responses['/api/v1/cube/scvm/status'].data.scvm_status = 'running';
          window.__responses['/api/v1/cube/ccvm/status'].data.State = 'running';
        });
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
        await overviewToggle.filter({hasText: 'ABLESTACK 클러스터 요약'}).waitFor();
        await ensureOverviewOpen();
        await clusterStatus.getByText('정상', {exact: true}).first().waitFor();
        await page.screenshot({path: path.join(captures, 'cluster-summary.png'), fullPage: true});
        await page.setViewportSize({width: 2234, height: 960});
        await page.evaluate(() => document.documentElement.classList.add('pf-v6-theme-dark'));
        const ribbon = overview.locator('.ct-deploy-ribbon--complete');
        const footer = ribbon.locator('.ct-deploy-ribbon__footer');
        const tools = footer.getByRole('button', {name: '관리 도구', exact: true});
        await ribbon.getByText('4.23.0.0-Mold.Europa.202611251209', {exact: true}).waitFor();
        const gridTracks = () => clusterStatus.evaluate(grid => {
          const cards = Array.from(grid.children, item => item.getBoundingClientRect());
          return {
            columns: new Set(cards.map(card => card.x)).size,
            rows: new Set(cards.map(card => card.y)).size,
          };
        });
        assert.deepEqual(await gridTracks(), {columns: 2, rows: 2}, 'wide screens retain the 2×2 grid');
        const [shortcutBounds, toolsBounds] = await Promise.all([
          footer.getByRole('button', {name: '스토리지센터', exact: true}).boundingBox(), tools.boundingBox(),
        ]);
        assert.ok(Math.abs(shortcutBounds.y - toolsBounds.y) <= 1, 'desktop shortcuts and management tools share a row');
        assert.equal(await clusterStatus.locator('dt').first().evaluate(el => getComputedStyle(el).fontSize), '17px');
        assert.equal(await clusterStatus.locator('.ct-card-dot-status').first().evaluate(el => getComputedStyle(el).fontSize), '16px');
        await assertReadable(clusterStatus.locator('dt'), 'dark cluster summary labels');
        await ribbon.screenshot({path: path.join(captures, 'cluster-overview-dark.png'), animations: 'disabled'});
        await page.setViewportSize({width: 390, height: 844});
        assert.deepEqual(await gridTracks(), {columns: 1, rows: 4}, 'mobile cards stack in reading order');
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
          'expanded mobile overview has no horizontal overflow');
        await tools.click();
        await managementMenu.getByRole('menuitem', {name: '설정파일 다운로드', exact: true}).waitFor();
        await page.keyboard.press('Escape');
        await managementMenu.waitFor({state: 'hidden'});
        await page.setViewportSize({width: 390, height: 1200});
        await ribbon.screenshot({path: path.join(captures, 'cluster-overview-mobile.png'), animations: 'disabled'});
        await page.evaluate(() => document.documentElement.classList.remove('pf-v6-theme-dark'));
        await page.setViewportSize({width: 1440, height: 1100});
      }
      await overviewToggle.click();
    }
    if (product === 'hci') {
      const osLabel = page.locator('.ct-deploy-ribbon__meta > div').filter({has:page.getByText('Cube 버전',{exact:true})}).locator('strong');
      const moldLabel = page.locator('.ct-deploy-ribbon__meta > div').filter({has:page.getByText('Mold 버전',{exact:true})}).locator('strong');
      await page.evaluate(()=>{window.__responses['/api/v1/version']={code:200,os_version:'ABLESTACK Europa v4.10.0',kernel_version:'5.14.0-741.24.1',mold_version:'4.23.0.0-Mold.Europa.202611251209',errors:{cockpit_version:'RPM query failed'}};});
      await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
      await osLabel.filter({hasText:'ABLESTACK Europa'}).waitFor({state:'attached'});
      assert.equal(await moldLabel.textContent(), '4.23.0.0-Mold.Europa.202611251209');
      assert.equal(await osLabel.getAttribute('title'), null, 'an optional RPM failure does not hide or mark the OS version');
      const kernelLabel=osLabel.locator('small');
      assert.equal(await kernelLabel.textContent().then(text=>text.trim()),'(5.14.0-741.24.1)');
      await page.locator('.ct-deploy-details > summary').click();
      assert.equal(await kernelLabel.evaluate(node=>getComputedStyle(node).display),'block','kernel version appears on a separate line');
      await page.screenshot({path:path.join(captures,'os-and-kernel-version.png'),fullPage:true});
      await page.locator('.ct-deploy-details > summary').click();
      await page.evaluate(()=>{window.__responses['/api/v1/version']={code:200,os_version:'',kernel_version:'5.14.0-741.24.1',errors:{os_version:'OS 버전 파일을 읽지 못했습니다.'}};});
      await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
      await osLabel.filter({hasText:'확인 불가'}).waitFor({state:'attached'});
      assert.equal(await osLabel.getAttribute('title'),'OS 버전 파일을 읽지 못했습니다.','OS read errors remain available on the version label');
      await page.evaluate(()=>{window.__responses['/api/v1/version']={code:200,os_version:'ABLESTACK Europa v4.10.0',kernel_version:'5.14.0-741.24.1'};});
      await page.getByRole('button',{name:'상태 새로고침',exact:true}).click();
      await osLabel.filter({hasText:'Europa'}).waitFor({state:'attached'});
      assert.equal(await osLabel.getAttribute('title'),null,'successful refresh clears the previous error');
    }
    assert.ok(await page.evaluate(() => window.__requests.every((call) => call.options.superuser === 'require')));
    if (product !== 'scvm') assert.ok(await page.evaluate(() => window.__requests.some((call) => call.request.path === '/api/v1/cube/system/config')));
    assert.equal(await page.locator('option[value="open_deploy_run"]').count(), 0, 'all-in-one toolbar entry is suspended');
    if (product === 'scvm') {
      for (const service of catalog) {
        await page.getByRole('navigation', { name: '스토리지 서비스 메뉴' }).getByRole('button', { name: service.title, exact: true }).click();
        await page.getByRole('table', { name: service.title + ' 목록' }).waitFor();
        for (const action of service.actions.filter((action) => action.method !== 'GET')) {
          await page.locator('#service-action-' + service.id).selectOption(action.id);
          assert.equal(await page.locator('#service-confirm').count(), 1, 'all storage mutations require confirmation');
          assert.equal(await page.getByRole('button', { name: action.label, exact: true }).isDisabled(), true);
          assert.equal(await page.locator('.ct-storage-services__form .pf-v6-c-form__group').count(), action.fields.length + 1);
        }
      }
      await page.getByRole('navigation', { name: '스토리지 서비스 메뉴' }).getByRole('button', { name: 'GlueFS', exact: true }).click();
      await page.locator('#service-action-gluefs').selectOption('create');
      await page.locator('#field-name').fill('fixture-fs');
      await page.locator('#service-confirm').check();
      await page.getByRole('button', { name: '파일시스템 생성', exact: true }).click();
      await page.locator('.pf-v6-c-alert__title').filter({ hasText: '파일시스템 생성 작업이 완료되었습니다.' }).waitFor();
      await page.screenshot({ path: path.join(captures, 'scvm-services.png'), fullPage: true });
      assert.deepEqual(errors, [], 'SCVM: all storage forms and a creation flow render without exceptions');
      console.log('scvm: all service forms, confirmation and creation passed');
      await page.close(); continue;
    }
    await page.waitForFunction(() => document.querySelector('.ct-deploy-details')?.open === false);
    await page.screenshot({ path: path.join(captures, product + '-light.png'), fullPage: true });
    await page.evaluate(() => document.documentElement.classList.add('pf-v6-theme-dark'));
    await page.screenshot({ path: path.join(captures, product + '-dark.png'), fullPage: true });
    await page.setViewportSize({ width: 2285, height: 1123 });
    const wideCards = await page.locator('.ct-status-card').evaluateAll((cards) => cards.map((card) => {
      const { x, y, width } = card.getBoundingClientRect();
      return { x, y, width };
    }));
    assert.equal(new Set(wideCards.map((card) => Math.round(card.y))).size, Math.ceil(expectedCards / 2), 'wide screens keep two cards per row');
    if (expectedCards > 1) {
      assert.ok(Math.abs(wideCards[0].width - wideCards[1].width) < 1, 'columns share the available width equally');
      assert.ok(wideCards[1].x > wideCards[0].x, 'second card is in the right column');
      assert.ok(wideCards[2].y > wideCards[0].y, 'third card starts the second row');
    }
    await page.screenshot({ path: path.join(captures, product + '-wide.png'), fullPage: true });
    await page.setViewportSize({ width: 1440, height: 1100 });
    if (product === 'filesystem') {
      await page.locator('.ct-status-card').last().scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(captures, product + '-gfs.png') });
    }
    if (product === 'hci') {
      const completedStatus = structuredClone(responses['/api/v1/cube/deploy/status']);
      const wizardSteps = [
        ['prepare_cluster_config', '클러스터 구성 준비', {ccfg_status: 'false', scvm_bootstrap_status: 'false', ccvm_bootstrap_status: 'false'}],
        ['deploy_storage_vm', '스토리지센터 가상머신 배포', {scvm_status: 'not deployed', scvm_bootstrap_status: 'false', sc_status: ''}],
        ['deploy_cloud_vm', '클라우드센터 가상머신 배포', {ccvm_status: 'not deployed', ccvm_bootstrap_status: 'false'}],
      ];
      const setupWizardStage = async ([action, , raw]) => {
        const status = structuredClone(completedStatus);
        Object.assign(status.data.raw, raw, {wall_monitoring_status: 'false'});
        status.data.available_actions = [action];
        await page.evaluate(status => { window.__responses['/api/v1/cube/deploy/status'] = status; }, status);
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      };
      const currentStep = (label) => page.locator('.ct-deploy-details[open] .ct-deploy-ribbon__stage--current')
        .filter({has: page.getByText(label, {exact: true})});
      const nicMenu = (dialog, id) => dialog.locator('#' + id + '-options');
      const selectNic = async (dialog, id, name) => {
        await dialog.locator('#' + id).click();
        await nicMenu(dialog, id).getByRole('option', {name}).click();
      };
      const verifyNicColors = async (menu) => {
        for (const [state, dominant] of [['connected', 1], ['disconnected', 0]]) {
          const label = menu.locator('.ct-nic-select--' + state).first();
          await label.waitFor();
          const channels = await label.evaluate((element) => getComputedStyle(element).color.match(/\d+/g).map(Number));
          assert.equal(channels[dominant], Math.max(...channels), state + ' uses the expected text color');
          assert.ok(channels[0] !== channels[1], state + ' uses a distinct color');
          await assertReadable(label, state + ' NIC choice');
        }
      };
      for (const step of wizardSteps) {
        const [action, label] = step;
        const title = label + ' 마법사';
        await setupWizardStage(step);
        await currentStep(label).click();
        const dialog = page.getByRole('dialog', { name: title, exact: true });
        await dialog.waitFor();
        const next = dialog.getByRole('button', { name: '다음', exact: true });
        await next.click();
        await page.screenshot({ path: path.join(captures, action + '.png'), fullPage: true });
        if (action === 'prepare_cluster_config') {
          await next.click();
          const sshMode = dialog.locator('.pf-v6-c-form__group').filter({has: page.locator('#ssh-key-new')});
          assert.equal(await sshMode.locator('.pf-v6-c-form__label-text').innerText(), 'SSH KEY 파일');
          await dialog.locator('#ssh-key-existing').check();
          assert.equal(await dialog.getByRole('textbox', {name: /id_rsa.*내용/}).count(), 0, 'key content previews are not rendered');
          await dialog.locator('#ssh-key-file').setInputFiles({name: 'invalid.dat', mimeType: 'application/octet-stream', buffer: Buffer.from('invalid fixture')});
          await dialog.locator('.ct-cluster-config-wizard__ssh-preview-summary').filter({hasText: '확인 필요'}).waitFor();
          assert.equal(await dialog.getByRole('textbox', {name: /id_rsa.*내용/}).count(), 0, 'file validation stays visible without rendering private or public key contents');
          await page.screenshot({path: path.join(captures, 'ssh-key-file-status.png')});
          await dialog.locator('#ssh-key-new').check();
          await next.click();
          await page.screenshot({path: path.join(captures, 'cluster-config-new-labels.png')});
          await dialog.locator('#hosts-file-existing').check();
          const registration = dialog.locator('.ct-file-attach').filter({has: page.locator('#host-registration')});
          const clusterFile = dialog.locator('.ct-file-attach').filter({has: page.locator('#hosts-file')});
          assert.equal(await registration.getByRole('button', {name: '초기화', exact: true}).isDisabled(), true);
          await dialog.locator('#host-registration').setInputFiles({name: 'ablecube1.cube-agent.json', mimeType: 'application/json',
            buffer: Buffer.from(JSON.stringify({format: 'ablestack-cube-enrollment-v1', host: 'ablecube1', digest: 'a'.repeat(64),
              bundles: {ablecube1: {'agent.json': '{}', 'ca.crt': 'fixture CA', 'node.crt': 'fixture certificate', 'node.key': 'fixture key'}}}))});
          await registration.locator('strong').filter({hasText: 'ablecube1.cube-agent.json'}).waitFor();
          await dialog.locator('#hosts-file').setInputFiles({name: 'cluster.json', mimeType: 'application/json',
            buffer: Buffer.from(JSON.stringify(responses['/api/v1/cube/cluster/config']))});
          await clusterFile.locator('strong').filter({hasText: 'cluster.json'}).waitFor();
          assert.equal(await registration.locator('.ct-file-attach__surface').evaluate((node) => getComputedStyle(node).borderRadius),
            await clusterFile.locator('.ct-file-attach__surface').evaluate((node) => getComputedStyle(node).borderRadius), 'both uploads share the same control');
          const prepareLabel = dialog.locator('.pf-v6-c-form__group').filter({has: page.locator('#hosts-file-new')}).locator('.pf-v6-c-form__label-text');
          assert.equal(await prepareLabel.innerText(), '구성 파일 준비 방식');
          for (const text of ['현재 호스트', '클러스터 구성 호스트 수']) {
            const group = dialog.locator('.pf-v6-c-form__group').filter({has: page.getByText(text, {exact: true})});
            assert.equal(await group.locator('.pf-v6-c-form__label-text').innerText(), text);
            assert.equal(await group.locator('.pf-v6-c-form__group-label').evaluate((node) => getComputedStyle(node).justifyContent), 'center', 'form labels are centered in their column');
          }
          assert.equal(await dialog.getByText('노드 IP 기준', {exact: true}).count(), 0);
          const helpText = '클러스터 노드 간 통신에 사용할 네트워크를 선택합니다.';
          assert.equal(await page.getByText(helpText, {exact: true}).count(), 0, 'help text stays out of the form until requested');
          await dialog.getByRole('button', {name: '클러스터 관리 네트워크 도움말', exact: true}).hover();
          await page.getByRole('tooltip').filter({hasText: helpText}).waitFor();
          await page.waitForFunction(() => Array.from(document.querySelectorAll('[role="tooltip"]')).some((node) => Number(getComputedStyle(node).opacity) === 1));
          await page.screenshot({path: path.join(captures, 'cluster-file-uploads-and-tooltip.png')});
          await page.mouse.move(0, 0);
          await page.getByRole('tooltip').waitFor({state: 'hidden'});
          await registration.getByRole('button', {name: '초기화', exact: true}).click();
          await registration.locator('strong').filter({hasText: '선택된 호스트 등록 파일 없음'}).waitFor();
          assert.equal(await registration.getByRole('button', {name: '초기화', exact: true}).isDisabled(), true);
          await dialog.locator('#host-registration').setInputFiles({name: 'ablecube1.cube-agent.json', mimeType: 'application/json', buffer: Buffer.from('{"format":"wrong"}')});
          await dialog.locator('.pf-v6-c-alert__title').filter({hasText: '호스트 통신 등록 파일 형식을 확인해 주세요.'}).waitFor();
          await registration.getByRole('button', {name: '초기화', exact: true}).click();
          assert.equal(await dialog.locator('.pf-v6-c-alert__title').filter({hasText: '호스트 통신 등록 파일 형식을 확인해 주세요.'}).count(), 0);
        }
        if (action === 'deploy_storage_vm') {
          await next.click();
          await dialog.getByRole('button',{name:'건너뛰기',exact:true}).click();
          const disks = dialog.locator('.ct-storage-vm-wizard__disk-list');
          await disks.getByRole('checkbox').first().waitFor();
          assert.equal(await disks.locator('input:checked').count(), 0, 'PCI devices require an explicit selection');
          await page.screenshot({path: path.join(captures, 'storage-pci-no-defaults.png')});
          await disks.getByRole('checkbox').first().check();
          await dialog.getByRole('radio', {name: 'Disk Passthrough', exact: true}).check();
          await disks.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true}).waitFor();
          assert.equal(await dialog.getByText('디바이스 장치', {exact: true}).count(), 1);
          assert.deepEqual(await disks.locator('label').allTextContents(), ['/dev/sda · 240G', '/dev/sdb · 900G · ATA Fixture SSD', '/dev/nvme0n1 · 1.8T · Fixture NVMe']);
          assert.equal(await disks.getByRole('checkbox', {name: '/dev/sda · 240G', exact: true}).isDisabled(), true, 'the OS disk with partitions cannot be selected');
          assert.equal(await disks.getByRole('checkbox', {name: '/dev/sda · 240G', exact: true}).isChecked(), false);
          assert.equal(await disks.locator('input:checked').count(), 0, 'physical disks require an explicit selection');
          await page.screenshot({path: path.join(captures, 'storage-disks-no-defaults.png')});
          await disks.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true}).check();
          await disks.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true}).uncheck();
          assert.equal(await disks.locator('input:checked').count(), 0, 'clearing a selection does not choose another disk');
          await disks.getByRole('checkbox', {name: '/dev/nvme0n1 · 1.8T · Fixture NVMe', exact: true}).check();
          await page.screenshot({path: path.join(captures, 'storage-disk-passthrough.png')});
          await page.evaluate(() => {
            for (const disk of window.__responses['/api/v1/cube/disk?action=list'].val.blockdevices) {
              if (disk.type === 'disk') disk.children = [{name: disk.name + '-partition', type: 'part'}];
            }
          });
          await dialog.getByRole('radio', {name: 'PCI Passthrough', exact: true}).check();
          await dialog.getByRole('radio', {name: 'Disk Passthrough', exact: true}).check();
          await page.waitForFunction(() => {
            const disks = Array.from(document.querySelectorAll('.ct-storage-vm-wizard__disk-list input[type="checkbox"]'));
            return disks.length === 3 && disks.every((disk) => disk.disabled && !disk.checked);
          });
          await page.evaluate((response) => { window.__responses['/api/v1/cube/disk?action=list'] = response; }, responses['/api/v1/cube/disk?action=list']);
          await dialog.getByRole('radio', {name: 'PCI Passthrough', exact: true}).check();
          await dialog.getByRole('radio', {name: 'Disk Passthrough', exact: true}).check();
          await disks.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true}).waitFor({state:'visible'});
          await page.waitForFunction(() => document.querySelector('.ct-storage-vm-wizard__disk-list input:not(:disabled)') !== null);
          assert.equal(await disks.locator('input:checked').count(), 0, 'switching modes never restores a default selection');
          await disks.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true}).check();
          await next.click();
          for (const [id, prompt] of [
            ['storage-vm-mgmt-bridge', '관리 NIC용 Bridge를 선택하세요'],
            ['storage-vm-storage-nic1', 'PN 네트워크 NIC를 선택하세요'],
            ['storage-vm-replica-nic1', 'CN 네트워크 NIC를 선택하세요'],
          ]) {
            assert.equal(await dialog.locator('#' + id).getAttribute('value'), '', 'network devices require an explicit selection');
            assert.equal(await dialog.locator('#' + id).innerText(), prompt);
          }
          const singleNetwork = 'NIC Passthrough 단일 네트워크 구성';
          const redundantNetwork = 'NIC Passthrough 이중화 네트워크 구성';
          const bridgeNetwork = 'Bridge 네트워크 구성';
          const networkModeGroup = dialog.getByRole('radiogroup', {name: '스토리지 NIC 구성 방식', exact: true});
          const networkHelp = dialog.locator('.ct-storage-vm-wizard__info').filter({hasText: '네트워크 자원 구성 시 참고사항'});
          const modeLayout = await networkModeGroup.evaluate((node) => ({
            available: node.clientWidth,
            used: node.scrollWidth,
            tops: Array.from(node.querySelectorAll('input')).map((radio) => radio.getBoundingClientRect().top),
          }));
          assert.equal(new Set(modeLayout.tops).size, 1, 'all storage network modes share a row');
          assert.equal(modeLayout.used, modeLayout.available, 'all storage network modes fit in the desktop wizard');
          for (const [name, description] of [
            [singleNetwork, 'PN과 CN에 물리 NIC를 한 개씩 직접 연결'],
            [redundantNetwork, 'PN과 CN에 물리 NIC를 두 개씩 직접 연결하고 네트워크별 이중화'],
            [bridgeNetwork, 'PN과 CN을 호스트의 브리지에 연결'],
          ]) {
            assert.equal(await networkModeGroup.getByRole('radio', {name, exact: true}).count(), 1);
            await networkHelp.getByText(name, {exact: true}).waitFor();
            await networkModeGroup.locator('label').filter({hasText: name}).hover();
            const tooltip = page.getByRole('tooltip').getByText(description, {exact: true});
            await tooltip.waitFor();
            const lines = await tooltip.evaluate((content) => {
              const range = document.createRange();
              range.selectNodeContents(content);
              return range.getClientRects().length;
            });
            assert.equal(lines, 1, 'storage network descriptions must fit on one line');
          }
          await dialog.getByText('스토리지 NIC 구성 방식', {exact: true}).hover();
          await page.getByRole('tooltip').waitFor({state: 'hidden'});
          await page.screenshot({path: path.join(captures, 'storage-network-no-defaults.png')});
          await selectNic(dialog, 'storage-vm-mgmt-bridge', /^bridge0 \(/);
          await networkModeGroup.getByRole('radio', {name: redundantNetwork, exact: true}).check();
          const pnBondButton = dialog.getByRole('button', {name: 'PN 네트워크 본딩 설정', exact: true});
          const cnBondButton = dialog.getByRole('button', {name: 'CN 네트워크 본딩 설정', exact: true});
          await dialog.getByText('PN 네트워크', {exact: true}).waitFor();
          await dialog.getByText('CN 네트워크', {exact: true}).waitFor();
          assert.equal(await pnBondButton.isDisabled(), true);
          assert.equal(await cnBondButton.isDisabled(), true);
          for (const [id, prompt] of [
            ['storage-vm-storage-nic1', 'PN 네트워크 NIC 1번을 선택하세요'],
            ['storage-vm-storage-nic2', 'PN 네트워크 NIC 2번을 선택하세요'],
            ['storage-vm-replica-nic1', 'CN 네트워크 NIC 1번을 선택하세요'],
            ['storage-vm-replica-nic2', 'CN 네트워크 NIC 2번을 선택하세요'],
          ]) {
            assert.equal(await dialog.locator('#' + id).getAttribute('value'), '', 'bonding does not select devices automatically');
            assert.equal(await dialog.locator('#' + id).innerText(), prompt);
          }
          await networkModeGroup.getByRole('radio', {name: bridgeNetwork, exact: true}).check();
          assert.equal(await pnBondButton.count(), 0);
          for (const [id, prompt] of [
            ['storage-vm-storage-bridge', 'PN 네트워크 Bridge를 선택하세요'],
            ['storage-vm-replica-bridge', 'CN 네트워크 Bridge를 선택하세요'],
          ]) {
            assert.equal(await dialog.locator('#' + id).getAttribute('value'), '', 'bridge mode does not select devices automatically');
            assert.equal(await dialog.locator('#' + id).innerText(), prompt);
          }
          await networkModeGroup.locator('label').filter({hasText: bridgeNetwork}).hover();
          await page.getByRole('tooltip').getByText('PN과 CN을 호스트의 브리지에 연결', {exact: true}).waitFor();
          await networkModeGroup.getByRole('radio', {name: singleNetwork, exact: true}).check();
          await selectNic(dialog, 'storage-vm-storage-nic1', /^eno1 \(/);
          const storageNicToggle = dialog.locator('#storage-vm-replica-nic1');
          for (const dark of [false, true]) {
            await page.evaluate((dark) => document.documentElement.classList.toggle('pf-v6-theme-dark', dark), dark);
            await storageNicToggle.press('Enter');
            const storageNicMenu = nicMenu(dialog, 'storage-vm-replica-nic1');
            await verifyNicColors(storageNicMenu);
            await storageNicMenu.getByRole('option', {name: /^eno2 \(/})
              .getByText('ethernet · MAC 02:ab:00:18:00:01 · Intel X710 · 드라이버 i40e', {exact: true}).waitFor();
            await page.keyboard.press('Escape');
            await nicMenu(dialog, 'storage-vm-replica-nic1').waitFor({state: 'hidden'});
          }
          await page.evaluate(() => document.documentElement.classList.remove('pf-v6-theme-dark'));
          await selectNic(dialog, 'storage-vm-replica-nic1', /^eno2 \(/);
          assert.equal(await storageNicToggle.getAttribute('value'), '0000:18:00.1', 'a disconnected passthrough NIC is selectable');
          assert.equal(await cnBondButton.count(), 0);
          await networkModeGroup.getByRole('radio', {name: redundantNetwork, exact: true}).check();
          await selectNic(dialog, 'storage-vm-storage-nic1', /^eno1 \(/);
          await selectNic(dialog, 'storage-vm-storage-nic2', /^ens1f0 \(/);
          await selectNic(dialog, 'storage-vm-replica-nic1', /^eno2 \(/);
          await selectNic(dialog, 'storage-vm-replica-nic2', /^ens1f1 \(/);
          await pnBondButton.click();
          const pnBond = page.getByRole('dialog', {name: 'PN 네트워크 본딩 설정', exact: true});
          assert.deepEqual((await pnBond.getByRole('listitem').allTextContents()).map((text) => text.split(' ')[0]), ['eno1', 'ens1f0']);
          const pnMtu = pnBond.getByRole('spinbutton', {name: /^MTU/});
          assert.equal(await pnMtu.inputValue(), '9000');
          await pnMtu.fill('67');
          await pnBond.getByRole('button', {name: '저장', exact: true}).click();
          await pnBond.getByRole('heading', {name: /MTU는 68~65535 사이의 정수/}).waitFor();
          await pnMtu.fill('8900');
          await pnBond.getByRole('textbox', {name: /^본드 이름/}).fill('bond0');
          await pnBond.getByLabel('주 NIC', {exact: true}).selectOption('0000:3b:00.0');
          await pnBond.getByLabel('링크 동작 지연 (ms)', {exact: true}).fill('150');
          await pnBond.getByRole('button', {name: '저장', exact: true}).click();
          await pnBond.getByRole('heading', {name: /링크 동작 및 해제 지연 시간은 검사 주기의 배수로 입력해 주세요/}).waitFor();
          await pnBond.getByLabel('링크 동작 지연 (ms)', {exact: true}).fill('200');
          await pnBond.getByRole('button', {name: '저장', exact: true}).click();
          await pnBond.waitFor({state: 'hidden'});
          await cnBondButton.click();
          const cnBond = page.getByRole('dialog', {name: 'CN 네트워크 본딩 설정', exact: true});
          assert.deepEqual((await cnBond.getByRole('listitem').allTextContents()).map((text) => text.split(' ')[0]), ['eno2', 'ens1f1']);
          const cnMtu = cnBond.getByRole('spinbutton', {name: /^MTU/});
          assert.equal(await cnMtu.inputValue(), '9000');
          await cnMtu.fill('1500');
          await cnBond.getByLabel('본딩 모드', {exact: true}).selectOption('802.3ad');
          await cnBond.getByLabel('LACP 전송 주기', {exact: true}).selectOption('fast');
          assert.equal(await cnBond.getByLabel('주 NIC', {exact: true}).count(), 0);
          await cnBond.getByRole('button', {name: '저장', exact: true}).click();
          await cnBond.waitFor({state: 'hidden'});
          const toggleBounds = [];
          for (const [id, label, linkState] of [
            ['storage-vm-storage-nic1', 'eno1 (0000:18:00.0 · connected · 10G)', 'connected'],
            ['storage-vm-storage-nic2', 'ens1f0 (0000:3b:00.0 · connected · 25G)', 'connected'],
            ['storage-vm-replica-nic1', 'eno2 (0000:18:00.1 · disconnected · 10G)', 'disconnected'],
            ['storage-vm-replica-nic2', 'ens1f1 (0000:3b:00.1 · connected · 25G)', 'connected'],
          ]) {
            const toggle = dialog.locator('#' + id);
            assert.equal(await toggle.innerText(), label);
            assert.equal(await toggle.locator('.ct-nic-select--' + linkState).innerText(), linkState);
            toggleBounds.push(await toggle.boundingBox());
          }
          assert.equal(new Set(toggleBounds.map(({x, width}) => x + ':' + width)).size, 1, 'PN and CN NIC selects align');
          await verifyNicColors(dialog.locator('.ct-storage-vm-wizard__bond-row'));
          await next.click();
          const profile = dialog.getByRole('table', {name: '클러스터 구성 프로파일', exact: true});
          await profile.waitFor();
          assert.equal(await dialog.locator('.pf-v6-c-wizard__main-body').innerText().then((text) => text.trim().startsWith('클러스터 구성 프로파일')), true, 'additional network information starts with the saved cluster profile');
          assert.equal(await dialog.locator('#storage-vm-hosts-file-existing, #storage-vm-hosts-file-new, #storage-vm-current-hostname, #storage-vm-host-count').count(), 0, 'SCVM deployment does not show profile creation, current host or host-count controls');
          assert.equal(await dialog.getByText('cluster.json의 호스트 정보를 자동으로 적용했습니다.', {exact: true}).count(), 0);
          assert.equal(await profile.locator('tbody tr').count(), 3, 'all saved cluster hosts remain visible');
          assert.equal(await profile.getByRole('textbox', {name: '호스트명 1', exact: true}).inputValue(), 'ablecube1');
          assert.equal(await profile.getByRole('textbox', {name: '호스트명 1', exact: true}).isDisabled(), true, 'the existing profile stays read-only');
          assert.equal(await dialog.locator('#storage-vm-hostname').inputValue(), 'scvm1');
          assert.equal(await dialog.locator('#storage-vm-mgmt-ip').inputValue(), '10.10.12.10/16');
          assert.equal(await dialog.getByLabel(/^PN 네트워크 본드 IP/).inputValue(), '100.100.12.10');
          assert.equal(await dialog.getByLabel(/^CN 네트워크 본드 IP/).inputValue(), '100.200.12.10');
          await page.screenshot({path: path.join(captures, 'storage-additional-network-profile.png')});
          await next.click();
          assert.equal(await dialog.getByText('8 vCore', {exact: true}).count(), 1, 'CPU default is present in React state without changing the select');
          assert.equal(await dialog.getByText('16 GiB', {exact: true}).count(), 1, 'memory default is present in React state without changing the select');
          assert.equal(await dialog.getByText('PN 네트워크 본드 · bond0 · 활성 백업 · MTU 8900', {exact: true}).count(), 1);
          assert.equal(await dialog.getByText('CN 네트워크 본드 · bond-cn · 802.3ad (LACP) · MTU 1500', {exact: true}).count(), 1);
          assert.equal(await dialog.getByText(/PN 네트워크 NIC 1번.*MAC 02:ab:00:18:00:00.*Intel X710/).count(), 1);
          assert.equal(await dialog.getByText('스토리지 NIC 구성 방식 : ' + redundantNetwork, {exact: true}).count(), 1);
          await page.screenshot({path: path.join(captures, 'storage-compute-defaults-review.png')});
          await dialog.getByRole('button', {name: '구성', exact: true}).click();
          await page.getByRole('dialog', {name: '스토리지센터 가상머신 배포 진행 확인', exact: true}).getByRole('button', {name: '실행', exact: true}).click();
          await page.waitForFunction(() => window.__requests.some((call) => call.request.path === '/api/v1/cube/deploy/run'));
          const submitted = await page.evaluate(() => window.__requests.find((call) => call.request.path === '/api/v1/cube/deploy/run').request.body);
          assert.deepEqual(submitted.target_hostnames, ['ablecube1']);
          assert.equal(submitted.scvm_by_host.ablecube1.cpu, 8, 'default CPU is included in the deployment request');
          assert.equal(submitted.scvm_by_host.ablecube1.memory, 16, 'default memory is included in the deployment request');
          assert.equal(submitted.scvm_by_host.ablecube1.disk_passthrough_list.length, 1, 'only the explicitly selected disk is submitted');
          assert.equal(submitted.scvm_by_host.ablecube1.management_network_bridge, 'bridge0');
          const scvm = submitted.scvm_by_host.ablecube1;
          assert.equal(scvm.storage_traffic_network_type, 'nic_passthrough_bonding');
          assert.deepEqual(scvm.server_nic_passthrough_bonding_list, ['0000:18:00.0', '0000:3b:00.0']);
          assert.deepEqual(scvm.replication_nic_passthrough_bonding_list, ['0000:18:00.1', '0000:3b:00.1']);
          assert.equal(scvm.storage_bonds.pn.name, 'bond0');
          assert.equal(scvm.storage_bonds.pn.primary, '0000:3b:00.0');
          assert.equal(scvm.storage_bonds.pn.updelay_ms, 200);
          assert.equal(scvm.storage_bonds.pn.mtu, 8900);
          assert.equal(scvm.storage_bonds.cn.mode, '802.3ad');
          assert.equal(scvm.storage_bonds.cn.lacp_rate, 'fast');
          assert.equal(scvm.storage_bonds.cn.mtu, 1500);
          assert.equal(await page.getByRole('dialog', {name: '입력값을 확인해주세요', exact: true}).count(), 0);
          await page.evaluate(() => { window.__responses['/api/v1/cube/_tasks'] = {jobs: [{job_id: 'fixture-scvm-defaults', status: 'running', message: '스토리지센터 가상머신을 배포합니다.', logs: ['스토리지센터 가상머신을 배포합니다.']}]}; });
          const logToggle = dialog.getByRole('button', {name: '로그 숨기기', exact: true});
          await logToggle.waitFor();
          assert.equal(await dialog.getByRole('button', {name: '로그 새로고침', exact: true}).count(), 0);
          assert.equal(await dialog.getByRole('button', {name: '진행 로그', exact: true}).count(), 0);
          const log = dialog.locator('pre');
          await page.evaluate(() => {
            window.__responses['/api/v1/cube/_tasks'].jobs[0].logs = [
              ...Array.from({length:199}, (_,index)=>'구성 진행 로그 ' + (index+1)),
              '새 로그가 자동으로 갱신되었습니다.',
            ];
          });
          await log.filter({hasText: '새 로그가 자동으로 갱신되었습니다.'}).waitFor();
          const atLogBottom = () => log.evaluate(node => node.scrollHeight > node.clientHeight &&
            Math.abs(node.scrollHeight - node.clientHeight - node.scrollTop) <= 1);
          assert.equal(await atLogBottom(), true, 'long logs automatically show their last line');
          await log.evaluate(node => { node.scrollTop = 0; });
          await page.evaluate(() => {
            const logs = window.__responses['/api/v1/cube/_tasks'].jobs[0].logs;
            logs.shift(); logs.push('200줄 제한에서도 마지막 줄을 표시합니다.');
          });
          await log.filter({hasText:'200줄 제한에서도 마지막 줄을 표시합니다.'}).waitFor();
          assert.equal(await atLogBottom(), true, 'the last line follows updates even when the log count stays at 200');
          await log.evaluate(node => { node.scrollTop = 0; });
          await logToggle.click();
          const showLog = dialog.getByRole('button', {name: '로그 표시', exact: true});
          await showLog.waitFor();
          await log.waitFor({state: 'hidden'});
          await page.evaluate(() => { window.__responses['/api/v1/cube/_tasks'].jobs[0].logs.push('접힌 상태에서도 로그를 갱신합니다.'); });
          await page.waitForFunction(() => document.querySelector('.ct-storage-vm-wizard pre')?.textContent.includes('접힌 상태에서도 로그를 갱신합니다.'));
          await showLog.click();
          await logToggle.waitFor();
          await log.filter({hasText: '접힌 상태에서도 로그를 갱신합니다.'}).waitFor();
          assert.equal(await atLogBottom(), true, 'reopening the log shows the latest line');
          await page.mouse.move(0, 0);
          for (const dark of [false, true]) {
            await page.evaluate((dark) => document.documentElement.classList.toggle('pf-v6-theme-dark', dark), dark);
            await logToggle.evaluate(async (node) => {
              // Read final theme colors after the button's color transition settles.
              await Promise.all(node.getAnimations().map((animation) => animation.finished.catch(() => undefined)));
            });
            await assertReadable(dialog.locator('.ct-wizard-status-row__text'), (dark ? 'dark' : 'light') + ' deployment status');
            await assertReadable(logToggle, (dark ? 'dark' : 'light') + ' log toggle');
            await page.screenshot({path: path.join(captures, 'storage-deploy-' + (dark ? 'dark' : 'light') + '.png')});
          }
          await page.evaluate(() => { window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: []}; });
        }
        if (action === 'deploy_cloud_vm') {
          await next.click();
          for (const [id, prompt] of [
            ['cloud-vm-mgmt-bridge', '관리네트워크 Bridge를 선택하세요'],
            ['cloud-vm-svc-bridge', '서비스네트워크 Bridge를 선택하세요'],
          ]) {
            assert.equal(await dialog.locator('#' + id).getAttribute('value'), '');
            assert.equal(await dialog.locator('#' + id).innerText(), prompt);
          }
          await dialog.locator('#cloud-vm-svc-enabled').check();
          assert.equal(await dialog.locator('#cloud-vm-svc-bridge').getAttribute('value'), '', 'enabling service networking still requires a bridge choice');
          await selectNic(dialog, 'cloud-vm-mgmt-bridge', /^bridge0 \(/);
          await dialog.locator('#cloud-vm-svc-bridge').click();
          const cloudNicMenu = nicMenu(dialog, 'cloud-vm-svc-bridge');
          await verifyNicColors(cloudNicMenu);
          await cloudNicMenu.getByRole('option', {name: /^br-storage \(/}).click();
          await selectNic(dialog, 'cloud-vm-mgmt-bridge', /^br-replication \(/);
          assert.equal(await dialog.locator('#cloud-vm-svc-bridge').getAttribute('value'), 'br-storage', 'valid user selections are preserved');
          await selectNic(dialog, 'cloud-vm-mgmt-bridge', /^br-storage \(/);
          await page.waitForFunction(() => document.getElementById('cloud-vm-svc-bridge').value === '');
          assert.equal(await dialog.locator('#cloud-vm-svc-bridge').innerText(), '서비스네트워크 Bridge를 선택하세요', 'a service bridge excluded by the management choice is cleared');
          await next.click();
          const profile=dialog.getByRole('table',{name:'클러스터 구성 프로파일',exact:true});
          await profile.waitFor();
          assert.equal(await dialog.locator('.pf-v6-c-wizard__main-body').innerText().then(text=>text.trim().startsWith('클러스터 구성 프로파일')),true,'CCVM network information starts with the saved cluster profile');
          assert.equal(await dialog.locator('#cloud-vm-hosts-file-existing, #cloud-vm-hosts-file-new, #cloud-vm-current-host, #cloud-vm-host-count').count(),0,'CCVM deployment does not show file selection, current host or host-count controls');
          assert.equal(await dialog.getByText('cluster.json의 호스트 정보를 자동으로 적용했습니다.',{exact:true}).count(),0);
          assert.equal(await dialog.getByText('추가 네트워크 정보',{exact:true}).count(),0);
          await dialog.getByText('클러스터 및 네트워크 정보',{exact:true}).first().waitFor();
          const savedProfile=await page.evaluate(()=>{
            const document=window.__responses['/api/v1/cube/cluster/config'];
            return document.clusterConfig || document;
          });
          assert.equal(await profile.locator('tbody tr').count(),savedProfile.hosts.length,'all saved cluster hosts remain visible');
          assert.equal(await profile.getByRole('textbox',{name:'호스트명 1',exact:true}).inputValue(),savedProfile.hosts[0].hostname);
          assert.equal(await profile.getByRole('textbox',{name:'호스트명 1',exact:true}).isDisabled(),true,'the saved profile stays read-only');
          assert.equal(await dialog.locator('#cloud-vm-mgmt-ip').inputValue(),savedProfile.ccvm.ip+'/'+savedProfile.mngtNic.cidr);
          assert.equal(await dialog.locator('#cloud-vm-mgmt-ip').isDisabled(),true);
          await page.screenshot({path:path.join(captures,'cloud-cluster-network-profile.png')});
          await next.click();
          await dialog.locator('.ct-cloud-vm-wizard__review-header').filter({hasText:'클러스터 및 네트워크 정보'}).waitFor();
          await dialog.getByText('저장된 cluster.json 사용',{exact:true}).waitFor();
        }
        await dialog.getByRole('button', { name: 'Close', exact: true }).click();
        if (action !== 'prepare_cluster_config') {
          const cancel = page.getByRole('dialog', { name: /배포 취소 확인/ });
          await cancel.waitFor();
          await cancel.getByRole('button', { name: '실행', exact: true }).click();
          await cancel.waitFor({ state: 'hidden' });
        }
        await dialog.waitFor({ state: 'hidden' });
        if (action === 'deploy_cloud_vm') {
          const nicPath = '/api/v1/cube/nics?action=detail';
          await page.evaluate((path) => {
            window.__responses[path] = {code: 200, val: {bridges: [
              {DEVICE: 'bridge0', TYPE: 'bridge', STATE: 'connected'},
              {DEVICE: 'virbr0', TYPE: 'bridge', STATE: 'connected'},
            ]}};
          }, nicPath);
          await currentStep(label).click();
          await dialog.waitFor();
          await next.click();
          await next.click();
          await page.waitForFunction(() => document.getElementById('cloud-vm-mgmt-bridge')?.value === 'bridge0');
          assert.equal(await dialog.locator('#cloud-vm-svc-bridge').getAttribute('value'), '');
          await dialog.getByRole('button', {name: 'Close', exact: true}).click();
          await page.getByRole('dialog', {name: /배포 취소 확인/}).getByRole('button', {name: '실행', exact: true}).click();
          await dialog.waitFor({state: 'hidden'});
          await page.evaluate(([path, response]) => { window.__responses[path] = response; }, [nicPath, responses[nicPath]]);
        }
        if (action === 'deploy_storage_vm') {
          await currentStep(label).click();
          await dialog.waitFor();
          for (let step = 0; step < 2; step += 1) await next.click();
          await dialog.getByRole('button',{name:'건너뛰기',exact:true}).click();
          for (let step = 0; step < 3; step += 1) await next.click();
          assert.equal(await dialog.getByText('8 vCore', {exact: true}).count(), 1, 'reopening restores the CPU default in React state');
          assert.equal(await dialog.getByText('16 GiB', {exact: true}).count(), 1, 'reopening restores the memory default in React state');
          const before = await page.evaluate(() => window.__requests.filter((call) => call.request.path === '/api/v1/cube/deploy/run').length);
          await dialog.getByRole('button', {name: '구성', exact: true}).click();
          await page.getByRole('dialog', {name: '스토리지센터 가상머신 배포 진행 확인', exact: true}).getByRole('button', {name: '실행', exact: true}).click();
          const validation = page.getByRole('dialog', {name: '입력값을 확인해주세요', exact: true});
          await validation.getByText('디스크를 입력해주세요.', {exact: true}).waitFor();
          assert.equal(await page.evaluate(() => window.__requests.filter((call) => call.request.path === '/api/v1/cube/deploy/run').length), before, 'unselected devices cannot start deployment');
          await validation.getByRole('button', {name: '확인', exact: true}).click();
          for (let step = 0; step < 3; step += 1) await dialog.getByRole('button', {name:'이전',exact:true}).click();
          await dialog.locator('.ct-storage-vm-wizard__disk-list input[type="checkbox"]').first().waitFor();
          assert.equal(await dialog.locator('.ct-storage-vm-wizard__disk-list input:checked').count(),0);
          await dialog.locator('.ct-storage-vm-wizard__disk-list input[type="checkbox"]').first().check();
          for (let step = 0; step < 3; step += 1) await next.click();
          await dialog.getByRole('button', {name: '구성', exact: true}).click();
          await page.getByRole('dialog', {name: '스토리지센터 가상머신 배포 진행 확인', exact: true}).getByRole('button', {name: '실행', exact: true}).click();
          await validation.getByText('관리 NIC용 Bridge를 입력해주세요.', {exact: true}).waitFor();
          assert.equal(await page.evaluate(() => window.__requests.filter((call) => call.request.path === '/api/v1/cube/deploy/run').length), before, 'unselected networking cannot start deployment');
          await validation.getByRole('button', {name: '확인', exact: true}).click();
          await dialog.getByRole('button', {name: 'Close', exact: true}).click();
          await page.getByRole('dialog', {name: /배포 취소 확인/}).getByRole('button', {name: '실행', exact: true}).click();
          await dialog.waitFor({state: 'hidden'});
        }
        assert.deepEqual(errors, [], title + ': opening, next and cancel have no runtime exceptions');
        await page.getByRole('button', { name: '상태 새로고침', exact: true }).waitFor();
      }
      await setupWizardStage(wizardSteps[0]);
      for (const ui of [{}, {cluster_type_powerflex: true}, {cluster_type_hci_filesystem: true},
        {cluster_type_powerflex: true, cluster_type_hci_filesystem: true},
        {cluster_type_powerflex: false, cluster_type_hci_filesystem: false}]) {
        await page.evaluate((ui) => { window.__responses['/api/v1/cube/system/config'].val.ui = ui; }, ui);
        await currentStep('클러스터 구성 준비').click();
        const wizard = page.getByRole('dialog', {name: '클러스터 구성 준비 마법사', exact: true});
        await wizard.getByRole('button', {name: '다음', exact: true}).click();
        const expected = 3 + Number(ui.cluster_type_powerflex === true) + Number(ui.cluster_type_hci_filesystem === true);
        await page.waitForFunction((expected) => document.querySelectorAll('.ct-cluster-config-wizard__type-card').length === expected, expected);
        assert.equal(await wizard.locator('.ct-cluster-config-wizard__type-card').filter({hasText: 'PowerFlex'}).count(), Number(ui.cluster_type_powerflex === true));
        assert.equal(await wizard.locator('.ct-cluster-config-wizard__type-card').filter({hasText: 'ABLESTACK-HCI-Filesystem'}).count(), Number(ui.cluster_type_hci_filesystem === true));
        assert.equal(await wizard.getByText(/ABLESTACK HCI Filesystem은 Glue/).count(), Number(ui.cluster_type_hci_filesystem === true));
        const layout = await wizard.locator('.ct-cluster-config-wizard__type-grid').evaluate((grid) => ({
          left: grid.getBoundingClientRect().left, right: grid.getBoundingClientRect().right,
          cards: Array.from(grid.children).map((card) => {
            const rect = card.getBoundingClientRect();
            return {left: rect.left, right: rect.right, top: Math.round(rect.top), width: rect.width};
          }),
        }));
        for (const top of new Set(layout.cards.map((card) => card.top))) {
          const row = layout.cards.filter((card) => card.top === top);
          assert.ok(Math.abs(row[0].left - layout.left) < 2 && Math.abs(row.at(-1).right - layout.right) < 2, 'every product row fills the available width');
          assert.ok(row.every((card) => Math.abs(card.width - row[0].width) < 2), 'products in each row have equal widths');
        }
        const vmCard = wizard.locator('.ct-cluster-config-wizard__type-card').filter({has: page.getByText('ABLESTACK-VM', {exact: true})});
        await vmCard.click();
        assert.equal(await vmCard.getAttribute('aria-pressed'), 'true');
        assert.equal(await wizard.locator('.ct-cluster-config-wizard__type-card[aria-pressed="true"]').count(), 1);
        await wizard.locator('.ct-cluster-config-wizard__type-card').filter({has: page.getByText('ABLESTACK-HCI', {exact: true})}).click();
        await page.screenshot({path: path.join(captures, 'cluster-types-' + expected + '-' + Boolean(ui.cluster_type_powerflex) + '.png')});
        await wizard.getByRole('button', {name: 'Close', exact: true}).click();
        await wizard.waitFor({state: 'hidden'});
      }
      await page.evaluate(status => { window.__responses['/api/v1/cube/deploy/status'] = status; }, completedStatus);
      const stageSummary = page.locator('.ct-deploy-ribbon__copy');
      for (const kind of ['scvm', 'ccvm']) {
        await page.evaluate((kind) => {
          const id = 'a'.repeat(32);
          window.__responses['/api/v1/cube/deploy/status'].data.raw[kind + '_bootstrap_status'] = 'false';
          window.__responses['/api/v1/cube/' + kind + '/bootstrap'] = {code: 202, bridge_job: id};
          window.__responses['/api/v1/cube/_tasks/' + id] = {code: 200, job: {status: 'running'}};
          window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: [{job_id: id, kind: 'center-bootstrap', status: 'running', cancellable:true, message: '구성 작업을 진행합니다.', logs: ['Glue 구성 스크립트를 실행합니다.']}]};
        }, kind);
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
        if (!await page.locator('.ct-deploy-details').evaluate((node) => node.open)) {
          await page.locator('.ct-deploy-details > summary').click();
        }
        const title = kind === 'scvm' ? '스토리지센터 구성' : '클라우드센터 구성';
        await stageSummary.getByText(`${title}을 기다리는 중입니다.`, {exact: true}).waitFor();
        await page.locator('.ct-deploy-ribbon__stage--current').filter({has: page.getByText(title, {exact: true})}).click();
        const dialog = page.getByRole('dialog', { name: title, exact: true });
        await dialog.getByRole('button', { name: '구성', exact: true }).click();
        await dialog.locator('pre').filter({hasText: 'Glue 구성 스크립트를 실행합니다.'}).waitFor();
        assert.ok(await page.evaluate((kind) => window.__requests.some((call) =>
          call.request.path === '/api/v1/cube/' + kind + '/bootstrap' && call.request.body.run_script === true), kind), 'center configuration starts its bootstrap');
        if (kind === 'scvm') {
          const fsid = '76543210-abcd-4321-9876-0123456789ab';
          await page.evaluate(() => {
            const task = window.__responses['/api/v1/cube/_tasks'].jobs[0];
            task.status = 'failed'; task.message = 'scvm1의 process-exporter 설정 파일이 없습니다.\n자세한 내용은 /var/log/scvm_bootstrap.log에서 확인해 주세요.';
            window.__responses['/api/v1/cube/_tasks/' + task.job_id] = {code:200,job:{...task}};
          });
          await dialog.getByText('scvm1의 process-exporter 설정 파일이 없습니다.', {exact:true}).waitFor();
          await dialog.getByText('자세한 내용은 /var/log/scvm_bootstrap.log에서 확인해 주세요.', {exact:true}).waitFor();
          await page.locator('.pf-v6-c-expandable-section__toggle').filter({hasText:'로그 표시'}).waitFor();
          await page.evaluate((fsid) => {
            const task = window.__responses['/api/v1/cube/_tasks'].jobs[0];
            window.__storageReconfigurePlan = {fsid, targets: ['ablecube1', 'ablecube2', 'scvm1', 'scvm2']};
            task.status='running'; task.message='구성 작업을 진행합니다.';
            window.__responses['/api/v1/cube/_tasks/' + task.job_id] = {code:200,job:{...task}};
          }, fsid);
          const retry = dialog.getByRole('button',{name:'다시 구성',exact:true});
          await retry.click();
          await dialog.getByText(fsid, {exact:true}).waitFor();
          assert.equal(await retry.isDisabled(), true);
          assert.equal(await page.evaluate(() => window.__requests.some(call => call.request.body?.reconfigure_fsid !== undefined)), false);
          await dialog.getByRole('checkbox', {name:'삭제할 FSID와 대상 노드를 확인했습니다.'}).check();
          await retry.click();
          await page.waitForFunction((fsid) => window.__requests.some(call => call.request.body?.reconfigure_fsid === fsid), fsid);
          await dialog.getByRole('button',{name:'작업 중단',exact:true}).click();
          const stopDialog=page.getByRole('dialog',{name:'실행 중인 작업 중단',exact:true});
          await stopDialog.getByText(/이미 적용된 설정은 되돌리지 않습니다/).waitFor();
          await stopDialog.getByRole('button',{name:'계속 진행',exact:true}).click();
          assert.equal(await page.evaluate(() => window.__requests.filter(call=>call.request.path.endsWith('/cancel')).length),0);
          await dialog.getByRole('button',{name:'작업 중단',exact:true}).click();
          await stopDialog.getByRole('button',{name:'작업 중단',exact:true}).click();
          await stopDialog.waitFor({state:'hidden'});
          await dialog.getByRole('button',{name:'중단 요청됨',exact:true}).waitFor();
          assert.equal(await dialog.getByRole('button',{name:'중단 요청됨',exact:true}).isDisabled(),true);
          await page.screenshot({path:path.join(captures,'scvm-task-cancelling.png')});
          await page.evaluate(() => {
            const task=window.__responses['/api/v1/cube/_tasks'].jobs[0];
            task.status='cancelled';task.message='작업이 중단되었습니다. 실제 구성을 확인한 후 다시 시도해 주세요.';
            window.__responses['/api/v1/cube/_tasks/'+task.job_id]={code:200,job:{...task}};
          });
          await dialog.getByText('작업이 중단되었습니다. 실제 구성을 확인한 후 다시 시도해 주세요.',{exact:true}).waitFor();
          assert.equal(await dialog.getByRole('button',{name:'취소',exact:true}).isEnabled(),true);
          await page.screenshot({path:path.join(captures,'scvm-task-cancelled-retry.png')});
          await page.evaluate(() => {
            const task=window.__responses['/api/v1/cube/_tasks'].jobs[0];
            window.__storageReconfigurePlan = {fsid: '', targets: ['ablecube1', 'scvm1']};
            task.status='running';task.message='구성 작업을 진행합니다.';
            window.__responses['/api/v1/cube/_tasks/'+task.job_id]={code:200,job:{...task}};
          });
          await retry.click();
          await page.waitForFunction(() => window.__requests.some(call => call.request.body?.reconfigure_fsid === ''));
        }
        await page.evaluate(() => { window.__responses['/api/v1/cube/_tasks/' + 'a'.repeat(32)] = {code: 200, job: {status: 'succeeded', result: {code: 200}}}; });
        await dialog.getByRole('button', { name: '닫기', exact: true }).click();
        await dialog.waitFor({state: 'hidden'});
        await page.evaluate((kind) => {
          window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: []};
          window.__responses['/api/v1/cube/deploy/status'].data.raw[kind + '_bootstrap_status'] = 'true';
        }, kind);
      }
      const taskTitle = (message) => page.locator('.pf-v6-c-alert__title').filter({hasText: message});
      const preparedStatus = structuredClone(completedStatus);
      Object.assign(preparedStatus.data.raw, {
        ccfg_status: 'true', scvm_status: 'not deployed', scvm_bootstrap_status: 'false', sc_status: '',
        ccvm_status: 'not deployed', ccvm_bootstrap_status: 'false', wall_monitoring_status: 'false',
      });
      Object.assign(preparedStatus.data, {stage: 'storage_vm_configure', message_key: 'storage_vm_not_deployed', available_actions: ['deploy_storage_vm']});
      await page.evaluate((status) => {
        window.__responses['/api/v1/cube/deploy/status'] = status;
        window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: [{
          job_id: 'b'.repeat(32), status: 'running', message: '클러스터 구성 준비를 적용하고 있습니다.',
          logs: ['클러스터 구성과 호스트 통신 등록을 적용합니다.'],
        }]};
      }, preparedStatus);
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await page.locator('.ct-deploy-details[open] .ct-deploy-ribbon__stage--current').filter({hasText: '스토리지센터 가상머신 배포'}).waitFor();
      await taskTitle('클러스터 구성 준비를 적용하고 있습니다.').waitFor();
      await page.evaluate(() => {
        const task = window.__responses['/api/v1/cube/_tasks'].jobs[0];
        task.status = 'succeeded'; task.message = '클러스터 구성 준비가 완료되었습니다.';
      });
      await taskTitle('클러스터 구성 준비를 적용하고 있습니다.').waitFor({state: 'hidden'});
      assert.equal(await taskTitle('클러스터 구성 준비가 완료되었습니다.').count(), 0, 'successful task logs close automatically on the dashboard');
      assert.equal(await page.locator('.ct-deploy-details').evaluate((node) => node.open), true, 'cluster preparation does not collapse the remaining deployment steps');
      await page.screenshot({path: path.join(captures, 'cluster-prepare-success-next-step.png'), fullPage: true});
      // A fresh visit must also keep the next step visible without restoring a successful log banner.
      responses['/api/v1/cube/deploy/status'] = preparedStatus;
      responses['/api/v1/cube/_tasks'] = {code: 200, jobs: [{job_id: 'b'.repeat(32), status: 'succeeded', message: '클러스터 구성 준비가 완료되었습니다.', logs: []}]};
      await page.reload();
      await page.locator('.ct-deploy-details[open] .ct-deploy-ribbon__stage--current').filter({hasText: '스토리지센터 가상머신 배포'}).waitFor();
      await page.waitForFunction(() => window.__requests.some((call) => call.request.path === '/api/v1/cube/_tasks'));
      assert.equal(await taskTitle('클러스터 구성 준비가 완료되었습니다.').count(), 0, 'successful logs stay hidden after reload');
      await page.getByText('ABLESTACK 설치 및 구성 단계', {exact: true}).waitFor();
      for (const kind of ['scvm', 'ccvm']) {
        const status = structuredClone(kind === 'scvm' ? preparedStatus : completedStatus);
        const label = kind === 'scvm' ? '스토리지센터 가상머신 배포' : '클라우드센터 가상머신 배포';
        if (kind === 'ccvm') {
          Object.assign(status.data.raw, {ccvm_status: 'not deployed', ccvm_bootstrap_status: 'false', wall_monitoring_status: 'false'});
          Object.assign(status.data, {stage: 'cloud_vm_configure', message_key: 'cloud_vm_not_deployed', available_actions: ['deploy_cloud_vm']});
        }
        await page.evaluate((status) => { window.__responses['/api/v1/cube/deploy/status'] = status; }, status);
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
        const step = page.locator('.ct-deploy-ribbon__stage--current').filter({hasText: label});
        await step.waitFor();
        await stageSummary.getByText(`${label}를 기다리는 중입니다.`, {exact: true}).waitFor();
        await page.screenshot({path: path.join(captures, kind + '-deployment-step.png')});
        const bootstrapCalls = await page.evaluate(() => window.__requests.filter((call) => call.request.path.endsWith('/bootstrap')).length);
        await step.click();
        const wizard = page.getByRole('dialog', {name: label + ' 마법사', exact: true});
        await wizard.waitFor();
        assert.equal(await page.getByRole('dialog', {name: kind === 'scvm' ? '스토리지센터 구성' : '클라우드센터 구성', exact: true}).count(), 0, 'deployment opens the VM wizard, not the bootstrap confirmation');
        if (kind === 'scvm') {
          await wizard.getByRole('button', {name:'다음',exact:true}).click();
          await wizard.getByRole('button', {name:'다음',exact:true}).click();
          await wizard.getByRole('button',{name:'건너뛰기',exact:true}).click();
          await wizard.locator('.ct-storage-vm-wizard__disk-list input[type="checkbox"]').first().waitFor();
          assert.equal(await wizard.locator('.ct-storage-vm-wizard__disk-list input:checked').count(), 0, 'reopening the wizard clears previous disk selections');
        }
        await wizard.getByRole('button', {name: 'Close', exact: true}).click();
        const cancel = page.getByRole('dialog', {name: /배포 취소 확인/});
        await cancel.getByRole('button', {name: '실행', exact: true}).click();
        await wizard.waitFor({state: 'hidden'});
        assert.equal(await page.evaluate(() => window.__requests.filter((call) => call.request.path.endsWith('/bootstrap')).length), bootstrapCalls, 'opening the deployment wizard never starts bootstrap');
      }
      await page.evaluate((status) => {
        status.data.raw.wall_monitoring_status = 'false';
        window.__responses['/api/v1/cube/deploy/status'] = status;
      }, completedStatus);
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await stageSummary.getByText('모니터링센터 구성을 기다리는 중입니다.', {exact: true}).waitFor();
      await page.evaluate(() => {
        window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: [{
          job_id: 'c'.repeat(32), status: 'failed', message: '클러스터 구성 준비에 실패했습니다.', logs: ['호스트 연결 상태를 확인해 주세요.'],
        }]};
      });
      await taskTitle('클러스터 구성 준비에 실패했습니다.').waitFor();
      await page.getByText('호스트 연결 상태를 확인해 주세요.', {exact: true}).waitFor();
      await page.evaluate((status) => {
        window.__responses['/api/v1/cube/_tasks'] = {code: 200, jobs: []};
        window.__responses['/api/v1/cube/deploy/status'] = status;
      }, completedStatus);
      responses['/api/v1/cube/deploy/status'] = completedStatus;
      responses['/api/v1/cube/_tasks'] = {code: 200, jobs: []};
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await page.waitForFunction(() => document.querySelector('.ct-deploy-details')?.open === false);
      await taskTitle('클러스터 구성 준비에 실패했습니다.').waitFor({state: 'hidden'});
      const scvmCard = page.locator('.ct-status-card').filter({hasText: '스토리지센터 가상머신 상태'});
      const scvmMenu = page.locator('.ct-status-card__dropdown').filter({hasText: '스토리지센터VM 삭제'});
      const scvmDelete = scvmMenu.getByRole('menuitem', {name: '스토리지센터VM 삭제', exact: true});
      const scvmDeploy = scvmMenu.getByRole('menuitem', {name: '스토리지센터VM 배포', exact: true});
      const openScvmMenu = () => scvmCard.getByRole('button', {name: '카드 메뉴 열기'}).click();
      const scvmStatusPath = '/api/v1/cube/scvm/status';
      const scvmLifecyclePath = '/api/v1/cube/scvm/lifecycle';
      const simulateScvmStatus = (scvm_status) => page.evaluate(({path, scvm_status}) => {
        window.__responses[path] = {code: 200, data: {scvm_status}};
      }, {path: scvmStatusPath, scvm_status});
      await simulateScvmStatus('N/A');
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await scvmCard.getByText('스토리지센터 가상머신 상태 정보를 확인할 수 없습니다.', {exact: true}).waitFor();
      await openScvmMenu();
      assert.equal(await scvmDelete.isDisabled(), true, 'unknown registration cannot be deleted');
      assert.equal(await scvmDeploy.count(), 0, 'unknown registration cannot be redeployed');
      await page.keyboard.press('Escape');
      await simulateScvmStatus('shut off');
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await scvmCard.getByText('스토리지센터 가상머신이 정지 상태입니다.', {exact: true}).waitFor();
      await openScvmMenu();
      assert.equal(await scvmDeploy.count(), 0, 'a stopped VM is still registered');
      await scvmDelete.click();
      await simulateScvmStatus('not deployed');
      await page.evaluate((path) => { window.__responses[path] = {code: 200, val: true}; }, scvmLifecyclePath);
      await page.getByRole('dialog', {name: '스토리지 센터 가상머신 상태 변경'}).getByRole('button', {name: '삭제', exact: true}).click();
      const deleted = page.getByRole('dialog', {name: '스토리지센터VM 삭제', exact: true});
      await deleted.getByText('스토리지센터 VM이 삭제되었습니다.', {exact: true}).waitFor();
      await deleted.getByRole('button', {name: '완료', exact: true}).click();
      await scvmCard.getByText('미배포', {exact: true}).waitFor();
      const scvmChoice = page.getByRole('dialog', {name: '스토리지센터VM 배포 방식 선택'});
      const freshWizard = page.getByRole('dialog', {name: '스토리지센터 가상머신 배포 마법사', exact: true});
      const recoveryOverview = page.locator('.ct-deploy-details');
      const showScvmStage = async (message, scvmStatus, actions) => {
        await page.evaluate(({status, message, scvmStatus, actions}) => {
          Object.assign(status.data, {message_key: message, available_actions: actions});
          Object.assign(status.data.raw, {scvm_status: scvmStatus, scvm_group_ready: scvmStatus === 'running', scvm_bootstrap_status: 'false'});
          window.__responses['/api/v1/cube/deploy/status'] = status;
        }, {status: completedStatus, message, scvmStatus, actions});
        await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      };
      await showScvmStage('storage_vm_recovery_required', 'not deployed', ['recover_storage_vm']);
      await recoveryOverview.getByRole('button', {name: '기존 VM 복구 또는 새 VM 배포', exact: true}).click();
      assert.equal(await recoveryOverview.getByRole('button', {name: '스토리지센터', exact: true}).count(), 0);
      await scvmChoice.getByRole('button', {name: '기존 VM 복구', exact: true}).waitFor();
      await scvmChoice.getByRole('button', {name: '새 VM 배포', exact: true}).waitFor();
      await scvmChoice.getByRole('button', {name: '취소', exact: true}).click();
      await showScvmStage('storage_vm_not_configured', 'running', ['configure_storage_vm']);
      await recoveryOverview.getByRole('button', {name: '스토리지센터 구성', exact: true}).waitFor();
      assert.equal(await recoveryOverview.getByRole('button', {name: '스토리지센터', exact: true}).count(), 0);
      await page.evaluate((status) => { window.__responses['/api/v1/cube/deploy/status'] = status; }, completedStatus);
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await recoveryOverview.locator('summary').filter({hasText: 'ABLESTACK 클러스터 요약'}).waitFor();
      const backupNotice = freshWizard.locator('.pf-v6-c-alert__title').filter({hasText: '복구에 필요한 VM 설정 또는 시스템 디스크를 찾을 수 없어 새 VM 배포로 진행합니다.'});
      const closeFreshWizard = async () => {
        await freshWizard.getByRole('button', {name: 'Close', exact: true}).click();
        await page.getByRole('dialog', {name: /배포 취소 확인/}).getByRole('button', {name: '실행', exact: true}).click();
        await freshWizard.waitFor({state: 'hidden'});
        await scvmCard.getByText('미배포', {exact: true}).waitFor();
      };
      await openScvmMenu();
      assert.equal(await scvmDelete.isDisabled(), true, 'deleted VM cannot be deleted again');
      await scvmDeploy.click();
      await scvmChoice.getByRole('button', {name: '새 VM 배포', exact: true}).click();
      await freshWizard.waitFor();
      assert.equal(await backupNotice.count(), 0, 'direct fresh deployment does not claim backup is missing');
      await freshWizard.getByRole('button', {name: '다음', exact: true}).click();
      await freshWizard.getByRole('button', {name: '다음', exact: true}).click();
      await freshWizard.getByRole('button', {name: '건너뛰기', exact: true}).click();
      await freshWizard.getByRole('radio', {name: 'Disk Passthrough', exact: true}).check();
      const disk = freshWizard.getByRole('checkbox', {name: '/dev/sdb · 900G · ATA Fixture SSD', exact: true});
      await disk.waitFor();
      assert.equal(await disk.isChecked(), false, 'fresh deployment leaves data disks unselected');
      await disk.check();
      await freshWizard.getByRole('button', {name: '다음', exact: true}).click();
      await freshWizard.getByText('관리 NIC용 Bridge', {exact: false}).first().waitFor();
      await closeFreshWizard();

      await page.evaluate((path) => { window.__responses[path] = {code: 200, val: {restore_available: false}}; }, scvmLifecyclePath);
      await openScvmMenu();
      await scvmDeploy.click();
      await scvmChoice.getByRole('button', {name: '기존 VM 복구', exact: true}).click();
      await backupNotice.waitFor();
      await closeFreshWizard();

      await page.evaluate((path) => { window.__responses[path] = {code: 200, val: true}; }, scvmLifecyclePath);
      await openScvmMenu();
      await scvmDeploy.click();
      await scvmChoice.getByRole('button', {name: '기존 VM 복구', exact: true}).click();
      const restoredScvm = page.getByRole('dialog', {name: '스토리지센터VM 복구', exact: true});
      await restoredScvm.getByText('스토리지센터 VM이 복구되었습니다.', {exact: true}).waitFor();
      assert.equal(await freshWizard.count(), 0, 'existing VM recovery bypasses the fresh deployment wizard');
      await restoredScvm.getByRole('button', {name: '완료', exact: true}).click();
      await page.evaluate(({path, initial}) => { window.__responses[path] = initial; }, {path: scvmStatusPath, initial: responses[scvmStatusPath]});
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await page.setViewportSize({ width: 390, height: 844 });
      const mobileColumns = await page.locator('.ct-status-card').evaluateAll((cards) => new Set(cards.map((card) => Math.round(card.getBoundingClientRect().x))).size);
      assert.equal(mobileColumns, 1, 'mobile cards use a single column');
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), 'mobile page has no horizontal overflow');
      await page.screenshot({ path: path.join(captures, product + '-mobile.png'), fullPage: true });
      await page.setViewportSize({ width: 1440, height: 1100 });
      const deployDetails = page.locator('.ct-deploy-details');
      const detailsWasOpen = await deployDetails.evaluate((details) => details.open);
      if (!detailsWasOpen) await deployDetails.locator('summary').click();
      const storageError = 'Glue 명령어 실행에 실패했습니다.\n호스트의 Glue 설정 파일을 확인해 주세요.';
      await page.evaluate((message) => {
        window.__storageCenterPopupUrls = [];
        window.open = (url) => { window.__storageCenterPopupUrls.push(url); return null; };
        window.__responses['/api/v1/cube/url?option=storageCenter'] = {
          code: 500, bridge_error: true, message: message.replace('\n', '<br>'),
        };
      }, storageError);
      await page.getByRole('button', {name: '스토리지센터', exact: true}).click();
      const storageNotice = page.locator('.ct-status-action-notice');
      await storageNotice.getByText('Glue 명령어 실행에 실패했습니다.', {exact: false}).waitFor();
      assert.equal(await storageNotice.innerText(), storageError, 'the storage connection warning uses Glue and renders on two lines');
      assert.deepEqual(await page.evaluate(() => window.__storageCenterPopupUrls), []);
      if (!detailsWasOpen) await deployDetails.locator('summary').click();
      await page.evaluate(() => { window.__responses['/api/v1/cube/ccvm/status'] = { code: 200, data: { State: 'not deployed' } }; });
      const previousVmQueries = await page.evaluate(() => window.__requests.filter((call) => call.request.path === '/api/v1/cube/ccvm/status').length);
      await page.getByRole('button', { name: '상태 새로고침' }).click();
      await page.waitForFunction((previous) => window.__requests.filter((call) => call.request.path === '/api/v1/cube/ccvm/status').length > previous, previousVmQueries);
      const card = page.locator('.ct-status-card').filter({ hasText: '클라우드센터 가상머신 상태' });
      await card.getByText('미배포', {exact: true}).waitFor();
      await card.getByText('클라우드센터 가상머신이 배포되지 않았습니다.', {exact: true}).waitFor();
      const storageTitle = page.locator('.ct-status-card__title-main').getByText('스토리지센터 클러스터 상태', {exact: true});
      const titleFontSize = await storageTitle.evaluate(node => getComputedStyle(node).fontSize);
      await page.evaluate(() => {
        const response = structuredClone(window.__responses['/api/v1/cube/deploy/status']);
        response.data.os_type = '';
        response.data.stage = 'cluster_config_prepare';
        response.data.raw.ccfg_status = 'false';
        response.data.message_key = 'cluster_config_required';
        response.data.available_actions = ['manage_license', 'download_config_file', 'prepare_cluster_config'];
        window.__responses['/api/v1/cube/deploy/status'] = response;
      });
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await page.getByText('다음 단계', {exact: true}).waitFor();
      assert.equal(await page.getByText('진행 필요', {exact: true}).count(), 0);
      assert.equal(await page.getByRole('button', {name: /올인원/}).count(), 0, 'all-in-one buttons stay hidden on an unfinished cluster');
      for (const viewport of [{width: 2260, height: 980}, {width: 1440, height: 560}, {width: 390, height: 844}]) {
        await page.setViewportSize(viewport);
        const toggle = page.getByRole('button', {name: '관리 도구', exact: true});
        await toggle.scrollIntoViewIfNeeded();
        await toggle.click();
        const menu = page.locator('.ct-deploy-management-menu');
        await menu.getByRole('menuitem', {name: '설정파일 다운로드', exact: true}).waitFor();
        await menu.getByRole('menuitem', {name: '라이선스 관리', exact: true}).waitFor();
        await menu.getByRole('menuitem', {name: '구축 결과 보고서 생성', exact: true}).waitFor();
        await menu.getByRole('menuitem', {name: '보안 증적 다운로드', exact: true}).waitFor();
        await menu.getByRole('menuitem', {name: 'ABLESTACK 업데이트', exact: true}).waitFor();
        await page.waitForFunction(() => {
          const menu = document.querySelector('.ct-deploy-management-menu');
          if (!menu) return false;
          const rect = menu.getBoundingClientRect();
          return Number(getComputedStyle(menu).opacity) === 1 && rect.top >= 0 && rect.left >= 0 && rect.right <= innerWidth + 1 && rect.bottom <= innerHeight + 1;
        });
        assert.equal(await menu.evaluate((node) => node.closest('.pf-v6-c-page__main') === null), true, 'menu escapes the scroll container');
        await menu.getByRole('menuitem', {name: 'ABLESTACK 업데이트', exact: true}).scrollIntoViewIfNeeded();
        await page.screenshot({path: path.join(captures, 'management-menu-' + viewport.width + 'x' + viewport.height + '.png')});
        await page.keyboard.press('Escape');
        await menu.waitFor({state: 'hidden'});
      }
      await page.setViewportSize({width: 1440, height: 1100});
      await page.getByRole('button', {name: '관리 도구', exact: true}).click();
      await page.locator('.ct-deploy-management-menu').getByRole('menuitem', {name: '라이선스 관리', exact: true}).click();
      await page.getByText('라이선스가 등록되어 있습니다.', {exact: true}).waitFor();
      await page.getByRole('button', {name: '취소', exact: true}).click();
      await page.locator('.ct-license-management-modal').waitFor({state: 'hidden'});
      const connectionError = '클라우드센터 웹 서비스에 연결할 수 없습니다.\n클라우드센터 서비스 상태를 확인하거나 잠시 후 다시 시도해 주세요.';
      await page.evaluate((message) => {
        window.__centerPopupUrls = [];
        window.open = (url) => {
          window.__centerPopupUrls.push(url);
          return window.__blockCenterPopup ? null : { opener: window };
        };
        window.__responses['/api/v1/cube/url?option=cloudCenter'] = {
          code: 500, bridge_error: true, message,
        };
      }, connectionError);
      const connect = page.getByRole('button', {name: '클라우드센터', exact: true});
      await connect.click();
      const connectionNotice = page.locator('.ct-status-action-notice');
      await connectionNotice.getByText(connectionError.replace('\n', ' '), {exact: true}).waitFor();
      assert.equal(await connectionNotice.innerText(), connectionError.replace('\n', ' '));
      assert.deepEqual(await connectionNotice.evaluate(node => {
        const styles = getComputedStyle(node);
        const range = document.createRange();
        range.selectNodeContents(node);
        return {fontSize: styles.fontSize, alignment: styles.textAlign, lines: range.getClientRects().length};
      }), {fontSize: titleFontSize, alignment: 'center', lines: 1});
      await assertReadable(connectionNotice, 'cloud-center connection warning');
      await page.setViewportSize({width: 390, height: 844});
      assert.equal(await connectionNotice.evaluate(node => node.scrollWidth <= node.clientWidth), true);
      await page.setViewportSize({width: 1440, height: 1100});
      assert.deepEqual(await page.evaluate(() => window.__centerPopupUrls), [], 'unavailable services do not open a popup');
      const cloudCenterUrl = 'https://192.0.2.30:18443/';
      await page.evaluate((url) => {
        window.__responses['/api/v1/cube/url?option=cloudCenter'] = {code: 200, val: {cloudCenter: url}};
      }, cloudCenterUrl);
      await connect.click();
      await page.waitForFunction(() => window.__centerPopupUrls.length === 1);
      assert.deepEqual(await page.evaluate(() => window.__centerPopupUrls), [cloudCenterUrl], 'successful connections open the resolved address directly');
      await page.evaluate(() => { window.__blockCenterPopup = true; });
      await connect.click();
      const fallback = connectionNotice.getByRole('link', {name: '클라우드센터 연결 열기'});
      await fallback.waitFor();
      assert.equal(await fallback.getAttribute('href'), cloudCenterUrl, 'popup blocking leaves a direct link');
      await page.evaluate(() => { window.__permission.allowed = false; window.__permission.callbacks.forEach((callback) => callback()); });
      const accessWarning = page.locator('.pf-v6-c-alert__title').filter({ hasText: '관리자 접근을 활성화해 주세요.' });
      await accessWarning.waitFor();
      assert.equal((await accessWarning.innerText()).trim().split('\n').at(-1), '관리자 접근을 활성화해 주세요.');
      assert.equal(await page.locator('.ct-status-card').count(), 0, 'revoked access removes all status cards');
    }
    if (product === 'standalone') {
      await page.evaluate(() => {
        const response = window.__responses['/api/v1/cube/deploy/status'];
        response.data.raw.local_configure = 'false';
        response.data.stage = 'local_storage_configure';
        response.data.message_key = 'local_storage_not_configured';
        response.data.available_actions = ['configure_local_storage'];
      });
      await page.getByRole('button', {name: '상태 새로고침', exact: true}).click();
      await page.locator('.ct-deploy-details[open]').waitFor();
      await page.getByRole('button', {name: '로컬 스토리지 구성', exact: true}).click();
      const dialog = page.getByRole('dialog', {name: '로컬 스토리지 구성', exact: true});
      assert.equal(await dialog.getByRole('button', {name: '구성', exact: true}).isDisabled(), true);
      await dialog.locator('#local-storage-disks').fill('/dev/disk/by-id/fixture-storage-disk');
      await dialog.locator('#local-storage-confirm').check();
      await dialog.getByRole('button', {name: '구성', exact: true}).click();
      await dialog.locator('.pf-v6-c-alert__title').filter({hasText: '로컬 스토리지 구성이 완료되었습니다.'}).waitFor();
      assert.ok(await page.evaluate(() => window.__requests.some((call) => call.request.path === '/api/v1/cube/local/manage')));
      await dialog.getByRole('button', {name: '닫기', exact: true}).click();
      await dialog.waitFor({state: 'hidden'});
    }
    assert.ok(await page.evaluate(() => window.__requests.every((call) => call.request.path !== '/api/v1/cube/deploy/run')), 'manual workflows never start all-in-one deployment');
    assert.deepEqual(errors, [], product + ': no runtime exceptions');
    console.log(product + ': dashboard, license registration, permissions and screenshots passed');
    await page.close();
  }
  console.log('Screenshots: ' + captures);
} finally {
  await browser?.close();
  server.close();
}
