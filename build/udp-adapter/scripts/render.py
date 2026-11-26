#!/usr/bin/env python3
"""Render a single-pair template from the installed native Liqo template."""
import copy


def render(original, role, name, key, adapter_image, bridge_image, secret):
    template = copy.deepcopy(original)
    expected = 'WgGateway' + role.capitalize() + 'Template'
    if template.get('kind') != expected:
        raise ValueError(f'expected {expected}')
    template.pop('status', None)
    template['metadata'] = {'name': name, 'namespace': 'liqo', 'annotations': {
        'udp-adapter.liqo.io/service-key': key, 'udp-adapter.liqo.io/role': role}}
    deployment = template['spec']['template']['spec']['deployment']['spec']
    if deployment.get('replicas') != 1:
        raise ValueError('UDP adapter requires exactly one gateway replica')
    pod = deployment['template']['spec']
    containers = pod['containers']
    if [c['name'] for c in containers] != ['gateway', 'wireguard', 'geneve']:
        raise ValueError('base template must contain gateway, wireguard, geneve only')
    args = containers[1]['args']
    def replace(flag, value):
        positions = [i for i, arg in enumerate(args) if arg.startswith(flag + '=')]
        if len(positions) != 1:
            raise ValueError(f'exactly one {flag} argument required')
        args[positions[0]] = flag + '=' + value
    if role == 'client':
        replace('--endpoint-address', '127.0.0.1')
        replace('--endpoint-port', '51820')
        adapter_args = ['--mode=dial', '--udp-listen=127.0.0.1:51820',
                        '--tcp-address=127.0.0.1:55001', '--reconnect-delay=250ms']
        bridge_args = ['--listen', f'{key}/127.0.0.1:55001,proto=raw']
    else:
        ports = [a.split('=', 1)[1] for a in args if a.startswith('--listen-port=')]
        if len(ports) != 1:
            raise ValueError('exactly one server WireGuard listen port required')
        replace('--preserve-client-endpoint', 'true')
        adapter_args = ['--mode=listen', '--udp-listen=127.0.0.1:55002',
                        f'--udp-target=127.0.0.1:{ports[0]}', '--tcp-address=127.0.0.1:55002']
        bridge_args = ['--backend', f'{key}/127.0.0.1:55002']
    # Secret files are 0440; the non-root bridge needs a matching volume group.
    security = pod.setdefault('securityContext', {})
    if security.get('fsGroup', 1000) != 1000:
        raise ValueError('base fsGroup conflicts with bridge group 1000')
    security['fsGroup'] = 1000
    common_security = {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                       'runAsNonRoot': True, 'capabilities': {'drop': ['ALL']}}
    containers.extend([
        {'name': 'udp-adapter', 'image': adapter_image, 'imagePullPolicy': 'IfNotPresent',
         'args': adapter_args, 'securityContext': {**common_security, 'runAsUser': 65532},
         'resources': {'requests': {'cpu': '50m', 'memory': '32Mi'}}},
        {'name': 'zenoh-bridge', 'image': bridge_image, 'imagePullPolicy': 'IfNotPresent',
         'args': bridge_args + ['--zenoh-config', '/etc/zenoh/config.json5',
                               '--reliability', 'stream', '--metrics-addr', '0.0.0.0:9100'],
         'securityContext': {**common_security, 'runAsUser': 1000, 'runAsGroup': 1000},
         'volumeMounts': [{'name': 'zenoh-config', 'mountPath': '/etc/zenoh', 'readOnly': True}],
         'readinessProbe': {'httpGet': {'path': '/readyz', 'port': 9100}, 'periodSeconds': 2},
         'resources': {'requests': {'cpu': '50m', 'memory': '64Mi'}}}])
    pod['volumes'].append({'name': 'zenoh-config',
                           'secret': {'secretName': secret, 'defaultMode': 288}})
    return template
