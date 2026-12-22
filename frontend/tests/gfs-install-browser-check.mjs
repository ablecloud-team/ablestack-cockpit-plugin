// The real GFS form and services run against fixture responses; no disks or hosts are touched.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { sassPlugin } from 'esbuild-sass-plugin';
import { mkdtemp, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { chromium } from 'playwright-core';

const frontend = fileURLToPath(new URL('../', import.meta.url));
const output = await mkdtemp(path.join(os.tmpdir(), 'ablestack-gfs-install-'));
await build({
  absWorkingDir: frontend,
  stdin: {contents: `
    import React from 'react'; import {createRoot} from 'react-dom/client';
    import '@patternfly/patternfly/patternfly.css';
    import Wizard from './src/wizard/gfs-storage-configure-wizard.tsx';
    import GfsDiskActionModal from './src/cards/gfs-disk-action-modal.tsx';
    const existing = {id:'vg/lv',name:'test-gfs',mount:'/mnt/test-gfs',pv:'/dev/vg/lv',vg:'vg',lv:'lv',size:'60 TB',uuid:'fixture',disks:[]};
    const candidate = {id:'lun-1',value:'/dev/mapper/fixture-lun-1',name:'LUN 1',device:'/dev/dm-1',size:'5 TB',pathMode:'Multipath',inUse:false};
    createRoot(document.getElementById('app')).render(location.hash === '#extend' ?
      <GfsDiskActionModal action="extend" isOpen gfsDisks={[existing]} availableDisks={[candidate]}
        onClose={()=>{}} onConfirm={(...args)=>{window.__extension=args;}} /> :
        <Wizard isOpen diskInventoryAction={location.hash === '#hci' ? 'external-gfs' : 'gfs'} onClose={()=>{}} />);
  `, resolveDir: frontend, loader: 'tsx'},
  bundle: true, outfile: path.join(output, 'app.js'), platform: 'browser', jsx: 'automatic',
  loader: {'.woff2':'file','.woff':'file','.ttf':'file','.svg':'file'},
  plugins: [sassPlugin({silenceDeprecations:['legacy-js-api','import','global-builtin','color-functions']}),
    {name:'fixture-cockpit',setup(builder) {
      builder.onLoad({filter:/platform\/cockpit\.ts$/},()=>({contents:'export default window.__fixtureCockpit;',loader:'ts'}));
    }}],
});
const fixture = `
window.__requests=[];
let gfsDiskInitialized=false;
let gfsEraseAttempts=0;
let vmSynced=false;
const options=new URLSearchParams(location.search);
const vmMaps=[1,2,3].map(i=>({id:'/dev/mapper/fixture-lun-'+i,path:'/dev/mapper/fixture-lun-'+i,name:'LUN '+i,
  size:'40 TB',state:'running',type:'mpath',wwn:'fixture-wwn-'+i,...(i===3?{children:[{type:'part'}]}:{})}));
const singleLun={id:'/dev/disk/by-id/wwn-fixture-single',path:'/dev/sdb',name:'Single LUN',type:'disk'};
const groupedLuns=['fixture-vg-a','fixture-vg-b'].map(id=>'/dev/disk/by-id/wwn-'+id);
window.__fixtureCockpit={spawn(){let resolve;const p=new Promise(done=>resolve=done);p.input=function(payload){
  const r=JSON.parse(payload);window.__requests.push(r);let result={code:200};
  if(r.path==='/api/v1/cube/_tasks')result={jobs:[]};
  if(r.path==='/api/v1/cube/system/config')result={code:200,val:{ui:options.has('single')?{vm_storage_single_path:true}:{}}};
  if(r.path==='/api/v1/cube/multipath/sync'){
    if(r.body.action==='sync')vmSynced=true;
    result={code:200,target:'local',results:r.body.action==='sync'?[]:[
      {target:'local',code:200}, {hostname:'fixture-host-1',code:200}
    ]};
  }
  if(r.path==='/api/v1/cube/cluster/config')result={clusterConfig:{type:location.hash==='#hci'?'ablestack-hci':'ablestack-vm',hosts:[1,2,3].map(i=>({hostname:'fixture-host-'+i,ablecube:'192.0.2.'+i}))}};
  if(r.body?.action==='add-hci-gfs')result={code:200,val:{mount_point:'/mnt/glue-gfs-1'}};
  if(r.path==='/api/v1/cube/disk/initialize?scope=gfs')result={code:200,hostname:'fixture-host-1',disks:[
    ...(gfsDiskInitialized?[]:[{path:'/dev/disk/by-id/dm-uuid-mpath-lun3',identity:'fixture-stamp',
      label:'/dev/dm-3 · WWID fixture-lun3 · 40 TiB',can_initialize:true,state:'파티션 있음'}]),
    ...groupedLuns.map((path,i)=>({path,identity:'vg-fixture-'+i,label:'WWID fixture-vg-'+(i===0?'a':'b'),
     can_initialize:true,state:'비활성 LVM · vg_fixture',required_paths:groupedLuns}))
  ]};
  if(r.path==='/api/v1/cube/disk/initialize'&&r.body?.scope==='gfs'){
    gfsDiskInitialized=++gfsEraseAttempts>1;
    result={code:200,success:gfsDiskInitialized,results:[{path:r.body.devices[0].path,
      status:gfsDiskInitialized?'completed':'failed',message:gfsDiskInitialized?'삭제 완료':'장치 갱신 실패'}]};
  }
  if(r.path==='/api/v1/cube/disk?action=external-gfs')result={code:200,val:{blockdevices:[
    {id:'/dev/disk/by-id/dm-uuid-mpath-lun1',path:'/dev/dm-1',name:'LUN 1',size:'40 TiB',type:'mpath'},
    {id:'/dev/disk/by-id/wwn-0x6002',path:'/dev/sdb',name:'LUN 2',size:'40 TiB',type:'disk'},
    {id:'/dev/disk/by-id/dm-uuid-mpath-lun3',path:'/dev/dm-3',name:'LUN 3',size:'40 TiB',type:'mpath',in_use:!gfsDiskInitialized}
  ]}};
  else if(r.path.startsWith('/api/v1/cube/disk?'))result={code:200,val:{blockdevices:[
    singleLun,
    ...(!options.has('needs-sync')||vmSynced?[
      {type:'disk',name:'sdc',children:vmMaps},
      {type:'disk',name:'sdd',children:vmMaps}
    ]:[])
  ]}};
  setTimeout(()=>resolve(JSON.stringify(result)),30);
};return p;}};`;
await writeFile(path.join(output,'index.html'),`<!doctype html><html lang="ko"><meta charset="utf-8"><link rel="stylesheet" href="app.css"><body><div id="app"></div><script>${fixture}</script><script src="app.js"></script></body></html>`);

const browser = await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
let page;
const errors=[];
try {
  page=await browser.newPage({viewport:{width:1440,height:1080}});
  page.on('pageerror',error=>{errors.push(error.message);console.error('PAGE ERROR: '+error.message);});
  const gfsPage=pathToFileURL(path.join(output,'index.html')).href;
  const openDiskStep=async()=>{
    await page.getByRole('dialog',{name:'GFS 스토리지 구성 마법사'}).waitFor();
    const next=page.getByRole('button',{name:'다음',exact:true});
    await next.click();
    await page.getByText('다중 경로 (Multipath)',{exact:true}).waitFor();
    assert.equal(await page.getByRole('radio',{name:'단일 경로',exact:true}).count(),0);
    await page.getByText(/공유 LUN을 다중 경로로 연결한 뒤/).waitFor();
    assert.equal(await next.isDisabled(),true);
    await page.locator('.ct-gfs-storage-wizard__external-sync-action').getByRole('button',{name:'건너뛰기',exact:true}).click();
    await page.getByText('건너뜀',{exact:true}).waitFor();
    await next.click();
    await page.getByRole('checkbox',{name:'LUN 1 선택',exact:true}).waitFor();
    assert.equal(await page.getByRole('checkbox',{name:'Single LUN 선택',exact:true}).count(),0);
    assert.equal(await page.getByRole('checkbox',{name:'LUN 3 선택',exact:true}).isDisabled(),true);
    assert.equal(await page.evaluate(()=>window.__requests.some(({path})=>path==='/api/v1/cube/multipath/sync')),false);
  };
  await page.goto(gfsPage);
  await openDiskStep();
  const openPreparation = page.getByRole('button',{name:'GFS 디스크 초기화',exact:true});
  const preparation = page.getByRole('dialog',{name:'GFS 디스크 초기화',exact:true});
  const selectionTable = page.getByRole('table',{name:'GFS 디스크 목록',exact:true});
  await openPreparation.click();
  await preparation.waitFor();
  assert.equal(await selectionTable.count(),0);
  await preparation.getByRole('button',{name:'닫기',exact:true}).click();
  await selectionTable.waitFor();
  assert.equal(await page.getByRole('combobox',{name:'Stripe당 데이터 블록 크기',exact:true}).count(),0);
  assert.equal(await page.getByText(/파일시스템당 최대/).count(),0);
  await page.getByRole('checkbox',{name:'LUN 1 선택',exact:true}).check();
  await page.getByRole('checkbox',{name:'LUN 2 선택',exact:true}).check();
  await page.getByRole('button',{name:'다음',exact:true}).click();
  const addresses=page.locator('input[id^="gfs-ipmi-common-ip-"]');
  assert.equal(await addresses.count(),3);
  for(let i=0;i<3;i++)await addresses.nth(i).fill('192.0.2.'+(101+i));
  await page.locator('#gfs-ipmi-common-user').fill('fixture-admin');
  await page.locator('#gfs-ipmi-common-pass').fill('fixture-password');
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('button',{name:'구성',exact:true}).click();
  await page.getByRole('dialog',{name:'GFS 스토리지 구성 진행',exact:true}).getByRole('button',{name:'실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'PCS 클러스터와 IPMI STONITH 및 GFS 디스크 구성이 완료되었습니다.'}).waitFor();
  const actions=await page.evaluate(()=>window.__requests.filter(({path})=>path==='/api/v1/cube/gfs/manage').map(({body})=>body));
  assert.deepEqual(actions.map(({action})=>action), ['init-pcs-cluster','configure-stonith','create-gfs','set-alert']);
  assert.deepEqual(actions[2].disks, ['/dev/mapper/fixture-lun-1','/dev/mapper/fixture-lun-2']);
  assert.equal(Object.hasOwn(actions[2],'stripe_size_kib'),false);

  await page.goto(gfsPage+'?needs-sync');
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('button',{name:'외부 스토리지 동기화 실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'외부 스토리지 동기화가 완료되었습니다.'}).waitFor();
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('checkbox',{name:'LUN 1 선택',exact:true}).waitFor();
  assert.equal(await page.getByRole('checkbox',{name:'Single LUN 선택',exact:true}).count(),0);
  assert.deepEqual(await page.evaluate(()=>window.__requests.filter(({path})=>
    path==='/api/v1/cube/disk?action=gfs'||path==='/api/v1/cube/multipath/sync').map(({body})=>body.action??'inventory')),
  ['inventory','sync','inventory']);

  await page.goto(gfsPage+'?single');
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('radio',{name:'단일 경로',exact:true}).check();
  await page.getByRole('button',{name:'외부 스토리지 재검색 실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'외부 스토리지 재검색이 완료되었습니다.'}).waitFor();
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('checkbox',{name:'Single LUN 선택',exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.__requests.filter(({path})=>path==='/api/v1/cube/multipath/sync')
    .map(({body})=>body.action)),['rescan']);

  await page.goto(gfsPage+'#hci');
  await page.reload();
  await page.getByRole('dialog',{name:'외부 GFS2 스토리지 추가 마법사',exact:true}).waitFor();
  await page.getByRole('button',{name:'다음',exact:true}).click();
  const next = page.getByRole('button',{name:'다음',exact:true});
  const hostResults = page.locator('.ct-gfs-storage-wizard__sync-result');
  await page.getByRole('button',{name:'외부 스토리지 동기화 실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'외부 스토리지 동기화가 완료되었습니다.'}).waitFor();
  assert.equal(await hostResults.count(),0);
  await page.getByRole('radio',{name:'단일 경로',exact:true}).check();
  assert.equal(await next.isDisabled(),true);
  await page.getByRole('button',{name:'외부 스토리지 재검색 실행',exact:true}).click();
  await hostResults.getByText('fixture-host-1',{exact:true}).waitFor();
  assert.equal(await hostResults.getByText('local',{exact:true}).count(),0);
  await next.click();
  const oldLun = page.getByRole('checkbox',{name:'LUN 3 선택',exact:true});
  assert.equal(await oldLun.isDisabled(),true);
  await openPreparation.click();
  const independent = preparation.getByRole('checkbox',{name:/WWID fixture-lun3/});
  const groupedA = preparation.getByRole('checkbox',{name:'WWID fixture-vg-a',exact:true});
  const groupedB = preparation.getByRole('checkbox',{name:'WWID fixture-vg-b',exact:true});
  const confirmSelection = preparation.getByRole('button',{name:'선택한 디스크 초기화',exact:true});
  await preparation.locator('.pf-v6-c-alert__title').filter({hasText:'같은 볼륨 그룹(VG)의 LUN은 함께 선택됩니다.'}).waitFor();
  await independent.check();
  assert.equal(await groupedA.isChecked(),false);
  assert.equal(await groupedB.isChecked(),false);
  await groupedA.check();
  assert.equal(await groupedB.isChecked(),true);
  await confirmSelection.click();
  const groupedConfirmation = page.getByRole('dialog',{name:'디스크 초기화 확인',exact:true});
  await groupedConfirmation.getByText('초기화 목록에 같은 볼륨 그룹(VG)의 LUN이 함께 포함되어 있습니다.',{exact:true}).waitFor();
  await groupedConfirmation.getByRole('button',{name:'취소',exact:true}).click();
  await groupedB.uncheck();
  assert.equal(await groupedA.isChecked(),false);
  assert.equal(await independent.isChecked(),true);
  await confirmSelection.click();
  const erase = page.getByRole('dialog',{name:'디스크 초기화 확인',exact:true});
  await erase.getByText(/해당 LUN을 사용하는 모든 호스트/).waitFor();
  const phrase = erase.getByRole('textbox',{name:'디스크 초기화 확인 문구'});
  const eraseButton = erase.getByRole('button',{name:'데이터 삭제 및 초기화',exact:true});
  await phrase.fill('확인했습니다 ');
  assert.equal(await eraseButton.isDisabled(),true);
  await phrase.fill('확인했습니다');
  await eraseButton.click();
  await preparation.getByText(/실패 · 장치 갱신 실패/).waitFor();
  assert.equal(await selectionTable.count(),0);
  await independent.check();
  await confirmSelection.click();
  await phrase.fill('확인했습니다');
  await eraseButton.click();
  await erase.waitFor({state:'hidden'});
  await preparation.waitFor({state:'hidden'});
  await selectionTable.waitFor();
  assert.equal(await oldLun.isDisabled(),false);
  assert.equal(await page.getByText(/삭제 완료/).count(),0);
  await oldLun.check();
  await openPreparation.click();
  await groupedA.waitFor();
  assert.equal(await preparation.getByText(/fixture-lun3/).count(),0);
  await preparation.getByRole('button',{name:'닫기',exact:true}).click();
  assert.equal(await oldLun.isChecked(),true);
  await oldLun.uncheck();
  const eraseRequests = await page.evaluate(() => window.__requests.filter(r=>r.method==='POST'&&r.path==='/api/v1/cube/disk/initialize'));
  const eraseRequest = {scope:'gfs', confirmation:'확인했습니다',
    devices:[{path:'/dev/disk/by-id/dm-uuid-mpath-lun3', identity:'fixture-stamp'}]};
  assert.deepEqual(eraseRequests.map(r=>r.body), [eraseRequest,eraseRequest]);
  for (const name of ['LUN 1 선택','LUN 2 선택']) await page.getByRole('checkbox',{name,exact:true}).check();
  await next.click();
  for(let i=0;i<3;i++)await addresses.nth(i).fill('192.0.2.'+(101+i));
  await page.locator('#gfs-ipmi-common-user').fill('fixture-admin');
  await page.locator('#gfs-ipmi-common-pass').fill('fixture-password');
  await next.click();
  await page.getByRole('button',{name:'구성',exact:true}).click();
  await page.getByRole('dialog',{name:'GFS 스토리지 구성 진행',exact:true}).getByRole('button',{name:'실행',exact:true}).click();
  await page.locator('.pf-v6-c-alert__title').filter({hasText:'외부 GFS2 스토리지를 모든 호스트에 마운트했습니다.'}).waitFor();
  await page.locator('.ct-gfs-storage-wizard__footer').getByRole('button',{name:'완료',exact:true}).click();
  await page.getByText('/mnt/glue-gfs-1',{exact:true}).waitFor();
  const hciRequests = await page.evaluate(() => window.__requests.filter(({path})=>/\/(gfs\/manage|multipath\/sync)$/.test(path)));
  assert.deepEqual(hciRequests.map(({body})=>body.action),['sync','rescan','add-hci-gfs']);
  assert.ok(hciRequests.slice(0,2).every(({body})=>body.hci_gfs===true));
  assert.deepEqual(hciRequests[2].body.disks,['/dev/disk/by-id/dm-uuid-mpath-lun1','/dev/disk/by-id/wwn-0x6002']);

  await page.goto(pathToFileURL(path.join(output,'index.html')).href+'#extend');
  await page.reload();
  await page.getByRole('checkbox',{name:'test-gfs 선택',exact:true}).check();
  const extend = page.getByRole('button',{name:'확장',exact:true});
  await extend.click();
  assert.equal(await page.evaluate(()=>window.__extension[2].extendMethod),'resize');
  await page.getByRole('radio',{name:'새로운 LUN 디스크 추가',exact:true}).check();
  assert.equal(await extend.isDisabled(),true);
  await page.getByRole('checkbox',{name:'LUN 1 선택',exact:true}).check();
  await extend.click();
  assert.deepEqual(await page.evaluate(()=>window.__extension[2].addDisks),['/dev/mapper/fixture-lun-1']);
  assert.equal(await page.getByText(/파일시스템당 최대/).count(),0);
  assert.deepEqual(errors,[]);
  console.log('GFS: VM installation and expansion and HCI add-on with external LUNs passed.');
  console.log('Screenshots: '+output);
}catch(error){
  if(page){await page.screenshot({path:path.join(output,'failed.png'),fullPage:true}).catch(()=>{});console.error((await page.locator('body').innerText()).slice(-3000));}
  console.error('Screenshots: '+output);throw error;
}finally{await browser.close();}
