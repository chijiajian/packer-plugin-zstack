#!/bin/sh
# checks/bundle.sh [--candidate TRUSTED_LOCK] BASE_INPUTS UPSTREAM PROVIDER_RELEASE NEW_CHECK_DIRECTORY
# Retains bundle/ and two independent normalized inventories and size reports.
set -eu
candidate=
if [ "$#" -eq 6 ] && [ "$1" = --candidate ]; then
    candidate=$2
    test -n "$candidate"
    shift 2
fi
[ "$#" -eq 4 ] || { echo "expected BASE_INPUTS UPSTREAM PROVIDER_RELEASE NEW_CHECK_DIRECTORY" >&2; exit 2; }
m=$(cd "$(dirname "$0")/.." && pwd)
mkdir "$4"
tmp=$(mktemp -d "$4/temp.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
for run in first second; do
    if [ -n "$candidate" ]; then
        "$m/bundle.sh" --candidate "$candidate" "$1" "$2" "$3" "$tmp/$run" > "$4/$run.bytes.json"
    else
        "$m/bundle.sh" "$1" "$2" "$3" "$tmp/$run" > "$4/$run.bytes.json"
    fi
    (cd "$tmp/$run" && sha256sum --quiet -c SHA256SUMS && cd zstack && sha256sum --quiet -c SHA256SUMS)
done
cmp "$tmp/first/SHA256SUMS" "$tmp/second/SHA256SUMS"
cmp "$4/first.bytes.json" "$4/second.bytes.json"
python3 -B - "$m" "$tmp" "$4" "$1" <<'PY'
import io
import json
from pathlib import Path
import sys
import tarfile

import yaml

sys.path.insert(0, sys.argv[1])
import bundle

temp, reports, base = map(Path, sys.argv[2:])
for run in ("first", "second"):
    root = temp/run
    records = {}
    for path in sorted((root/"rendered").glob("*.yaml")):
        for obj in yaml.load_all(path.read_bytes(), Loader=yaml.CSafeLoader):
            if obj and obj["kind"] in ("CustomResourceDefinition", "Role", "RoleBinding",
                                      "ClusterRole", "ClusterRoleBinding"):
                key = "/".join([path.stem, obj["kind"], obj["metadata"].get("namespace", ""), obj["metadata"]["name"]])
                bundle.check(key not in records, "duplicate resource")
                records[key] = obj
    records["template"] = list(yaml.safe_load_all((root/"validation.yaml").read_bytes()))
    bundle.check(len(records["template"]) == 7, "template count")
    lock = json.loads((root/"materials.lock").read_bytes())
    version = Path(lock["sources"]["zstack"]).name
    if version == bundle.CANDIDATE:
        records["zsvirt"] = list(yaml.safe_load_all((root/"validation-zsvirt.yaml").read_bytes()))
        bundle.check(len(records["zsvirt"]) == 7, "missing ZSvirt graph")
    (reports/(run+".json")).write_text(json.dumps(records, sort_keys=True, separators=(",", ":")))
    totals = json.loads((reports/(run+".bytes.json")).read_bytes())
    sizes = {"tools": (base/"k3s").stat().st_size,
             "images": (base/"k3s-airgap-images-amd64.tar.gz").stat().st_size, "manifests": 0}
    for path in root.rglob("*"):
        if path.is_file():
            category = ("images" if path.suffix == ".tar" else
                        "tools" if path.name in ("capz-cni", "capz-render", "clusterctl") else "manifests")
            sizes[category] += path.stat().st_size
    bundle.check(totals["bytes"] == sizes and sum(sizes.values()) == totals["total"], "byte accounting")


def reject(label, contains, function, *args):
    try:
        function(*args)
    except ValueError as exc:
        bundle.check(contains in str(exc), label+": wrong diagnostic")
        print(label, "rejected:", exc)
        return
    raise RuntimeError("accepted "+label)


# Positive and negative workload fixtures exercise hook, init and solver discovery.
containers = {"initContainers": [{"image": "init:1", "imagePullPolicy": "Never"}],
              "containers": [{"image": "hook:1", "imagePullPolicy": "Never",
                              "args": ["--acme-http01-solver-image=solver:1"]}]}
used = bundle.references([{"kind": "Job", "spec": {"template": {"spec": containers}}}])
bundle.match(used, {"hook:1", "init:1", "solver:1"}, "Job")
for name in sorted(used):
    reject("missing "+name, name, bundle.match, used-{name}, used, "Job")
meta = temp/"metadata.yaml"
meta.write_text((root/"zstack/infrastructure-zstack"/version/"metadata.yaml").read_text().replace("v1beta2", "v1beta1"))
reject("metadata", "contract", bundle.metadata, meta, version)
expected = json.loads((root/"materials.lock").read_bytes())["images"]["zstack"]
archive = root/"zstack/manager.oci.tar"
alias = bundle.CONTROLLER+":"+version
with tarfile.open(archive) as source:
    for bad in ("platform", "blob"):
        with tarfile.open(temp/"image.tar", "w") as edited:
            for entry in source.getmembers():
                content = source.extractfile(entry)
                if bad == "platform" and entry.name == "index.json":
                    content = io.BytesIO(content.read().replace(b"amd64", b"arm64"))
                if bad == "blob" and entry.name.startswith("blobs/") and entry.size < 4096:
                    content = io.BytesIO(b"x"*entry.size)
                edited.addfile(entry, content)
        reject(bad, "amd64" if bad == "platform" else "corrupted", bundle.oci, temp/"image.tar", expected, alias)
reject("checksum", "SHA256", bundle.copy, archive, temp/"controller.tar", "0"*64)
PY
cmp "$4/first.json" "$4/second.json"
mv "$tmp/first" "$4/bundle"
cat "$4/first.bytes.json"
