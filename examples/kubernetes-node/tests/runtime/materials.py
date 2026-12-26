"""Validate the locked host inputs and produce a single-platform OCI archive."""
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

HERE = Path(__file__).resolve().parent


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as src:
        for block in iter(lambda: src.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def checked(path, sha):
    if not path.is_file() or sha256(path) != sha:
        raise ValueError(f'missing or incorrect digest: {path.name}')
    return path


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, separators=(',', ':')) + '\n').encode()


def blob(store, digest):
    if not re.fullmatch('sha256:[a-f0-9]{64}', digest):
        raise ValueError('invalid OCI digest')
    return checked(store / 'blobs/sha256' / digest[7:], digest[7:])


def inspect_image(store, image):
    path = blob(store, image['manifest'])
    manifest = json.loads(path.read_bytes())
    if manifest['config']['digest'] != image['config']:
        raise ValueError('config mismatch: ' + image['name'])
    blobs = {path}
    for item in [manifest['config'], *manifest['layers']]:
        file = blob(store, item['digest'])
        if file.stat().st_size != item['size']:
            raise ValueError('blob length mismatch: ' + file.name)
        blobs.add(file)
    config = json.loads((store / 'blobs/sha256' / image['config'][7:]).read_bytes())
    if (config['os'], config['architecture']) != ('linux', 'amd64'):
        raise ValueError('wrong architecture: ' + image['name'])
    descriptor = dict(mediaType=manifest['mediaType'], size=path.stat().st_size,
                      digest=image['manifest'], platform={'os': 'linux', 'architecture': 'amd64'},
                      annotations={'io.containerd.image.name': image['name'],
                                   'org.opencontainers.image.ref.name': image['name']})
    return descriptor, blobs


def archive(store, images, target):
    descriptors, files = [], set()
    for image in images:
        descriptor, blobs = inspect_image(store, image)
        descriptors.append(descriptor)
        files.update(blobs)
    with tarfile.open(target, 'w', format=tarfile.USTAR_FORMAT) as tar:
        for name, obj in [('oci-layout', {'imageLayoutVersion': '1.0.0'}),
                          ('index.json', {'schemaVersion': 2, 'manifests': descriptors})]:
            data = canonical(obj)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for path in sorted(files):
            info = tarfile.TarInfo('blobs/sha256/' + path.name)
            info.size = path.stat().st_size
            with path.open('rb') as stream:
                tar.addfile(info, stream)


def inventory(store, lock):
    observed = {}
    for name, record in lock['materials'].items():
        path = store / 'files' / name
        digest = sha256(path)
        if digest != record['sha256']:
            raise ValueError('incorrect digest: ' + name)
        observed[name] = dict(record, sha256=digest)
        if name.endswith('.deb'):
            for key, expected in [('Architecture', 'amd64'), ('Package', name[:-4]),
                                  ('Version', record['version'])]:
                actual = subprocess.check_output(['dpkg-deb', '-f', path, key], text=True).strip()
                if actual != expected:
                    raise ValueError(f'{name}: wrong {key}')
    if lock['platform'] != 'linux/amd64':
        raise ValueError('unsupported platform')
    addons = (store / 'files/calico.yaml').read_text()
    plugins = set(re.findall(r'^ +image: (\S+)', addons, re.M))
    if not plugins or not all(ref.startswith('quay.io/calico/') for ref in plugins):
        raise ValueError('unexpected Calico image reference')
    names = [img['name'] for img in lock['images']]
    if len(names) != len(set(names)):
        raise ValueError('duplicate image tag')
    if set(names) != plugins | set(lock['kubeadmImages']) | {lock['probe']}:
        raise ValueError('image references differ from the release manifests')
    if lock['sandbox'] not in lock['kubeadmImages']:
        raise ValueError('sandbox image not in kubeadm inventory')
    images = []
    for image in lock['images']:
        descriptor, _ = inspect_image(store, image)
        images.append(dict(image, manifest=descriptor['digest']))
    return canonical(dict(lock, materials=observed, images=images))


def assemble(store, destination):
    lock = json.loads((HERE / 'lock.json').read_text())
    inventory_data = inventory(store, lock)
    destination.mkdir()
    (destination / 'lock.json').write_bytes(inventory_data)
    for name in lock['materials']:
        shutil.copyfile(store / 'files' / name, destination / name)
        checked(destination / name, lock['materials'][name]['sha256'])
    archive(store, lock['images'], destination / 'images.tar')
    if inventory_data != inventory(store, json.loads((HERE / 'lock.json').read_text())):
        raise ValueError('inventory drift between passes')
    with (destination / 'SHA256SUMS').open('w') as sums:
        for path in sorted(destination.iterdir()):
            if path.name != 'SHA256SUMS':
                print(sha256(path), ' ', path.name, file=sums, sep='')
    return inventory_data
