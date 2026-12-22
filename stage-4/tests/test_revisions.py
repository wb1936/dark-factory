"""Revision moments, flag discovery and the historical read APIs."""
from test_service import ServiceCase


class Revisions(ServiceCase):
    route = "/advisories/A"

    def amendment(self, day, key=None, **changes):
        return self.post(self.route + "/amendments", dict(day=day, **changes), "feed", key)

    def test_deadline_moves_but_the_opening_survives_while_coverage_holds(self):
        self.release("heron p", "1", "2", "3")
        self.publish("A", "heron p", None, "2", 90, day=1)
        record = self.get(self.route)["advisory"]
        self.assertIsNone(record["amended_day"])
        self.assertIsNone(record["withdrawn_day"])
        self.scan("d1", 2, {"heron p": "1.0"})
        self.scan("d2", 3, {"heron p": "2"})
        body = {"severity": 40, "ranges": [{"introduced": "1", "fixed": "3"}]}
        first = self.amendment(11, "initial", **body)
        self.assertEqual(first, (200, {"advisory": {**record, **body, "amended_day": 11}}))
        self.assertEqual(self.get("/summary?as_of=10")["risk"], 3 * 90 * 5)
        self.assertEqual(self.get("/summary")["risk"], 8 * 40)
        self.assertEqual([(e["opened_day"], e["fix_by"]) for e in self.get("/exposures")["exposures"]],
                         [(2, 92), (11, 101)])
        self.amendment(12, ranges=[{"introduced": "2", "fixed": None}])
        self.amendment(12, ranges=body["ranges"], severity=0)
        self.assertEqual([(e["opened_day"], e["fix_by"]) for e in self.get("/exposures")["exposures"]],
                         [(12, 192), (11, 191)])
        status, result = self.post(self.route + "/withdrawal", {"day": 13}, "feed")
        self.assertEqual(status, 200)
        self.assertEqual(result["advisory"], {**record, **body, "severity": 0,
                                              "amended_day": 12, "withdrawn_day": 13})
        self.assertEqual(self.get("/exposures")["exposures"], [])
        self.assertEqual(self.get("/summary?as_of=11")["risk"], 320)
        self.assertEqual(self.plan(14, 2), [])
        self.refused(self.amendment(14, severity=80), 409, "withdrawn")
        for suffix in ("/withdrawal", "/exploited"):
            self.refused(self.post(self.route + suffix, {"day": 14}, "feed"), 409, "withdrawn")
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.restart()
        self.assertEqual(self.amendment(11, "initial", **body), first)
        self.assertEqual(self.get(self.route), result)

    def test_validation_and_retroactive_flag_across_revisions(self):
        self.release("heron p", "1")
        self.scan("d1", 1, {"heron p": "1"})
        self.publish("A", "heron p", None, None, 80, day=2)
        for bad in ({}, {"severity": True}, {"ranges": []}, {"severity": -1}, {"likelihood": 2},
                    {"ranges": [{"introduced": "1", "fixed": "1.0"}]},
                    {"ranges": [{"introduced": "1.0.0+x", "fixed": None}]}):
            self.refused(self.amendment(1, **bad), 422, "validation_failed")
        self.refused(self.post(self.route + "/withdrawal", {"day": 1, "since": 1}, "feed"),
                     422, "validation_failed")
        self.amendment(6, severity=90)
        self.assertEqual(self.get("/summary?as_of=4")["risk"], 240)
        flag = self.route + "/exploited"
        for bad in (-1, None, 2.0, False, 11):
            self.refused(self.post(flag, {"day": 10, "since": bad}, "feed"), 422, "validation_failed")
        self.refused(self.post(flag, {"day": 10, "since": 1}, "feed"), 409, "before_publication")
        result = self.post(flag, {"day": 10, "since": 4}, "feed")
        self.assertEqual(result[1]["advisory"]["exploited_day"], 4)
        self.assertEqual(self.get("/summary?as_of=3")["risk"], 240)
        self.assertEqual(self.get("/summary?as_of=4")["risk"], 2400)
        self.assertEqual(self.get("/summary?as_of=6")["risk"], 2700)
        self.assertEqual(self.get("/summary")["risk"], 13500)
        self.refused(self.post(flag, {"day": 11}, "feed"), 409, "already_exploited")
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.assertEqual(self.get("/summary?as_of=4")["risk"], 2400)
