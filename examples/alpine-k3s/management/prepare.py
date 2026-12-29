#!/usr/bin/env python3
"""Acquire pinned inputs or run the isolated, offline Alpine management build."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
LOCK = HERE / "base.lock"
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.23/"
K3S = "https://github.com/k3s-io/k3s/releases/download/"
SCRIPTS = ("base.lock", "first-boot.sh", "sanitize.sh", "checks/identity.sh", "checks/management-api.sh",
           "install.sh", "readiness.sh")


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()


def parse_lock():
    files = {}
    image = None
    for line in LOCK.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("container "):
            image = line.split()[1]
            continue
        sha, role, relative = line.split()
        name = Path(relative).name
        key = name if role == "k3s" else f"{role}/{name}"
        if role not in ("tools", "guest", "k3s") or name in ("", ".", "..") or key in files:
            raise ValueError("invalid base.lock entry")
        files[key] = (sha, (K3S if role == "k3s" else ALPINE) + relative)
    if not image or not image.startswith("alpine@sha256:") or "k3s" not in files:
        raise ValueError("incomplete base.lock")
    # Optional registry mirror changes the location only, never the pinned digest.
    mirror = os.environ.get("ALPINE_REGISTRY")
    if mirror:
        if not mirror[0].isalnum() or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.:-" for c in mirror):
            raise ValueError("ALPINE_REGISTRY must be a registry hostname[:port]")
        image = f"{mirror}/library/{image}"
    return image, files


def run(*args):
    subprocess.run(args, check=True)


def fetch(cache, image, files):
    # Never overwrite bad cached bytes. Quarantine mismatches before retrying.
    def download(key):
        sha, url = files[key]
        path = cache / key
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=cache) as stage:
                run("curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                    "--retry", "3", "--max-time", "600", url, "-o", stage.name)
                if digest(Path(stage.name)) != sha:
                    raise ValueError(f"download checksum mismatch: {key}")
                os.link(stage.name, path)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(download, files))
    if subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL).returncode:
        run("docker", "pull", "--platform", "linux/amd64", image)


def verify(cache, files):
    # The guest and tool installation use *.apk. Reject extra files before copying.
    actual = set()
    for path in cache.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("non-regular input in cache")
        if path.is_file():
            actual.add(path.relative_to(cache).as_posix())
    if actual != set(files):
        raise ValueError("missing or unexpected files in offline cache")
    for name, (sha, _) in files.items():
        if digest(cache / name) != sha:
            raise ValueError(f"cache checksum mismatch: {name}")


# SHA-256 of the independently reproduced 8.2 SHA256SUMS, pinned in source.
BUNDLE_HASH = "f1297f1581883074e0da9628b5108c23441613a9ab946df2db98312eca2bd6c4"


def plan(bundle, staged, candidate_sha256=None):
    import yaml

    approved = BUNDLE_HASH if candidate_sha256 is None else candidate_sha256
    sums = bundle / "SHA256SUMS"
    if digest(sums) != approved:
        raise ValueError("unexpected management release")
    files = {name: (sha, None) for sha, name in
             (line.split("  ") for line in sums.read_text().splitlines())}
    files["SHA256SUMS"] = (approved, None)
    verify(bundle, files)
    if candidate_sha256 is not None:
        from bundle import candidate_lock
        candidate_lock((bundle/"materials.lock").read_bytes())
        if not {"validation.yaml", "validation-zsvirt.yaml"} <= files.keys():
            raise ValueError("missing dual-platform validation")

    manifests = staged / "stages"
    manifests.mkdir()
    with (staged / "plan").open("w") as output:
        for path in sorted((bundle / "rendered").glob("*.yaml")):
            objects = list(yaml.load_all(path.read_bytes(), Loader=yaml.CSafeLoader))
            for obj in objects:
                kind, meta = obj["kind"], obj["metadata"]
                if kind in ("Deployment", "CustomResourceDefinition"):
                    meta.setdefault("annotations", {})["capz.zstack.io/bundle"] = approved
                    labels = meta.get("labels", {})
                    version = labels.get("app.kubernetes.io/version", "")
                    prefix = f"{approved}|{version}|"
                if kind == "Deployment":
                    container, = obj["spec"]["template"]["spec"]["containers"]
                    value = prefix + container["image"] + "|Never"
                elif kind == "CustomResourceDefinition":
                    spec = obj["spec"]
                    value = prefix + labels.get("cluster.x-k8s.io/v1beta2", "") + "|" + spec["scope"] + "|"
                    for v in spec["versions"]:
                        value += f'{v["name"]}:{str(v["served"]).lower()}:{str(v["storage"]).lower()},'
                elif kind.endswith("WebhookConfiguration"):
                    endpoint, = {(w["clientConfig"]["service"]["namespace"], w["clientConfig"]["service"]["name"])
                                 for w in obj["webhooks"]}
                    print(path.stem, "Endpoint", *endpoint, "-", file=output)
                    value = len(obj["webhooks"])
                elif kind == "Certificate":
                    value = "-"
                else:
                    continue
                print(path.stem, kind, meta.get("namespace", "-"), meta["name"], value, file=output)
            (manifests / path.name).write_text(json.dumps(
                {"apiVersion": "v1", "kind": "List", "items": objects}, sort_keys=True, separators=(",", ":")))
    (staged / "bundle.sha256").write_text(approved + "  SHA256SUMS\n")


def build(cache, image, output, bundle, candidate_sha256=None):
    if output.exists() or cache in output.parents:
        raise ValueError("use a new output directory outside the input cache")
    # Only target the newly allocated container. No host mounts or devices.
    cid = subprocess.check_output([
        "docker", "create", "--pull=never", "--platform", "linux/amd64",
        "--network", "none", image, "sh", "/build/sanitize.sh",
    ], text=True).strip()
    try:
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            for name in SCRIPTS:
                target = staged / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes((HERE / name).read_bytes())
            plan(bundle, staged, candidate_sha256)
            hashes = {name: digest(staged / name) for name in (*SCRIPTS, "plan")}
            hashes["bundle"] = BUNDLE_HASH if candidate_sha256 is None else candidate_sha256
            hashes["prepare.py"] = digest(Path(__file__))
            hashes["management.pkr.hcl"] = digest(HERE.parent / "management.pkr.hcl")
            run("docker", "cp", str(staged), f"{cid}:/build")
        run("docker", "cp", str(bundle), f"{cid}:/bundle")
        run("docker", "cp", str(cache), f"{cid}:/offline")
        run("docker", "start", "-a", cid)
        exit_code = subprocess.check_output([
            "docker", "inspect", "-f", "{{.State.ExitCode}}", cid,
        ], text=True).strip()
        if exit_code != "0":
            raise RuntimeError(f"assembly failed (container exit {exit_code})")
        output.mkdir(parents=True)
        run("docker", "cp", f"{cid}:/management.qcow2", str(output))
        disk = output / "management.qcow2"
        with disk.open("rb") as f:
            header = f.read(32)
        if header[:4] != b"QFI\xfb" or any(header[8:20]):
            raise ValueError("expected a standalone QCOW2 image")
        record = {
            "architecture": "x86_64", "firmware": "BIOS", "builder": image,
            "inputs": hashes,
            "virtualBytes": int.from_bytes(header[24:32], "big"),
            "compressedBytes": disk.stat().st_size, "sha256": digest(disk),
        }
        (output / "management.json").write_text(json.dumps(record, indent=2) + "\n")
    finally:
        run("docker", "rm", "-f", cid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["fetch", "verify", "build"])
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--candidate-sha256", help="independently approved SHA256 of v0.2.0 bundle/SHA256SUMS")
    args = parser.parse_args()
    if args.candidate_sha256 is not None and args.operation != "build":
        parser.error("candidate approval is only used for build")
    if args.operation == "build" and not (args.output and args.bundle):
        parser.error("build requires --output and --bundle")
    image, files = parse_lock()
    cache = args.inputs.resolve()
    if args.operation == "fetch":
        fetch(cache, image, files)
    verify(cache, files)
    print(f"Verified {len(files)} offline inputs", flush=True)
    if args.operation == "build":
        build(cache, image, args.output.resolve(), args.bundle.resolve(), args.candidate_sha256)


if __name__ == "__main__":
    main()
