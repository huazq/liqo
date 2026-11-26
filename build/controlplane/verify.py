#!/usr/bin/env python3
"""Check all rendered image references, including Liqo workload templates."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

bundle = Path(sys.argv[1])
text = (bundle / 'verification/rendered-cluster-a.yaml').read_text()
resources = [obj for obj in yaml.safe_load_all(text) if obj]
expected = set((bundle / 'images.txt').read_text().splitlines())
refs = set(re.findall(r'^\s*(?:-\s*)?(?:image|containerImage):\s*[\"\']?([^\s\"\']+)', text, re.M))
refs.update(re.findall(r'--zenoh-bridge-image=([^\s]+)', text))
assert refs == expected, f'image mismatch: missing={refs - expected}, unused={expected - refs}'
controller = next(obj for obj in resources if obj['kind'] == 'Deployment' and
                  obj['metadata']['name'] == 'liqo-controller-manager')
args = controller['spec']['template']['spec']['containers'][0]['args']
assert '--controlplane-transport=zenoh' in args
assert '--networking-enabled=true' in args
assert '--zenoh-config-secret-name=zenoh-config' in args
assert 'udp-adapter' not in text
crds = [yaml.safe_load(p.read_text()) for p in sorted((bundle / 'crds').glob('*.yaml'))]
assert any(obj['metadata']['name'] == 'remoteapiaccesses.core.liqo.io' for obj in crds)
assert all(obj['kind'] == 'CustomResourceDefinition' for obj in crds)
result = {'renderedResources': len(resources), 'images': len(refs), 'crds': len(crds),
          'zenohControlPlane': True, 'nativeNetworking': True, 'imageReferencesComplete': True}

# Check the flags emitted for both regular Pods and controller-created templates.
help_by_image = {}


def check_containers(value):
    if isinstance(value, dict):
        if 'image' in value and any(arg.startswith('--') for arg in value.get('args', [])):
            image = value['image']
            if image not in help_by_image:
                help_by_image[image] = subprocess.check_output(
                    ['docker', 'run', '--rm', '--network', 'none', image, '--help'],
                    text=True, stderr=subprocess.STDOUT)
            for arg in value['args']:
                if not arg.startswith('--'):
                    continue
                flag = arg.split('=', 1)[0]
                assert re.search(r'(?<!\S)-{1,2}' + re.escape(flag.lstrip('-')) + r'(?:\s|=|$)', help_by_image[image]), \
                    f'unsupported rendered flag {flag} in {image}'
        for nested in value.values():
            check_containers(nested)
    elif isinstance(value, list):
        for nested in value:
            check_containers(nested)


for resource in resources:
    check_containers(resource)
bridge_image = next(ref for ref in expected if '/zenoh-bridge-tcp:' in ref)
bridge_help = subprocess.check_output(
    ['docker', 'run', '--rm', '--network', 'none', bridge_image, '--help'], text=True)
for flag in ['--listen', '--backend', '--zenoh-config', '--reliability', '--metrics-addr']:
    assert flag in bridge_help
result['renderedContainerFlagsSupported'] = True
metadata = json.loads((bundle / 'manifest.json').read_text())
test_env = {**os.environ, 'GOTOOLCHAIN': metadata['goVersion'].split()[2]}
with (bundle / 'verification/controlplane-tests.log').open('w') as output:
    subprocess.run(
        ['go', 'test', './pkg/controlplane/zenoh', './pkg/liqo-controller-manager/controlplane', '-count=1'],
        cwd=Path(__file__).resolve().parents[2], env=test_env, stdout=output,
        stderr=subprocess.STDOUT, check=True)
result['controlPlaneUnitTestsPassed'] = True
(bundle / 'verification/package-check.json').write_text(json.dumps(result, indent=2) + '\n')
print(json.dumps(result, indent=2))
