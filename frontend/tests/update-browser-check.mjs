// Render the real update modal with simulated backend responses only.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { sassPlugin } from 'esbuild-sass-plugin';
import { mkdtemp, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { chromium } from 'playwright-core';

const frontend = fileURLToPath(new URL('../', import.meta.url));
const output = await mkdtemp(path.join(os.tmpdir(), 'ablestack-update-ui-'));
await build({
  absWorkingDir: frontend,
  stdin: {contents: `
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import '@patternfly/patternfly/patternfly.css';
    import './src/status/status.scss';
    import Modal from './src/status/ablestack-update-modal.tsx';
    createRoot(document.getElementById('app')).render(<Modal isOpen onClose={() => {}} onCompleted={(message) => window.__completed.push(message)} />);
  `, resolveDir: frontend, loader: 'tsx'},
  bundle: true, outfile: path.join(output, 'app.js'), platform: 'browser',
  loader: {'.woff2': 'file', '.woff': 'file', '.ttf': 'file', '.svg': 'file'},
  plugins: [sassPlugin({silenceDeprecations: ['legacy-js-api', 'import', 'global-builtin', 'color-functions']}),
    {name: 'fixture-cockpit', setup(builder) {
      builder.onLoad({filter: /platform\/cockpit\.ts$/}, () => ({contents: 'export default window.__fixtureCockpit;', loader: 'ts'}));
    }}],
});
await writeFile(path.join(output, 'index.html'), `<!doctype html><html lang="ko"><head><meta charset="utf-8"><link rel="stylesheet" href="app.css"></head><body>
<div id="app"></div><script>
window.__completed=[]; window.__requests=[]; window.__kernelMismatch=false; window.__jsonPlan=false;
const clusterType = new URLSearchParams(location.search).get('cluster') || 'ablestack-hci';
window.__fixtureCockpit={spawn(){let resolve;const process=new Promise(done=>resolve=done);process.input=function(payload){
  const request=JSON.parse(payload);window.__requests.push(request);const type=request.body?.update_type||'all';
  if(request.path==='/api/v1/version'){resolve(JSON.stringify({code:200,kernel_version:'5.14.0-new',os_version:'ABLESTACK Current'}));return;}
  if(request.path==='/api/v1/cube/cluster/config'){resolve(JSON.stringify({clusterConfig:{type:clusterType}}));return;}
  if(request.body.action==='log'){resolve(JSON.stringify({code:200,val:{log_file:'/var/log/ablestack-update.log',
    text:'[2026-11-17 09:45:33] 호스트 업데이트 완료\\n[2026-11-17 09:46:04] ERROR: 호스트 업데이트 후 커널 로그에 스토리지 오류가 감지되었습니다.'}}));return;}
  if(type==='tools'&&window.__kernelMismatch){resolve(JSON.stringify({code:500,val:'현재 커널 버전(5.14.0-old)이 맞지 않아 설치할 수 없습니다. 대상 커널: 5.14.0-new'}));return;}
  const background=type!=='tools'&&request.body.action==='run';
  resolve(JSON.stringify({code:200,val:{mount_path:request.body.mount_path,copy_path:'/opt/ABLESTACK_UPDATE',
    current_ablestack_version:'ABLESTACK Current',target_ablestack_version:'ABLESTACK Next',
    current_kernel:'5.14.0-new',target_kernel:'5.14.0-new',update_type:type,package_count:window.__jsonPlan?3:37,
    cluster_type:clusterType,maintenance_supported:clusterType!=='ablestack-standalone',
    rpm_only:window.__jsonPlan,role_packages:window.__jsonPlan?{
      host:['cloudstack-agent.x86_64','curl.x86_64'],scvm:[],ccvm:['cloudstack-management.noarch']}:null,
    work_update_script:'/opt/ABLESTACK_UPDATE/update/'+(type==='tools'?'update-qemu-exec-tools.sh':'update-all.sh'),
    background,log_file:'/var/log/ablestack-update.log',
    message:background?'전체 업데이트를 백그라운드에서 시작했습니다.':'ABLESTACK Tools 업데이트 실행이 완료되었습니다.'}}));
};return process;}};
</script><script src="app.js"></script></body></html>`);

const browser = await chromium.launch({headless: true, executablePath:
  process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
let page;
try {
  page = await browser.newPage({viewport: {width: 1280, height: 1100}});
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const open = async (clusterType = 'ablestack-hci') => {
    const url = pathToFileURL(path.join(output, 'index.html'));
    url.searchParams.set('cluster', clusterType);
    await page.goto(url.href);
    await page.getByRole('dialog', {name: 'ABLESTACK 업데이트'}).waitFor();
  };
  await open();
  await page.getByText('HCI', {exact: true}).waitFor();
  assert.equal(await page.getByRole('tab').count(), 4);
  const tooltip = page.getByRole('tooltip');
  assert.equal(await tooltip.count(), 0);
  const maintenanceHelp = page.getByRole('button', {name: '호스트 유지보수 모드 설명'});
  await maintenanceHelp.focus();
  await tooltip.getByText('호스트 패치 전에 유지보수 모드로 진입하고, 업데이트가 완료되면 유지보수 모드를 해제합니다.', {exact: true}).waitFor();
  await maintenanceHelp.blur();
  await tooltip.waitFor({state: 'hidden'});
  await page.getByRole('button', {name: 'HA 비활성화 설명'}).hover();
  await tooltip.getByText('업데이트 전 클러스터 및 호스트 HA를 비활성화 합니다. 업데이트가 완료되면 HA를 활성화 합니다.', {exact: true}).waitFor();
  await page.mouse.move(0, 0);
  await tooltip.waitFor({state: 'hidden'});
  await page.getByRole('region', {name: '업데이트 로그'}).getByText(/호스트 업데이트 후 커널 로그에 스토리지 오류/).waitFor();
  await page.getByRole('tab', {name: /^ABLESTACK Tools 업데이트/}).click();
  assert.equal(await page.getByRole('switch', {name: '호스트 유지보수 모드'}).count(), 0);
  assert.equal(await page.locator('#ablestack-update-mount-path').inputValue(), '/opt/ABLESTACK_UPDATE');
  await page.getByRole('button', {name: '버전 확인', exact: true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText: '업데이트 버전 확인이 완료되었습니다.'}).waitFor();
  assert.equal(await page.getByText('5.14.0-new', {exact: true}).count(), 2);
  await page.getByRole('switch', {name: '업데이트 실행 확인'}).press('Space');
  await page.getByRole('button', {name: '실행', exact: true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText: 'Tools 업데이트 실행이 완료'}).waitFor();
  await page.screenshot({path: path.join(output, 'tools-completed.png')});
  assert.equal(await page.evaluate(() => window.__requests.filter((r) => r.body?.action==='run' && r.body.update_type==='tools').length), 1);

  await open();
  await page.evaluate(() => window.__kernelMismatch = true);
  await page.getByRole('tab', {name: /^ABLESTACK Tools 업데이트/}).click();
  await page.getByRole('button', {name: '버전 확인', exact: true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText: '현재 커널 버전'}).waitFor();
  assert.equal(await page.getByRole('button', {name: '실행', exact: true}).isDisabled(), true);
  await page.screenshot({path: path.join(output, 'tools-kernel-mismatch.png')});
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.body.scrollWidth <= window.innerWidth), true);
  await page.screenshot({path: path.join(output, 'tools-mobile.png'), fullPage: true});

  await page.setViewportSize({width: 1280, height: 1100});
  await open();
  await page.locator('#ablestack-update-mount-path').fill('/mnt/iso');
  await page.getByRole('button', {name: '버전 확인', exact: true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText: '업데이트 버전 확인이 완료되었습니다.'}).waitFor();
  await page.getByRole('switch', {name: '업데이트 실행 확인'}).press('Space');
  assert.equal(await page.getByRole('button', {name: '실행', exact: true}).isDisabled(), true);
  assert.equal(await page.locator('#ablestack-update-mold-password').getAttribute('type'), 'password');
  assert.equal(await page.getByLabel('Mold API 주소', {exact:true}).count(), 0);
  await page.getByLabel('Mold Password', {exact:true}).fill('private-ui-password');
  await page.getByRole('button', {name: '실행', exact: true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText: '백그라운드에서 시작'}).waitFor();
  assert.equal(await page.locator('.ct-ablestack-update-modal__alert.pf-m-success').count(), 0);
  await page.screenshot({path: path.join(output, 'background-started.png')});
  assert.equal(await page.locator('#ablestack-update-mold-password').inputValue(), '');
  const fullRun = await page.evaluate(() => window.__requests.find(r=>r.body?.action==='run'&&r.body.update_type==='all'));
  assert.equal(fullRun.body.mold_credentials.password, 'private-ui-password');
  assert.equal(fullRun.body.mold_credentials.api_url, undefined);
  assert.equal(fullRun.body.no_maintenance, undefined);
  assert.equal(await page.evaluate(() => window.__requests.filter(r=>r.body?.action!=='run').some(r=>r.body?.mold_credentials)), false);
  await open();
  await page.getByRole('tab', {name:'기타 업데이트',exact:true}).click();
  await page.locator('#ablestack-update-mount-path').fill('/mnt/rpm-update');
  await page.getByRole('button', {name:'버전 확인',exact:true}).click();
  await page.getByText('37개',{exact:true}).waitFor();
  const maintenanceSwitch = page.getByRole('switch', {name: '호스트 유지보수 모드'});
  const haSwitch = page.getByRole('switch', {name: 'HA 비활성화', exact: true});
  assert.equal(await maintenanceSwitch.count(), 0);
  await page.getByLabel('Mold Password',{exact:true}).fill('private-other-password');
  await page.getByRole('switch',{name:'업데이트 실행 확인'}).press('Space');
  await page.getByRole('button',{name:'실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'백그라운드에서 시작'}).waitFor();
  const otherRun = await page.evaluate(() => window.__requests.find(r=>r.body?.action==='run'&&r.body.update_type==='packages'));
  assert.equal(otherRun.body.mold_credentials.password,'private-other-password');
  assert.equal(otherRun.body.no_maintenance, true);
  assert.equal(otherRun.body.no_ha, undefined);
  await page.screenshot({path:path.join(output,'other-packages-started.png')});
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.body.scrollWidth<=window.innerWidth),true);
  await page.screenshot({path:path.join(output,'other-packages-mobile.png'),fullPage:true});
  await page.setViewportSize({width:1280,height:1100});
  await open();
  await page.evaluate(()=>window.__jsonPlan=true);
  await page.locator('#ablestack-update-mount-path').fill('/mnt/unified');
  await page.getByRole('button',{name:'버전 확인',exact:true}).click();
  const plan = page.getByLabel('역할별 설치 패키지',{exact:true});
  await plan.getByText('cloudstack-agent.x86_64, curl.x86_64',{exact:true}).waitFor();
  await plan.getByText('대상 없음 · 생략',{exact:true}).waitFor();
  await page.getByText('3개',{exact:true}).waitFor();
  await page.getByText(/ABLESTACK Cube 및 시스템 가상머신의 패키지를 업데이트합니다/).waitFor();
  await page.screenshot({path:path.join(output,'json-plan-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.body.scrollWidth<=window.innerWidth),true);
  await plan.scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,'json-plan-mobile.png'),fullPage:true});

  await page.setViewportSize({width:1280,height:1100});
  await open('ablestack-vm');
  await page.getByText('VM', {exact: true}).waitFor();
  assert.equal(await maintenanceSwitch.isChecked(), true);
  await maintenanceSwitch.press('Space');
  assert.equal(await maintenanceSwitch.isChecked(), false);
  await page.getByRole('tab', {name:'Mold 업데이트',exact:true}).click();
  assert.equal(await maintenanceSwitch.count(), 0);
  await page.locator('#ablestack-update-mount-path').fill('/mnt/mold');
  await page.getByRole('button',{name:'버전 확인',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'업데이트 버전 확인이 완료되었습니다.'}).waitFor();
  await page.getByLabel('Mold Password',{exact:true}).fill('private-mold-password');
  await page.getByRole('switch',{name:'업데이트 실행 확인'}).press('Space');
  await page.getByRole('button',{name:'실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'백그라운드에서 시작'}).waitFor();
  const moldRun = await page.evaluate(() => window.__requests.find(r=>r.body?.action==='run'&&r.body.update_type==='mold'));
  assert.equal(moldRun.body.no_maintenance, true);

  for (const useMaintenance of [true, false]) {
    await open('ablestack-vm');
    await haSwitch.press('Space');
    if (!useMaintenance) await maintenanceSwitch.press('Space');
    await page.locator('#ablestack-update-mount-path').fill('/mnt/iso');
    await page.getByRole('button',{name:'버전 확인',exact:true}).click();
    await page.locator('.pf-v6-c-alert__title').filter({hasText:'업데이트 버전 확인이 완료되었습니다.'}).waitFor();
    const password = page.getByLabel('Mold Password', {exact: true});
    assert.equal(await password.count(), useMaintenance ? 1 : 0);
    if (useMaintenance) await password.fill('private-maintenance-password');
    await page.getByRole('switch',{name:'업데이트 실행 확인'}).press('Space');
    await page.getByRole('button',{name:'실행',exact:true}).click();
    await page.locator('.pf-v6-c-alert__title').filter({hasText:'백그라운드에서 시작'}).waitFor();
    const run = await page.evaluate(() => window.__requests.find(r=>r.body?.action==='run'));
    assert.equal(run.body.no_ha, true);
    assert.equal(run.body.no_maintenance, useMaintenance ? undefined : true);
    assert.equal(Boolean(run.body.mold_credentials), useMaintenance);
  }
  await open('ablestack-standalone');
  await page.getByText('Standalone', {exact: true}).waitFor();
  assert.equal(await maintenanceSwitch.count(), 0);
  assert.equal(await haSwitch.count(), 0);
  assert.equal(await page.getByLabel('Mold Password', {exact: true}).count(), 0);
  await page.locator('#ablestack-update-mount-path').fill('/mnt/standalone');
  await page.getByRole('button',{name:'버전 확인',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'업데이트 버전 확인이 완료되었습니다.'}).waitFor();
  assert.equal(await maintenanceSwitch.count(), 0);
  await page.getByRole('switch',{name:'업데이트 실행 확인'}).press('Space');
  await page.getByRole('button',{name:'실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'백그라운드에서 시작'}).waitFor();
  const standaloneRun = await page.evaluate(() => window.__requests.find(r=>r.body?.action==='run'));
  assert.equal(standaloneRun.body.no_maintenance, true);
  assert.equal(standaloneRun.body.mold_credentials, undefined);
  assert.deepEqual(errors, []);
  console.log('Update modal: HCI, VM, Standalone, Tools, background start, credentials, JSON role plan, and mobile layout passed.');
  console.log('Screenshots: ' + output);
} catch (error) {
  if (page) {
    await page.screenshot({path: path.join(output, 'failed.png'), fullPage: true}).catch(() => {});
    console.error((await page.locator('body').innerText()).slice(-2500));
  }
  console.error('Screenshots: ' + output);
  throw error;
} finally {
  await browser.close();
}
