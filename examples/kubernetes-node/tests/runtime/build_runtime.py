"""Build from a sealed base, then test the exact candidate on disposable disks."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from materials import HERE, assemble, checked, sha256

ROOT = HERE.parent.parent
BASE = ROOT / 'tests/base'


def harness():
    # Private instance of the base harness with a single read-only audit target.
    spec = importlib.util.spec_from_file_location('base_harness', BASE / 'build.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.DISKS = ['base']
    return module


def run(source, digest, store, output):
    source, store, output = [Path(p).resolve() for p in (source, store, output)]
    checked(source, digest)
    output.mkdir(mode=0o700)
    vm = harness()
    with tempfile.TemporaryDirectory(dir=output) as work:
        root = Path(work)
        phases = {}
        for phase in ('install', 'cold', 'audit'):
            directory = root / phase
            directory.mkdir()
            os.chdir(directory)
            if phase == 'install':
                vm.overlay('builder', source)
                subprocess.run(['qemu-img', 'resize', '-q', 'builder', '20G'], check=True)
                seed = vm.stage('builder', ROOT / 'runtime.sh',
                                [('capz-sanitize.sh', ROOT / 'sanitize.sh')])
                shutil.copyfile(HERE / 'check-runtime.sh', seed / 'check-runtime.sh')
                inventory = assemble(store, seed / 'materials')
                print('Validated package checksums and OCI layers', flush=True)
                result, accel = vm.boot('builder', seed)
                if result != ['installed', 'complete']:
                    raise ValueError('missing installation evidence')
                subprocess.run(['qemu-img', 'convert', '-c', '-O', 'qcow2', 'builder', '../base'], check=True)
                candidate = root / 'base'
                candidate.chmod(0o400)
                before = sha256(candidate)
            elif phase == 'cold':
                vm.overlay('builder', candidate)
                seed = vm.stage('builder', HERE / 'cold.sh', [])
                (seed / 'meta-data').write_text('instance-id: iid-capz-runtime-test\nlocal-hostname: node-cold\n')
                result, accel = vm.boot('builder', seed)
                if result != ['cri', 'sandbox', 'probe', 'negatives', 'complete']:
                    raise ValueError('missing offline runtime evidence')
            else:
                vm.overlay('inspector', source)
                Path('base').symlink_to(candidate)
                seed = vm.stage('inspector', HERE / 'audit.sh', [('audit.py', BASE / 'audit.py')])
                result, accel = vm.boot('inspector', seed, inspect=True)
                if result != ['attach', 'clean', 'complete']:
                    raise ValueError('missing read-only audit evidence')
            phases[phase] = {'checks': result, 'accelerator': accel}
            os.chdir(root)
            shutil.rmtree(directory)
        checked(source, digest)
        checked(candidate, before)
        subprocess.run(['qemu-img', 'check', '-q', candidate], check=True)
        info = json.loads(subprocess.check_output(['qemu-img', 'info', '--output=json', candidate]))
        if info.get('backing-filename'):
            raise ValueError('unexpected backing file')
        (output / 'inventory.json').write_bytes(inventory)
        report = {'sourceSha256': digest, 'inventorySha256': sha256(output / 'inventory.json'),
                  'fileSha256': before, 'virtualBytes': info['virtual-size'],
                  'compressedBytes': candidate.stat().st_size, 'phases': phases}
        (output / 'verification.json').write_text(json.dumps(report, indent=2) + '\n')
        candidate.rename(output / 'node-runtime.qcow2')
        os.chdir(output)
        print(json.dumps(report))


if __name__ == '__main__':
    run(*sys.argv[1:])
