"""Reads should reflect the last accepted change of each day, without undoing later state."""
from test_dependencies import GraphCase, edge
from test_service import RESET


class Past(GraphCase):
    def test_end_of_day_including_changes_and_non_inventory_events(self):
        self.release("heron lib", "1", "2")
        self.publish_release("heron app", "1", edge("lib", "2"))
        self.publish("A", "heron lib", None, "2", 90, day=1)
        self.scan("d1", 2, {"heron lib": "1.0"})
        self.scan("d1", 3, {"heron lib": "1"})
        self.scan("d1", 3, {"heron lib": "0!1", "heron app": "1"})
        self.post("/deployments/d1/changes", {"day": 3, "windows": [1], "criticality": 4})
        self.publish("B", "heron lib", None, None, 10, day=4)
        self.post("/advisories/A/exploited", {"day": 9}, "feed")
        self.post("/deployments/d1/changes", {"day": 10, "criticality": 2})
        self.scan("d1", 11, {"heron lib": "2"})
        self.scan("d1", 11, {"heron lib": "1"})
        self.scan("d1", 13)
        self.release("later", "1.0.0", day=10**30)

        def check():
            for day, count, risk in [(0, 0, 0), (1, 0, 0), (2, 1, 270), (3, 1, 360), (4, 2, 400),
                                     (8, 2, 400), (9, 2, 3640), (10, 2, 9020), (11, 2, 1820),
                                     (12, 2, 1820), (13, 0, 0), (10**29, 0, 0)]:
                summary = self.get(f"/summary?as_of={day}")
                self.assertEqual((summary["day"], summary["open_exposures"], summary["risk"]),
                                 (day, count, risk))
            for day, version, via, opened, exploited, overdue in [
                    (2, "1.0", ["lib"], 2, False, False), (3, "0!1", ["app"], 2, False, False),
                    (9, "0!1", ["app"], 2, True, False), (10, "0!1", ["app"], 2, True, True),
                    (11, "1", ["lib"], 11, True, False)]:
                page = self.get(f"/exposures?as_of={day}&limit=1&deployment_id=d1", "team-1")
                [e] = page["exposures"]
                self.assertEqual(e, {"deployment_id": "d1", "advisory_id": "A", "ecosystem": "heron",
                                     "package": "lib", "version": version, "via": via,
                                     "opened_day": opened, "fix_by": opened + 7,
                                     "exploited": exploited, "accepted_until": None,
                                     "overdue": overdue})
                self.assertEqual(page["has_more"], day >= 4)
            [b] = self.get("/exposures?as_of=11&after=d1/A&ecosystem=heron")["exposures"]
            self.assertEqual((b["advisory_id"], b["opened_day"]), ("B", 4))
            initial = self.get("/deployments/d1?as_of=1")["deployment"]
            self.assertEqual((initial["packages"], initial["last_scan_day"]), ([], None))
            d = self.get("/deployments/d1?as_of=7", "team-1")["deployment"]
            self.assertEqual((d["windows"], d["criticality"], d["last_scan_day"]), ([1], 4, 3))
            self.assertEqual(self.get("/exposures?as_of=9", "team-2")["exposures"], [])
            self.assertEqual(self.get("/summary")["day"], 10**30)
        check()
        document = self.get("/_test/export")
        self.post("/_test/reset", RESET)
        self.assertEqual(self.post("/_test/import", document)[0], 204)
        self.restart()
        check()

    def test_latest_read_does_not_seal_the_day(self):
        self.release("p", "1.0.0")
        self.publish("A", "p", None, None, 90)
        for d in ("d1", "d2"):
            self.scan(d, 0, p="1.0.0")
        self.assertEqual(self.get("/summary?as_of=0")["risk"], 720)
        self.assertEqual(len(self.get("/exposures?as_of=0")["exposures"]), 2)
        self.post("/advisories/A/exploited", {"day": 0}, "feed")
        self.assertEqual(self.get("/summary?as_of=0")["risk"], 7200)
        self.scan("d2", 0)
        self.assertEqual(self.get("/summary?as_of=0")["risk"], 2700)
        self.publish("B", "p", None, None, 40, day=7)
        self.assertEqual(len(self.get("/exposures?as_of=0")["exposures"]), 1)
        self.assertEqual(len(self.get("/exposures?as_of=7")["exposures"]), 2)
        self.release("q", "1.0.0", day=8)
        for day, risk in ((8, 13620), (0, 2700), (7, 2820), (8, 13620)):
            self.assertEqual(self.get(f"/summary?as_of={day}")["risk"], risk)

    def test_read_day_validation_after_visibility_and_paging(self):
        for route in ("/summary", "/exposures", "/deployments/d1"):
            for bad in ("", "-1", "1", "1.0", "null", "0x0", "no", "9" * 5000):
                self.refused(self.send("GET", f"{route}?as_of={bad}"), 422, "validation_failed")
        for first in ("limit", "after"):
            self.assertIn(first, self.get(f"/exposures?as_of=bad&{first}=")["error"]["message"])
        self.refused(self.send("GET", "/deployments/d2?as_of=5", token="team-1"), 404, "not_found")
        self.refused(self.send("GET", "/summary?as_of=5", token="team-1"), 403, "forbidden")
        self.refused(self.send("GET", "/exposures?as_of=5", token="bad"), 401, "unauthenticated")
