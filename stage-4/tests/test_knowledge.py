"""Late reports may split an exposure long after a later scan restored the inventory."""
from test_dependencies import GraphCase, edge


class Knowledge(GraphCase):
    def exposure(self, day, known=None):
        path = f"/exposures?as_of={day}"
        if known is not None:
            path += f"&known={known}"
        rows = self.get(path)["exposures"]
        return rows[0] if rows else None

    def test_unchanged_report_bounds_correction_but_does_not_pin_opening(self):
        self.release("heron p", "1")
        self.publish_release("heron app", "1", edge("p"))
        self.publish("A", "heron p", None, None, 90)
        items = {"heron p": "1.0", "heron app": "1"}
        self.scan("d1", 0, items)
        self.scan("d1", 4, items)  # zero journal delta; still an event
        self.post("/deployments/d1/changes", {"criticality": 2, "day": 5})
        self.assertEqual(self.plan(6, 0), [])
        self.assertEqual(self.exposure(4, 6)["opened_day"], 0)
        result = self.post("/deployments/d1/scans", {"day": 2, "packages": []}, "scanner", "late")
        self.assertEqual(result[1]["deployment"]["last_scan_day"], 4)
        self.assertEqual(result[1]["deployment"]["criticality"], 2)
        self.assertIsNone(self.exposure(2, 6))
        self.assertEqual(self.exposure(2, 5)["via"], ["app"])
        self.assertEqual(self.exposure(4, 5)["opened_day"], 0)
        self.assertEqual(self.exposure(4, 6)["opened_day"], 4)
        self.assertEqual(self.get("/deployments/d1?as_of=3")["deployment"]["packages"], [])
        self.assertEqual(self.get("/deployments/d1?as_of=4")["deployment"]["criticality"], 3)
        self.assertEqual(self.get("/deployments/d1?as_of=4")["deployment"]["last_scan_day"], 4)
        self.post("/advisories/A/exploited", {"day": 10, "since": 2}, "feed")
        self.scan("d1", 2, {"heron p": "0!1"})  # same event day, new knowledge day
        self.assertIsNone(self.exposure(3, 9))
        self.assertEqual(self.exposure(3, 10)["via"], ["p"])
        self.assertEqual(self.exposure(4, 10)["fix_by"], 9)
        self.assertEqual(self.exposure(4, 9)["fix_by"], 11)
        self.assertFalse(self.exposure(4, 9)["exploited"])
        self.assertTrue(self.exposure(4, 10)["exploited"])
        self.assertEqual(self.get("/summary?as_of=4&known=9")["risk"], 270)
        self.assertEqual(self.get("/summary?as_of=4&known=10")["risk"], 2700)
        self.assertEqual(self.get("/summary")["risk"], 9000)
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.restart()
        self.assertEqual(self.post("/deployments/d1/scans", {"day": 2, "packages": []},
                                   "scanner", "late"), result)
        self.assertEqual(self.exposure(4, 5)["opened_day"], 0)
        self.assertEqual(self.exposure(4, 6)["opened_day"], 4)
        self.assertEqual(self.exposure(4, 10)["opened_day"], 2)

    def test_moments_replay_in_event_order_with_acceptance_order_for_ties(self):
        self.release("heron p", "1", "2")
        self.publish("A", "heron p", None, "2", 40)
        self.scan("d1", 1, {"heron p": "1"})
        self.scan("d1", 5, {"heron p": "2"})  # closes BEFORE amendment
        path = "/advisories/A/amendments"
        self.post(path, {"day": 5, "severity": 90, "ranges": [edge("p")["range"]]}, "feed")
        self.scan("d1", 5, {"heron p": "1"})
        self.release("later", "1.0.0", day=8)
        self.scan("d1", 0, {"heron p": "1"})
        self.assertEqual(self.exposure(4)["opened_day"], 0)
        self.assertEqual(self.exposure(4, 7)["opened_day"], 1)
        self.assertEqual(self.exposure(5)["opened_day"], 5)
        self.assertEqual(self.exposure(5)["fix_by"], 12)
        self.scan("d1", 5, {})
        self.assertIsNone(self.exposure(5, 8))
        self.assertEqual(self.exposure(5, 7)["fix_by"], 12)
        self.scan("d1", 5, {"heron p": "1"})
        self.assertEqual(self.exposure(5, 8)["opened_day"], 5)
        self.post("/advisories/A/withdrawal", {"day": 9}, "feed")
        self.scan("d1", 4, {"heron p": "2"})
        self.assertIsNone(self.exposure(4))
        self.assertTrue(self.exposure(4, 8))
        self.assertIsNone(self.exposure(9))

    def test_first_cut_after_known_and_inclusive_grace_boundary(self):
        self.release("p", "1.0.0")
        self.publish("A", "p", None, None, 90)
        self.plan(20, 0)
        self.scan("d1", 6, p="1.0.0")
        self.assertIsNone(self.exposure(6, 19))
        self.assertEqual(self.exposure(6, 20)["opened_day"], 6)
        self.assertEqual(self.get("/summary")["day"], 20)
        self.refused(self.post("/deployments/d1/scans", {"day": 5, "packages": []}, "scanner"),
                     409, "stale_time")
        self.refused(self.post("/deployments/d1/changes", {"day": 19, "criticality": 1}),
                     409, "stale_time")
        self.assertEqual(self.plan(100, 0), [])
        self.scan("d1", 86)
        self.assertIsNone(self.exposure(90))
        self.assertEqual(self.exposure(90, 99)["opened_day"], 6)
        self.assertEqual(self.exposure(6, 20)["opened_day"], 6)
        self.assertIsNone(self.exposure(6, 19))

    def test_known_validation_and_visibility(self):
        self.plan(7, 0)
        for base in ("/summary?", "/exposures?"):
            for query in ("known=7", "as_of=5&known=4", "as_of=5&known=8", "as_of=1&known=",
                          "as_of=1&known=1.0", "as_of=0&known=-1", "as_of=0&known=no"):
                self.refused(self.send("GET", base + query), 422, "validation_failed")
            self.assertIn("as_of", self.get(base + "as_of=bad&known=bad")["error"]["message"])
        self.assertIn("limit", self.get("/exposures?known=bad&limit=0")["error"]["message"])
        self.refused(self.send("GET", "/exposures?deployment_id=d2&known=bad", token="team-1"),
                     404, "not_found")
        self.refused(self.send("GET", "/summary?known=bad", token="team-1"), 403, "forbidden")
