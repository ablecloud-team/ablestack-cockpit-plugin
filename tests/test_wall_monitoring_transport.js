const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = readFileSync(path.join(__dirname, '../src/features/card-cloud-cluster-status.js'), 'utf8');
const start = source.indexOf("$('#button-execution-modal-monitoring-config-update').on(");
const end = source.indexOf("$('#button-cancel-modal-monitoring-config-update').on(", start);
const handler = source.slice(start, end);

for (const [type, expectedScvmArgs] of [
  ['ablestack-hci-filesystem', ['--scvm', '192.0.2.20']],
  ['ablestack-vm', []],
]) {
  test(type + ' updates Wall once through the administrator bridge', async () => {
    const commands = [];
    const files = [];
    const messages = [];
    let click;
    vm.runInNewContext(handler, {
      $: () => ({
        on: (_, callback) => { click = callback; },
        hide: () => {},
        show: () => {},
        text: () => {},
        html: (message) => messages.push(message),
      }),
      ablestack: {
        spawn: async (args, options) => {
          commands.push({ args: Array.from(args), host: options && options.host });
          return '{"code":200}';
        },
        file: (name) => {
          files.push(name);
          return { read: async () => JSON.stringify({
            clusterConfig: {
              type,
              ccvm: { ip: '192.0.2.100' },
              hosts: [{ ablecube: '192.0.2.10', scvmMngt: '192.0.2.20' }],
            },
          }) };
        },
      },
      pluginpath: '/cockpit/ablestack',
      createLoggerInfo: () => {},
      console: { log: () => {} },
    });
    click();
    await new Promise(setImmediate);
    assert.deepEqual(files, ['/cockpit/ablestack/tools/properties/cluster.json']);
    assert.deepEqual(commands, [
      { args: ['python3', '/cockpit/ablestack/python/cloudinit_status/cloudinit_status.py', 'ping', '--target', 'ccvm'], host: undefined },
      { args: ['python3', '/usr/share/ablestack/ablestack-wall/python/config_wall.py', 'update',
        '--ccvm', '192.0.2.100', '--cube', '192.0.2.10', ...expectedScvmArgs], host: '192.0.2.100' },
    ]);
    assert.equal(messages.at(-1), '모니터링센터 수집 정보 업데이트를 성공하였습니다');
  });
}
