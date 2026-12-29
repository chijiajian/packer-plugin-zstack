#!/bin/sh
# Read only the three local evidence files for one boot. No platform access.
set -eu
[ "$#" -eq 1 ] || { echo 'usage: cold-start.sh DIR/{first,reboot,clone}' >&2; exit 2; }
exec python3 -I -B - "$1" <<'PY'
from datetime import datetime
import json
import math
from pathlib import Path
import sys


def require(value, reason):
    if not value:
        raise SystemExit("boot rejected: " + reason)


def unique(items):
    require(len(dict(items)) == len(items), "duplicate fact")
    return dict(items)


def timeline(path, cold):
    expected = ["start", "ok clock", "ok storage", "ok api", "ok dns", "ok inventory", "ok images"]
    for stage in ("cert-manager", "certificate", "core", "bootstrap", "control-plane", "infrastructure"):
        if cold:
            expected.append("create "+stage)
        if stage != "certificate":
            expected.append("ok "+stage+"-objects")
        expected.append("ok "+stage)
    expected += ["ok admission", "ok inventory", "ready"]
    lines = path.read_text().splitlines()
    require(len(lines) == len(expected), "incomplete or repeated stages")
    previous, last = None, 0
    result = {}
    for line, action in zip(lines, expected):
        utc, elapsed, observed = line.removeprefix("capz ").split(maxsplit=2)
        stamp = datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ")
        seconds = int(elapsed)
        require(last <= seconds and (previous is None or stamp >= previous), "clock regression")
        require(observed == action, "stage order or failure at " + action)
        previous, last = stamp, seconds
        if action in ("start", "ready") or (action.startswith("ok ") and not action.endswith("-objects")):
            key = action.removeprefix("ok ")
            if key == "inventory" and key in result:
                key = "finalInventory"
            result[key] = seconds
    require(last > 0, "empty boot interval")
    return result


def peaks(path, duration):
    # virsh domstats: wall seconds, cumulative cpu.time (ns), balloon.rss (KiB).
    previous = start = None
    cpu_peak = rss_peak = samples = 0
    for line in path.read_text().splitlines():
        t, cpu, rss = line.split()
        t, cpu, rss = float(t), int(cpu), int(rss)
        require(math.isfinite(t) and t >= 0 and cpu >= 0 and rss > 0, "invalid sample")
        if previous is None:
            start = t
        else:
            dt, delta = t-previous[0], cpu-previous[1]
            require(0 < dt <= 6 and delta >= 0, "sample gap or counter reset")
            cpu_peak = max(cpu_peak, delta / (dt * 1e9))
        previous = t, cpu
        rss_peak = max(rss_peak, rss)
        samples += 1
    require(samples >= 2 and math.isfinite(cpu_peak) and cpu_peak > 0, "missing CPU samples")
    require(previous[0] - start + 6 >= duration, "incomplete sampling window")
    return {"samples": samples, "sampleSeconds": round(previous[0]-start, 3),
            "peakCores": round(cpu_peak, 4), "peakRSSKiB": rss_peak}


def boot(root):
    require(root.name in ("first", "reboot", "clone"), "unknown checkpoint")
    facts = json.loads((root/"facts.json").read_text(), object_pairs_hook=unique)
    gates = {"noIPv4Route", "noIPv6Route", "fencedBeforeBoot", "internalReady",
             "egressAudited", "registrationAbsent", "ready"}
    counts = {"publicPulls", "publicDependencies", "clusterCount"}
    require(type(facts) is dict and set(facts) == gates | counts | {"diskUsedKiB"}, "missing or unexpected facts")
    for key in sorted(gates):
        require(facts[key] is True, key)
    for key in sorted(counts):
        require(type(facts[key]) is int and facts[key] == 0, key)
    used = facts["diskUsedKiB"]
    require(type(used) is int and 0 < used <= 12*1024**2, "disk measurement")
    stages = timeline(root/"events", root.name != "reboot")
    return {"upSeconds": stages, **peaks(root/"stats.tsv", stages["ready"]), **facts}


try:
    print(json.dumps(boot(Path(sys.argv[1])), sort_keys=True, allow_nan=False))
except (OSError, ValueError, TypeError, OverflowError, RecursionError):
    sys.exit("boot rejected: missing or malformed evidence")
PY
