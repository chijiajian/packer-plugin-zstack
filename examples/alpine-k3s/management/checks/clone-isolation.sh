#!/bin/sh
# Validate a private, normalized evidence directory. Never collect or print credentials.
set -eu
[ "$#" -eq 1 ] || { echo 'usage: clone-isolation.sh DIR | --self-test' >&2; exit 2; }
exec python3 -I -B - "$(dirname "$0")" "$1" <<'PY'
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

PIN = {"platform": "5.7.0.33", "artifact": "r2",
       "sha256": "f7946f2372937ad94adb9214b944c5327d467fe87f943a20c0296bb32d7da35d",
       "virtualBytes": 12884901888, "compressedBytes": 554434560, "vcpu": 4, "memoryMiB": 6144}
CHECKS = ("first", "reboot", "clone")
IDENTITIES = ("machineID", "serverCA", "systemUID")
GATES = {"authorized", "pristine", "sameDiskReboot", "freshClone"}


def require(value, reason):
    if not value:
        raise SystemExit("release rejected: " + reason)


def unique(items):
    require(len(dict(items)) == len(items), "duplicate key")
    return dict(items)


def proof(values, expected, label):
    require(type(values) is list and len(values) == len(expected)
            and all(x is y for x, y in zip(values, expected)), label)


def verify(root):
    data = json.loads((root/"evidence.json").read_text(), object_pairs_hook=unique)
    require(type(data) is dict and set(data) == set(PIN) | GATES |
            {"importSeconds", "recovery", "identity", "marker", "connection"}, "missing or unexpected fields")
    for key, value in PIN.items():
        require(type(data[key]) is type(value) and data[key] == value, key)
    for gate in sorted(GATES):
        require(data[gate] is True, gate)
    seconds = data["importSeconds"]
    require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0, "import duration")
    require(data["recovery"] in ("cleaned", "retained"), "unknown resource disposition")
    ids = data["identity"]
    require(type(ids) is dict and set(ids) == set(IDENTITIES), "identity evidence")
    for key in IDENTITIES:
        proof(ids[key], [True, False], key+" continuity/isolation")
    for key in ("marker", "connection"):
        proof(data[key], [True, True, False], key+" continuity/isolation")
    results = {}
    for checkpoint in CHECKS:
        proc = subprocess.run([Path(sys.argv[1]).resolve()/"cold-start.sh", root/checkpoint], capture_output=True)
        if proc.returncode:
            sys.stderr.buffer.write(proc.stderr)
            require(False, checkpoint)
        results[checkpoint] = json.loads(proc.stdout)
    return {**PIN, "importSeconds": seconds, "recovery": data["recovery"], "boots": results,
            "identityStable": True, "cloneIsolated": True, "markerAndConnectionIsolated": True}


def fixtures(root):
    sample = dict(PIN, importSeconds=1, recovery="cleaned", **dict.fromkeys(GATES, True),
                  identity={key: [True, False] for key in IDENTITIES},
                  marker=[True, True, False], connection=[True, True, False])
    facts = dict(diskUsedKiB=100, noIPv4Route=True, noIPv6Route=True, fencedBeforeBoot=True,
                 internalReady=True, egressAudited=True, publicPulls=0, publicDependencies=0,
                 registrationAbsent=True, clusterCount=0, ready=True)
    evidence = root/"evidence.json"
    evidence.write_text(json.dumps(sample))
    for name in CHECKS:
        d = root/name
        d.mkdir()
        steps = "start clock storage api dns inventory images".split()
        for component in ("cert-manager", "certificate", "core", "bootstrap", "control-plane", "infrastructure"):
            if name != "reboot":
                steps.append("create "+component)
            if component != "certificate":
                steps.append(component+"-objects")
            steps.append(component)
        steps += ["admission", "inventory", "ready"]
        with (d/"events").open("w") as out:
            for i, step in enumerate(steps):
                at = datetime(2026, 12, 26)+timedelta(seconds=i)
                prefix = "" if step in ("start", "ready") or step.startswith("create ") else "ok "
                print(at.isoformat()+"Z", i, prefix+step, file=out)
        (d/"stats.tsv").write_text("".join(f"{i}\t{i*2000000000}\t{100+i}\n" for i in range(0, 34, 3)))
        (d/"facts.json").write_text(json.dumps(facts))
    observed = verify(root)["boots"]["first"]
    require(observed["peakCores"] == 2 and observed["peakRSSKiB"] == 133, "metric calculation")

    def reject(file, payload):
        original = file.read_bytes()
        file.write_text(payload)
        try:
            verify(root)
        except SystemExit:
            return
        finally:
            file.write_bytes(original)
        raise RuntimeError("negative fixture accepted")

    for changes in ({"authorized": False}, {"sha256": "wrong"}, {"machine-id": "unexpected"},
                    {"marker": [True, False, False]}, {"connection": [True, True, True]},
                    {"identity": dict(sample["identity"], serverCA=[True, True])}):
        reject(evidence, json.dumps(sample | changes))
    for change in ({"publicPulls": 1}, {"noIPv6Route": False}, {"clusterCount": 1}, {"registrationAbsent": False}):
        reject(root/"first/facts.json", json.dumps(facts | change))
    reject(root/"first/stats.tsv", "0 1 1\n3 0 1\n")
    reject(root/"first/events", "blocked\n")
    reject(root/"reboot/events", (root/"first/events").read_text())
    (root/"clone/facts.json").unlink()
    try:
        verify(root)
    except SystemExit:
        print("Synthetic fixture passed; 14 negative fixtures rejected")
        return
    raise RuntimeError("missing evidence accepted")


try:
    if sys.argv[2] == "--self-test":
        with tempfile.TemporaryDirectory() as temp:
            fixtures(Path(temp))
    else:
        print(json.dumps(verify(Path(sys.argv[2])), sort_keys=True, indent=2, allow_nan=False))
except (OSError, ValueError, TypeError, OverflowError, RecursionError):
    sys.exit("release rejected: missing or malformed evidence")
PY
