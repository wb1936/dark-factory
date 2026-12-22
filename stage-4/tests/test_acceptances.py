from test_dependencies import GraphCase, edge


class Acceptances(GraphCase):
    def accept(self, day, until, advisory="A", deployment="d1", token="ops", key=None):
        pair = {"deployment_id": deployment, "advisory_id": advisory}
        body = {**pair, "day": day, "until": until}
        result = self.post("/acceptances", body, token, key)
        if result[0] == 201:
            self.assertEqual(result[1], {"acceptance": {**pair, "from": day, "until": until}})
        return result

    def test_pair_coverage_persists_across_reopen_and_retroactive_gap(self):
        self.release("p", "1.0.0", "2.0.0")
        self.publish("A", "p", None, "2.0.0", 95)
        self.scan("d1", 0, p="1.0.0")
        self.scan("d2", 0, p="1.0.0")
        self.post("/advisories/A/exploited", {"day": 1}, "feed")
        self.assertEqual(self.get("/summary")["risk"], 8 * 950)
        saved = self.accept(5, 9, token="team-1", key="risk")
        self.assertEqual(saved[0], 201)
        self.assertEqual(self.accept(8, 15)[0], 201)
        self.assertEqual(self.accept(9, 10)[0], 201)
        self.assertEqual(self.get("/summary"), {"day": 9, "open_exposures": 2, "overdue": 1,
                                               "exploited_open": 2, "risk": 5 * 950 * 5})
        self.scan("d1", 10, p="2.0.0")
        self.scan("d1", 11, p="1.0.0")
        self.scan("d1", 3)  # day-5 acceptance remains a fact even after this correction
        self.plan(16, 0)
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.restart()
        self.assertEqual(self.accept(5, 9, token="team-1", key="risk"), saved)
        for day, known, until in ((4, 9, None), (7, 7, 9), (8, 9, 15), (9, 10, 15),
                                  (11, 11, 15), (15, 16, 15), (16, 16, None)):
            [row] = self.get(f"/exposures?as_of={day}&known={known}", "team-1")["exposures"]
            self.assertEqual((row["accepted_until"], row["overdue"]), (until, False))
        self.assertEqual(self.get("/exposures?as_of=7", "team-1")["exposures"], [])
        self.assertEqual(self.get("/summary?as_of=16")["risk"], 5 * 950 * 5 + 3 * 950)

    def test_shared_base_risk_is_adjusted_only_for_the_right_pair_and_day(self):
        self.release("p", "1.0.0")
        for advisory in ("A", "B"):
            self.publish(advisory, "p", None, None, 90)
        for d in ("d1", "d2"):
            self.scan(d, 0, p="1.0.0")
        self.accept(0, 10, "A", "d1")
        self.accept(0, 11, "B", "d2")
        self.plan(9, 0)
        self.assertEqual(self.get("/summary")["risk"], 8 * 90 * 5)
        self.post("/advisories/A/exploited", {"day": 10, "since": 4}, "feed")
        self.plan(12, 0)
        for day, known, risk, overdue, flagged in ((9, 9, 3600, 2, 0), (9, 10, 23850, 2, 2),
                                                    (11, 11, 37350, 3, 2), (12, 12, 39600, 4, 2),
                                                    (10, 10, 23850, 2, 2), (9, 9, 3600, 2, 0)):
            self.assertEqual(self.get(f"/summary?as_of={day}&known={known}"), {
                "day": day, "open_exposures": 4, "overdue": overdue, "exploited_open": flagged,
                "risk": risk})

    def test_scope_order_and_refusal_retry(self):
        self.refused(self.accept(0, 3, token="feed"), 403, "forbidden")
        self.refused(self.accept(2, 1, deployment="unknown"), 422, "validation_failed")
        self.refused(self.accept(0, 1, deployment="d2", token="team-1"), 404, "not_found")
        self.refused(self.accept(0, 1, deployment="unknown"), 404, "not_found")
        refused = self.accept(0, 3, key="n")
        self.refused(refused, 409, "not_exposed")
        self.release("p", "1.0.0")
        self.publish("A", "p", None, None, 0)
        self.scan("d1", 1, p="1.0.0")
        self.assertEqual(self.accept(0, 3, key="n"), refused)
        self.refused(self.accept(0, 3, deployment="unknown"), 409, "stale_time")
        self.assertEqual(self.accept(1, 1)[0], 201)
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
        self.assertEqual(self.accept(0, 3, key="n"), refused)

    def test_no_scan_means_failed_upgrade_and_acceptance_expires(self):
        self.release("p", "1.0.0", "2.0.0")
        self.publish("A", "p", None, "2.0.0", 0)
        self.scan("d1", 0, p="1.0.0")
        expected = [("d1", "p", "2.0.0")]
        self.assertEqual(self.plan(0, 2), expected)
        self.assertEqual(self.plan(3, 2), expected)
        self.assertEqual(self.accept(4, 7)[0], 201)
        self.assertEqual(self.plan(7, 2), [])
        self.assertEqual(self.plan(10, 2), expected)
        self.assertEqual(self.get("/deployments/d1")["deployment"]["last_scan_day"], 0)
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)

    def test_staggered_expiry_rejoins_a_shared_plan_on_each_deployment(self):
        self.release("heron p", "1", "2")
        self.publish("A", "heron p", None, "2", 90)
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0, 3]})
        for d, until in (("d1", 3), ("d2", 7)):
            self.scan(d, 0, {"heron p": "1"})
            self.assertEqual(self.accept(0, until, deployment=d)[0], 201)
        self.assertEqual(self.plan(0, 2), [])
        self.assertEqual(self.plan(3, 2), [])
        self.assertEqual(self.plan(7, 2), [("d1", "p", "2")])
        self.assertEqual(self.plan(10, 2), [("d1", "p", "2"), ("d2", "p", "2")])
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)

    def test_one_accepted_advisory_does_not_exempt_other_goals_or_block_helpers(self):
        self.release("heron app", "1")
        self.publish_release("heron app", "2", edge("lib", "3"))
        self.release("heron lib", "1", "2", "3")
        self.publish("A", "heron lib", None, "2", 100)
        self.publish("B", "heron app", None, "2", 0)
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0, 3]})
        for d in ("d1", "d2"):
            self.scan(d, 0, {"heron app": "1", "heron lib": "1"})
        self.assertEqual(self.accept(0, 7)[0], 201)
        self.assertEqual(self.accept(0, 7, "B", "d2")[0], 201)
        self.assertEqual(self.accept(0, 7, "A", "d2")[0], 201)
        self.assertEqual(sorted(self.plan(0, 3)), [("d1", "app", "2"), ("d1", "lib", "3")])
        self.assertEqual(self.accept(0, 3, "B")[0], 201)
        self.assertEqual(self.plan(3, 3), [])
        self.assertEqual(sorted(self.plan(7, 3)), [("d1", "app", "2"), ("d1", "lib", "3")])
        self.assertEqual(self.post("/_test/import", self.get("/_test/export"))[0], 204)
