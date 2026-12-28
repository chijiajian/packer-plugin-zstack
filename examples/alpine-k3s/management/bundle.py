"""Assemble an offline, identity-free management payload from pinned local artifacts."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import yaml

HERE = Path(__file__).resolve().parent
ROOT = Path("/opt/capz")
PLATFORM = {"architecture": "amd64", "os": "linux"}
PROVIDERS = {
    "core": ("cluster-api", "CoreProvider", "repo/cluster-api/v1.15.1"),
    "bootstrap": ("kubeadm", "BootstrapProvider", "repo/bootstrap-kubeadm/v1.15.1"),
    "control-plane": ("kubeadm", "ControlPlaneProvider", "repo/control-plane-kubeadm/v1.15.1"),
    "infrastructure": ("zstack", "InfrastructureProvider", "zstack/infrastructure-zstack/v0.1.0"),
}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy(source, target, expected, executable=False):
    check(source.is_file() and not source.is_symlink(), f"{target.name}: missing or unsafe input")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    check(sha(target) == expected, f"{target.name}: SHA256 mismatch")
    target.chmod(0o755 if executable else 0o644)


def match(actual, expected, component):
    for name in expected:
        check(name in actual, f"{component}: missing {name}")
    check(set(actual) == set(expected), f"{component}: unexpected reference")


def oci(archive, expected, alias=None):
    # No extraction. Keep small descriptors in memory and hash all layer bytes.
    sizes, small = {}, {}
    with tarfile.open(archive, "r|*") as tar:
        for member in tar:
            if member.isdir():
                continue
            key = member.name
            check(member.isfile() and key not in sizes, f"{archive.name}: invalid OCI member")
            stream = tar.extractfile(member)
            if member.size <= 2**20:
                small[key] = stream.read()
                actual = hashlib.sha256(small[key]).hexdigest()
            else:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            check(key in ("index.json", "oci-layout", "manifest.json") or key == "blobs/sha256/"+actual,
                  f"{archive.name}: corrupted OCI blob")
            sizes[key] = member.size

    def blob(desc):
        key = "blobs/" + desc["digest"].replace(":", "/")
        check(sizes.get(key) == desc["size"], f"{archive.name}: missing or incomplete blob")
        return key

    def read(desc):
        return json.loads(small[blob(desc)])

    index = json.loads(small["index.json"])["manifests"]
    images = {d["annotations"]["io.containerd.image.name"]: d for d in index}
    check(len(images) == len(index), f"{archive.name}: duplicate image name")
    if alias:
        check(alias in images and images.pop(alias)["digest"] == next(iter(expected.values())),
              f"{archive.name}: controller alias")
    match(images, expected, archive.name)
    records = []
    for name, desc in sorted(images.items()):
        manifest = read(desc)
        if "manifests" in manifest:
            children = [d for d in manifest["manifests"] if PLATFORM.items() <= d["platform"].items()]
            check(len(children) == 1, f"{name}: no unique linux/amd64 manifest")
            desc = children[0]
            manifest = read(desc)
        check(desc["digest"] == expected[name], f"{name}: manifest mismatch")
        config = read(manifest["config"])
        check(PLATFORM.items() <= desc["platform"].items() and PLATFORM.items() <= config.items(),
              f"{name}: expected linux/amd64")
        check(manifest["layers"], f"{name}: missing layers")
        for layer in manifest["layers"]:
            blob(layer)
        records.append((name, desc["digest"], manifest["config"]["digest"]))
    return records


def metadata(path, version):
    obj = yaml.safe_load(path.read_bytes())
    major, minor, _ = map(int, version[1:].split("."))
    check(obj["apiVersion"] == "clusterctl.cluster.x-k8s.io/v1alpha3" and obj["kind"] == "Metadata"
          and [s["contract"] for s in obj["releaseSeries"] if (s["major"], s["minor"]) == (major, minor)]
          == ["v1beta2"], f"{path.parent.parent.name}: incompatible contract")


def references(objects):
    # Include Jobs, hooks, CronJobs, init and sidecar containers. Ignore schema examples.
    refs = set()
    for obj in objects:
        if not obj:
            continue
        spec = obj.get("spec", {})
        if obj["kind"] == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        pod = spec if obj["kind"] == "Pod" else spec.get("template", {}).get("spec", {})
        for group in ("containers", "initContainers", "ephemeralContainers"):
            for container in pod.get(group, []):
                check(container.get("imagePullPolicy") == "Never", f'{obj["kind"]}: unsafe pull policy')
                refs.add(container["image"])
                for arg in container.get("args", []):
                    if arg.startswith("--acme-http01-solver-image="):
                        refs.add(arg.split("=", 1)[1])
    return refs


def offline(home, *command, variables=None):
    env = {"HOME": str(home), "CLUSTERCTL_DISABLE_VERSIONCHECK": "true", "KUBECONFIG": "/dev/null",
           **(variables or {})}
    return subprocess.check_output(["strace", "-f", "-qq", "-o", "/dev/null",
                                    "-e", "inject=socket:error=EACCES", *command], env=env,
                                   stderr=subprocess.DEVNULL, timeout=60)


CANDIDATE = "v0.2.0"
CONTROLLER = "registry.invalid/zstack/capz-controller"
# Same upstream manifest and layer identities, rebuilt as a deterministic OCI archive.
UPSTREAM_TAR = "2d3c885ac3b98aadc75b456c2d19647b8fc6f16cf0300af15a85f4ff0f769d5a"


def unique(pairs):
    obj = dict(pairs)
    check(len(pairs) == len(obj), "duplicate key in materials")
    return obj


def candidate_lock(data):
    lock = json.loads(data, object_pairs_hook=unique)
    expected = json.loads((HERE/"materials.lock").read_bytes())
    expected["sources"]["zstack"] = "infrastructure-zstack/" + CANDIDATE
    expected["sha256"]["oci/upstream-linux-amd64.oci.tar"] = UPSTREAM_TAR
    pin = lock["zstack/SHA256SUMS"]
    check(re.fullmatch("[0-9a-f]{64}", pin) and pin not in ("0"*64, expected["zstack/SHA256SUMS"]),
          "unapproved provider release")
    expected["zstack/SHA256SUMS"] = pin
    (_, image), = lock["images"]["zstack"].items()
    check(re.fullmatch("sha256:[0-9a-f]{64}", image) and image != "sha256:"+"0"*64
          and image not in expected["images"]["zstack"].values(), "stale controller")
    expected["images"]["zstack"] = {CONTROLLER+"@"+image: image}
    check(lock == expected, "unexpected candidate materials")
    return lock


def render(out, home, lock, providers):
    cli = out / "bin/clusterctl"
    config = yaml.safe_load((out / "repository.yaml").read_bytes())
    check(len(config["providers"]) == len(providers), "repository: expected four providers")
    cfg = home / "repository.yaml"
    for (role, (name, kind, folder)), entry in zip(providers.items(), config["providers"]):
        path = Path(folder) / (role + "-components.yaml")
        check(entry == {"name": name, "type": kind, "url": str(ROOT/path)}, f"{role}: repository mapping")
        entry["url"] = str(out/path)
        metadata(out/folder/"metadata.yaml", path.parent.name)
    cfg.write_text(yaml.safe_dump(config))
    raw = {"cert-manager": (out / "cert-manager.yaml").read_bytes()}
    for role, (name, _, folder) in providers.items():
        raw[role] = offline(home, cli, "generate", "provider", "--config", cfg,
                            "--"+role, name+":"+Path(folder).name)
    used = set()
    (out / "rendered").mkdir()
    for role, source in raw.items():
        data = source.replace(b"imagePullPolicy: IfNotPresent", b"imagePullPolicy: Never")
        refs = references(yaml.load_all(data, Loader=yaml.CSafeLoader))
        check(refs, f"{role}: no workload")
        used.update(refs)
        (out / "rendered" / (role+".yaml")).write_bytes(data)
    match(used, lock["images"]["upstream"] | lock["images"]["zstack"], "workload")
    release = out / "zstack"
    example = release / "templates/kubeadm/example.json"
    variables = json.loads(example.read_bytes())
    variables["NAMESPACE"] = "default"  # Server-side dry run requires an existing namespace.
    demo = home / "demo.json"
    demo.write_text(json.dumps(variables))
    infra = out/providers["infrastructure"][2]
    flavors = ("cloud", "zsvirt") if infra.name == CANDIDATE else ("",)
    for flavor in flavors:
        template = release/"templates/cluster-template.yaml" if flavor else infra/"cluster-template.yaml"
        args = [flavor] if flavor else []
        sample = offline(home, release/"capz-render", *args, template, demo)
        official = offline(home, cli, "generate", "cluster", "demo", "--config", cfg,
                           "-i", "zstack:"+infra.name, "-n", "default", "--worker-machine-count=2",
                           *(["--flavor", flavor] if flavor else []), variables=variables)
        objects = list(yaml.safe_load_all(sample))
        check(len(objects) == 7 and objects == list(yaml.safe_load_all(official)), "zstack: template mismatch")
        if flavor:
            check(objects[1]["kind"] == "ZStackCluster" and objects[1]["spec"]["platform"] == flavor
                  and objects[1]["spec"]["endpointPolicy"] == "external"
                  and "controlPlaneEndpoint" not in objects[1]["spec"]
                  and objects[0]["spec"]["controlPlaneEndpoint"] ==
                  {"host": variables["ZSTACK_ENDPOINT_HOST"], "port": 6443}, "zstack: unexpected endpoint")
        name = "validation-zsvirt.yaml" if flavor == "zsvirt" else "validation.yaml"
        (out / name).write_bytes(sample)
    cni = release / "templates/addons/cni"
    check(sha(cni/"runtime-lock.json") == sha(HERE/"../../kubernetes-node/tests/runtime/lock.json"),
          "Calico: node inventory mismatch")
    rendered = offline(home, cni/"capz-cni", "-runtime-lock", cni/"runtime-lock.json",
                       "-target", cni/"example.json")
    images = references(json.loads(rendered)["items"])
    match(images, [i["name"] for i in json.loads((cni/"lock.json").read_bytes())["images"]], "Calico")


def assemble(base, upstream, release, out, home, candidate=None):
    out.mkdir()
    providers = dict(PROVIDERS)
    for file in ("materials.lock", "repository.yaml", "base.lock"):
        shutil.copyfile(HERE/file, out/file)
    if candidate is not None:
        data = candidate.read_bytes()
        lock = candidate_lock(data)
        (out/"materials.lock").write_bytes(data)
        name, kind, old = providers["infrastructure"]
        new = "zstack/" + lock["sources"]["zstack"]
        providers["infrastructure"] = name, kind, new
        repo = out/"repository.yaml"
        repo.write_text(repo.read_text().replace(old, new))
    else:
        lock = json.loads((out/"materials.lock").read_bytes())
    check(lock["platform"] == "linux/amd64", "management: wrong platform")
    check(sha(out/"base.lock") == lock["base.lock"], "K3s: changed base lock")
    airgap = "k3s-airgap-images-amd64.tar.gz"
    paths = {"k3s": "/usr/local/bin/", airgap: "/var/lib/rancher/k3s/agent/images/"}
    sizes = {}
    with (out/"base.sha256").open("w") as sums:
        for line in (out/"base.lock").read_text().splitlines():
            if " k3s " in line:
                digest, _, path = line.split()
                name = Path(path).name
                check(sha(base/name) == digest, f"{name}: SHA256 mismatch")
                sizes[name] = (base/name).stat().st_size
                sums.write(f"{digest}  {paths[name]}{name}\n")
    sums = out/"zstack/SHA256SUMS"
    copy(release/"SHA256SUMS", sums, lock["zstack/SHA256SUMS"])
    for line in sums.read_text().splitlines():
        digest, name = line.split("  ")
        copy(release/name, out/"zstack"/name, digest, Path(name).name in ("capz-cni", "capz-render"))
    for name, digest in lock["sha256"].items():
        src = upstream/name
        if name.endswith("metadata.yaml"):
            for role, (_, _, folder) in providers.items():
                if role != "infrastructure":
                    copy(src, out/folder/src.name, digest)
        elif name.endswith("-components.yaml"):
            copy(src, out/providers[src.name.removesuffix("-components.yaml")][2]/src.name, digest)
        elif name.endswith("clusterctl-linux-amd64"):
            copy(src, out/"bin/clusterctl", digest, True)
        else:
            copy(src, out/("upstream.oci.tar" if name.endswith(".tar") else "cert-manager.yaml"), digest)

    archives = {"k3s": base/airgap, "upstream": out/"upstream.oci.tar", "zstack": out/"zstack/manager.oci.tar"}
    with (out/"images.tsv").open("w") as inventory:
        for kind, archive in archives.items():
            tag = CONTROLLER+":"+Path(providers["infrastructure"][2]).name if kind == "zstack" else None
            for item in oci(archive, lock["images"][kind], tag):
                print(kind, *item, sep="\t", file=inventory)
    render(out, home, lock, providers)
    counts = {"images": sizes[airgap], "tools": sizes["k3s"], "manifests": 0}
    paths = sorted(p for p in out.rglob("*") if p.is_file())
    with (out/"SHA256SUMS").open("w") as sums:
        for file in paths:
            group = "images" if file in archives.values() else "tools" if file.stat().st_mode & 0o111 else "manifests"
            counts[group] += file.stat().st_size
            sums.write(f"{sha(file)}  {file.relative_to(out)}\n")
    counts["manifests"] += (out/"SHA256SUMS").stat().st_size
    return {"bytes": counts, "total": sum(counts.values()), "sha256sums": sha(out/"SHA256SUMS")}


def main():
    args = sys.argv[1:]
    candidate = None
    if len(args) == 6 and args[0] == "--candidate":
        candidate, args = Path(args[1]), args[2:]
    if len(args) != 4:
        sys.exit("usage: bundle.sh [--candidate TRUSTED_LOCK] BASE_INPUTS UPSTREAM PROVIDER_RELEASE NEW_DIRECTORY")
    base, upstream, release, target = map(Path.absolute, map(Path, args))
    check(not target.exists() and not target.is_symlink(), "output must be new")
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        tmp = Path(staging)
        out = tmp/"bundle"
        os.umask(0o022)
        report = assemble(base, upstream, release, out, tmp, candidate)
        out.rename(target)
        print(json.dumps(report))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, yaml.YAMLError, tarfile.TarError, subprocess.SubprocessError) as exc:
        if isinstance(exc, (yaml.YAMLError, json.JSONDecodeError)):
            sys.exit("management bundle: malformed locked document")
        sys.exit(f"management bundle: {exc}")
