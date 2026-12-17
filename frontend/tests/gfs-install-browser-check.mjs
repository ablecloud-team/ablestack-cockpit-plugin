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
window.__fixtureCockpit={spawn(){let resolve;const p=new Promise(done=>resolve=done);p.input=function(payload){
  const r=JSON.parse(payload);window.__requests.push(r);let result={code:200};
  if(r.path==='/api/v1/cube/_tasks')result={jobs:[]};
  if(r.path==='/api/v1/cube/cluster/config')result={clusterConfig:{type:location.hash==='#hci'?'ablestack-hci':'ablestack-vm',hosts:[1,2,3].map(i=>({hostname:'fixture-host-'+i,ablecube:'192.0.2.'+i}))}};
  if(r.body?.action==='add-hci-gfs')result={code:200,val:{mount_point:'/mnt/glue-gfs-1'}};
  if(r.path==='/api/v1/cube/disk?action=external-gfs')result={code:200,val:{blockdevices:[
    {id:'/dev/disk/by-id/dm-uuid-mpath-lun1',path:'/dev/dm-1',name:'LUN 1',size:'40 TiB',type:'mpath'},
    {id:'/dev/disk/by-id/wwn-0x6002',path:'/dev/sdb',name:'LUN 2',size:'40 TiB',type:'disk'}
  ]}};
  else if(r.path.startsWith('/api/v1/cube/disk?'))result={code:200,val:{blockdevices:[1,2,3].map(i=>({id:'/dev/mapper/fixture-lun-'+i,path:'/dev/mapper/fixture-lun-'+i,name:'LUN '+i,size:'40 TB',state:'running',type:'mpath',wwn:'fixture-wwn-'+i}))}};
  setTimeout(()=>resolve(JSON.stringify(result)),30);
};return p;}};`;
await writeFile(path.join(output,'index.html'),`<!doctype html><html lang="ko"><meta charset="utf-8"><link rel="stylesheet" href="app.css"><body><div id="app"></div><script>${fixture}</script><script src="app.js"></script></body></html>`);

const browser = await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
let page;
const errors=[];
try {
  page=await browser.newPage({viewport:{width:1440,height:1080}});
  page.on('pageerror',error=>{errors.push(error.message);console.error('PAGE ERROR: '+error.message);});
  const openDiskStep=async()=>{
    await page.getByRole('dialog',{name:'GFS 스토리지 구성 마법사'}).waitFor();
    await page.getByRole('button',{name:'다음',exact:true}).click();
    await page.getByRole('radio',{name:'건너뛰기',exact:true}).check();
    await page.getByRole('button',{name:'다음',exact:true}).click();
    await page.getByRole('checkbox',{name:'LUN 1 선택',exact:true}).waitFor();
  };
  await page.goto(pathToFileURL(path.join(output,'index.html')).href);
  await openDiskStep();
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

  await page.goto(pathToFileURL(path.join(output,'index.html')).href+'#hci');
  await page.reload();
  await page.getByRole('dialog',{name:'외부 GFS2 스토리지 추가 마법사',exact:true}).waitFor();
  await page.getByRole('button',{name:'다음',exact:true}).click();
  await page.getByRole('radio',{name:'단중화',exact:true}).check();
  await page.getByRole('button',{name:'외부 스토리지 재검색 실행',exact:true}).click();
  const next = page.getByRole('button',{name:'다음',exact:true});
  await next.click();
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
  assert.deepEqual(hciRequests.map(({body})=>body.action),['rescan','add-hci-gfs']);
  assert.equal(hciRequests[0].body.hci_gfs,true);
  assert.deepEqual(hciRequests[1].body.disks,['/dev/disk/by-id/dm-uuid-mpath-lun1','/dev/disk/by-id/wwn-0x6002']);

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
