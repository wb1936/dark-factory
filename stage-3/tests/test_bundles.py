"""Joint legality is different from a sequence of individually legal moves."""
import hashlib
import json

from test_dependencies import GraphCase, edge


class Bundles(GraphCase):
    def test_upgrade_requires_both_clients_and_a_middle_version(self):
        self.release("lib", "1.0.0", "1.1.0", "2.0.0")
        for name in ("api", "worker"):
            self.publish_release(name, "1.0.0", edge("lib", None, "1.1.0"))
        self.publish_release("api", "2.0.0", edge("lib", "1.1.0"))
        self.publish_release("worker", "2.0.0", edge("lib", "1.1.0", "2.0.0"))
        self.publish("A", "lib", None, "1.1.0", 90)
        self.scan("d1", 0, api="1.0.0", worker="1.0.0", lib="1.0.0")
        self.assertEqual(self.plan(0, 2), [])
        expected = [("d1", "api", "2.0.0"), ("d1", "lib", "1.1.0"), ("d1", "worker", "2.0.0")]
        self.assertEqual(sorted(self.plan(3, 4)), expected)
        self.yank("lib", "1.1.0", day=3)
        self.assertEqual(self.plan(7, 4), [])
        self.assertEqual(self.get("/summary")["open_exposures"], 1)
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)

    def test_dropped_requirement_unrelated_breakage_and_zero_severity(self):
        self.release("heron lib", "1", "2")
        self.publish_release("heron api", "1", edge("lib", None, "2"))
        self.release("heron api", "2")
        self.publish_release("heron extra", "1", edge("absent"))
        self.publish("A", "heron lib", None, "2", 0)
        self.scan("d1", 0, {"heron lib": "1.0", "heron api": "1", "heron extra": "1"})
        self.assertEqual(sorted(self.plan(0, 3)), [("d1", "api", "2"), ("d1", "lib", "2")])

    def test_cycle_and_shared_capacity_across_deployments(self):
        for p, q in (("lib", "api"), ("api", "lib")):
            self.release(f"heron {p}", "1")
            self.publish_release(f"heron {p}", "2", edge(q, "2"))
        self.publish("A", "heron lib", None, "2", 80)
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0, 3]})
        for d in ("d1", "d2"):
            self.scan(d, 0, {"heron lib": "1", "heron api": "1"})
        self.assertEqual(self.plan(0, 1), [])
        self.assertEqual(len(self.plan(3, 3)), 4)
        self.post("/freezes", {"day": 3, "from": 7, "until": 8, "deployment_id": "d2"})
        self.assertEqual(sorted(self.plan(7, 3)), [("d1", "api", "2"), ("d1", "lib", "2")])
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)

    def test_reconsider_smaller_feasible_target_and_reject_impossible_transfers(self):
        self.release("heron lib", "1")
        self.publish_release("heron lib", "2", edge("absent"))
        self.publish_release("heron lib", "3", edge("support", "2"), edge("other", "2"))
        self.publish_release("heron lib", "4", edge("support", "2"))
        self.release("heron support", "1", "2")
        self.release("heron other", "1", "2")
        self.release("crane absent", "1")
        self.publish("A", "heron lib", None, "2", 80)
        self.scan("d1", 0, {"heron lib": "1", "heron support": "1", "heron other": "1",
                            "crane absent": "1"})
        self.assertEqual(sorted(self.plan(0, 2)), [("d1", "lib", "4"), ("d1", "support", "2")])
        before = self.get("/_test/export")
        for upgrades in ([], [["heron/lib", "2", ["d1"]]], [["heron/lib", "4", ["d1"]]]):
            bad = self.get("/_test/export")
            bad["entries"][-1]["change"][1]["upgrades"] = upgrades
            canonical = b"".join(json.dumps(line, sort_keys=True, separators=(",", ":")).encode()
                                 + b"\n" for line in bad["entries"])
            bad["seal"] = hashlib.sha256(canonical).hexdigest()
            self.refused(self.post("/_test/import", bad), 422, "validation_failed")
            self.assertEqual(self.get("/_test/export"), before)
        self.restart()
        self.assertEqual(self.get("/_test/export"), before)

    def test_harmless_alternative_avoids_a_new_exploited_exposure(self):
        for name in ("lib", "support", "unsafe", "alpha", "beta"):
            self.release(f"heron {name}", "1")
        self.publish_release("heron lib", "2", edge("support", "2"))
        self.publish_release("heron unsafe", "2", edge("ghost"))
        for name in ("support", "alpha", "beta"):
            self.release(f"heron {name}", "2")
        self.publish("A", "heron lib", None, "2", 10)
        self.publish("B", "heron support", "2", None, 100)
        self.post("/advisories/B/exploited", {"day": 0}, "feed")
        self.scan("d1", 0, {f"heron {p}": "1" for p in ("lib", "support", "unsafe", "alpha", "beta")})
        self.assertEqual(sorted(self.plan(0, 2)), [("d1", "alpha", "2"), ("d1", "beta", "2")])
        # A transfer must validate even an upgrade inside an equivalent run of versions.
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.assertEqual(sorted(self.plan(3, 3)), [("d1", "lib", "2"), ("d1", "support", "2")])

    def test_changed_weights_and_scans_invalidate_proposals(self):
        for p in ("a", "b"):
            self.release(p, "1.0.0")
            self.publish_release(p, "2.0.0", edge("support"))
        self.release("support", "1.0.0")
        self.scan("d1", 0, a="1.0.0", b="1.0.0", support="1.0.0")
        self.publish("A", "a", None, "2.0.0", 90)
        self.publish("B", "b", None, "2.0.0", 95, day=3)
        self.assertEqual(self.plan(3, 1), [("d1", "b", "2.0.0")])
        self.assertEqual(self.plan(10, 1), [("d1", "a", "2.0.0")])
        self.post("/advisories/B/exploited", {"day": 10}, "feed")
        self.assertEqual(self.plan(14, 1), [("d1", "b", "2.0.0")])
        self.scan("d1", 14, a="1.0.0", b="1.0.0")
        self.assertEqual(self.plan(17, 1), [])

    def test_already_paid_slot_frees_a_joint_close(self):
        self.release("heron lib", "1", "2")
        self.release("heron app", "1")
        self.publish_release("heron app", "2", edge("lib", "2"))
        self.publish("A", "heron lib", None, "2", 90)
        self.publish("B", "heron app", None, "2", 10)
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0]})
        self.scan("d1", 0, {"heron lib": "1"})
        self.scan("d2", 0, {"heron lib": "1", "heron app": "1"})
        self.assertEqual(sorted(self.plan(0, 3)), [("d1", "lib", "2"), ("d2", "app", "2"),
                                                   ("d2", "lib", "2")])
