#!/usr/bin/env python3
"""
Generates laion-1b-vector/track.json with the corpora definitions.

The LAION 1B corpus is split into 100 zstd-compressed NDJSON files with exactly
10,000,000 documents each. File N contains the documents with
vid in [N * 10M, (N + 1) * 10M). Every line has the form

    {"vid":<int>,"emb":"<4096 base64 chars>"}\n

so the uncompressed size of each file can be computed exactly from the vid
range. Compressed sizes are read from the bucket with HEAD requests; files that
are not (yet) available are emitted without "compressed-bytes" and a warning is
printed, so re-run this script once all files are uploaded.

Usage:
    python _tools/generate_track_json.py
"""

import json
import os
import sys
import urllib.request

BASE_URL = "https://rally-tracks.elastic.co/laion-1b"
FILE_TEMPLATE = "laion-1b-documents_base64-{:03d}.json.zst"
# The first 1,000,000 documents (vids 0..999,999) as a separate small file (~3 GB), so that the 1m dataset does
# not need to download the first 30 GB file.
FILE_1M = "laion-1b-documents_base64-1m.json.zst"
DOCS_1M = 1_000_000
NUM_FILES = 100
DOCS_PER_FILE = 10_000_000
DIMS = 768
# len('{"vid":') + len(',"emb":"') + base64(768 * 4 bytes) + len('"}') + len('\n')
LINE_OVERHEAD = 7 + 8 + (DIMS * 4 * 4 // 3) + 2 + 1
# anything smaller than this is an error page, not a data file
MIN_VALID_FILE_SIZE = 1_000_000

TRACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def uncompressed_bytes(start_vid, num_docs):
    total = 0
    end_vid = start_vid + num_docs  # exclusive
    digits = 1
    lo = 0
    while lo < end_vid:
        hi = 10**digits  # exclusive upper bound for numbers with `digits` digits
        overlap = max(0, min(hi, end_vid) - max(lo, start_vid))
        total += overlap * (LINE_OVERHEAD + digits)
        lo = hi
        digits += 1
    return total


def compressed_bytes(file_name):
    req = urllib.request.Request(f"{BASE_URL}/{file_name}", method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            size = int(resp.headers.get("Content-Length", "0"))
    except Exception:  # noqa: BLE001
        return None
    return size if size >= MIN_VALID_FILE_SIZE else None


def file_entry(index, num_docs, compressed):
    entry = {
        "source-file": FILE_TEMPLATE.format(index),
        "document-count": num_docs,
    }
    if compressed is not None:
        entry["compressed-bytes"] = compressed
    # The uncompressed size is that of the whole file, even if fewer documents are ingested
    entry["uncompressed-bytes"] = uncompressed_bytes(index * DOCS_PER_FILE, DOCS_PER_FILE)
    return entry


def corpus(name, description, entries):
    return {"name": name, "base-url": BASE_URL, "meta": {"description": description}, "documents": entries}


def main():
    size_1m = compressed_bytes(FILE_1M)
    entry_1m = {"source-file": FILE_1M, "document-count": DOCS_1M}
    if size_1m is not None:
        entry_1m["compressed-bytes"] = size_1m
    entry_1m["uncompressed-bytes"] = uncompressed_bytes(0, DOCS_1M)

    sizes = []
    missing = []
    for i in range(NUM_FILES):
        size = compressed_bytes(FILE_TEMPLATE.format(i))
        if size is None:
            missing.append(i)
        sizes.append(size)

    corpora = [
        corpus(
            "laion-1b", "Full LAION 1B dataset (1,000,000,000 vectors)", [file_entry(i, DOCS_PER_FILE, sizes[i]) for i in range(NUM_FILES)]
        ),
        corpus("laion-100m", "First 100,000,000 vectors of LAION 1B", [file_entry(i, DOCS_PER_FILE, sizes[i]) for i in range(10)]),
        corpus("laion-10m", "First 10,000,000 vectors of LAION 1B", [file_entry(0, DOCS_PER_FILE, sizes[0])]),
        corpus("laion-1m", "First 1,000,000 vectors of LAION 1B", [entry_1m]),
    ]

    # Only the selected corpora are rendered: offline download tools prepare every corpus the track declares, and
    # corpora that share files would otherwise be cached under the first corpus that declares them.
    corpus_blocks = []
    for c in corpora:
        corpus_json = "\n".join("    " + line for line in json.dumps(c, indent=2).splitlines())
        corpus_blocks.append(f'    {{%- if "{c["name"]}" in p_corpora %}}{{{{ corpus_comma() }}}}\n{corpus_json}\n    {{%- endif %}}')
    corpora_json = "[\n" + "\n".join(corpus_blocks) + "\n  ]"

    track = f"""{{% import "rally.helpers" as rally with context %}}
{{%- set p_dataset = dataset | default("1b") %}}
{{%- set p_corpora = corpora | default(["laion-" ~ p_dataset]) %}}
{{%- if p_corpora is string %}}{{% set p_corpora = [p_corpora] %}}{{% endif %}}
{{%- set corpus_comma = joiner(",") %}}
{{
  "version": 2,
  "description": "Benchmark for vector search with 1B LAION CLIP embeddings (768-dim, L2-normalized)",
  "indices": [
    {{
      "name": "laion",
      "body": "index.json"
    }}
  ],
  "corpora": {corpora_json},
  "operations": [
    {{{{ rally.collect(parts="operations/*.json") }}}}
  ],
  "challenges": [
    {{{{ rally.collect(parts="challenges/*.json") }}}}
  ]
}}
"""
    with open(os.path.join(TRACK_DIR, "track.json"), "w") as f:
        f.write(track)

    if size_1m is None:
        missing.append(FILE_1M)
    if missing:
        print(f"WARNING: {len(missing)} files not available, emitted without compressed-bytes: {missing}", file=sys.stderr)
    print(f"Wrote {os.path.join(TRACK_DIR, 'track.json')}")


if __name__ == "__main__":
    main()
