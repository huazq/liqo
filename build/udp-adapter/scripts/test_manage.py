"""Registration tests: copying credentials must never adopt an unrelated Secret."""
import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import manage


class ConfigurationCopyTests(unittest.TestCase):
    def setUp(self):
        self.side = {'namespace': 'tenant', 'secretCreated': False}
        self.state = {'pair': '201-202', 'secretName': 'zenoh-config'}
        self.source = {'metadata': {'name': 'zenoh-config'}, 'type': 'Opaque',
                       'data': {'config.json5': 'e30=', 'tls.crt': 'bmV3'}}
        self.namespace = {'metadata': {'name': 'tenant', 'resourceVersion': '1',
                                      'labels': {'liqo.io/tenant-namespace': 'true'},
                                      'annotations': {}}}
        self.existing = None
        self.writes = []
        self.get_mock = mock.patch.object(manage, 'get', side_effect=self.get).start()
        mock.patch.object(manage, 'kubectl', side_effect=self.kubectl).start()
        mock.patch.object(manage, 'save').start()
        self.addCleanup(mock.patch.stopall)

    def get(self, side, resource, name=None, namespace=None):
        if resource == 'secrets':
            return {'items': []}
        return copy.deepcopy(self.namespace if resource == 'namespace' else self.source)

    def kubectl(self, side, *args, payload=None):
        if args[0] == 'get':
            return json.dumps(self.existing)
        self.writes.append((args, json.loads(payload) if payload else None))
        return ''

    def paired_secret(self):
        return {'apiVersion': 'v1', 'kind': 'Secret', 'type': 'Opaque',
                'metadata': {'name': 'zenoh-config', 'namespace': 'tenant',
                             'resourceVersion': '2', 'annotations': {
                                 'udp-adapter.liqo.io/pair': self.state['pair']}},
                'data': copy.deepcopy(self.source['data'])}

    def sync(self):
        manage.copy_secret(self.side, self.state, Path('/unused/state.json'))

    def test_new_copy_authorizes_namespace_and_marks_secret(self):
        self.sync()
        self.assertTrue(self.side['secretCreated'])
        namespace_patch = json.loads(self.writes[0][0][-1])
        self.assertEqual(namespace_patch['metadata']['annotations'][manage.CONFIG_SOURCE],
                         'liqo/zenoh-config')
        created = self.writes[-1][1]
        self.assertEqual(created['metadata']['labels'][manage.CONFIG_MANAGED], 'true')
        self.assertEqual(created['metadata']['annotations'][manage.CONFIG_SOURCE],
                         'liqo/zenoh-config')
        self.assertEqual(created['data'], self.source['data'])

    def test_unowned_equal_secret_is_not_adopted(self):
        self.existing = self.paired_secret()
        self.existing['metadata']['annotations'] = {}
        with self.assertRaisesRegex(ValueError, 'not owned'):
            self.sync()
        self.assertEqual(self.writes, [])

    def test_matching_legacy_pair_is_registered_without_losing_metadata(self):
        self.existing = self.paired_secret()
        self.existing['metadata']['annotations']['keep'] = 'annotation'
        self.sync()
        updated = self.writes[-1][1]
        self.assertEqual(updated['metadata']['annotations']['keep'], 'annotation')
        self.assertEqual(updated['metadata']['labels'][manage.CONFIG_MANAGED], 'true')
        self.assertFalse(self.side['secretCreated'])

    def test_stale_unregistered_secret_is_not_overwritten(self):
        self.existing = self.paired_secret()
        self.existing['data']['tls.crt'] = 'b2xk'
        with self.assertRaisesRegex(ValueError, 'unmanaged tenant Secret differs'):
            self.sync()
        self.assertEqual(self.writes, [])

    def test_registered_copy_can_catch_up_to_source(self):
        self.existing = self.paired_secret()
        self.existing['metadata']['labels'] = {manage.CONFIG_MANAGED: 'true'}
        self.existing['metadata']['annotations'][manage.CONFIG_SOURCE] = 'liqo/zenoh-config'
        self.existing['data']['tls.crt'] = 'b2xk'
        self.sync()
        self.assertEqual(self.writes[-1][1]['data'], self.source['data'])

    def test_unregistered_secret_with_different_type_is_not_adopted(self):
        self.existing = self.paired_secret()
        self.existing['type'] = 'kubernetes.io/tls'
        with self.assertRaisesRegex(ValueError, 'unmanaged tenant Secret differs'):
            self.sync()
        self.assertEqual(self.writes, [])

    def test_namespace_must_be_explicitly_authorized_for_this_source(self):
        self.namespace['metadata']['annotations'][manage.CONFIG_SOURCE] = 'other/config'
        with self.assertRaisesRegex(ValueError, 'another configuration source'):
            self.sync()
        self.assertEqual(self.writes, [])


    def test_rollback_preserves_preexisting_namespace_authorization(self):
        self.namespace['metadata']['annotations'][manage.CONFIG_SOURCE] = 'liqo/zenoh-config'
        self.sync()
        self.writes = []
        self.existing = self.paired_secret()
        manage.release_config_secret(self.side, self.state)
        self.assertTrue(any(args[0] == 'delete' for args, _ in self.writes))
        self.assertFalse(any(args[:2] == ('patch', 'namespace') for args, _ in self.writes))

    def test_rollback_removes_only_its_namespace_authorization(self):
        self.sync()
        self.namespace['metadata']['annotations'][manage.CONFIG_SOURCE] = 'liqo/zenoh-config'
        self.existing = self.paired_secret()
        self.writes = []
        manage.release_config_secret(self.side, self.state)
        patch = json.loads(self.writes[-1][0][-1])
        self.assertEqual(patch['metadata']['resourceVersion'], '1')
        self.assertIsNone(patch['metadata']['annotations'][manage.CONFIG_SOURCE])

    def test_rollback_retains_legacy_secret_data_and_restores_registration(self):
        self.existing = self.paired_secret()
        self.sync()
        self.existing = self.writes[-1][1]
        self.existing['data']['tls.crt'] = 'cm90YXRlZA=='
        self.writes = []
        manage.release_config_secret(self.side, self.state)
        patches = [json.loads(args[-1]) for args, _ in self.writes if args[:2] == ('patch', 'secret')]
        self.assertEqual(len(patches), 1)
        self.assertNotIn('data', patches[0])
        self.assertEqual(patches[0]['metadata']['resourceVersion'], '2')
        self.assertIsNone(patches[0]['metadata']['labels'][manage.CONFIG_MANAGED])
        self.assertIsNone(patches[0]['metadata']['annotations'][manage.CONFIG_SOURCE])

    def test_rollback_keeps_authorization_changed_by_another_admin(self):
        self.sync()
        self.namespace['metadata']['annotations'][manage.CONFIG_SOURCE] = 'other/config'
        self.existing = self.paired_secret()
        self.writes = []
        manage.release_config_secret(self.side, self.state)
        self.assertFalse(any(args[:2] == ('patch', 'namespace') for args, _ in self.writes))


if __name__ == '__main__':
    unittest.main()
