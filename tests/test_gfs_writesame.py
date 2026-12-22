"""Run GFS2 writesame against a synthetic sysfs and three simulated Cube hosts."""
import errno
import importlib.util
import io
import json
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python/common'))
import gfs_writesame as policy


class WritesameTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.nodes = ['cube1', 'cube2', 'cube3']
        self.disks = {f'naa.600000000000000{i}': f'mpath-3600000000000000{i}' for i in range(1, 4)}
        self.settings = {}
        self.commands = []
        for index, host in enumerate(self.nodes, 1):
            for lun_index, wwid in enumerate([*self.disks, 'naa.unrelated'], 1):
                uuid = self.disks.get(wwid, 'mpath-unrelated')
                self.add_lun(host, index + lun_index * 4, wwid, uuid)

    def add_lun(self, host, start, wwid, uuid):
        sysfs = self.root / host / 'sys'
        klass = sysfs / 'class/scsi_disk'
        # sysfs maps and H:C:T:L addresses differ between the nodes.
        block = sysfs / 'block' / f'dm-{start}'
        (block / 'dm').mkdir(parents=True)
        (block / 'dm/uuid').write_text(uuid + '\n')
        (block / 'dm/name').write_text(f'{host}-{start}\n')
        (block / 'slaves').mkdir()
        for n in range(4):
            hctl = f'{start + n}:0:0:0'
            name = f'sd{chr(97 + start + n)}'
            scsi = klass / hctl
            scsi.mkdir(parents=True)
            device = sysfs / 'devices' / hctl
            physical_disk = device / 'block' / name
            physical_disk.mkdir(parents=True)
            (scsi / 'device').symlink_to(device)
            (physical_disk / 'device').symlink_to(device)
            (device / 'wwid').write_text(wwid + '\n')
            (device / 'state').write_text('running\n')
            (device / 'rescan').touch()
            mode = scsi / 'zeroing_mode'
            mode.write_text('writesame_16_unmap\n')
            (scsi / 'provisioning_mode').write_text('unmap\n')
            (block / 'slaves' / name).symlink_to(physical_disk)
            self.settings.setdefault((host, wwid), []).append((mode, block / 'slaves' / name))

    def command(self, *args, **kwargs):
        self.commands.append(args)
        return 'ok'

    def host(self, host, action, payload=None):
        root = self.root / host
        with patch.multiple(policy, SYS=root / 'sys', RULES=root / 'writesame.rules',
                            LEGACY_RULES=root / 'legacy.rules', JOURNAL=root / 'writesame.json',
                            LOCK=root / 'writesame.lock', output=self.command):
            try:
                if action == 'boot':
                    return policy.boot()
                return policy.local_action(action, payload)
            except (OSError, ValueError) as error:
                raise ValueError(f'{host} · {error}') from None

    def configure_fc(self, hosts, wwids):
        for host in hosts:
            sysfs = self.root / host / 'sys'
            for wwid in wwids:
                for mode, slave in self.settings[host, wwid]:
                    host_id = mode.parent.name.split(':')[0]
                    (sysfs / 'class/fc_host' / f'host{host_id}').mkdir(parents=True, exist_ok=True)
                    (sysfs / 'class/block').mkdir(exist_ok=True)
                    (sysfs / 'class/block' / slave.name).symlink_to(slave.resolve())
                    (slave / 'queue').mkdir()
                    (slave / 'queue/write_zeroes_max_bytes').write_text('33554432\n')
                    (mode.parent / 'device/vpd_pgb2').write_bytes(bytes.fromhex('00 b2 00 04 00 44 00 00'))
                    mode.write_text('writesame\n')

    def legacy_rules(self, host, entries):
        root = self.root / host
        policy_v1 = {wwid: {'map': self.disks[wwid], 'minimum': 4} for wwid in entries}
        lines = [policy.HEADER + json.dumps(policy_v1, sort_keys=True)]
        for wwid, mode in sorted(entries.items()):
            lines.extend(policy.device_rules(wwid, mode, legacy=True))
        (root / 'writesame.rules').write_text('\n'.join(lines) + '\n')
        (root / 'writesame.rules').chmod(0o640)
        preserved = '# FC admin rules\n' + policy.device_rules('naa.unrelated', policy.WRITE_SAME, legacy=True)[0]
        preserved += '\nSUBSYSTEM=="block", ENV{LOCAL_TAG}="keep"\n'
        shadow = '\n'.join(policy.device_rules(wwid, mode, legacy=True)[0] for wwid, mode in entries.items())
        (root / 'legacy.rules').write_text(preserved + shadow + '\n')
        return preserved

    def rule_snapshot(self, host):
        paths = [self.root / host / name for name in ('writesame.rules', 'legacy.rules')]
        return [(path.read_bytes(), path.stat().st_mode) if path.exists() else None for path in paths]

    def modes_snapshot(self):
        return {mode: mode.read_text() for paths in self.settings.values() for mode, _ in paths}

    def test_fc_migration_preserves_both_legacy_modes_and_unselected_rules(self):
        existing, added_a, added_b = self.disks
        self.configure_fc(self.nodes, self.disks)
        before = {}
        for host in self.nodes:
            old_mode = policy.WRITE_SAME_UNMAP if host == 'cube3' else policy.WRITE_SAME
            before[host] = self.legacy_rules(host, {existing: old_mode, added_a: policy.WRITE_SAME})
        with patch.object(policy, 'on_host', side_effect=self.host):
            only_existing = policy.protect_luns({existing: self.disks[existing]}, self.nodes)
            # The two newly added LUNs are verified with the already registered PV.
            all_luns = policy.protect_luns(self.disks, self.nodes)
        for host in self.nodes:
            with self.subTest(host=host):
                root = self.root / host
                persisted = json.loads((root / 'writesame.rules').read_text().splitlines()[0][len(policy.HEADER):])
                self.assertEqual({wwid: entry['mode'] for wwid, entry in persisted.items()},
                                 dict.fromkeys(self.disks, policy.WRITE_SAME_UNMAP))
                self.assertEqual(persisted[existing]['minimum'], 4)
                self.assertEqual(only_existing[host][existing]['mode'], policy.WRITE_SAME_UNMAP)
                self.assertEqual(set(all_luns[host]), {existing, added_a, added_b})
                self.assertEqual((root / 'legacy.rules').read_text(), before[host])
                self.assertEqual((root / 'writesame.rules').stat().st_mode & 0o777, 0o640)
                rules = (root / 'writesame.rules').read_text()
                self.assertEqual(rules.count('PROGRAM=='), 6)
                self.assertIn(f"fc-unmap-supported block %k '{existing}'", rules)
                self.assertEqual(len(self.host(host, 'check')), 3)
                for wwid in self.disks:
                    report = all_luns[host][wwid]
                    self.assertEqual(set(report['current_modes'].values()), {policy.WRITE_SAME_UNMAP})
                    self.assertEqual(set(report['provisioning_modes'].values()), {'unmap'})
                    self.assertEqual(set(report['write_zeroes_max_bytes'].values()), {33554432})
                self.assertFalse((root / 'writesame.json').exists())

    def test_fc_gate_checks_all_peers_and_rejects_no_lbpws_nonzero_pattern_and_zero_limit(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        mode, slave = self.settings['cube3', wwid][-1]
        vpd = mode.parent / 'device/vpd_pgb2'
        queue = slave / 'queue/write_zeroes_max_bytes'
        for flags, limit, error in [
            (0x04, 33554432, 'LBPWS=0, LBPRZ=1'),
            (0x48, 33554432, 'LBPWS=1, LBPRZ=2'),
            (0x44, 0, 'write_zeroes_max_bytes=0'),
        ]:
            with self.subTest(flags=flags, limit=limit):
                vpd.write_bytes(bytes([0, 0xb2, 0, 4, 0, flags, 0, 0]))
                queue.write_text(str(limit))
                before = self.modes_snapshot()
                with patch.object(policy, 'on_host', side_effect=self.host) as run:
                    with self.assertRaisesRegex(ValueError, rf'cube3 · {wwid}.*{error}'):
                        policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
                self.assertEqual([call.args[1] for call in run.call_args_list], ['probe'] * 3)
                self.assertEqual(self.modes_snapshot(), before)
        self.assertFalse(self.commands)

    def test_wwid_cannot_use_different_targets_on_different_peers(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes[:2], [wwid])
        before = self.modes_snapshot()
        with patch.object(policy, 'on_host', side_effect=self.host):
            with self.assertRaisesRegex(ValueError, f'cube3 · {wwid}.*목표 모드'):
                policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
        self.assertEqual(self.modes_snapshot(), before)

    def test_udev_guard_checks_wwid_transport_vpd_and_queue(self):
        wwid = next(iter(self.disks))
        self.configure_fc(['cube1'], [wwid])
        mode, slave = self.settings['cube1', wwid][0]
        with patch.object(policy, 'SYS', self.root / 'cube1/sys'):
            policy.udev_support('scsi', mode.parent.name, wwid)
            policy.udev_support('block', slave.name, wwid)
            with self.assertRaisesRegex(ValueError, 'WWID'):
                policy.udev_support('block', slave.name, 'naa.unrelated')
            (mode.parent / 'device/vpd_pgb2').unlink()
            with patch.object(policy.subprocess, 'run') as run:
                run.return_value.stdout = bytes.fromhex('00 b2 00 04 00 44 00 00')
                policy.udev_support('block', slave.name, wwid)
                self.assertEqual(run.call_args.args[0],
                                 ['/usr/bin/sg_vpd', '--page=0xb2', '--raw', '/dev/' + slave.name])
                run.side_effect = FileNotFoundError('sg_vpd')
                with self.assertRaisesRegex(ValueError, 'VPD 0xb2 조회 실패'):
                    policy.udev_support('block', slave.name, wwid)
            other_mode, other = self.settings['cube1', 'naa.unrelated'][0]
            with self.assertRaisesRegex(ValueError, 'FC 전송 경로'):
                policy.udev_support('scsi', other_mode.parent.name, 'naa.unrelated')

    def test_unrecognized_selected_99_rule_stops_migration(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        for host in self.nodes:
            self.legacy_rules(host, {wwid: policy.WRITE_SAME})
        root = self.root / 'cube3/legacy.rules'
        with root.open('a') as file:
            file.write(f'ATTRS{{wwid}}=="{wwid}", ATTR{{zeroing_mode}}="write", ENV{{LOCAL_TAG}}="keep"\n')
        before = [self.rule_snapshot(host) for host in self.nodes]
        with patch.object(policy, 'on_host', side_effect=self.host):
            with self.assertRaisesRegex(ValueError, 'cube3.*알 수 없는 기존 zeroing 규칙'):
                policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
        self.assertEqual([self.rule_snapshot(host) for host in self.nodes], before)
        self.assertFalse(self.commands)

    def test_partial_path_write_failure_restores_every_host_and_both_rule_files(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        for host in self.nodes[:2]:
            self.legacy_rules(host, {wwid: policy.WRITE_SAME})
        prior_rules = {host: self.rule_snapshot(host) for host in self.nodes}
        prior_modes = self.modes_snapshot()
        rejected = self.settings['cube2', wwid][1][0]
        original = Path.write_text

        def reject(path, value, *args, **kwargs):
            if path == rejected and value.strip() == policy.WRITE_SAME_UNMAP:
                self.assertEqual(self.settings['cube2', wwid][0][0].read_text().strip(), policy.WRITE_SAME_UNMAP)
                raise OSError('kernel rejected zeroing_mode')
            return original(path, value, *args, **kwargs)

        with patch.object(policy, 'on_host', side_effect=self.host), patch.object(Path, 'write_text', reject):
            with self.assertRaisesRegex(ValueError, 'cube2.*kernel rejected.*복원 확인'):
                policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
        self.assertEqual(self.modes_snapshot(), prior_modes)
        self.assertEqual({host: self.rule_snapshot(host) for host in self.nodes}, prior_rules)
        self.assertFalse(list(self.root.glob('*/writesame.json')))

    def test_lost_apply_reply_and_failed_rollback_keep_recovery_state_for_retry(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        before = self.modes_snapshot()
        operation = {}

        def disconnected(host, action, payload=None):
            if host == 'cube3' and action == 'rollback':
                operation.update(payload)
                raise ValueError('cube3 · rollback · disconnected')
            result = self.host(host, action, payload)
            if host == 'cube3' and action == 'apply':
                raise ValueError('cube3 · apply · lost response')
            return result

        with patch.object(policy, 'on_host', side_effect=disconnected):
            with self.assertRaisesRegex(ValueError, 'lost response.*복원 미완료.*disconnected'):
                policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
        self.assertTrue((self.root / 'cube3/writesame.json').is_file())
        self.assertEqual(self.rule_snapshot('cube1'), [None, None])
        self.assertEqual(self.rule_snapshot('cube2'), [None, None])
        with self.assertRaisesRegex(ValueError, operation['transaction']):
            self.host('cube3', 'registered')
        self.host('cube3', 'rollback', operation)
        self.host('cube3', 'rollback', operation)
        self.assertEqual(self.modes_snapshot(), before)
        self.assertEqual(self.rule_snapshot('cube3'), [None, None])
        self.assertFalse(list(self.root.glob('*/writesame.json')))

    def test_failed_rule_reload_or_final_verification_rolls_back_after_apply(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        for host in self.nodes:
            self.legacy_rules(host, {wwid: policy.WRITE_SAME})
        before_rules = [self.rule_snapshot(host) for host in self.nodes]
        before_modes = self.modes_snapshot()
        original_command = self.command
        for failed_action in ('apply', 'verify'):
            with self.subTest(failed_action=failed_action):
                def command(*args, **kwargs):
                    if args == ('udevadm', 'control', '--reload-rules'):
                        raise ValueError('reload failed')
                    return original_command(*args, **kwargs)

                def fail(host, action, payload=None):
                    if host == 'cube3' and action == failed_action:
                        if action == 'apply':
                            with patch.object(self, 'command', side_effect=command):
                                return self.host(host, action, payload)
                        raise ValueError('cube3 · verify · drift detected')
                    return self.host(host, action, payload)

                with patch.object(policy, 'on_host', side_effect=fail):
                    with self.assertRaisesRegex(ValueError, '(reload failed|drift detected).*복원 확인'):
                        policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
                self.assertEqual(self.modes_snapshot(), before_modes)
                self.assertEqual([self.rule_snapshot(host) for host in self.nodes], before_rules)
                self.assertFalse(list(self.root.glob('*/writesame.json')))

    def test_three_hosts_three_luns_four_paths_and_unrelated_lun(self):
        with patch.object(policy, 'on_host', side_effect=self.host):
            first = policy.protect_luns(self.disks, self.nodes)
            again = policy.protect_luns(self.disks, self.nodes)
        for host in self.nodes:
            self.assertEqual(set(first[host]), set(self.disks))
            rules = (self.root / host / 'writesame.rules').read_text()
            self.assertNotIn('naa.unrelated', rules)
            self.assertIn('ACTION=="add|change", SUBSYSTEM=="scsi_disk"', rules)
            self.assertIn('ATTR{device/scsi_disk/*/zeroing_mode}="writesame"', rules)
            for wwid in self.disks:
                self.assertEqual(len(first[host][wwid]['paths']), 4)
                self.assertEqual(set(first[host][wwid]['previous_modes'].values()), {'writesame_16_unmap'})
                self.assertEqual(set(again[host][wwid]['previous_modes'].values()), {'writesame'})
                for mode, _ in self.settings[host, wwid]:
                    self.assertEqual(mode.read_text(), 'writesame\n')
                    self.assertEqual(mode.with_name('provisioning_mode').read_text(), 'unmap\n')
            for mode, _ in self.settings[host, 'naa.unrelated']:
                self.assertEqual(mode.read_text(), 'writesame_16_unmap\n')
        self.assertEqual(sum(cmd[0] == 'restorecon' for cmd in self.commands), 3)

    def test_degraded_peer_blocks_all_rule_changes_before_first_apply(self):
        wwid = next(iter(self.disks))
        mode, slave = self.settings['cube2', wwid][-1]
        (mode.parent / 'device/wwid').unlink()
        slave.unlink()
        with patch.object(policy, 'on_host', side_effect=self.host) as run:
            with self.assertRaisesRegex(ValueError, f'cube2 · {wwid} · 경로 3/4'):
                policy.protect_luns(self.disks, self.nodes)
        self.assertEqual([step.args[1] for step in run.call_args_list], ['probe'] * 3)
        self.assertFalse(any((self.root / host / 'writesame.rules').exists() for host in self.nodes))

    def test_map_mismatch_and_missing_zeroing_mode_are_errors(self):
        wwid = next(iter(self.disks))
        mode, slave = self.settings['cube2', wwid][0]
        slave.unlink()
        with patch.object(policy, 'on_host', side_effect=self.host):
            with self.assertRaisesRegex(ValueError, f'cube2 · {wwid}.*일치하지'):
                policy.protect_luns(self.disks, self.nodes)
            slave.touch()
            mode.unlink()
            with self.assertRaisesRegex(ValueError, f'cube2 · {wwid}.*zeroing_mode'):
                policy.protect_luns(self.disks, self.nodes)
        self.assertFalse(self.commands)

    def test_enxio_from_wwid_read_only_blocks_a_selected_map(self):
        wwid = next(iter(self.disks))
        requested = policy.policy_for({wwid: self.disks[wwid]})
        original_read = Path.read_text
        for affected in ('naa.unrelated', wwid):
            with self.subTest(affected=affected):
                mode, _ = self.settings['cube3', affected][0]
                unreadable = (mode.parent / 'device/wwid').resolve()

                def read_text(path, *args, **kwargs):
                    if path.name == 'wwid' and path.resolve() == unreadable:
                        raise OSError(errno.ENXIO, 'No such device or address')
                    return original_read(path, *args, **kwargs)

                with patch.object(Path, 'read_text', read_text):
                    if affected == wwid:
                        with self.assertRaisesRegex(ValueError, f'cube3 · {wwid}.*일치하지'):
                            self.host('cube3', 'probe', requested)
                    else:
                        result = self.host('cube3', 'probe', requested)
                        self.assertEqual(set(result), {wwid})
                        self.assertEqual(len(result[wwid]['paths']), 4)

    def test_usb_device_is_excluded_even_with_a_matching_wwid(self):
        sysfs = self.root / 'cube3/sys'
        usb_bus = sysfs / 'bus/usb'
        usb_bus.mkdir(parents=True)
        wwid = next(iter(self.disks))
        usb = sysfs / 'devices/usb1'
        device = usb / '0:0:0:0'
        block = device / 'block/sdz'
        block.mkdir(parents=True)
        (usb / 'subsystem').symlink_to(usb_bus)
        (block / 'device').symlink_to(device)
        (device / 'wwid').write_text(wwid)
        scsi = sysfs / 'class/scsi_disk/0:0:0:0'
        scsi.mkdir()
        (scsi / 'device').symlink_to(device)

        requested = policy.policy_for({wwid: self.disks[wwid]})
        result = self.host('cube3', 'probe', requested)
        self.assertEqual(len(result[wwid]['paths']), 4)
        self.assertNotIn('0:0:0:0', result[wwid]['paths'])
        with patch.object(policy, 'sys_block', return_value=block):
            with self.assertRaisesRegex(ValueError, 'USB 장치'):
                policy.selected_luns(['/dev/disk/by-id/wwn-usb-alias'], unique=True, whole=True)

    def test_new_lun_is_added_and_known_minimum_survives_path_loss(self):
        wwid1, wwid2, _ = self.disks
        with patch.object(policy, 'on_host', side_effect=self.host):
            policy.protect_luns({wwid1: self.disks[wwid1]}, self.nodes)
            policy.protect_luns({wwid1: self.disks[wwid1], wwid2: self.disks[wwid2]}, self.nodes)
            for host in self.nodes:
                mode, slave = self.settings[host, wwid2][-1]
                (mode.parent / 'device/wwid').unlink()
                slave.unlink()
            with self.assertRaisesRegex(ValueError, f'cube1 · {wwid2}: SCSI 경로 3/4'):
                policy.protect_luns({wwid2: self.disks[wwid2]}, self.nodes)

    def test_boot_rechecks_returned_paths_without_waiting_for_missing_ones(self):
        wwid = next(iter(self.disks))
        self.configure_fc(self.nodes, [wwid])
        with patch.object(policy, 'on_host', side_effect=self.host):
            policy.protect_luns({wwid: self.disks[wwid]}, self.nodes)
        missing, live = [path for path, _ in self.settings['cube1', wwid]][:2]
        (missing.parent / 'device/wwid').unlink()
        live.write_text('writesame\n')
        paths = self.host('cube1', 'boot')[wwid]['paths']
        self.assertEqual(len(paths), 3)
        self.assertEqual(live.read_text(), 'writesame_16_unmap\n')

    def test_rescan_reapplies_all_paths_and_preserves_other_rules(self):
        wwid, other, _ = self.disks
        devices = {wwid: self.disks[wwid], other: self.disks[other]}
        self.configure_fc(self.nodes, [wwid])
        with patch.object(policy, 'on_host', side_effect=self.host):
            policy.protect_luns(devices, self.nodes)

        def rescan(host, action, payload=None):
            if action == 'apply' and payload.get('rescan'):
                # A capacity revalidation may reset zeroing_mode.
                for mode, _ in self.settings[host, wwid]:
                    mode.write_text('writesame\n')
                sysfs = self.root / host / 'sys/block'
                dm = next(block for block in sysfs.iterdir()
                          if (block / 'dm/uuid').read_text().strip() == self.disks[wwid])
                with patch.object(policy, 'sys_block', return_value=dm):
                    return self.host(host, action, payload)
            return self.host(host, action, payload)

        with patch.object(policy, 'on_host', side_effect=rescan):
            policy.protect_luns({wwid: self.disks[wwid]}, self.nodes, rescan=True)
        for host in self.nodes:
            self.assertIn(other, (self.root / host / 'writesame.rules').read_text())
            for mode, _ in self.settings[host, wwid]:
                self.assertEqual(mode.read_text(), 'writesame_16_unmap\n')
                self.assertEqual((mode.parent / 'device/rescan').read_text(), '1\n')
        self.assertEqual(sum(cmd[:3] == ('multipathd', 'resize', 'map') for cmd in self.commands), 3)

    def test_partial_rescan_restores_modes_captured_before_revalidation(self):
        wwid = next(iter(self.disks))
        devices = {wwid: self.disks[wwid]}
        self.configure_fc(self.nodes, [wwid])
        with patch.object(policy, 'on_host', side_effect=self.host):
            policy.protect_luns(devices, self.nodes)
        before = self.modes_snapshot()
        paths = [mode for mode, _ in self.settings['cube1', wwid]]
        rescans = [(mode.parent / 'device/rescan').resolve() for mode in paths]
        original = Path.write_text

        def revalidate(path, value, *args, **kwargs):
            if path.name == 'rescan' and path.resolve() == rescans[0]:
                original(paths[0], 'write\n')
            if path.name == 'rescan' and path.resolve() == rescans[1]:
                raise OSError('rescan failed')
            return original(path, value, *args, **kwargs)

        with patch.object(policy, 'on_host', side_effect=self.host), patch.object(Path, 'write_text', revalidate):
            with self.assertRaisesRegex(ValueError, 'cube1.*rescan failed.*복원 확인'):
                policy.protect_luns(devices, self.nodes, rescan=True)
        self.assertEqual(self.modes_snapshot(), before)
        self.assertFalse(list(self.root.glob('*/writesame.json')))

    def test_remote_failure_prevents_apply(self):
        def unavailable(host, action, payload):
            if host == 'cube2':
                raise ValueError('cube2 · probe · connection refused')
            return self.host(host, action, payload)
        with patch.object(policy, 'on_host', side_effect=unavailable):
            with self.assertRaisesRegex(ValueError, 'cube2 · probe · connection refused'):
                policy.protect_luns(self.disks, self.nodes)
        self.assertFalse(self.commands)

    def test_pv_map_partition_and_map_alias_have_the_same_identity(self):
        wwid = next(iter(self.disks))
        sysfs = self.root / 'cube1/sys'
        block = next(path for path in (sysfs / 'block').iterdir()
                     if (path / 'dm/uuid').read_text().strip() == self.disks[wwid])
        partition = sysfs / 'block/dm-partition'
        (partition / 'dm').mkdir(parents=True)
        (partition / 'dm/uuid').write_text(f'part1-{self.disks[wwid]}\n')
        (partition / 'slaves').mkdir()
        (partition / 'slaves' / block.name).symlink_to(block)
        with patch.object(policy, 'sys_block', side_effect=[partition, block]):
            self.assertEqual(policy.selected_luns(['pv', 'alias']), {wwid: self.disks[wwid]})
        with patch.object(policy, 'sys_block', side_effect=[partition, block]):
            with self.assertRaisesRegex(ValueError, '중복 선택'):
                policy.selected_luns(['pv', 'alias'], unique=True)


class WritesameEntryPointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        props = root / 'tools/properties'
        props.mkdir(parents=True)
        self.profile = {'clusterConfig': {'type': 'ablestack-vm',
                        'hosts': [{'hostname': f'cube{i}'} for i in (1, 2, 3)]}}
        (props / 'cluster.json').write_text(json.dumps(self.profile))
        stub = types.ModuleType('ablestack')
        stub.pluginpath = str(root)
        stub.createReturn = lambda **values: json.dumps(values)
        self.modules = {}
        for name, path in {'disk_manage': 'python/clvm/disk_manage.py', 'gfs_manage': 'python/gfs/gfs_manage.py'}.items():
            spec = importlib.util.spec_from_file_location(name, ROOT / path)
            mod = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, {'ablestack': stub, 'remote_session': Mock(), 'sh': Mock()}):
                spec.loader.exec_module(mod)
            self.modules[name] = mod
        self.existing = {'naa.one': 'mpath-one', 'naa.two': 'mpath-two'}
        self.new = {'naa.three': 'mpath-three'}
        self.hosts = ['cube1', 'cube2', 'cube3']

    def test_add_extend_failure_is_before_any_partition_or_maintenance_command(self):
        module = self.modules['disk_manage']
        with patch.object(policy, 'vg_pvs', return_value=['/dev/pv1', '/dev/pv2']), \
             patch.object(policy, 'selected_luns', side_effect=[self.existing, self.new]), \
             patch.object(policy, 'mounted_volume', return_value=('vg', 'lv')), \
             patch.object(module, 'pending_gfs_luns'), \
             patch.object(policy, 'protect_luns', side_effect=ValueError('cube2 · naa.three · missing path')) as protect, \
             patch.object(module.os, 'popen'), patch.object(module, 'run_command') as execute, \
             redirect_stdout(io.StringIO()) as stdout:
            module.rescan_and_extend_gfs_disk('add-extend', 'vg', 'lv', '/mnt/data', ['/dev/lun3'], 'data', 'true')
        protect.assert_called_once_with(self.existing | self.new, self.hosts, rescan=False)
        execute.assert_not_called()
        self.assertIn('cube2 · naa.three', json.loads(stdout.getvalue())['val'])

    def test_rescan_uses_all_existing_pvs_and_remains_non_destructive(self):
        module = self.modules['disk_manage']
        with patch.object(policy, 'vg_pvs', return_value=['/dev/pv1', '/dev/pv2']), \
             patch.object(policy, 'selected_luns', side_effect=[self.existing, {}]), \
             patch.object(policy, 'mounted_volume', return_value=('vg', 'lv')), \
             patch.object(policy, 'protect_luns', return_value={}) as protect, \
             patch.object(module.os, 'popen'), patch.object(module, 'run_command') as execute, \
             redirect_stdout(io.StringIO()) as stdout:
            module.rescan_and_extend_gfs_disk('rescan', 'vg', 'lv', '/mnt/data', None, None, None)
        protect.assert_called_once_with(self.existing, self.hosts, rescan=True)
        execute.assert_not_called()
        self.assertEqual(json.loads(stdout.getvalue())['code'], 200)

    def test_add_extend_skips_already_joined_lun_and_rechecks_before_vgextend(self):
        module = self.modules['disk_manage']
        paths = {'/dev/old-alias': Path('/sys/block/dm-2'), '/dev/lun3': Path('/sys/block/dm-3')}
        snapshots = {'cube1': {}, 'cube2': {}, 'cube3': {}}
        sequence = []
        with patch.object(module, 'lvm_rows', return_value=[]), \
             patch.object(policy, 'identify', side_effect=[('naa.one', 'mpath-one'), ('naa.three', 'mpath-three')]), \
             patch.object(policy, 'sys_block', side_effect=paths.__getitem__), \
             patch.object(module, 'partprobe_lun'), \
             patch.object(module, 'run_command', side_effect=lambda command, **_: sequence.append(command)), \
             patch.object(policy, 'protect_luns', side_effect=lambda *_: sequence.append('verify') or snapshots), \
             patch.object(module, 'extend_filesystem', side_effect=lambda *_: sequence.append('grow')):
            pending = module.pending_gfs_luns(list(paths), 'vg', self.existing, self.new)
            result = module.extend_managed_gfs('add-extend', 'vg', 'lv', '/mnt/data',
                                               pending, 'data', self.hosts, snapshots,
                                               self.existing, self.new)
        self.assertEqual(result, snapshots)
        self.assertEqual([command.split()[0] for command in sequence], ['parted', 'pvcreate', 'verify', 'vgextend', 'grow'])
        self.assertNotIn('/dev/old-alias', ' '.join(sequence))

    def test_apply_existing_cli_only_calls_policy_and_lvm_discovery(self):
        module = self.modules['gfs_manage']
        with patch.object(sys, 'argv', ['gfs_manage.py', '--apply-writesame', '--mount-point', '/mnt/data']), \
             patch.object(policy, 'mounted_volume', return_value=('vg', 'lv')), \
             patch.object(policy, 'vg_pvs', return_value=['/dev/pv1', '/dev/pv2']), \
             patch.object(policy, 'selected_luns', return_value=self.existing), \
             patch.object(policy, 'protect_luns', return_value={}) as protect, \
             patch.object(module, 'run_command') as execute, redirect_stdout(io.StringIO()) as stdout:
            module.main()
        protect.assert_called_once_with(self.existing, self.hosts)
        execute.assert_not_called()
        self.assertEqual(json.loads(stdout.getvalue())['val']['vg'], 'vg')


if __name__ == '__main__':
    unittest.main()
