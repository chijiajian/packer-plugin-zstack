"""Candidate selection must never change the pinned legacy bundle."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bundle


class Candidate(unittest.TestCase):
    def setUp(self):
        self.original = json.loads((bundle.HERE/"materials.lock").read_bytes())
        self.lock = copy.deepcopy(self.original)
        self.lock["sources"]["zstack"] = "infrastructure-zstack/v0.2.0"
        self.lock["sha256"]["oci/upstream-linux-amd64.oci.tar"] = bundle.UPSTREAM_TAR
        self.lock["zstack/SHA256SUMS"] = "a"*64
        image = "sha256:"+"b"*64
        self.lock["images"]["zstack"] = {bundle.CONTROLLER+"@"+image: image}

    def test_version(self):
        self.assertRegex(bundle.UPSTREAM_TAR, "^[a-f0-9]{64}$")
        data = json.dumps(self.lock)
        self.assertEqual(bundle.candidate_lock(data), self.lock)
        with self.assertRaises(ValueError):
            bundle.candidate_lock('{"platform":"linux/amd64",'+data[1:])
        with self.assertRaises(ValueError):
            bundle.candidate_lock(json.dumps(self.original))

    def test_mixed_versions(self):
        for field in ["images", "sources", "sha256", "zstack/SHA256SUMS"]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                bundle.candidate_lock(json.dumps(self.lock | {field: self.original[field]}))

    def test_incomplete(self):
        for key, value in [("images", {}), ("sha256", {}), ("platform", "linux/arm64"),
                           ("zstack/SHA256SUMS", "0"*64), ("other", 1)]:
            with self.subTest(key=key), self.assertRaises((KeyError, ValueError)):
                bundle.candidate_lock(json.dumps(self.lock | {key: value}))
