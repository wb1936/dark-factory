"""The rules that are easiest to break, checked through `Service.handle` without a network."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from itertools import count

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from exposure.api import Service  # noqa: E402
from exposure.http_server import Request  # noqa: E402
from exposure.journal import Journal  # noqa: E402

RESET = {
    "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [1]}],
    "feed_token": "feed", "scanner_token": "scanner", "ops_token": "ops"}


class ServiceCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "journal.jsonl")
        self.keys = count()
        self.start()
        self.addCleanup(lambda: self.journal.close())
        self.assertEqual(self.post("/_test/reset", RESET)[0], 204)

    def start(self):
        self.journal = Journal(self.path)
        self.service = Service(self.journal)

    def restart(self):
        self.journal.close()
        self.start()

    def send(self, method, target, body=None, token="ops", key=None):
        headers = {"authorization": f"Bearer {token}",
                   "idempotency-key": key or f"key-{next(self.keys)}"}
        request = Request(method, target, headers, True)
        request.body = b"" if body is None else json.dumps(body).encode()
        status, text = self.service.handle(request)
        return status, text and json.loads(text)

    def post(self, target, body, token="ops", key=None):
        return self.send("POST", target, body, token, key)

    def get(self, target, token="ops"):
        return self.send("GET", target, token=token)[1]

    def refused(self, answer, status, code):
        self.assertEqual((answer[0], answer[1]["error"]["code"]), (status, code))

    # Below, "libz" is the plain package and "heron libz" the one in heron.

    @staticmethod
    def named(package):
        ecosystem, _, name = package.rpartition(" ")
        return {"ecosystem": ecosystem, "package": name} if ecosystem else {"package": name}

    def release(self, package, *versions, day=0):
        for version in versions:
            body = {**self.named(package), "version": version, "day": day}
            self.assertEqual(self.post("/releases", body, "feed")[0], 201)

    def yank(self, package, version, day=0):
        return self.post("/yanks", {**self.named(package), "version": version, "day": day}, "feed")

    def scan(self, deployment, day, packages=None, **plain):
        body = {"day": day, "packages": [{**self.named(package), "version": version} for
                                         package, version in {**(packages or {}), **plain}.items()]}
        answer = self.post(f"/deployments/{deployment}/scans", body, "scanner")
        self.assertEqual(answer[0], 200)

    def publish(self, id, package, introduced, fixed, severity, day=0):
        body = {"advisory_id": id, **self.named(package), "severity": severity, "likelihood": 0,
                "ranges": [{"introduced": introduced, "fixed": fixed}], "day": day}
        self.assertEqual(self.post("/advisories", body, "feed")[0], 201)

    def plan(self, day, slots):
        status, answer = self.post("/plans", {"day": day, "slots": slots})
        self.assertEqual(status, 201)
        return [(u["deployment_id"], u["package"], u["version"]) for u in answer["plan"]["upgrades"]]


class Requests(ServiceCase):
    def test_checks_run_in_the_order_of_the_specification(self):
        self.release("libz", "1.0.0", day=16)  # day 1 is now outside 14-day scan grace
        scans = "/deployments/{}/scans"
        self.refused(self.post(scans.format("nope"), {}, "wrong"), 401, "unauthenticated")
        self.refused(self.post(scans.format("nope"), {}, "feed"), 403, "forbidden")
        self.refused(self.post(scans.format("nope"), {}, "scanner"), 404, "not_found")
        self.refused(self.post(scans.format("d1"), {"day": 1}, "scanner"), 422, "validation_failed")
        stale = {"day": 1, "packages": [{"package": "libz", "version": "2.0.0"}]}
        self.refused(self.post(scans.format("d1"), stale, "scanner"), 409, "stale_time")
        self.refused(self.post(scans.format("d1"), {**stale, "day": 16}, "scanner"),
                     409, "unknown_release")

    def test_a_refused_request_does_not_raise_the_day(self):
        self.refused(self.post("/deployments/d1/scans", {"day": 9, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, "scanner"), 409, "unknown_release")
        self.assertEqual(self.get("/summary")["day"], 0)

    def test_a_refusal_is_replayed_even_after_its_reason_is_gone(self):
        scan = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
        flag = {"day": 0}
        first = self.post("/deployments/d1/scans", scan, "scanner", key="k")
        missing = self.post("/advisories/A1/exploited", flag, "feed", key="k")
        self.refused(first, 409, "unknown_release")
        self.refused(missing, 404, "not_found")
        self.release("libz", "1.0.0", day=3)
        self.publish("A1", "libz", None, None, 50, day=3)
        self.restart()
        self.assertEqual(self.post("/deployments/d1/scans", scan, "scanner", key="k"), first)
        self.assertEqual(self.post("/advisories/A1/exploited", flag, "feed", key="k"), missing)
        self.refused(self.post("/deployments/d2/scans", scan, "scanner", key="k"),
                     409, "idempotency_key_reuse")

    def test_a_new_token_keeps_the_callers_keys(self):
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        first = self.post("/releases", body, "feed", key="k")
        self.assertEqual(self.post("/tokens", {"role": "feed", "token": "feed-2", "day": 1})[0], 200)
        self.refused(self.post("/releases", body, "feed", key="k"), 401, "unauthenticated")
        self.assertEqual(self.post("/releases", body, "feed-2", key="k"), first)
        self.refused(self.post("/tokens", {"team_id": "t1", "token": "feed", "day": 1}),
                     409, "token_taken")

    def test_the_deployment_filter_shows_only_that_deployment(self):
        self.release("libz", "1.0.0")
        self.publish("A1", "libz", None, None, 50)
        self.scan("d1", 0, libz="1.0.0")
        self.scan("d2", 0, libz="1.0.0")
        self.assertEqual(len(self.get("/exposures")["exposures"]), 2)
        self.assertEqual([e["deployment_id"] for e in
                          self.get("/exposures?deployment_id=d2")["exposures"]], ["d2"])


class Exposures(ServiceCase):
    def test_an_exposure_that_never_stops_holding_keeps_its_fix_by_day(self):
        self.release("libz", "1.0.0", "1.1.0", "1.2.0")
        self.publish("A1", "libz", "1.0.0", "1.2.0", 90)
        self.scan("d1", 2, libz="1.0.0")
        self.scan("d1", 5, libz="1.1.0")
        [kept] = self.get("/exposures")["exposures"]
        self.assertEqual((kept["version"], kept["opened_day"], kept["fix_by"]), ("1.1.0", 2, 9))
        self.scan("d1", 9)
        self.assertEqual(self.get("/exposures")["exposures"], [])
        self.scan("d1", 9, libz="1.1.0")
        [reopened] = self.get("/exposures")["exposures"]
        self.assertEqual((reopened["opened_day"], reopened["overdue"]), (9, False))

    def test_risk_counts_criticality_exploitation_and_days_past_fix_by(self):
        self.release("libz", "1.0.0")
        self.publish("A1", "libz", None, None, 90)
        self.scan("d1", 0, libz="1.0.0")
        self.post("/advisories/A1/exploited", {"day": 7}, "feed")
        self.assertEqual(self.get("/summary"), {
            "day": 7, "open_exposures": 1, "overdue": 0, "exploited_open": 1, "risk": 3 * 90 * 10})
        self.release("other", "1.0.0", day=8)
        self.assertEqual(self.get("/summary")["risk"], 3 * 90 * 10 * 5)


class Ecosystems(ServiceCase):
    def test_a_package_is_its_ecosystem_and_name_and_plain_is_the_default(self):
        for package, version in (("libz", "1.0.0"), ("wren libz", "1.0.0+a"),
                                 ("heron libz", "1.0"), ("crane libz", "1.0-01")):
            self.release(package, version)
        for package, same in (("plain libz", "1.0.0"), ("wren libz", "1.0.0"),
                              ("heron libz", "0!1"), ("crane libz", "01.0-1")):
            body = {**self.named(package), "version": same, "day": 0}
            self.refused(self.post("/releases", body, "feed"), 409, "already_released")
        self.publish("A1", "heron libz", None, "1.1", 50)
        self.scan("d1", 0, {"wren libz": "1.0.0+b", "libz": "1.0.0", "heron libz": "1.0.0",
                            "crane libz": "1.0-1"})
        self.assertEqual(
            [(p["ecosystem"], p["package"], p["version"])
             for p in self.get("/deployments/d1")["deployment"]["packages"]],
            [("crane", "libz", "1.0-1"), ("heron", "libz", "1.0.0"), ("plain", "libz", "1.0.0"),
             ("wren", "libz", "1.0.0+b")])
        self.assertEqual(self.get("/exposures?ecosystem=crane")["exposures"], [])
        [exposure] = self.get("/exposures?ecosystem=heron")["exposures"]
        self.assertEqual((exposure["ecosystem"], exposure["version"]), ("heron", "1.0.0"))

    def test_an_unknown_ecosystem_or_a_version_of_another_one_is_invalid(self):
        self.release("heron libz", "1.0")
        for wrong in ({"ecosystem": "Heron"}, {"ecosystem": None}, {"ecosystem": "crane!"},
                      {"ecosystem": "plain", "version": "1.0"}, {"version": "1.0"}):
            body = {"package": "libz", "version": "1.0.0", "day": 0, **wrong}
            self.refused(self.post("/releases", body, "feed"), 422, "validation_failed")
            self.refused(self.post("/yanks", body, "feed"), 422, "validation_failed")
        self.refused(self.send("GET", "/exposures?ecosystem="), 422, "validation_failed")
        body = {"advisory_id": "A1", "ecosystem": "heron", "package": "libz", "severity": 1,
                "likelihood": 0, "ranges": [{"introduced": "2.0", "fixed": "2.0.0"}], "day": 0}
        self.refused(self.post("/advisories", body, "feed"), 422, "validation_failed")

    def test_another_spelling_of_the_same_version_keeps_the_exposure(self):
        self.release("crane libz", "1.0")
        self.publish("A1", "crane libz", "1.0-0", None, 90)
        self.scan("d1", 1, {"crane libz": "1.0"})
        self.scan("d1", 3, {"crane libz": "0:1.0-00"})
        [exposure] = self.get("/exposures")["exposures"]
        self.assertEqual((exposure["version"], exposure["opened_day"]), ("0:1.0-00", 1))


class Plans(ServiceCase):
    def test_reused_scores_follow_deadlines_and_changes(self):
        self.release("a", "1.0.0", "2.0.0")
        self.release("b", "1.0.0", "2.0.0")
        self.publish("A", "a", None, "2.0.0", 70)
        self.scan("d1", 0, a="1.0.0", b="1.0.0")
        self.publish("B", "b", None, "2.0.0", 80, day=10)
        self.assertEqual(self.plan(14, 1), [("d1", "b", "2.0.0")])
        # A's 14-day cost starts rising on day 18; B's is still flat.
        self.assertEqual(self.plan(21, 1), [("d1", "a", "2.0.0")])
        self.release("a", "3.0.0", day=21)
        self.assertEqual(self.plan(24, 1), [("d1", "a", "3.0.0")])
        self.post("/advisories/B/exploited", {"day": 24}, "feed")
        self.assertEqual(self.plan(28, 1), [("d1", "b", "2.0.0")])
        self.scan("d1", 28, a="1.0.0", b="2.0.0")
        self.post("/deployments/d1/changes", {"day": 28, "windows": [1]})
        self.assertEqual(self.plan(29, 1), [("d1", "a", "3.0.0")])
        self.publish("C", "a", "3.0.0", None, 100, day=29)
        self.assertEqual(self.plan(36, 1), [("d1", "a", "2.0.0")])
        self.assertEqual(self.plan(42, 1), [])

    def test_only_deployments_with_a_window_that_day_are_upgraded(self):
        self.release("libz", "1.9.0", "1.10.0")
        self.publish("A1", "libz", None, "1.10.0", 50)
        self.scan("d1", 0, libz="1.9.0")
        self.scan("d2", 0, libz="1.9.0")
        self.assertEqual(self.plan(7, 5), [("d1", "libz", "1.10.0")])
        self.assertEqual(self.plan(8, 5), [("d2", "libz", "1.10.0")])
        self.assertEqual(self.plan(9, 5), [])

    def test_an_upgrade_avoids_releases_with_worse_advisories(self):
        self.release("libz", "1.0.0", "1.1.0", "1.2.0", "1.3.0")
        self.publish("A1", "libz", None, "1.1.0", 40)
        self.publish("A2", "libz", "1.1.0", "1.2.0", 100)
        self.publish("A3", "libz", "1.3.0", None, 100)
        self.scan("d1", 0, libz="1.0.0")
        self.assertEqual(self.plan(0, 5), [("d1", "libz", "1.2.0")])

    def test_free_slots_force_a_harmful_upgrade_only_when_nothing_harmless_fills_the_plan(self):
        self.release("libz", "1.0.0", "1.1.0")
        self.release("clean", "1.0.0", "1.1.0")
        self.publish("A1", "libz", None, "1.1.0", 10)
        self.publish("A2", "libz", "1.1.0", None, 100)
        self.scan("d1", 0, libz="1.0.0", clean="1.0.0")
        self.assertEqual(self.plan(0, 1), [("d1", "clean", "1.1.0")])
        self.assertEqual(self.plan(3, 2), [("d1", "libz", "1.1.0")])


class SharedSlots(ServiceCase):
    def test_one_slot_takes_a_release_to_every_deployment_except_for_plain_packages(self):
        for package in ("libz", "heron libz", "crane libz"):
            self.release(package, "1.0.0", "2.0.0")
            self.publish(f"A-{package.replace(' ', '-')}", package, None, "2.0.0", 50)
        runs = {"libz": "1.0.0", "heron libz": "1.0.0", "crane libz": "1.0.0"}
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0]})
        self.scan("d1", 0, runs)
        self.scan("d2", 0, runs)
        status, answer = self.post("/plans", {"day": 0, "slots": 3})
        upgrades = [(u["ecosystem"], u["deployment_id"]) for u in answer["plan"]["upgrades"]]
        self.assertEqual(sorted(upgrades), [("crane", "d1"), ("crane", "d2"), ("heron", "d1"),
                                            ("heron", "d2"), ("plain", "d2")])
        self.assertEqual(len(self.plan(7, 4)), 6)

    def test_a_second_release_of_a_package_takes_a_second_slot(self):
        self.release("wren libz", "1.0.0", "1.1.0", "2.0.0", "2.1.0")
        self.publish("A1", "wren libz", None, "1.1.0", 50)
        self.publish("A2", "wren libz", "2.0.0", "2.1.0", 40)
        self.publish("A3", "wren libz", "2.1.0", None, 45)  # d2's only way out has its own flaw
        self.post("/deployments/d2/changes", {"day": 0, "windows": [0]})
        self.scan("d1", 0, {"wren libz": "1.0.0"})
        self.scan("d2", 0, {"wren libz": "2.0.0"})
        self.assertEqual(self.plan(0, 1), [("d1", "libz", "1.1.0")])
        self.assertEqual(sorted(self.plan(7, 2)), [("d1", "libz", "1.1.0"), ("d2", "libz", "2.1.0")])

    def test_no_plan_upgrades_to_a_yanked_release_but_a_scan_may_report_it(self):
        self.release("heron libz", "1.0", "1.1", "2.0")
        self.publish("A1", "heron libz", None, "1.1", 50)
        self.scan("d1", 0, {"heron libz": "1.0"})
        self.refused(self.yank("heron libz", "3.0"), 409, "unknown_release")
        status, answer = self.yank("heron libz", "2.0.0")
        self.assertEqual((status, answer), (200, {"yank": {
            "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0}}))
        self.refused(self.yank("heron libz", "2"), 409, "already_yanked")
        self.assertEqual(self.plan(0, 5), [("d1", "libz", "1.1")])
        self.yank("heron libz", "1.1", day=1)
        self.assertEqual(self.plan(7, 5), [])
        self.scan("d1", 7, {"heron libz": "2.0"})
        self.assertEqual(self.get("/exposures")["exposures"], [])

    def test_a_frozen_deployment_is_left_alone_from_the_first_to_the_last_day(self):
        self.release("heron libz", "1.0", "1.1")
        self.publish("A1", "heron libz", None, "1.1", 50)
        self.scan("d1", 0, {"heron libz": "1.0"})
        freeze = {"deployment_id": "d1", "from": 3, "until": 7, "day": 1}
        self.refused(self.post("/freezes", freeze, "feed"), 403, "forbidden")
        self.refused(self.post("/freezes", freeze, "team-2"), 404, "not_found")
        for wrong in ({"from": 0}, {"until": 2}, {"from": None}):
            self.refused(self.post("/freezes", {**freeze, **wrong}), 422, "validation_failed")
        self.assertEqual(self.post("/freezes", freeze, "team-1"), (201, {"freeze": freeze}))
        planned = {day: len(self.plan(day, 1)) for day in (3, 7, 10)}
        self.assertEqual(planned, {3: 0, 7: 0, 10: 1})
        self.restart()
        self.post("/freezes", {**freeze, "from": 14, "until": 14, "day": 10})
        self.assertEqual((self.plan(14, 1), len(self.plan(17, 1))), ([], 1))


class Upgrade(ServiceCase):
    def test_the_state_and_the_answers_of_a_stage_1_service_live_on(self):
        with open(os.path.join(os.path.dirname(__file__), "stage_1_export.json")) as file:
            old = json.load(file)

        def repeat():
            for request in old["requests"]:
                answer = self.post(request["path"], request["body"], request["token"],
                                   request["key"])
                self.assertEqual(answer, (request["status"], json.loads(request["reply"])))

        self.assertEqual(self.post("/_test/import", old["document"])[0], 204)
        repeat()
        [exposure, _] = self.get("/exposures?ecosystem=plain")["exposures"]
        self.assertEqual((exposure["ecosystem"], exposure["package"], exposure["fix_by"]),
                         ("plain", "libz", 10))
        self.assertEqual(self.yank("libz", "1.2.0", day=5)[0], 200)
        self.assertEqual(self.plan(7, 5), [])
        document = self.get("/_test/export")
        self.restart()
        repeat()
        self.post("/_test/reset", RESET)
        self.assertEqual(self.post("/_test/import", document)[0], 204)
        repeat()
        self.assertEqual(self.get("/_test/export"), document)
        mislabelled = {**document, "format": "exposure-journal-1"}
        self.refused(self.post("/_test/import", mislabelled), 422, "validation_failed")


class Recovery(ServiceCase):
    def test_invalid_history_is_atomic_even_with_matching_checksum(self):
        self.release("p", "1.0.0")
        self.scan("d1", 1, p="1.0.0")
        original = self.get("/_test/export")
        entries = original["entries"]
        impossible = self.get("/_test/export")["entries"]
        impossible[-1]["change"][1]["changed"]["p"] = "9.0.0"
        for history in ([{"change": ["unknown", {}], "reply": None}],
                        [{"change": ["reset", {}], "reply": None}],
                        entries + entries[:1], entries + entries[-1:], impossible):
            encoded = b"".join(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
                               + b"\n" for item in history)
            document = {**original, "entries": history, "seal": hashlib.sha256(encoded).hexdigest()}
            self.refused(self.post("/_test/import", document), 422, "validation_failed")
            self.assertEqual(self.get("/_test/export"), original)
            self.assertEqual(self.get("/summary")["day"], 1)
        self.restart()
        self.assertEqual(self.get("/_test/export"), original)

    def test_a_line_cut_short_by_a_kill_is_dropped(self):
        self.release("libz", "1.0.0")
        with open(self.path, "ab") as journal:
            journal.write(b'{"change":["release",{"day":4')
        self.restart()
        self.assertEqual(self.get("/summary")["day"], 0)
        self.release("libz", "2.0.0", day=1)
        self.restart()
        self.scan("d1", 1, libz="2.0.0")

    def test_import_restores_the_exported_state_and_refuses_an_altered_document(self):
        self.release("libz", "1.0.0")
        self.publish("A1", "libz", None, None, 90)
        self.scan("d1", 4, libz="1.0.0")
        before = self.get("/exposures"), self.get("/summary")
        document = self.get("/_test/export")
        self.post("/_test/reset", {**RESET, "deployments": []})
        for altered in ({}, [], {**document, "entries": document["entries"][:-1]},
                        {**document, "seal": "0" * 64}, {**document, "more": 1}):
            self.refused(self.post("/_test/import", altered), 422, "validation_failed")
        self.assertEqual(self.get("/summary")["day"], 0)
        self.assertEqual(self.post("/_test/import", document)[0], 204)
        self.restart()
        self.assertEqual((self.get("/exposures"), self.get("/summary")), before)
        self.assertEqual(self.get("/_test/export"), document)


if __name__ == "__main__":
    unittest.main()
