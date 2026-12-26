"""Maintainer tool. Resolve the exact linux/amd64 children at the upstream registries."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import subprocess
import sys

ACCEPT = ', '.join(('application/vnd.oci.image.index.v1+json',
                    'application/vnd.docker.distribution.manifest.list.v2+json',
                    'application/vnd.oci.image.manifest.v1+json',
                    'application/vnd.docker.distribution.manifest.v2+json'))



def fetch(url):
    return subprocess.check_output(['curl', '--proto', '=https', '-fsSL', '--max-time', '90',
                                    '--retry', '2', '-H', 'Accept: ' + ACCEPT, url])


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def resolve(ref):
    registry, path = ref.split('/', 1)
    repo, tag = path.rsplit(':', 1)
    origin = f'https://{registry}/v2/{repo}/manifests/'
    data = fetch(origin + tag)
    index = json.loads(data)
    if 'manifests' in index:
        selected, = [i for i in index['manifests'] if i['platform']['os'] == 'linux'
                     and i['platform']['architecture'] == 'amd64']
        data = fetch(origin + selected['digest'])
        if digest(data) != selected['digest']:
            raise ValueError('manifest digest mismatch: ' + ref)
    manifest = json.loads(data)
    result = {'name': ref, 'manifest': digest(data), 'config': manifest['config']['digest']}
    print(json.dumps(result), flush=True)
    return result


if __name__ == '__main__':
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(resolve, sys.argv[1:]))
