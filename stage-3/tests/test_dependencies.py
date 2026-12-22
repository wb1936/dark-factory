"""Dependency graph and post-upgrade invariants through the service API."""
from test_service import ServiceCase


def edge(name, introduced=None, fixed=None):
    return {"package": name, "range": {"introduced": introduced, "fixed": fixed}}


class GraphCase(ServiceCase):
    def publish_release(self, name, version, *requirements, day=0, key=None):
        body = {**self.named(name), "day": day, "version": version, "requires": list(requirements)}
        answer = self.post("/releases", body, "feed", key=key)
        self.assertEqual(answer, (201, {"release": {"ecosystem": "plain", **body}}))
        return body


class Graph(GraphCase):
    def test_release_ranges_and_shapes(self):
        body = {"day": 0, "package": "app", "ecosystem": "heron", "version": "1"}
        item = edge("lib", "1", "2")
        for bad in (None, {}, [None], [edge("app")], [item, item], [edge("Upper")],
                    [edge("lib", "1", "1.0")], [edge("lib", "1.0+x")],
                    [{"package": "lib"}], [{**item, "ecosystem": "heron"}],
                    [{**item, "range": {"fixed": "2"}}],
                    [{**item, "range": {**item["range"], "other": 1}}],
                    [edge(f"p{i}") for i in range(11)]):
            self.refused(self.post("/releases", {**body, "requires": bad}, "feed"),
                         422, "validation_failed")
        self.assertEqual(self.post("/releases", body, "feed"),
                         (201, {"release": {**body, "requires": []}}))
        self.refused(self.post("/yanks", {**body, "requires": []}, "feed"), 422, "validation_failed")
        self.publish_release("heron app", "2", *(edge(f"p{i}") for i in range(10)))

    def test_unmet_diamond_cycle_alias_and_other_ecosystem(self):
        first = self.publish_release("heron z", "1", edge("a"), edge("b"), key="first")
        self.publish_release("heron root", "1", edge("missing"), edge("leaf", "2", "3"))
        self.publish_release("heron a", "1", edge("leaf"))
        self.publish_release("heron b", "1", edge("leaf"))
        self.publish_release("heron leaf", "1", edge("a"))
        self.release("leaf", "1.0.0")
        self.publish("A", "heron leaf", None, None, 70)
        self.publish("B", "leaf", None, None, 50)
        installed = {f"heron {name}": "0!1.0" for name in ("a", "b", "root", "z", "leaf")}
        self.yank("heron root", "1.0")
        self.scan("d1", 1, installed, leaf="1.0.0")
        self.assertEqual([e["via"] for e in self.get("/exposures")["exposures"]],
                         [["root", "z"], ["leaf"]])
        document = self.get("/_test/export")
        self.assertEqual(self.post("/_test/import", document)[0], 204)
        self.restart()
        self.assertEqual(self.post("/releases", first, "feed", key="first"), (201, {"release": first}))
        self.assertEqual(self.get("/exposures")["exposures"][0]["via"], ["root", "z"])
        self.scan("d1", 3, {"heron a": "1", "heron leaf": "1"})
        self.assertEqual(self.get("/exposures")["exposures"][0]["via"], [])
        self.scan("d1", 3, {"heron leaf": "1"})
        [held] = self.get("/exposures")["exposures"]
        self.assertEqual((held["via"], held["opened_day"]), (["leaf"], 1))
