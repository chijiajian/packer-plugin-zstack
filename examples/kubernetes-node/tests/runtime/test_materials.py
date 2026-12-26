"""Small offline fixtures for the host checks. No registry or hypervisor needed."""
from pathlib import Path
import json
import tempfile
import unittest

from materials import HERE, archive, canonical, checked, inspect_image, inventory, sha256


class MaterialChecks(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.blobs = self.root / 'blobs/sha256'
        self.blobs.mkdir(parents=True)
        self.lock = json.loads((HERE / 'lock.json').read_bytes())

    def save(self, obj):
        tmp = self.root / 'new'
        tmp.write_bytes(canonical(obj))
        digest = sha256(tmp)
        tmp.rename(self.blobs / digest)
        return {'digest': 'sha256:' + digest, 'size': (self.blobs / digest).stat().st_size}

    def image(self, arch):
        config = self.save({'architecture': arch, 'os': 'linux'})
        manifest = self.save({'config': config, 'mediaType': 'application/vnd.oci.image.manifest.v1+json',
                              'layers': [self.save({'layer': 1})]})
        return dict(name='example.invalid/node:1', config=config['digest'], manifest=manifest['digest'])

    def test_missing_or_changed_dependency(self):
        path = self.root / 'package'
        with self.assertRaises(ValueError):
            checked(path, '0' * 64)
        path.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            checked(path, '0' * 64)

    def test_other_architecture_rejected_even_when_hashes_match(self):
        with self.assertRaisesRegex(ValueError, 'wrong architecture'):
            inspect_image(self.root, self.image('arm64'))

    def test_inconsistent_config_rejected(self):
        row = self.image('amd64')
        row['config'] = 'sha256:' + '0' * 64
        with self.assertRaisesRegex(ValueError, 'config mismatch'):
            inspect_image(self.root, row)

    def test_missing_calico_initializer_rejected(self):
        files = self.root / 'files'
        files.mkdir()
        manifest = files / 'calico.yaml'
        plugins = [x['name'] for x in self.lock['images'] if x['name'].startswith('quay.io/')]
        self.assertIn('quay.io/calico/third-party-cni-plugins:v3.33.0', plugins)
        manifest.write_text(''.join('  image: ' + name + '\n' for name in plugins))
        self.lock['materials'] = {'calico.yaml': {'sha256': sha256(manifest)}}
        self.lock['images'] = [x for x in self.lock['images'] if 'third-party-cni-plugins' not in x['name']]
        with self.assertRaisesRegex(ValueError, 'references differ'):
            inventory(self.root, self.lock)

    def test_two_archives_are_identical(self):
        image = self.image('amd64')
        a, b = self.root / 'a.tar', self.root / 'b.tar'
        archive(self.root, [image], a)
        archive(self.root, [image], b)
        self.assertEqual(sha256(a), sha256(b))


if __name__ == '__main__':
    unittest.main()
