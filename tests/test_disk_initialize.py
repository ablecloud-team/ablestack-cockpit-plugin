"""All block devices and commands are simulated; never erase a real disk."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

SPEC=importlib.util.spec_from_file_location('disk_initialize',Path(__file__).resolve().parents[1]/'python/disk/disk_initialize.py')
disk=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(disk)


def device(name, mounted=None, lvm=False):
    return dict(path='/dev/'+name,name='/dev/'+name,type='disk',size=1024**3,serial=name,wwn='wwn-'+name,
                **{'maj:min':'8:'+str(ord(name[-1]))},ro=False,rm=False,fstype=None,pttype='gpt',mountpoints=[],
                children=[dict(path='/dev/'+name+'1',type='part',fstype='LVM2_member' if lvm else 'ext4',
                               mountpoints=[mounted] if mounted else [])])


class DiskInitializeTests(unittest.TestCase):
    def setUp(self):
        self.devices=[device('sda','/'),device('sdb'),device('sdc'),device('sdd')]
        self.commands=[]
        self.fail=set()
        self.failed_refresh=set()
        self.failed_groups=set()
        self.keep_partitions=set()
        self.keep_table=set()
        self.volumes=[]
        self.vm_source='/dev/sdd'
        self.addCleanup(patch.stopall)
        patch.object(disk,'run',side_effect=self.run_command).start()
        patch.object(disk.shutil,'which',side_effect=lambda name:'/fake/'+name).start()
        patch.object(disk,'device_stamp',side_effect=lambda path:dict(inode=path,device=path)).start()

    def run_command(self,argv,timeout=30,input_data=None):
        self.commands.append(argv)
        if argv==disk.LSBLK:
            return json.dumps(dict(blockdevices=self.devices))
        if argv[0]=='virsh':
            if 'list' in argv:return 'ccvm\n'
            return '<domain><devices><disk><source dev="'+self.vm_source+'"/></disk></devices></domain>'
        if argv[0]=='pvs':
            return json.dumps(dict(report=[dict(pv=self.volumes)]))
        if argv[0]=='vgremove':
            self.assertEqual(argv[1:-1],['--yes','--'])
            group=argv[-1]
            if group in self.failed_groups:
                raise RuntimeError('simulated LVM group removal failure')
            for pv in self.volumes:
                if pv['vg_name']==group:
                    pv['vg_name']=''
            return ''
        if argv[0]=='pvremove':
            self.assertEqual(argv[1:-1],['--yes','--'])
            path=argv[-1]
            pv=next(row for row in self.volumes if row['pv_name']==path)
            self.assertEqual(pv['vg_name'],'')
            self.volumes.remove(pv)
            current=next(node for value in self.devices for node in disk.nodes(value) if node['path']==path)
            current['fstype']=None
            return ''
        if argv[0] in ('parted','fdisk'):
            if argv[0]=='parted':
                self.assertEqual(argv,['parted','--script',argv[2],'mklabel','gpt'])
                path=argv[2]
            else:
                self.assertEqual(len(argv),2)
                self.assertEqual(input_data,'g\nw\n')
                path=argv[1]
            if path in self.fail:
                raise RuntimeError('simulated partition table failure')
            current=next(value for value in self.devices if value['path']==path)
            self.assertFalse(any(node['fstype']=='LVM2_member' for node in current['children']))
            if path not in self.keep_partitions:
                current['children']=[]
            current['pttype']='gpt'
            return ''
        if argv[0]=='ceph-volume':
            self.assertEqual(argv[1:4],['lvm','zap','--destroy'])
            self.assertEqual(len(argv),5)
            path=argv[-1]
            current=next(value for value in self.devices if value['path']==path)
            self.assertFalse(current['children'],'whole-disk zap requires an empty partition table in this simulation')
            current['fstype']=None
            if path not in self.keep_table:
                current['pttype']=None
            self.volumes=[row for row in self.volumes if row['pv_name']!=path]
            return ''
        if argv[0] in ('partprobe','blockdev') and argv[-1] in self.failed_refresh:
            raise RuntimeError('simulated partition re-read failure')
        if argv[0] in ('partprobe','blockdev','udevadm'):return ''
        raise AssertionError(argv)

    def request(self,*paths):
        rows={row['path']:row for row in disk.inventory()}
        return dict(confirmation=disk.CONFIRMATION,devices=[dict(path=path,identity=rows[path]['identity']) for path in paths])

    def zaps(self):
        return [argv for argv in self.commands if argv[0]=='ceph-volume']

    def table_resets(self):
        return [argv for argv in self.commands if argv[0] in ('parted','fdisk')]

    def test_multiple_disks_are_zapped_individually_and_refreshed_before_next_disk(self):
        self.devices[2]['pttype']='dos'
        self.devices[2]['children'].append(dict(path='/dev/sdc2',type='part',fstype='xfs',mountpoints=[]))
        response=disk.initialize(self.request('/dev/sdb','/dev/sdc'))
        self.assertTrue(response['success'])
        self.assertEqual(self.zaps(),[['ceph-volume','lvm','zap','--destroy','/dev/sdb'],
                                      ['ceph-volume','lvm','zap','--destroy','/dev/sdc']])
        first=self.commands.index(self.zaps()[0]);second=self.commands.index(self.zaps()[1])
        between=self.commands[first+1:second]
        self.assertIn(['partprobe','/dev/sdb'],between)
        self.assertIn(['udevadm','trigger','--action=change','/sys/class/block/sdb'],between)
        self.assertIn(['udevadm','settle','--timeout=30'],between)
        self.assertIn(disk.LSBLK,between)
        self.assertEqual([row['status'] for row in response['results']],['completed','completed'])
        for path,zap in zip(('/dev/sdb','/dev/sdc'),self.zaps()):
            reset=self.commands.index(['parted','--script',path,'mklabel','gpt'])
            before_zap=self.commands[reset+1:self.commands.index(zap)]
            self.assertEqual(before_zap[:3],[['partprobe',path],
                                            ['udevadm','trigger','--action=change','/sys/class/block/'+Path(path).name],
                                            ['udevadm','settle','--timeout=30']])
            self.assertIn(disk.LSBLK,before_zap)

    def test_fdisk_is_used_when_parted_is_unavailable(self):
        with patch.object(disk.shutil,'which',side_effect=lambda name:None if name=='parted' else '/fake/'+name):
            response=disk.initialize(self.request('/dev/sdb'))
        self.assertTrue(response['success'])
        self.assertEqual(self.table_resets(),[['fdisk','/dev/sdb']])

    def test_only_partitioned_disks_need_a_partition_editor(self):
        self.devices[2].update(children=[],pttype=None)
        with patch.object(disk.shutil,'which',side_effect=lambda name:None if name in ('parted','fdisk') else '/fake/'+name):
            with self.assertRaisesRegex(ValueError,'parted 또는 fdisk'):
                disk.initialize(self.request('/dev/sdb','/dev/sdc'))
            self.assertEqual(self.zaps(),[])
            self.assertTrue(disk.initialize(self.request('/dev/sdc'))['success'])
        self.assertEqual(self.table_resets(),[])

    def test_warning_phrase_must_match_exactly(self):
        request=self.request('/dev/sdb')
        for value in ['',True,'확인했습니다.',' 확인했습니다','확인했습니다 ']:
            with self.subTest(value=value),self.assertRaises(ValueError):
                disk.initialize(dict(request,confirmation=value))
        self.assertEqual(self.zaps(),[])

    def test_root_and_running_vm_disks_cannot_be_initialized(self):
        for path in ['/dev/sda','/dev/sdd']:
            with self.subTest(path=path),self.assertRaises(ValueError):
                disk.initialize(self.request('/dev/sdb',path))
        self.assertEqual(self.zaps(),[],'the entire batch must be checked before the first zap')
        self.assertEqual(self.table_resets(),[])

    def test_swap_readonly_and_mapper_devices_are_blocked(self):
        self.devices[1]['children'][0]['fstype']='swap'
        self.devices[2]['ro']=True
        self.devices[3]['children'][0]['type']='crypt'
        rows=disk.inventory()
        self.assertFalse(any(row['can_initialize'] for row in rows))

    def test_changed_disk_identity_rejects_the_batch(self):
        request=self.request('/dev/sdb')
        self.devices[1]['serial']='replacement-disk'
        with self.assertRaisesRegex(ValueError,'변경'):
            disk.initialize(request)
        self.assertEqual(self.zaps(),[])

    def test_duplicate_or_unknown_targets_are_rejected(self):
        request=self.request('/dev/sdb')
        for paths in [request['devices']*2,[dict(path='/dev/sdb; rm -rf /',identity='a'*64)],[]]:
            with self.subTest(paths=paths),self.assertRaises(ValueError):
                disk.initialize(dict(request,devices=paths))
        self.assertEqual(self.zaps(),[])

    def test_leftover_kernel_partitions_prevent_whole_disk_zap(self):
        self.keep_partitions.add('/dev/sdb')
        response=disk.initialize(self.request('/dev/sdb'))
        self.assertFalse(response['success'])
        self.assertEqual(response['results'][0]['status'],'failed')
        self.assertIn('하위 장치가 남아',response['results'][0]['message'])
        self.assertEqual(self.zaps(),[])

    def test_failed_partition_refresh_prevents_whole_disk_zap(self):
        self.failed_refresh.add('/dev/sdb')
        request=self.request('/dev/sdb')
        response=disk.initialize(request)
        self.assertFalse(response['success'])
        self.assertIn('simulated partition re-read failure',response['results'][0]['message'])
        self.assertEqual(self.zaps(),[])
        self.failed_refresh.clear()
        self.assertTrue(disk.initialize(request)['success'])
        self.assertEqual(len(self.table_resets()),1)

    def test_leftover_partition_table_after_zap_is_not_reported_as_success(self):
        self.keep_table.add('/dev/sdb')
        response=disk.initialize(self.request('/dev/sdb'))
        self.assertFalse(response['success'])
        self.assertIn('데이터 삭제 후',response['results'][0]['message'])
        self.assertIn('해제되지',response['results'][0]['message'])

    def test_disk_is_revalidated_after_partition_reset(self):
        def change_disk_after_reset(argv,**kwargs):
            output=self.run_command(argv,**kwargs)
            if argv[0]=='parted':
                self.devices[1]['serial']='replacement-disk'
            return output

        with patch.object(disk,'run',side_effect=change_disk_after_reset):
            response=disk.initialize(self.request('/dev/sdb'))
        self.assertFalse(response['success'])
        self.assertIn('변경',response['results'][0]['message'])
        self.assertEqual(self.zaps(),[])

    def test_partial_failure_keeps_per_disk_results(self):
        self.fail.add('/dev/sdb')
        response=disk.initialize(self.request('/dev/sdb','/dev/sdc'))
        self.assertFalse(response['success'])
        self.assertEqual([row['status'] for row in response['results']],['failed','completed'])
        self.assertIn('일부 삭제',response['results'][0]['message'])
        self.assertIn('파티션 정리에 실패',response['results'][0]['message'])
        self.assertEqual([command[-1] for command in self.zaps()],['/dev/sdc'])

    def test_blockdev_is_used_when_partprobe_is_missing(self):
        with patch.object(disk.shutil,'which',side_effect=lambda name:None if name=='partprobe' else '/fake/'+name):
            response=disk.initialize(self.request('/dev/sdb'))
        self.assertTrue(response['success'])
        self.assertIn(['blockdev','--rereadpt','/dev/sdb'],self.commands)

    def test_a_shared_vg_cannot_erase_unselected_disks(self):
        self.devices[1]=device('sdb',lvm=True)
        self.volumes=[dict(pv_name='/dev/sdb1',vg_name='shared'),dict(pv_name='/dev/sdc1',vg_name='shared')]
        with self.assertRaisesRegex(ValueError,'선택하지 않은'):
            disk.initialize(self.request('/dev/sdb'))
        self.assertEqual(self.zaps(),[])
        self.assertEqual(self.table_resets(),[])
        self.assertFalse(any(command[0] in ('vgremove','pvremove') for command in self.commands))

    def test_selected_vg_members_are_processed_one_at_a_time(self):
        self.devices[1]=device('sdb',lvm=True)
        self.devices[2]=device('sdc',lvm=True)
        self.volumes=[dict(pv_name='/dev/sdb1',vg_name='shared'),dict(pv_name='/dev/sdc1',vg_name='shared')]
        self.assertTrue(disk.initialize(self.request('/dev/sdb','/dev/sdc'))['success'])
        self.assertEqual([command[-1] for command in self.zaps()],['/dev/sdb','/dev/sdc'])
        vg_remove=['vgremove','--yes','--','shared']
        self.assertEqual(self.commands.count(vg_remove),1)
        for path in ('/dev/sdb','/dev/sdc'):
            reset=self.commands.index(['parted','--script',path,'mklabel','gpt'])
            pv_remove=self.commands.index(['pvremove','--yes','--',path+'1'])
            self.assertLess(self.commands.index(vg_remove),pv_remove)
            self.assertLess(pv_remove,reset)
            self.assertLess(reset,self.commands.index(['ceph-volume','lvm','zap','--destroy',path]))

    def test_lvm_group_removal_failure_prevents_table_reset_and_zap(self):
        self.devices[1]=device('sdb',lvm=True)
        self.volumes=[dict(pv_name='/dev/sdb1',vg_name='data')]
        self.failed_groups.add('data')
        response=disk.initialize(self.request('/dev/sdb'))
        self.assertFalse(response['success'])
        self.assertIn('simulated LVM group removal failure',response['results'][0]['message'])
        self.assertEqual(self.table_resets(),[])
        self.assertEqual(self.zaps(),[])

    def test_lvm_partition_with_missing_volume_information_is_protected(self):
        self.devices[1]=device('sdb',lvm=True)
        with self.assertRaisesRegex(ValueError,'볼륨그룹의 디스크 구성을 확인할 수 없습니다'):
            disk.initialize(self.request('/dev/sdb'))
        self.assertEqual(self.table_resets(),[])
        self.assertEqual(self.zaps(),[])

    def test_vm_inventory_failure_blocks_erase(self):
        with patch.object(disk,'vm_disks',side_effect=RuntimeError('libvirt unavailable')):
            rows=disk.inventory()
        self.assertFalse(any(row['can_initialize'] for row in rows))

    def test_public_inventory_has_no_internal_device_tree(self):
        snapshot=disk.public_inventory()
        self.assertEqual(snapshot['code'],200)
        self.assertNotIn('_nodes',snapshot['disks'][0])


if __name__=='__main__':unittest.main()
