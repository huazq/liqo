"""Render the source Chart to verify connection checks stay on the gateways."""
from pathlib import Path
import subprocess
import unittest

import yaml


CHART = Path(__file__).resolve().parents[2] / 'deployments/liqo'


class GatewayPingTests(unittest.TestCase):
    def render(self, *settings):
        command = ['helm', 'template', 'ping-test', str(CHART), '--set-string', 'tag=test']
        for setting in settings:
            command.extend(['--set-string', setting])
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [obj for obj in yaml.safe_load_all(result.stdout) if obj]

    def test_default_chart_keeps_ping_flags_on_both_gateways(self):
        resources = self.render()
        self.check_ping_arguments(resources, '5', '2s', '10s')

    def test_custom_ping_values_reach_both_gateways_in_each_transport_mode(self):
        for mode in ('direct', 'zenoh'):
            with self.subTest(transport=mode):
                resources = self.render(
                    'controlPlane.transport=' + mode,
                    'controlPlane.zenoh.bridgeImage=example/bridge:test',
                    'controlPlane.zenoh.configSecretName=zenoh-config',
                    'networking.gatewayTemplates.ping.lossThreshold=11',
                    'networking.gatewayTemplates.ping.interval=7s',
                    'networking.gatewayTemplates.ping.updateStatusInterval=19s',
                )
                self.check_ping_arguments(resources, '11', '7s', '19s')

    def check_ping_arguments(self, resources, threshold, interval, update_interval):
        fabric = next(obj for obj in resources if obj['kind'] == 'DaemonSet'
                      and obj['metadata']['name'] == 'liqo-fabric')
        fabric_args = fabric['spec']['template']['spec']['containers'][0]['args']
        self.assertFalse(any(arg.startswith('--ping-') for arg in fabric_args), fabric_args)

        for kind in ('WgGatewayClientTemplate', 'WgGatewayServerTemplate'):
            with self.subTest(kind=kind):
                template = next(obj for obj in resources if obj['kind'] == kind)
                deployment = template['spec']['template']['spec']['deployment']
                containers = deployment['spec']['template']['spec']['containers']
                args = next(container['args'] for container in containers if container['name'] == 'gateway')
                expected = [
                    '--ping-enabled=true',
                    '--ping-loss-threshold=' + threshold,
                    '--ping-interval=' + interval,
                    '--ping-update-status-interval=' + update_interval,
                ]
                self.assertCountEqual([arg for arg in args if arg.startswith('--ping-')], expected)


if __name__ == '__main__':
    unittest.main()
