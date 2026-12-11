#!/usr/bin/env python3
"""Build the Zenoh control-plane Helm installer and a separate offline image archive."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = {
    'controllerManager': 'liqo-controller-manager',
    'crdReplicator': 'crd-replicator',
    'virtualKubelet': 'virtual-kubelet',
    'webhook': 'webhook',
    'ipam.internal': 'ipam',
    'proxy': 'proxy',
    'uninstaller': 'uninstaller',
    'metricAgent': 'metric-agent',
    'networking.fabric': 'fabric',
    'networking.gatewayTemplates.container.gateway': 'gateway',
    'networking.gatewayTemplates.container.wireguard': 'wireguard',
    'networking.gatewayTemplates.container.geneve': 'geneve',
}


def run(*args, env=None):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), cwd=ROOT, env=env, check=True)


def capture(*args, env=None):
    return subprocess.check_output(list(map(str, args)), cwd=ROOT, env=env, text=True).strip()


def put(path, content, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if executable:
        path.chmod(0o755)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def image_info(ref):
    return json.loads(capture('docker', 'image', 'inspect', ref))[0]


def export_images(path, refs):
    with subprocess.Popen(['docker', 'save', *refs], stdout=subprocess.PIPE) as process:
        with gzip.open(path, 'wb', compresslevel=1) as stream:
            shutil.copyfileobj(process.stdout, stream)
        if process.wait() != 0:
            raise RuntimeError('docker save failed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'controlplane')
    parser.add_argument('--arch', choices=['amd64', 'arm64'], default='amd64')
    parser.add_argument('--bridge-image', default='liqo-zenoh-bridge-tcp:compat-1.10')
    parser.add_argument('--go-toolchain', default='go1.25.5')
    parser.add_argument('--build-id', default='',
                        help='Optional unique suffix for rebuilding uncommitted source without reusing image tags')
    args = parser.parse_args()
    if args.build_id and not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?', args.build_id):
        parser.error('--build-id must contain 1-48 lowercase letters, digits, or hyphens and start and end with a letter or digit')
    sha = capture('git', 'rev-parse', 'HEAD')
    short = sha[:8]
    revision = f'{short}-{args.build_id}' if args.build_id else short
    tag = f'zenoh-{revision}'
    name = f'liqo-zenoh-controlplane-{revision}-linux-{args.arch}'
    out = args.output.resolve()
    bundle = out / name
    if bundle.exists():
        parser.error(f'output already exists: {bundle}; choose another --output')
    bridge_info = image_info(args.bridge_image)
    if (bridge_info['Os'], bridge_info['Architecture']) != ('linux', args.arch):
        parser.error('bridge image platform does not match --arch')
    env = {**os.environ, 'GOTOOLCHAIN': args.go_toolchain, 'CGO_ENABLED': '0',
           'GOOS': 'linux', 'GOARCH': args.arch}
    go_version = capture('go', 'version', env=env)
    work = out / f'.work-{name}'
    work.mkdir(parents=True, exist_ok=True)
    bundle.mkdir(parents=True)
    chart = work / 'chart'
    shutil.copytree(ROOT / 'deployments/liqo', chart)
    values = yaml.safe_load((chart / 'values.yaml').read_text())
    chart_meta = yaml.safe_load((chart / 'Chart.yaml').read_text())
    chart_meta.update(name='liqo-zenoh-controlplane', version=f'0.1.0-zenoh.{revision}',
                      appVersion=tag, description='Liqo with Zenoh control-plane API transport; native Liqo networking')
    put(chart / 'Chart.yaml', yaml.safe_dump(chart_meta, sort_keys=False))
    values.update(tag=tag, nameOverride='liqo', pullPolicy='IfNotPresent')
    values['telemetry']['enabled'] = False
    values['controlPlane'].update(transport='zenoh', zenoh={
        'bridgeImage': f'docker.io/liqo-zenoh-bundle/zenoh-bridge-tcp:{tag}',
        'configSecretName': 'zenoh-config', 'configSecretKey': 'config.json5'})
    image_refs = []
    records = []
    shutil.copy2(ROOT / 'build/liqo/Dockerfile', work / 'Dockerfile')
    for key, component in COMPONENTS.items():
        target = values
        for part in key.split('.'):
            target = target[part]
        repo = f'docker.io/liqo-zenoh-bundle/{component}'
        target['image'] = {'name': repo, 'version': tag}
        ref = f'{repo}:{tag}'
        source = f'./cmd/gateway/{component}' if component in ('wireguard', 'geneve') else f'./cmd/{component}'
        binary = work / 'bin' / args.arch / f'{component}_linux_{args.arch}'
        binary.parent.mkdir(parents=True, exist_ok=True)
        run('go', 'build', '-trimpath', '-ldflags=-s -w', '-o', binary, source, env=env)
        run('docker', 'build', '--platform', f'linux/{args.arch}', '--build-arg',
            f'COMPONENT={component}', '--build-arg', f'TARGETARCH={args.arch}',
            '-t', ref, '-f', work / 'Dockerfile', work)
        image_refs.append(ref)
        records.append({'reference': ref, 'source': source, 'sourceCommit': sha,
                        'binarySHA256': digest(binary)})
    cert_ref = f'docker.io/liqo-zenoh-bundle/cert-creator:{tag}'
    values['metricAgent']['initContainer']['image'] = {
        'name': 'docker.io/liqo-zenoh-bundle/cert-creator', 'version': tag}
    run('docker', 'build', '--platform', f'linux/{args.arch}', '-t', cert_ref,
        '-f', ROOT / 'build/cert-creator/Dockerfile', ROOT / 'build/cert-creator')
    image_refs.append(cert_ref)
    records.append({'reference': cert_ref, 'source': 'build/cert-creator/Dockerfile', 'sourceCommit': sha})
    bridge_ref = values['controlPlane']['zenoh']['bridgeImage']
    run('docker', 'tag', args.bridge_image, bridge_ref)
    bridge_version = capture('docker', 'run', '--rm', '--network', 'none', bridge_ref, '--version')
    image_refs.append(bridge_ref)
    records.append({'reference': bridge_ref, 'source': 'prebuilt local compatibility image',
                    'originalReference': args.bridge_image, 'originalImageID': bridge_info['Id'],
                    'binaryVersion': bridge_version, 'sourceCommit': None})
    put(chart / 'values.yaml', yaml.safe_dump(values, sort_keys=False))
    shutil.copy2(ROOT / 'build/controlplane/INSTALL.md', chart / 'README.md')
    (bundle / 'charts').mkdir()
    run('helm', 'lint', chart)
    run('helm', 'package', chart, '--destination', bundle / 'charts')
    shutil.copytree(ROOT / 'deployments/liqo/charts/liqo-crds/crds', bundle / 'crds')
    shutil.copytree(ROOT / 'build/controlplane/examples', bundle / 'examples')
    shutil.copytree(ROOT / 'build/controlplane/scripts', bundle / 'scripts')
    shutil.copy2(ROOT / 'build/controlplane/INSTALL.md', bundle / 'README.md')
    shutil.copy2(ROOT / 'LICENSE', bundle / 'LICENSE')
    put(bundle / 'images.txt', '\n'.join(sorted(image_refs)) + '\n')
    binary = bundle / 'bin' / 'liqoctl'
    binary.parent.mkdir()
    run('go', 'build', '-trimpath', '-ldflags=-s -w -X github.com/liqotech/liqo/pkg/liqoctl/version.LiqoctlVersion=' + tag,
        '-o', binary, './cmd/liqoctl', env=env)
    for record in records:
        info = image_info(record['reference'])
        if (info['Os'], info['Architecture']) != ('linux', args.arch):
            raise RuntimeError(f"unexpected image platform: {record['reference']}")
        record.update(imageID=info['Id'], repoDigests=info['RepoDigests'],
                      platform=f"{info['Os']}/{info['Architecture']}", sizeBytes=info['Size'])
    metadata = {'createdUTC': datetime.now(timezone.utc).isoformat(), 'sourceCommit': sha,
                'buildID': args.build_id,
                'sourceFilesSHA256': {
                    str(p.relative_to(ROOT)): digest(p)
                    for folder in ['cmd', 'pkg', 'internal', 'apis']
                    for p in sorted((ROOT / folder).rglob('*.go'))
                },
                'trackedChanges': capture('git', 'diff', 'HEAD', '--stat'), 'goVersion': go_version,
                'helmVersion': capture('helm', 'version', '--short'), 'platform': f'linux/{args.arch}',
                'scope': 'Zenoh control plane with native Liqo networking; external Zenoh router',
                'images': records, 'clusterVerification': 'not performed by packaging script'}
    put(bundle / 'manifest.json', json.dumps(metadata, indent=2) + '\n')
    rendered = bundle / 'verification' / 'rendered-cluster-a.yaml'
    rendered.parent.mkdir()
    packaged_chart = next((bundle / 'charts').glob('*.tgz'))
    with rendered.open('w') as stream:
        subprocess.run(['helm', 'template', 'liqo', str(packaged_chart), '-n', 'liqo', '-f',
                        str(bundle / 'examples/values-cluster-a.yaml')], stdout=stream, cwd=ROOT, check=True)
    run('python3', ROOT / 'build/controlplane/verify.py', bundle)
    images_archive = out / f'{name}-images.tar.gz'
    print('Exporting offline images:', images_archive, flush=True)
    export_images(images_archive, image_refs)
    run('gzip', '-t', images_archive)
    with tarfile.open(images_archive, 'r:gz') as archive:
        saved_images = json.load(archive.extractfile('manifest.json'))
        saved_refs = {ref if ref.startswith('docker.io/') else 'docker.io/' + ref
                      for item in saved_images for ref in item['RepoTags']}
        if saved_refs != set(image_refs):
            raise RuntimeError('image archive references do not match images.txt')
    report_path = bundle / 'verification/package-check.json'
    report = json.loads(report_path.read_text())
    report.update(imageArchiveIntegrity=True, imageArchiveReferencesComplete=True)
    put(report_path, json.dumps(report, indent=2) + '\n')
    checksums = ''.join(f'{digest(p)}  {p.relative_to(bundle)}\n'
                        for p in sorted(bundle.rglob('*')) if p.is_file())
    put(bundle / 'SHA256SUMS', checksums)
    installer = out / f'{name}-installer.tar.gz'
    with tarfile.open(installer, 'w:gz', compresslevel=1) as archive:
        archive.add(bundle, arcname=name)
    put(out / f'{name}-SHA256SUMS', ''.join(f'{digest(p)}  {p.name}\n' for p in [installer, images_archive]))
    print(f'Installer: {installer}\nImages: {images_archive}', flush=True)


if __name__ == '__main__':
    main()
