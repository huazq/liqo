#!/usr/bin/env python3
"""Prepare, install, verify or roll back one Liqo UDP adapter cluster pair."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from render import render

BUNDLE = Path(__file__).resolve().parents[1]
CONFIG_SOURCE = 'liqo.io/zenoh-config-source'
CONFIG_MANAGED = 'liqo.io/zenoh-config-managed'


def run(argv, payload=None, quiet=False):
    result = subprocess.run(list(map(str, argv)), input=payload, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        # Never echo stdin: it may contain a Secret.
        raise RuntimeError(f'{argv[0]} failed: {result.stderr.strip()}')
    if not quiet and result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    return result.stdout


def kubectl(side, *args, payload=None):
    return run(['kubectl', '--kubeconfig', side['kubeconfig'], *args], payload, quiet=True)


def get(side, resource, name=None, namespace=None):
    args = ['get', resource]
    if name:
        args.append(name)
    args.extend(['-n', namespace] if namespace else ['-A'])
    return json.loads(kubectl(side, *args, '-o', 'json'))


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n')
    path.chmod(0o600)


def cluster_id(side):
    return get(side, 'configmap', 'liqo-clusterid-configmap', 'liqo')['data']['CLUSTER_ID']


def check_identity(side):
    if cluster_id(side) != side['clusterID']:
        raise ValueError('cluster ID changed; prepare a new state directory')
    gw = get(side, 'gateway' + side['role'], side['name'], side['namespace'])
    if gw['metadata']['uid'] != side['gatewayUID']:
        raise ValueError('gateway recreated; prepare a new state directory')
    return gw


def ref_field(side):
    return side['role'] + 'TemplateRef'


def new_ref(side):
    return {**side['oldRef'], 'name': side['release'], 'namespace': 'liqo'}


def wait_gateway(side, template, timeout):
    expected = template['spec']['template']['spec']['deployment']['spec']['template']['spec']['containers']
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = get(side, 'deployment', 'gw-' + side['name'], side['namespace'])
        actual = d['spec']['template']['spec']['containers']
        # Liqo expands the template's server listen-port expression before deployment.
        wg_args = next((c.get('args', []) for c in actual if c['name'] == 'wireguard'), [])
        wg_port = next((a.split('=', 1)[1] for a in wg_args if a.startswith('--listen-port=')), '')
        resolved = json.loads(json.dumps(expected).replace('{{ .Spec.Endpoint.Port }}', wg_port))
        # Check addon args/images before accepting Ready: the old deployment may still be ready.
        matches = len(actual) == len(expected) and all(
            a['name'] == e['name'] and a['image'] == e['image'] and
            (a['name'] not in ('udp-adapter', 'zenoh-bridge') or a['args'] == e['args'])
            for a, e in zip(actual, resolved))
        if len(expected) == 5 and side['role'] == 'client':
            matches = matches and '--endpoint-address=127.0.0.1' in wg_args and '--endpoint-port=51820' in wg_args
        status = d.get('status', {})
        if (matches and status.get('observedGeneration', 0) >= d['metadata']['generation']
                and status.get('updatedReplicas') == 1 and status.get('readyReplicas') == 1
                and status.get('replicas') == 1):
            print(f"{side['role']}: gw-{side['name']} Ready ({len(actual)} containers)", flush=True)
            return
        time.sleep(2)
    raise RuntimeError(f"{side['role']} rollout timed out; inspect gw-{side['name']} in {side['namespace']}")


def connection_ready(side, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        conn = get(side, 'connection', 'gw-' + side['name'], side['namespace'])
        if conn.get('status', {}).get('value') == 'Connected':
            print(f"{side['role']}: Connection Connected", flush=True)
            return
        time.sleep(2)
    raise RuntimeError(f"{side['role']} connection did not become Connected")


def prepare(args):
    state_dir = args.state.resolve()
    if state_dir.exists():
        raise ValueError('state directory already exists; reuse install/verify/rollback or choose a new directory')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,34}', args.pair):
        raise ValueError('pair must be a lowercase DNS name, at most 35 characters')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', args.service_key):
        raise ValueError('invalid service key')
    sides = {role: {'role': role, 'kubeconfig': str(config.resolve())}
             for role, config in [('client', args.client_kubeconfig), ('server', args.server_kubeconfig)]}
    for side in sides.values():
        side['clusterID'] = cluster_id(side)
    if sides['client']['clusterID'] == sides['server']['clusterID']:
        raise ValueError('client and server must be different clusters')
    images = json.loads((BUNDLE / 'manifest.json').read_text())['images']
    state = {'pair': args.pair, 'serviceKey': args.service_key, 'secretName': args.secret_name, 'sides': sides}
    for role, side in sides.items():
        remote_id = sides['server' if role == 'client' else 'client']['clusterID']
        objects = get(side, 'gateway' + role)['items']
        matches = [o for o in objects if o['metadata'].get('labels', {}).get('liqo.io/remote-cluster-id') == remote_id]
        if len(matches) != 1:
            raise ValueError(f'{role}: expected one existing gateway to {remote_id}')
        gateway = matches[0]
        side.update(name=gateway['metadata']['name'], namespace=gateway['metadata']['namespace'],
                    gatewayUID=gateway['metadata']['uid'], oldRef=gateway['spec'][ref_field(side)],
                    release=f'udp-{args.pair}-{role}', secretCreated=False)
        if side['oldRef']['name'] != 'wireguard-' + role:
            raise ValueError('prepare requires native wireguard templates; roll back existing addon first')
        base = get(side, side['oldRef']['kind'], side['oldRef']['name'], side['oldRef']['namespace'])
        side['oldTemplate'] = base
        side['template'] = render(base, role, side['release'], args.service_key,
                                  images[0]['reference'], images[1]['reference'], args.secret_name)
        for kind in ['wggatewayclienttemplates', 'wggatewayservertemplates']:
            for obj in get(side, kind)['items']:
                if obj['metadata'].get('annotations', {}).get('udp-adapter.liqo.io/service-key') == args.service_key:
                    raise ValueError('service key already reserved in this cluster')
        secret = get(side, 'secret', args.secret_name, 'liqo')
        if not {'config.json5', 'ca.crt', 'tls.crt', 'tls.key'} <= secret.get('data', {}).keys():
            raise ValueError('Zenoh Secret requires config.json5, ca.crt, tls.crt, tls.key')
        connection_ready(side, 5)
        if get(side, 'deployment', 'gw-' + side['name'], side['namespace'])['spec']['replicas'] != 1:
            raise ValueError('existing deployment must have one replica')
    state_dir.mkdir(parents=True, mode=0o700)
    save(state_dir / 'state.json', state)
    chart = next((BUNDLE / 'charts').glob('*.tgz'))
    for role, side in sides.items():
        values = state_dir / f'{role}-values.yaml'
        save(values, {'gatewayTemplate': side['template']})
        rendered = run(['helm', 'template', side['release'], chart, '-n', 'liqo', '-f', values], quiet=True)
        (state_dir / f'{role}-template.yaml').write_text(rendered)
        kubectl(side, 'create', '--dry-run=server', '-f', '-', payload=rendered)
    print(f'Prepared {state_dir}; review client/server-values.yaml. No cluster resources changed.')


def copy_secret(side, state, state_path):
    name = state['secretName']
    source = get(side, 'secret', name, 'liqo')
    existing = json.loads(kubectl(side, 'get', 'secret', name, '-n', side['namespace'],
                                 '--ignore-not-found', '-o', 'json') or 'null')
    reference = 'liqo/' + name
    if existing:
        annotations = existing['metadata'].get('annotations', {})
        if annotations.get('udp-adapter.liqo.io/pair') != state['pair']:
            raise ValueError('tenant Secret is not owned by this pair; refusing to adopt it')
        if annotations.get(CONFIG_SOURCE, reference) != reference:
            raise ValueError('tenant Secret refers to another configuration source')
        managed = (existing['metadata'].get('labels', {}).get(CONFIG_MANAGED) == 'true'
                   and annotations.get(CONFIG_SOURCE) == reference)
        if not managed and (existing.get('data') != source['data']
                            or existing.get('type', 'Opaque') != source.get('type', 'Opaque')):
            raise ValueError('unmanaged tenant Secret differs from liqo Secret; refusing to overwrite')
    namespace = get(side, 'namespace', side['namespace'])
    if namespace['metadata'].get('labels', {}).get('liqo.io/tenant-namespace') != 'true':
        raise ValueError('configuration copies require a Liqo tenant namespace')
    authorized_source = namespace['metadata'].get('annotations', {}).get(CONFIG_SOURCE)
    if authorized_source not in (None, reference):
        raise ValueError('tenant namespace authorizes another configuration source')
    if not existing:
        # Save intent first so an interrupted create can be retried or rolled back.
        side['secretCreated'] = True
        save(state_path, state)
    if authorized_source != reference:
        side['configNamespaceAuthorizationCreated'] = True
        save(state_path, state)
        try:
            kubectl(side, 'patch', 'namespace', side['namespace'], '--type=merge', '-p', json.dumps({
                'metadata': {'resourceVersion': namespace['metadata']['resourceVersion'],
                             'annotations': {CONFIG_SOURCE: reference}}}))
        except Exception:
            side['configNamespaceAuthorizationCreated'] = False
            save(state_path, state)
            raise
    if existing:
        if not managed and 'configRegistrationBefore' not in side:
            side['configRegistrationBefore'] = {
                'managed': existing['metadata'].get('labels', {}).get(CONFIG_MANAGED),
                'source': existing['metadata'].get('annotations', {}).get(CONFIG_SOURCE)}
            save(state_path, state)
        existing['metadata'].setdefault('labels', {})[CONFIG_MANAGED] = 'true'
        annotations = existing['metadata'].setdefault('annotations', {})
        annotations[CONFIG_SOURCE] = reference
        annotations.pop('kubectl.kubernetes.io/last-applied-configuration', None)
        existing['data'] = source['data']
        existing['type'] = source.get('type', 'Opaque')
        kubectl(side, 'replace', '-f', '-', payload=json.dumps(existing))
        return
    clean = {'apiVersion': 'v1', 'kind': 'Secret', 'type': source.get('type', 'Opaque'),
             'metadata': {'name': name, 'namespace': side['namespace'],
                          'labels': {CONFIG_MANAGED: 'true'}, 'annotations': {
                              CONFIG_SOURCE: reference,
                              'udp-adapter.liqo.io/pair': state['pair']}}, 'data': source['data']}
    kubectl(side, 'create', '-f', '-', payload=json.dumps(clean))


def patch_ref(side, reference):
    kubectl(side, 'patch', 'gateway' + side['role'], side['name'], '-n', side['namespace'],
            '--type=merge', '-p', json.dumps({'spec': {ref_field(side): reference}}))


def release_config_secret(side, state):
    """Undo only registration owned by this state, retaining updated credentials."""
    name = state['secretName']
    reference = 'liqo/' + name
    obj = json.loads(kubectl(side, 'get', 'secret', name, '-n', side['namespace'],
                             '--ignore-not-found', '-o', 'json') or 'null')
    owned = obj and obj['metadata'].get('annotations', {}).get('udp-adapter.liqo.io/pair') == state['pair']
    if side['secretCreated']:
        if owned:
            kubectl(side, 'delete', 'secret', name, '-n', side['namespace'])
        side['secretCreated'] = False
    elif owned and 'configRegistrationBefore' in side:
        annotations = obj['metadata'].get('annotations', {})
        if (annotations.get(CONFIG_SOURCE) == reference
                and obj['metadata'].get('labels', {}).get(CONFIG_MANAGED) == 'true'):
            before = side['configRegistrationBefore']
            kubectl(side, 'patch', 'secret', name, '-n', side['namespace'], '--type=merge',
                    '-p', json.dumps({'metadata': {
                        'resourceVersion': obj['metadata']['resourceVersion'],
                        'labels': {CONFIG_MANAGED: before['managed']},
                        'annotations': {CONFIG_SOURCE: before['source']}}}))
        del side['configRegistrationBefore']
    if not side.get('configNamespaceAuthorizationCreated'):
        return
    remaining = get(side, 'secrets', namespace=side['namespace'])['items']
    if any(secret['metadata'].get('labels', {}).get(CONFIG_MANAGED) == 'true'
           and secret['metadata'].get('annotations', {}).get(CONFIG_SOURCE) == reference
           for secret in remaining):
        return
    namespace = get(side, 'namespace', side['namespace'])
    if namespace['metadata'].get('annotations', {}).get(CONFIG_SOURCE) == reference:
        kubectl(side, 'patch', 'namespace', side['namespace'], '--type=merge', '-p', json.dumps({
            'metadata': {'resourceVersion': namespace['metadata']['resourceVersion'],
                         'annotations': {CONFIG_SOURCE: None}}}))
    side['configNamespaceAuthorizationCreated'] = False


def rollback(state, state_path, timeout):
    for role in ['client', 'server']:
        side = state['sides'][role]
        gateway = check_identity(side)
        if gateway['spec'][ref_field(side)] not in [side['oldRef'], new_ref(side)]:
            raise ValueError('gateway reference changed externally; refusing to overwrite')
        patch_ref(side, side['oldRef'])
        wait_gateway(side, side['oldTemplate'], timeout)
    for side in state['sides'].values():
        run(['helm', 'uninstall', side['release'], '--kubeconfig', side['kubeconfig'],
             '-n', 'liqo', '--ignore-not-found'])
        release_config_secret(side, state)
    save(state_path, state)
    for side in state['sides'].values():
        connection_ready(side, timeout)
    print('Rolled back to native WireGuard. State retained for reinstall.')


def install(state, state_path, timeout):
    chart = next((BUNDLE / 'charts').glob('*.tgz'))
    for side in state['sides'].values():
        gateway = check_identity(side)
        if gateway['spec'][ref_field(side)] not in [side['oldRef'], new_ref(side)]:
            raise ValueError('gateway reference changed externally')
    try:
        for role in ['server', 'client']:
            side = state['sides'][role]
            copy_secret(side, state, state_path)
            run(['helm', 'upgrade', '--install', side['release'], chart, '--kubeconfig', side['kubeconfig'],
                 '-n', 'liqo', '-f', state_path.parent / f'{role}-values.yaml', '--atomic', '--timeout', f'{timeout}s'])
            patch_ref(side, new_ref(side))
            wait_gateway(side, side['template'], timeout)
        verify(state, timeout)
    except Exception:
        print('Install failed; restoring native gateway references.', file=sys.stderr, flush=True)
        rollback(state, state_path, timeout)
        raise


def verify(state, timeout):
    for side in state['sides'].values():
        gateway = check_identity(side)
        if gateway['spec'][ref_field(side)] != new_ref(side):
            raise ValueError('gateway is not using the prepared addon template')
        wait_gateway(side, side['template'], timeout)
        connection_ready(side, timeout)
    print('Gateway checks passed. Also run cross-cluster UDP traffic checks; Ready alone is insufficient.')


def sync_config(state, state_path):
    """Register an installed pair without reinstalling templates or changing references."""
    for side in state['sides'].values():
        gateway = check_identity(side)
        if gateway['spec'][ref_field(side)] != new_ref(side):
            raise ValueError('gateway is not using the prepared addon template')
    for role in ['server', 'client']:
        copy_secret(state['sides'][role], state, state_path)
    print('Configuration copies registered. Verify controller rollouts and cross-cluster traffic.')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'install', 'verify', 'rollback', 'sync-config'])
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--client-kubeconfig', type=Path)
    parser.add_argument('--server-kubeconfig', type=Path)
    parser.add_argument('--pair')
    parser.add_argument('--service-key')
    parser.add_argument('--secret-name', default='zenoh-config')
    parser.add_argument('--timeout', type=int, default=180)
    args = parser.parse_args()
    if args.command == 'prepare':
        if not all([args.client_kubeconfig, args.server_kubeconfig, args.pair, args.service_key]):
            parser.error('prepare requires --client-kubeconfig, --server-kubeconfig, --pair, --service-key')
        prepare(args)
    else:
        state_path = args.state.resolve() / 'state.json'
        state = json.loads(state_path.read_text())
        if args.command == 'install':
            install(state, state_path, args.timeout)
        elif args.command == 'rollback':
            rollback(state, state_path, args.timeout)
        elif args.command == 'sync-config':
            sync_config(state, state_path)
        else:
            verify(state, args.timeout)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        sys.exit(1)
