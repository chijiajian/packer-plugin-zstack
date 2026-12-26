"""Optional connected preparation. Fetch public objects only by locked hashes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from materials import HERE, checked, inspect_image, inventory


def download(url, target, expected):
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            tmp = Path(directory) / target.name
            subprocess.run(['curl', '--proto', '=https', '-fsSL', '--retry', '2',
                            '--max-time', '900', '--output', tmp, '-H',
                            'Accept: application/vnd.docker.distribution.manifest.v2+json, '
                            'application/vnd.oci.image.manifest.v1+json', url], check=True)
            checked(tmp, expected).rename(target)
    return checked(target, expected)


def fetch(store):
    lock = json.loads((HERE / 'lock.json').read_text())
    files, blobs = store / 'files', store / 'blobs/sha256'
    for folder in files, blobs:
        folder.mkdir(parents=True, exist_ok=True)
    for name, item in lock['materials'].items():
        download(item['source'], files / name, item['sha256'])
    for image in lock['images']:
        registry, path = image['name'].split('/', 1)
        origin = f"https://{registry}/v2/{path.rsplit(':', 1)[0]}/"
        digest = image['manifest']
        manifest = json.loads(download(origin + 'manifests/' + digest, blobs / digest[7:],
                                       digest[7:]).read_bytes())
        for item in [manifest['config'], *manifest['layers']]:
            digest = item['digest']
            download(origin + 'blobs/' + digest, blobs / digest[7:], digest[7:])
        inspect_image(store, image)
        print('verified', image['name'])
    inventory(store, lock)


if __name__ == '__main__':
    fetch(Path(sys.argv[1]))
