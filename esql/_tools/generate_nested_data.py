#!/usr/bin/env python3
"""
Generate corpus files for the ES|QL nested benchmark.

`--corpus products` (default) writes two bz2-compressed NDJSON files in --output-dir, one parent document per line:
  nested_products.json.bz2      100,000 parents with 100 nested children each (10 M nested documents)
  nested_products-1k.json.bz2   first 1,000 parents (Rally --test-mode)

`--corpus matrix` writes the same pair for the nested_matrix index, whose parents vary in child count, in the share of
children that match items.sku == "a" and in where those children sit:
  nested_matrix.json.bz2        25,000 parents
  nested_matrix-1k.json.bz2     first 1,000 parents (Rally --test-mode)

Each parent is seeded on its own, so the -1k file holds the same documents as the first 1,000 lines of the full file.
Matrix parents cycle through the selectivity groups, so the -1k file covers every group.
"""

import argparse
import bz2
import json
import random
from pathlib import Path

N_PARENTS_FULL = 100_000
N_PARENTS_TEST = 1_000
N_CHILDREN = 100
NATIVE_SELECTIVITY = 0.01
DEFAULT_SEED = 42

MATRIX_PARENTS = 25_000
MATRIX_BULK_SHARE = 0.6
MATRIX_BULK_MEAN = 60
MATRIX_BULK_STDDEV = 20
MATRIX_BULK_RANGE = (20, 100)
MATRIX_MAX_CHILDREN = 10_000
MATRIX_PARTIAL_SELECTIVITIES = (1, 10, 50)
MATRIX_POSITIONS = ("early", "late", "random")

SKU_NATIVE = "a"
SKU_OTHER = "b"

CORPORA = {
    "products": ("nested_products.json.bz2", "nested_products-1k.json.bz2"),
    "matrix": ("nested_matrix.json.bz2", "nested_matrix-1k.json.bz2"),
}
GCP_CORPUS_URI = "gs://rally-tracks/esql_nested"
PUBLIC_CORPUS_URL = "https://rally-tracks.elastic.co/esql_nested"


def random_item(rng: random.Random, sku: str) -> dict:
    return {"sku": sku, "qty": rng.randint(1, 20), "price": rng.randint(1, 50)}


def generate_parent(seed: int, parent_id: int, children: int, native_selectivity: float) -> dict:
    """Build one parent document. `items.sku` is "a" with probability `native_selectivity` and "b" otherwise."""
    rng = random.Random(f"{seed}:{parent_id}")
    items = []
    for _ in range(children):
        items.append(
            {
                "sku": SKU_NATIVE if rng.random() < native_selectivity else SKU_OTHER,
                "qty": rng.randint(1, 20),
                "price": rng.randint(1, 50),
            }
        )
    return {"product_id": f"p{parent_id}", "items": items}


def matrix_groups() -> list[tuple[int, str]]:
    """
    The (selectivity, position) groups of the matrix corpus. Selectivity is the percentage of children with sku "a";
    0 has position "absent" and 100 has position "all", the partial selectivities come in every position.
    """
    groups = [(0, "absent")]
    for selectivity in MATRIX_PARTIAL_SELECTIVITIES:
        for position in MATRIX_POSITIONS:
            groups.append((selectivity, position))
    groups.append((100, "all"))
    return groups


MATRIX_GROUPS = matrix_groups()


def matching_children(child_count: int, selectivity: int) -> int:
    """Number of children with sku "a". Any selectivity above 0 gives at least one, so small parents still match."""
    if selectivity == 0:
        return 0
    return max(1, round(child_count * selectivity / 100))


def matrix_child_count(rng: random.Random) -> int:
    """
    60% of parents get a normally distributed count around 60 within 20..100; the others get a count that is
    log-uniform over 1..10,000, so every decade up to 10,000 has the same number of them.
    """
    if rng.random() < MATRIX_BULK_SHARE:
        low, high = MATRIX_BULK_RANGE
        while True:
            count = round(rng.gauss(MATRIX_BULK_MEAN, MATRIX_BULK_STDDEV))
            if low <= count <= high:
                return count
    return min(MATRIX_MAX_CHILDREN, max(1, round(10 ** rng.uniform(0, 4))))


def generate_matrix_parent(seed: int, parent_id: int) -> dict:
    """
    Build one parent of the matrix corpus. The parent belongs to selectivity group `parent_id % len(groups)` and draws
    its child count from `matrix_child_count`. Its matching children are the first ones ("early"), the last ones
    ("late"), or at seeded random places ("random").
    """
    selectivity, position = MATRIX_GROUPS[parent_id % len(MATRIX_GROUPS)]
    rng = random.Random(f"{seed}:matrix:{parent_id}")
    child_count = matrix_child_count(rng)
    matches = matching_children(child_count, selectivity)
    if position == "early":
        matching = set(range(matches))
    elif position == "late":
        matching = set(range(child_count - matches, child_count))
    else:
        matching = set(rng.sample(range(child_count), matches))
    items = [random_item(rng, SKU_NATIVE if i in matching else SKU_OTHER) for i in range(child_count)]
    return {
        "product_id": f"m{parent_id}",
        "child_count": child_count,
        "selectivity": selectivity,
        "position": position,
        "items": items,
    }


def write_corpus(path: Path, n_parents: int, make_parent, label: str) -> int:
    """Write `n_parents` documents built by `make_parent(parent_id)` and return the uncompressed size in bytes."""
    print(f"  [{label}] writing {n_parents:,} parents -> {path}", flush=True)
    uncompressed = 0
    with bz2.open(path, "wb") as fh:
        for parent_id in range(n_parents):
            line = (json.dumps(make_parent(parent_id), separators=(",", ":")) + "\n").encode()
            fh.write(line)
            uncompressed += len(line)
            if (parent_id + 1) % 1_000 == 0:
                pct = 100.0 * (parent_id + 1) / n_parents
                print(f"    {parent_id + 1:>9,} / {n_parents:,}  ({pct:5.1f} %)", end="\r", flush=True)
    size = path.stat().st_size
    print(f"    done  {size:,} bytes  ({size / 1024 ** 2:.1f} MB)          ")
    return uncompressed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output-dir", required=True, help="Directory to write corpus files into.")
    ap.add_argument("--corpus", choices=sorted(CORPORA), default="products", help="Corpus to generate (default products)")
    ap.add_argument(
        "--n-parents",
        type=int,
        help=f"Parents in the full corpus file (default {N_PARENTS_FULL:,} for products, {MATRIX_PARENTS:,} for matrix)",
    )
    ap.add_argument(
        "--n-test-parents", type=int, default=N_PARENTS_TEST, help=f"Parents in the test-mode (-1k) file (default {N_PARENTS_TEST:,})"
    )
    ap.add_argument("--children", type=int, default=N_CHILDREN, help=f"Nested children per parent of products (default {N_CHILDREN})")
    ap.add_argument(
        "--native-selectivity",
        type=float,
        default=NATIVE_SELECTIVITY,
        help=f'Probability that a products child has sku "{SKU_NATIVE}" (default {NATIVE_SELECTIVITY})',
    )
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"Random seed for reproducibility (default {DEFAULT_SEED})")
    args = ap.parse_args()

    if args.corpus == "products":
        n_parents = N_PARENTS_FULL if args.n_parents is None else args.n_parents

        def make_parent(parent_id):
            return generate_parent(args.seed, parent_id, args.children, args.native_selectivity)

    else:
        n_parents = MATRIX_PARENTS if args.n_parents is None else args.n_parents

        def make_parent(parent_id):
            return generate_matrix_parent(args.seed, parent_id)

    corpus_file, test_corpus_file = CORPORA[args.corpus]
    d = Path(args.output_dir)
    d.mkdir(parents=True, exist_ok=True)

    print(f"\n=== Nested {args.corpus} corpus ===")
    write_corpus(d / test_corpus_file, args.n_test_parents, make_parent, "1k")
    uncompressed = write_corpus(d / corpus_file, n_parents, make_parent, "full")

    print("\n=== Summary ===")
    for fname in (test_corpus_file, corpus_file):
        size = (d / fname).stat().st_size
        print(f"  {fname:<35}  {size:>15,} bytes  ({size / 1024**2:7.1f} MB)")

    print(f"\nValues for the {corpus_file.split('.')[0]} corpus in esql/track.json:")
    print(f'  "document-count": {n_parents},')
    print(f'  "compressed-bytes": {(d / corpus_file).stat().st_size},')
    print(f'  "uncompressed-bytes": {uncompressed}')

    print(f"\nUpload the files in {d}/ with the GCP track data upload process:")
    print(f"  {GCP_CORPUS_URI}/")
    print(f"Rally downloads them from {PUBLIC_CORPUS_URL}/")


if __name__ == "__main__":
    main()
