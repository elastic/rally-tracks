#!/usr/bin/env python3
"""
Generate corpus files for the ES|QL nested benchmark.

Outputs two bz2-compressed NDJSON files in --output-dir, one parent document per line:
  nested_products.json.bz2      100,000 parents with 100 nested children each (10 M nested documents)
  nested_products-1k.json.bz2   first 1,000 parents (Rally --test-mode)

Each parent is seeded on its own, so the -1k file holds the same documents as the first 1,000 lines of the full file.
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

SKU_NATIVE = "a"
SKU_OTHER = "b"

CORPUS_FILE = "nested_products.json.bz2"
TEST_CORPUS_FILE = "nested_products-1k.json.bz2"
GCP_CORPUS_URI = "gs://rally-tracks/esql_nested"
PUBLIC_CORPUS_URL = "https://rally-tracks.elastic.co/esql_nested"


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


def write_corpus(path: Path, n_parents: int, children: int, native_selectivity: float, seed: int, label: str) -> int:
    """Write the corpus and return its uncompressed size in bytes."""
    print(f"  [{label}] writing {n_parents:,} parents -> {path}", flush=True)
    uncompressed = 0
    with bz2.open(path, "wb") as fh:
        for parent_id in range(n_parents):
            line = (json.dumps(generate_parent(seed, parent_id, children, native_selectivity), separators=(",", ":")) + "\n").encode()
            fh.write(line)
            uncompressed += len(line)
            if (parent_id + 1) % 10_000 == 0:
                pct = 100.0 * (parent_id + 1) / n_parents
                print(f"    {parent_id + 1:>9,} / {n_parents:,}  ({pct:5.1f} %)", end="\r", flush=True)
    size = path.stat().st_size
    print(f"    done  {size:,} bytes  ({size / 1024 ** 2:.1f} MB)          ")
    return uncompressed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output-dir", required=True, help="Directory to write corpus files into.")
    ap.add_argument("--n-parents", type=int, default=N_PARENTS_FULL, help=f"Parents in the full corpus file (default {N_PARENTS_FULL:,})")
    ap.add_argument(
        "--n-test-parents", type=int, default=N_PARENTS_TEST, help=f"Parents in the test-mode (-1k) file (default {N_PARENTS_TEST:,})"
    )
    ap.add_argument("--children", type=int, default=N_CHILDREN, help=f"Nested children per parent (default {N_CHILDREN})")
    ap.add_argument(
        "--native-selectivity",
        type=float,
        default=NATIVE_SELECTIVITY,
        help=f'Probability that a child has sku "{SKU_NATIVE}" (default {NATIVE_SELECTIVITY})',
    )
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"Random seed for reproducibility (default {DEFAULT_SEED})")
    args = ap.parse_args()

    d = Path(args.output_dir)
    d.mkdir(parents=True, exist_ok=True)

    print("\n=== Nested corpus ===")
    write_corpus(d / TEST_CORPUS_FILE, args.n_test_parents, args.children, args.native_selectivity, args.seed, "1k")
    uncompressed = write_corpus(d / CORPUS_FILE, args.n_parents, args.children, args.native_selectivity, args.seed, "full")

    print("\n=== Summary ===")
    for fname in (TEST_CORPUS_FILE, CORPUS_FILE):
        size = (d / fname).stat().st_size
        print(f"  {fname:<35}  {size:>15,} bytes  ({size / 1024**2:7.1f} MB)")

    print("\nValues for the nested_products corpus in esql/track.json:")
    print(f'  "document-count": {args.n_parents},')
    print(f'  "compressed-bytes": {(d / CORPUS_FILE).stat().st_size},')
    print(f'  "uncompressed-bytes": {uncompressed}')

    print(f"\nUpload the files in {d}/ with the GCP track data upload process:")
    print(f"  {GCP_CORPUS_URI}/")
    print(f"Rally downloads them from {PUBLIC_CORPUS_URL}/")


if __name__ == "__main__":
    main()
