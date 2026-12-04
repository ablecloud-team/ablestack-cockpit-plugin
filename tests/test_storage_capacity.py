"""Verify Glue status collects physical capacity and actual pool protection settings."""
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest.mock import Mock, patch


class StorageCapacityTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[1] / 'python/scc_status/scc_status_detail.py'
        with patch.dict(sys.modules, {'ablestack': types.ModuleType('ablestack')}):
            self.collect_capacity = runpy.run_path(str(script))['collect_capacity']

    def test_capacity_joins_pool_settings_by_id_and_resolves_each_ec_profile_once(self):
        responses = {
            ('df',): {
                'stats': {'total_bytes': 65536, 'total_avail_bytes': 49152, 'total_used_raw_bytes': 16384,
                          'total_used_raw_ratio': 0.25},
                'pools': [
                    {'name': 'block', 'id': 1, 'stats': {'stored': 0, 'max_avail': 12288}},
                    {'name': 'archive', 'id': 2, 'stats': {'stored': 4096, 'max_avail': 24576}},
                    {'name': 'backup', 'id': 3, 'stats': {'stored': 2048, 'max_avail': 24576}},
                ],
            },
            ('osd', 'pool', 'ls', 'detail'): [
                {'pool': 2, 'size': 6, 'type': 3, 'crush_rule': 2, 'erasure_code_profile': 'archive'},
                {'pool': 1, 'size': 4, 'type': 1, 'crush_rule': 0},
                {'pool': 3, 'size': 6, 'type': 3, 'crush_rule': 2, 'erasure_code_profile': 'archive'},
            ],
            ('osd', 'erasure-code-profile', 'get', 'archive'): {'k': '4', 'm': '2'},
        }
        query = Mock(side_effect=lambda *args: responses[args])
        with patch.dict(self.collect_capacity.__globals__, {'read_ceph_json': query}):
            result = self.collect_capacity(True)
        self.assertEqual(result['total_bytes'], 65536)
        self.assertEqual(result['usage_percentage'], '25.00')
        self.assertEqual(result['pool_capacities'][0], {
            'name': 'block', 'replica_size': 4, 'crush_rule': 0, 'stored_bytes': 0, 'max_avail_bytes': 12288,
        })
        self.assertEqual(result['pool_capacities'][1], {
            'name': 'archive', 'erasure_coded': True, 'ec_k': '4', 'ec_m': '2',
            'crush_rule': 2, 'stored_bytes': 4096, 'max_avail_bytes': 24576,
        })
        self.assertEqual(result['pool_capacities'][2]['ec_m'], '2')
        self.assertEqual(query.call_count, 3)

    def test_metadata_failure_preserves_physical_and_per_pool_stats(self):
        df = {'stats': {'total_bytes': 1024, 'total_avail_bytes': 0, 'total_used_raw_bytes': 1024},
              'pools': [{'name': 'data', 'id': 1, 'stats': {'stored': 100, 'max_avail': 0}}]}
        with patch.dict(self.collect_capacity.__globals__, {'read_ceph_json': Mock(side_effect=[df, None])}):
            result = self.collect_capacity(True)
        self.assertEqual(result['avail'], '0 B')
        self.assertEqual(result['pool_capacities'], [
            {'name': 'data', 'crush_rule': None, 'stored_bytes': 100, 'max_avail_bytes': 0},
        ])

    def test_summary_consumers_only_query_ceph_df(self):
        query = Mock(return_value={'stats': {}, 'pools': [{'name': 'data', 'id': 1}]})
        with patch.dict(self.collect_capacity.__globals__, {'read_ceph_json': query}):
            result = self.collect_capacity(False)
        query.assert_called_once_with('df')
        self.assertNotIn('pool_capacities', result)


if __name__ == '__main__':
    unittest.main()
