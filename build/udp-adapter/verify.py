#!/usr/bin/env python3
"""Check installer checksums and the exact two image references in an offline archive."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('images', type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    checked = 0
    for line in (bundle / 'SHA256SUMS').read_text().splitlines():
        expected, relative = line.split('  ', 1)
        path = (bundle / relative).resolve()
        if bundle not in path.parents or digest(path) != expected:
            raise RuntimeError(f'checksum mismatch: {relative}')
        checked += 1
    metadata = json.loads((bundle / 'manifest.json').read_text())
    expected_refs = {item['reference'] for item in metadata['images']}
    assert len(expected_refs) == 2
    assert expected_refs == set((bundle / 'images.txt').read_text().splitlines())
    with tarfile.open(args.images, 'r:gz') as archive:
        saved = json.load(archive.extractfile('manifest.json'))
        actual = {ref if ref.startswith('docker.io/') else 'docker.io/' + ref
                  for item in saved for ref in item['RepoTags']}
        assert actual == expected_refs
        for item in saved:
            record = next(record for record in metadata['images'] if
                          record['reference'].removeprefix('docker.io/') in item['RepoTags'] or
                          record['reference'] in item['RepoTags'])
            config_hash = hashlib.sha256(archive.extractfile(item['Config']).read()).hexdigest()
            assert record['imageID'] == 'sha256:' + config_hash
    print(json.dumps({'installerChecksums': checked, 'imageReferences': len(expected_refs),
                      'imageConfigIDsMatch': True, 'platform': metadata['platform']}))


if __name__ == '__main__':
    main()
