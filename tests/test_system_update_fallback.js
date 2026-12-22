// Run with: node tests/test_system_update_fallback.js
// Cockpit commands and DOM updates are simulated; no update script is executed.
async function testSystemUpdateFallback(source) {
  const names = ['mold-common', 'mold-agent', 'mold-management', 'mold-usage', 'mold-ui'];
  const tests = [];
  function assert(condition, message) {
    if (!condition) throw new Error(message);
  }
  async function rejects(action, pattern) {
    try { await action(); } catch (error) {
      assert(pattern.test(error.message), 'Unexpected error: ' + error.message);
      return;
    }
    throw new Error('Expected validation failure');
  }
  function fixture(options = {}) {
    const calls = [];
    const elements = new Map();
    const records = names.map((name) => {
      const rpmName = options.legacy ? name.replace(/^mold-/, 'cloudstack-') : name;
      return { name: rpmName, version: '2.0-1', arch: 'noarch', path: '/mnt/iso/rpms/' + rpmName + '.rpm' };
    });
    let executions = 0;
    function $(selector) {
      if (!elements.has(selector)) elements.set(selector, {
        value: '',
        text(value) { if (value === undefined) return this.value; this.value = value; return this; },
        val() { return options.type || 'all'; },
        prop() { return this; }, attr() { return this; }, on() { return this; },
        removeAttr() { return this; }, css() { return this; }
      });
      return elements.get(selector);
    }
    $.trim = (value) => String(value || '').trim();
    const cockpit = { async spawn(args) {
      calls.push(args);
      if (args[0] === 'test') {
        if (args[1] === '-f') {
          if (options.missingScript) throw new Error('missing update/update-mold.sh');
          if (!['/mnt/iso/update/update-all.sh', '/mnt/iso/update/update-mold.sh', '/mnt/iso/update/update-qemu-exec-tools.sh'].includes(args[2])) {
            throw new Error('updater is outside the ISO update directory: ' + args[2]);
          }
        }
        return '';
      }
      if (args[0] === 'cat') {
        if (args[1] === '/etc/os-release') return 'PRETTY_NAME="ABLESTACK Current"\n';
        if (options.ks === undefined) throw new Error('missing ks/ablestack-ks.cfg');
        return options.ks;
      }
      if (args[0] === 'rpm' || args[0] === 'aspkg') {
        if (args.includes('--version')) {
          if ((args[0] === 'aspkg' && !options.aspkg) || options.noRpm) throw new Error('command unavailable');
          return 'RPM';
        }
        if (args.includes('-qp')) {
          if (options.brokenRpm) throw new Error('not an RPM');
          if (options.malformed) return 'bad header';
          const record = records.find((entry) => entry.path === args[args.length - 1]);
          return [record.name, record.version, record.arch].join('\t') + '\n';
        }
        if (options.uninstalled) throw new Error('not installed');
        const commonName = options.legacy ? 'cloudstack-common' : 'mold-common';
        if (args[args.length - 1] !== commonName) throw new Error('not installed');
        return (options.installedVersion || '1.0-1') + '\n';
      }
      if (args[0] === '/bin/bash' && args[3] === 'mold-iso-info') {
        return ['/mnt/iso/rpms', ...records.map((record) => record.path), ''].join('\0');
      }
      if (args[0] === '/bin/bash' && args[1] === '/mnt/iso/update/update-qemu-exec-tools.sh') {
        assert(args.includes('--check') && args.includes('--iso-root'), 'Tools info is a kernel check only');
        if (options.kernelMismatch) throw new Error('현재 커널 버전이 맞지 않아 설치할 수 없습니다.');
        return 'TOOLS_CURRENT_KERNEL=5.14.0-new\nTOOLS_TARGET_KERNEL=5.14.0-new\n';
      }
      if (args[0] === '/bin/bash' && args[3] === 'ablestack-update') {
        executions++;
        return options.background ? 'ABLESTACK_UPDATE_STARTED_PID=12345\n' : 'update complete';
      }
      throw new Error('Unexpected command: ' + JSON.stringify(args));
    } };
    const api = new Function('$', 'cockpit', 'ablestack', 'document', source + '\nreturn {' +
      'loadSystemUpdateInfoFallback, runSystemUpdateFallback, updateSystemUpdateInfo, clearSystemUpdateLoadedInfo, resetSystemUpdateConfirmModal};')($, cockpit, cockpit, {});
    return { api, calls, records, $, get executions() { return executions; } };
  }
  function test(name, run) { tests.push({ name, run }); }

  test('Mold info accepts five RPMs without reading KS or executing updater', async () => {
    const f = fixture();
    const info = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    assert(info.target_mold_version === '2.0-1', 'target RPM version');
    assert(info.current_mold_version === '1.0-1', 'current RPM version');
    assert(info.target_ablestack_version === info.current_ablestack_version, 'OS unchanged');
    assert(info.mold_packages.length === 5, 'five packages');
    assert(info.update_script === '/mnt/iso/update/update-mold.sh', 'nested Mold updater');
    assert(info.work_update_script === '/opt/ABLESTACK_UPDATE/update/update-mold.sh', 'nested copied Mold updater');
    assert(!f.calls.some((args) => args[0] === 'cat' && args[1].includes('/ks/')), 'must not read KS');
    assert(f.executions === 0, 'must not execute ISO script during info');
  });
  test('Full update keeps KS version validation without RPM queries', async () => {
    const f = fixture({ ks: 'ABLESTACK_VERSION="ABLESTACK Next"\n' });
    const info = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'all');
    assert(info.target_ablestack_version === 'ABLESTACK Next', 'KS target version');
    assert(info.update_script === '/mnt/iso/update/update-all.sh', 'nested full updater');
    assert(info.work_update_script === '/opt/ABLESTACK_UPDATE/update/update-all.sh', 'nested copied full updater');
    assert(!f.calls.some((args) => ['rpm', 'aspkg'].includes(args[0])), 'no RPM requirement for all');
  });
  test('Mold label and versions use common VERSION-RELEASE without epoch or architecture', async () => {
    const current = '4.23.0.0-Europa.202612181729.1';
    const target = '4.23.0.0-Europa.202701020945.2';
    const f = fixture({ type: 'mold', installedVersion: current });
    f.records.find((pkg) => pkg.name === 'mold-common').version = target;
    f.api.clearSystemUpdateLoadedInfo();
    assert(f.$('#system-update-version-label').text() === 'Mold', 'label on type selection');
    const info = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    f.api.updateSystemUpdateInfo(info);
    assert(f.$('#system-update-version-label').text() === 'Mold', 'label after info loaded');
    assert(f.$('#system-update-current-ablestack-version').text() === current, 'installed common version');
    assert(f.$('#system-update-target-ablestack-version').text() === target, 'ISO common version');
    const query = f.calls.find((args) => args.includes('-q'));
    assert(query[query.length - 1] === 'mold-common', 'query common package');
    assert(query[query.indexOf('--qf') + 1] === '%{VERSION}-%{RELEASE}\n', 'query VERSION-RELEASE only');
    assert(!f.calls.some((args) => args.some((arg) => arg.includes('EPOCHNUM'))), 'no epoch in version query');
  });
  test('Mold fallback supports a legacy ISO and installed cloudstack-common', async () => {
    const f = fixture({ legacy: true });
    const info = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    assert(info.current_mold_version === '1.0-1', 'legacy installed version');
    assert(info.target_mold_version === '2.0-1', 'legacy ISO version');
    assert(info.mold_packages.every((pkg) => pkg.name.startsWith('cloudstack-')), 'legacy package names');
    assert(f.calls.filter((args) => args.includes('-q')).map((args) => args.at(-1)).join() ===
      'mold-common,cloudstack-common', 'preferred and fallback package queries');
  });
  test('Full update still rejects absent or empty KS versions', async () => {
    await rejects(() => fixture().api.loadSystemUpdateInfoFallback('/mnt/iso', 'all'), /ks/);
    await rejects(() => fixture({ ks: '' }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'all'), /ABLESTACK_VERSION/);
  });
  test('Unified RPM info displays explicit role lists and package count', async () => {
    const f = fixture();
    f.api.updateSystemUpdateInfo({update_type:'all',rpm_only:true,package_count:2,
      role_packages:{host:['mold-agent.noarch','curl.noarch'],scvm:[],ccvm:['curl.noarch']}});
    assert(f.$('#system-update-version-label').text() === 'RPM', 'RPM label');
    assert(f.$('#system-update-target-ablestack-version').text() === '2개', 'RPM count');
    const text = f.$('#system-update-role-packages').text();
    assert(text.includes('HOST: mold-agent.noarch, curl.noarch'), 'host plan');
    assert(text.includes('SCVM: 대상 없음 · 생략'), 'empty SCVM plan');
    f.api.clearSystemUpdateLoadedInfo();
    assert(f.$('#system-update-role-packages').text() === '', 'plan clears with old info');
  });
  test('Mold rejects missing package headers despite expected filenames', async () => {
    const f = fixture();
    f.records[4].name = 'unrelated-package';
    await rejects(() => f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /mold-ui/);
  });
  test('Mold rejects duplicate package headers', async () => {
    const f = fixture();
    f.records.push({ ...f.records[0], path: '/mnt/iso/rpms/misleading-name.rpm' });
    await rejects(() => f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /중복/);
  });
  test('Mold rejects empty payload', async () => {
    const f = fixture();
    f.records.length = 0;
    await rejects(() => f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /RPM 파일/);
  });
  test('Mold rejects corrupt and malformed RPMs', async () => {
    await rejects(() => fixture({ brokenRpm: true }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /not an RPM/);
    await rejects(() => fixture({ malformed: true }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /정보 형식/);
  });
  test('Mold rejects missing update script', async () => {
    await rejects(() => fixture({ missingScript: true }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /update-mold/);
  });
  test('Mold reports unavailable RPM commands', async () => {
    await rejects(() => fixture({ noRpm: true }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold'), /rpm\/aspkg/);
  });
  test('Mold uses existing aspkg', async () => {
    const f = fixture({ aspkg: true });
    await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    assert(!f.calls.some((args) => args[0] === 'rpm'), 'aspkg should be used');
  });
  test('Missing installed version does not reject valid ISO', async () => {
    const info = await fixture({ uninstalled: true }).api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    assert(info.current_mold_version === 'N/A', 'unknown installed version');
  });
  test('Package updates require the HA-aware helper instead of an unauthenticated fallback', async () => {
    for (const type of ['all','mold','packages']) {
      const f=fixture();
      await rejects(()=>f.api.runSystemUpdateFallback('/mnt/iso',type), /HA.*도우미/);
      assert(f.executions===0,'missing helper must not execute package updates');
    }
  });
  test('Tools info checks the running kernel without requiring KS', async () => {
    const f = fixture({type: 'tools'});
    const info = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'tools');
    assert(info.current_kernel === '5.14.0-new' && info.target_kernel === '5.14.0-new', 'kernel versions');
    assert(info.update_label === 'ABLESTACK Tools 업데이트', 'Tools label');
    assert(info.update_script.endsWith('/update/update-qemu-exec-tools.sh'), 'separate Tools script');
    assert(!f.calls.some((args) => args[0] === 'cat' && args[1].includes('/ks/')), 'no KS requirement');
    f.api.updateSystemUpdateInfo(info);
    f.api.resetSystemUpdateConfirmModal();
    assert(f.$('#system-update-version-label').text() === 'Tools 대상 커널', 'show kernel label');
    assert(f.$('#system-update-current-ablestack-version').text() === '5.14.0-new', 'show running kernel');
    assert(f.$('#system-update-warning-services').text().includes('재부팅'), 'require reboot before Tools');
  });
  test('Tools kernel mismatch prevents copy and installation', async () => {
    const f = fixture({type: 'tools', kernelMismatch: true});
    await rejects(() => f.api.runSystemUpdateFallback('/mnt/iso', 'tools'), /현재 커널 버전/);
    assert(f.executions === 0, 'must stop before mutation');
  });
  test('Tools run executes the separate installer', async () => {
    const f = fixture({type: 'tools'});
    const result = await f.api.runSystemUpdateFallback('/mnt/iso', 'tools');
    const command = f.calls.find((args) => args[3] === 'ablestack-update');
    assert(command[6] === 'update/update-qemu-exec-tools.sh' && command[7] === 'tools', 'Tools command');
    assert(result.val.update_type === 'tools' && !result.val.background, 'Tools completes synchronously');
  });
  test('Missing HA helper cannot start a package update in the background', async () => {
    const f=fixture();
    await rejects(()=>f.api.runSystemUpdateFallback('/mnt/iso','all'),/HA.*도우미/);
    assert(f.executions===0,'HA authentication is required before background launch');
  });
  test('Version and confirmation text follow the selected update type', async () => {
    const f = fixture({ ks: 'ABLESTACK_VERSION="ABLESTACK Next"\n' });
    const mold = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'mold');
    f.api.updateSystemUpdateInfo(mold);
    f.api.resetSystemUpdateConfirmModal();
    assert(f.$('#system-update-target-ablestack-version').text() === '2.0-1', 'show Mold version');
    assert(!f.$('#system-update-warning-restart').text().includes('재부팅'), 'no reboot requirement for Mold');
    const all = await f.api.loadSystemUpdateInfoFallback('/mnt/iso', 'all');
    f.api.updateSystemUpdateInfo(all);
    f.api.resetSystemUpdateConfirmModal();
    assert(f.$('#system-update-target-ablestack-version').text() === 'ABLESTACK Next', 'show OS version');
    assert(f.$('#system-update-version-label').text() === 'ABLESTACK', 'reset version label');
    assert(f.$('#system-update-warning-restart').text().includes('재부팅'), 'retain full update reboot notice');
  });
  for (const item of tests) {
    try { await item.run(); } catch (error) { throw new Error(item.name + ': ' + error.message); }
  }
  return tests.length;
}

if (typeof module !== 'undefined' && require.main === module) {
  const fs = require('fs');
  const path = require('path');
  const source = fs.readFileSync(path.join(__dirname, '../src/features/main.js'), 'utf8');
  const section = source.slice(source.indexOf('/** ABLESTACK Version 업데이트 제어 관련 action start */'),
    source.indexOf('/** ABLESTACK Version 업데이트 제어 관련 action end */'));
  testSystemUpdateFallback(section).then((count) => console.log(count + ' tests passed'))
    .catch((error) => { console.error(error); process.exitCode = 1; });
}
