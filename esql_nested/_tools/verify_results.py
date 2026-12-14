"""Checks the result of every query of the track against the value that the seeded generator implies.

Run it against a cluster that holds the index created by the track, with the same parameters that the track was run with:

    python esql_nested/_tools/verify_results.py --parents 1000 --children 100 --native-selectivity 0.01 --seed 42
"""

import argparse
import base64
import glob
import heapq
import importlib.util
import json
import os
import sys
import urllib.request

TRACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MIXED = lambda item: item["sku"] == "a" and item["qty"] * item["price"] > 100  # noqa: E731
TOTAL = lambda item: item["qty"] * item["price"]  # noqa: E731


class ParentCount:
    """Counts the parents for which `predicate` holds on their children (`NESTED_ANY`), optionally `NOT`ed or limited."""

    def __init__(self, predicate, negate=False, limit=None, parent_filter=None):
        self.predicate = predicate
        self.negate = negate
        self.limit = limit
        self.parent_filter = parent_filter
        self.count = 0

    def add(self, parent):
        if self.parent_filter is not None and self.parent_filter(parent) == False:
            return
        if any(self.predicate(item) for item in parent["items"]) != self.negate:
            self.count += 1

    def result(self):
        return self.count if self.limit is None else min(self.count, self.limit)


class AllOfNestedAny:
    """Counts the parents for which each predicate holds on some child, which may be a different child for each predicate."""

    def __init__(self, *predicates):
        self.predicates = predicates
        self.count = 0

    def add(self, parent):
        if all(any(predicate(item) for item in parent["items"]) for predicate in self.predicates):
            self.count += 1

    def result(self):
        return self.count


class ChildCount:
    """Counts the rows that `NESTED_EXPAND` produces and that satisfy `predicate`, optionally limited."""

    def __init__(self, predicate=lambda item: True, limit=None, parent_filter=None):
        self.predicate = predicate
        self.limit = limit
        self.parent_filter = parent_filter
        self.count = 0

    def add(self, parent):
        if self.parent_filter is not None and self.parent_filter(parent) == False:
            return
        self.count += sum(1 for item in parent["items"] if self.predicate(item))

    def result(self):
        return self.count if self.limit is None else min(self.count, self.limit)


class ChildSum:
    def __init__(self, value):
        self.value = value
        self.total = 0

    def add(self, parent):
        self.total += sum(self.value(item) for item in parent["items"])

    def result(self):
        return float(self.total)


class TopSum:
    """Sum of the `n` largest values of `value` over all children."""

    def __init__(self, value, n):
        self.value = value
        self.n = n
        self.heap = []

    def add(self, parent):
        for item in parent["items"]:
            heapq.heappush(self.heap, self.value(item))
            if len(self.heap) > self.n:
                heapq.heappop(self.heap)

    def result(self):
        return float(sum(self.heap))


class ParentsWithChildren:
    def __init__(self):
        self.count = 0

    def add(self, parent):
        self.count += 1

    def result(self):
        return self.count


def expectations():
    p2 = lambda parent: parent["product_id"] < "p2"  # noqa: E731
    return {
        "nested-any-exists": ParentCount(lambda item: True),
        "nested-any-native": ParentCount(lambda item: item["sku"] == "a"),
        "nested-any-compute": ParentCount(lambda item: TOTAL(item) > 100),
        "nested-any-mixed": ParentCount(MIXED),
        "nested-any-no-match": ParentCount(lambda item: item["sku"] == "a" and TOTAL(item) > 10000),
        "nested-any-range-native": ParentCount(lambda item: item["qty"] > 18 and item["price"] > 45),
        "nested-any-conjunctions-native": ParentCount(lambda item: item["sku"] == "a" and item["qty"] > 10 and item["price"] > 25),
        "nested-any-conjunctions-mixed": ParentCount(lambda item: item["sku"] == "a" and item["qty"] > 10 and TOTAL(item) > 500),
        "nested-any-function": ParentCount(lambda item: item["sku"] == "a" and abs(item["qty"] - 10) > 8),
        "nested-any-or-native": ParentCount(lambda item: item["sku"] == "a" or item["qty"] > 19),
        "nested-any-or-mixed": ParentCount(lambda item: item["sku"] == "a" or TOTAL(item) > 900),
        "nested-any-negated": ParentCount(lambda item: item["sku"] == "a", negate=True),
        "nested-any-negated-mixed": ParentCount(MIXED, negate=True),
        "nested-any-two-predicates": AllOfNestedAny(lambda item: item["sku"] == "a", lambda item: TOTAL(item) > 900),
        "nested-any-parent-filter": ParentCount(MIXED, parent_filter=p2),
        "nested-any-limit": ParentCount(MIXED, limit=10),
        "nested-expand-count": ChildCount(),
        "nested-expand-native": ChildCount(lambda item: item["sku"] == "a"),
        "nested-expand-compute": ChildCount(lambda item: TOTAL(item) > 100),
        "nested-expand-mixed": ChildCount(MIXED),
        "nested-expand-no-match": ChildCount(lambda item: item["sku"] == "a" and TOTAL(item) > 10000),
        "nested-expand-sum": ChildSum(TOTAL),
        "nested-expand-group-by-parent": ParentsWithChildren(),
        "nested-expand-group-by-child": ChildCount(lambda item: item["sku"] == "a"),
        "nested-expand-limit": ChildCount(limit=1000),
        "nested-expand-parent-filter": ChildCount(parent_filter=p2),
        "nested-expand-top-n": TopSum(TOTAL, 10),
    }


def load_generator():
    spec = importlib.util.spec_from_file_location("esql_nested_track", os.path.join(TRACK_DIR, "track.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.generate_parent


def load_queries():
    queries = {}
    for path in sorted(glob.glob(os.path.join(TRACK_DIR, "operations", "nested_*.json"))):
        with open(path) as f:
            for operation in json.loads("[" + f.read() + "]"):
                queries[operation["name"]] = operation["query"]
    return queries


def expected_results(seed, parents, children, native_selectivity):
    generate_parent = load_generator()
    accumulators = expectations()
    for parent_id in range(parents):
        parent = generate_parent(seed, parent_id, children, native_selectivity)
        for accumulator in accumulators.values():
            accumulator.add(parent)
    return {name: accumulator.result() for name, accumulator in accumulators.items()}


def run_query(host, auth, query):
    request = urllib.request.Request(
        f"{host}/_query",
        data=json.dumps({"query": query}).encode(),
        headers={"Content-Type": "application/json"},
    )
    if auth:
        request.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    with urllib.request.urlopen(request) as response:
        body = json.load(response)
    return body["values"][0][0]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="http://localhost:9200")
    parser.add_argument("--auth", help="user:password")
    parser.add_argument("--parents", type=int, default=100000)
    parser.add_argument("--children", type=int, default=100)
    parser.add_argument("--native-selectivity", type=float, default=0.01)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    expected = expected_results(args.seed, args.parents, args.children, args.native_selectivity)
    queries = load_queries()
    unchecked = sorted(set(queries) - set(expected))
    if unchecked:
        print(f"No expected value for: {', '.join(unchecked)}")
        sys.exit(2)

    failed = False
    for name, value in expected.items():
        actual = run_query(args.host, args.auth, queries[name])
        matches = actual == value
        failed = failed or matches == False
        print(f"{'ok' if matches else 'MISMATCH':9} {name:34} expected={value} actual={actual}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
