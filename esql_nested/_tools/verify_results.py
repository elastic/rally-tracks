"""Checks the result of every NESTED_ANY query against the count that the seeded generator implies.

Run it against a cluster that holds the index created by the track, with the same parameters that the track was run with:

    python esql_nested/_tools/verify_results.py --parents 1000 --children 100 --native-selectivity 0.01 --seed 42
"""

import argparse
import base64
import importlib.util
import json
import os
import sys
import urllib.request

TRACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PREDICATES = {
    "nested-any-exists": lambda item: True,
    "nested-any-native": lambda item: item["sku"] == "a",
    "nested-any-compute": lambda item: item["qty"] * item["price"] > 100,
    "nested-any-mixed": lambda item: item["sku"] == "a" and item["qty"] * item["price"] > 100,
    "nested-any-no-match": lambda item: item["sku"] == "a" and item["qty"] * item["price"] > 10000,
}


def load_generator():
    spec = importlib.util.spec_from_file_location("esql_nested_track", os.path.join(TRACK_DIR, "track.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.generate_parent


def load_queries():
    with open(os.path.join(TRACK_DIR, "operations", "queries.json")) as f:
        operations = json.loads("[" + f.read() + "]")
    return {operation["name"]: operation["query"] for operation in operations}


def expected_counts(seed, parents, children, native_selectivity):
    generate_parent = load_generator()
    counts = {name: 0 for name in PREDICATES}
    for parent_id in range(parents):
        items = generate_parent(seed, parent_id, children, native_selectivity)["items"]
        for name, predicate in PREDICATES.items():
            if any(predicate(item) for item in items):
                counts[name] += 1
    return counts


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

    expected = expected_counts(args.seed, args.parents, args.children, args.native_selectivity)
    queries = load_queries()
    failed = False
    for name, count in expected.items():
        actual = run_query(args.host, args.auth, queries[name])
        status = "ok" if actual == count else "MISMATCH"
        failed = failed or actual != count
        print(f"{status:9} {name:22} expected={count} actual={actual}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
