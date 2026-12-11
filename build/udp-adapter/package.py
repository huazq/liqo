#!/usr/bin/env python3
"""Build an offline UDP adapter Helm addon for linux/amd64."""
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

ROOT = Path(__file__).resolve().parents[2]


def run(*args, env=None):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), cwd=ROOT, env=env, check=True)


def capture(*args, env=None):
    return subprocess.check_output(list(map(str, args)), cwd=ROOT, env=env, text=True).strip()


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/udp-adapter')
    parser.add_argument('--build-id', default='')
    args = parser.parse_args()
    if args.build_id and not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?', args.build_id):
        parser.error('--build-id must contain 1-48 lowercase letters, digits, or hyphens and start and end with a letter or digit')
    sha = capture('git', 'rev-parse', 'HEAD')
    short = sha[:8]
    revision = f'{short}-{args.build_id}' if args.build_id else short
    name = f'liqo-udp-adapter-{revision}-linux-amd64'
    out = args.output.resolve()
    bundle = out / name
    work = out / ('.work-' + name)
    if bundle.exists():
        raise RuntimeError('output exists; move old output before rebuilding')
    work.mkdir(parents=True, exist_ok=True)
    bundle.mkdir(parents=True)
    env = {**os.environ, 'GOTOOLCHAIN': 'go1.25.5', 'CGO_ENABLED': '0', 'GOOS': 'linux', 'GOARCH': 'amd64'}
    go_version = capture('go', 'version', env=env)
    run('go', 'test', '-count=1', './test/spike/zenoh-wireguard/adapter', env=env)
    records = []
    adapter_ref = f'docker.io/liqo-zenoh-bundle/udp-adapter:udp-{revision}-r1'
    for binary in ['zenoh-udp-adapter', 'udp-echo', 'udp-probe']:
        target = work / binary
        source = './test/spike/zenoh-wireguard/cmd/' + binary
        run('go', 'build', '-trimpath', '-ldflags=-s -w', '-o', target, source, env=env)
        records.append({'path': source, 'binary': binary, 'sha256': digest(target)})
    (work / 'Dockerfile').write_text('FROM scratch\nCOPY zenoh-udp-adapter udp-echo udp-probe /\nUSER 65532:65532\nENTRYPOINT ["/zenoh-udp-adapter"]\n')
    run('docker', 'build', '--platform', 'linux/amd64', '-t', adapter_ref, work)
    run('docker', 'run', '--rm', '--network', 'none', adapter_ref, '--help')
    bridge_source = 'liqo-zenoh-bridge-tcp:compat-1.10'
    bridge_ref = f'docker.io/liqo-zenoh-bundle/zenoh-bridge-tcp:zenoh-{revision}'
    run('docker', 'tag', bridge_source, bridge_ref)
    images = []
    for ref in [adapter_ref, bridge_ref]:
        info = json.loads(capture('docker', 'image', 'inspect', ref))[0]
        if (info['Os'], info['Architecture']) != ('linux', 'amd64'):
            raise RuntimeError('incorrect image platform')
        images.append({'reference': ref, 'imageID': info['Id'], 'sizeBytes': info['Size'],
                       'platform': 'linux/amd64'})
    images[0].update(sourceCommit=sha, binaries=records)
    images[1].update(sourceCommit=None, source='prebuilt compatibility bridge',
                     originalReference=bridge_source,
                     binaryVersion=capture('docker', 'run', '--rm', '--network', 'none', bridge_ref, '--version'))
    chart = work / 'chart'
    shutil.copytree(ROOT / 'deployments/liqo-udp-adapter', chart, dirs_exist_ok=True)
    chart_metadata = (chart / 'Chart.yaml').read_text().replace('version: 0.1.0\n', f'version: 0.1.0-zenoh.{revision}\n')
    chart_metadata = re.sub(r'^appVersion:.*$', f'appVersion: zenoh-{revision}', chart_metadata, flags=re.M)
    (chart / 'Chart.yaml').write_text(chart_metadata)
    (bundle / 'charts').mkdir()
    shutil.copytree(ROOT / 'build/udp-adapter/scripts', bundle / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(ROOT / 'build/controlplane/scripts/import-images.sh', bundle / 'scripts/import-images.sh')
    shutil.copy2(ROOT / 'build/udp-adapter/verify.py', bundle / 'scripts/verify-package.py')
    shutil.copytree(ROOT / 'build/udp-adapter/examples', bundle / 'examples')
    # All bundled examples must reference images shipped in this release,
    # including the three native Gateway containers from the control-plane pack.
    for example in (bundle / 'examples').glob('*.yaml'):
        text = example.read_text()
        text = re.sub(r'docker.io/liqo-zenoh-bundle/([a-z-]+):[^\s\"\',]+',
                      lambda match: adapter_ref if match[1] == 'udp-adapter' else
                      f'docker.io/liqo-zenoh-bundle/{match[1]}:zenoh-{revision}', text)
        example.write_text(text)
    shutil.copy2(ROOT / 'build/udp-adapter/INSTALL.md', bundle / 'README.md')
    shutil.copy2(ROOT / 'LICENSE', bundle / 'LICENSE')
    (chart / 'README.md').write_text((bundle / 'README.md').read_text())
    run('helm', 'lint', chart, '-f', bundle / 'examples/client-values.yaml')
    run('helm', 'lint', chart, '-f', bundle / 'examples/server-values.yaml')
    run('helm', 'package', chart, '-d', bundle / 'charts')
    (bundle / 'manifest.json').write_text(json.dumps({
        'createdUTC': datetime.now(timezone.utc).isoformat(), 'sourceCommit': sha,
        'buildID': args.build_id,
        'goVersion': go_version, 'platform': 'linux/amd64', 'images': images,
        'trackedChanges': capture('git', 'diff', 'HEAD', '--stat'),
        'sourceFilesSHA256': {str(p.relative_to(ROOT)): digest(p) for p in
                              sorted((ROOT / 'test/spike/zenoh-wireguard').rglob('*.go'))},
        'scope': 'existing single-replica Liqo WireGuard gateways, one key per pair',
        'clusterVerification': 'not performed by packaging script; see release-level verification if present'}, indent=2) + '\n')
    refs = [item['reference'] for item in images]
    (bundle / 'images.txt').write_text('\n'.join(refs) + '\n')
    image_archive = out / (name + '-images.tar.gz')
    with subprocess.Popen(['docker', 'save', *refs], stdout=subprocess.PIPE) as process:
        with gzip.open(image_archive, 'wb', compresslevel=1) as stream:
            shutil.copyfileobj(process.stdout, stream)
        if process.wait():
            raise RuntimeError('docker save failed')
    run('gzip', '-t', image_archive)
    checksums = ''.join(f'{digest(p)}  {p.relative_to(bundle)}\n' for p in sorted(bundle.rglob('*')) if p.is_file())
    (bundle / 'SHA256SUMS').write_text(checksums)
    run('python3', ROOT / 'build/udp-adapter/verify.py', bundle, image_archive)
    installer = out / (name + '-installer.tar.gz')
    with tarfile.open(installer, 'w:gz') as archive:
        archive.add(bundle, arcname=name)
    (out / (name + '-SHA256SUMS')).write_text(''.join(f'{digest(p)}  {p.name}\n' for p in [installer, image_archive]))
    print(f'Installer: {installer}\nImages: {image_archive}')


if __name__ == '__main__':
    main()
