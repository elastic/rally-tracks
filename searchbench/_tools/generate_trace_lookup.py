#!/usr/bin/env python3
# Licensed to Elasticsearch B.V. under one or more contributor
# license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright
# ownership. Elasticsearch B.V. licenses this file to you under
# the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# 	http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""
Builds the `trace_lookup` corpora for the searchbench track from the OTel logs corpus.

Writes `trace_lookup.json.bz2` and `trace_lookup-1k.json.bz2`, which holds the first 1000 documents of
the former. Rally's test mode needs exactly 1000 lines in the latter. One document per TraceId that
contains at least one of the flag services; the `has_<service>` flags say which services appear in the
trace. Traces without a flag service are skipped, because every join query filters on
`has_<service> == true`.

Ported from searchbench's elastic/build_lookup.py, but reads the Rally corpus instead of the parquet
files, so the lookup matches exactly what the track ingests.

Usage: generate_trace_lookup.py [INPUT] [--output-dir DIR]

INPUT is a path or an http(s) URL of the corpus, newline-delimited JSON (`.json` or `.json.zst`). It
defaults to the published textbench corpus. A URL is streamed, so nothing is downloaded to disk.

Needs the `zstd` binary for `.zst` input and `curl` for URLs. Holds one entry per flagged trace in
memory, which is tens of GB for the full 1B documents.
"""

import argparse
import bz2
import itertools
import json
import os
import subprocess
import sys

FLAG_SERVICES = ["payment", "frontend", "cart"]
BIT = {s: 1 << i for i, s in enumerate(FLAG_SERVICES)}
TEST_MODE_DOCS = 1000
DEFAULT_INPUT = "https://rally-tracks.elastic.co/textbench/otel-logs.json.zst"

try:
    import orjson

    loads = orjson.loads
except ImportError:
    loads = json.loads


def open_corpus(source):
    """Returns (binary stream of JSON lines, processes to check after reading)."""
    is_url = source.startswith(("http://", "https://"))
    procs = []
    if is_url:
        procs.append(subprocess.Popen(["curl", "-fsSL", source], stdout=subprocess.PIPE))
    if source.endswith(".zst"):
        stdin = procs[-1].stdout if is_url else None
        procs.append(subprocess.Popen(["zstd", "-dc"] + ([] if is_url else [source]), stdin=stdin, stdout=subprocess.PIPE))
        if is_url:
            procs[0].stdout.close()
    elif not is_url:
        return open(source, "rb"), procs
    return procs[-1].stdout, procs


def update(flags, doc):
    bit = BIT.get(doc.get("ServiceName"))
    trace_id = doc.get("TraceId")
    if bit and trace_id:
        flags[trace_id] = flags.get(trace_id, 0) | bit


def write_corpus(flags, path, limit=None):
    """Returns (document-count, uncompressed-bytes)."""
    docs = size = 0
    with bz2.open(path, "wb") as out:
        for trace_id, mask in itertools.islice(flags.items(), limit):
            doc = {"TraceId": trace_id}
            for s, bit in BIT.items():
                doc[f"has_{s}"] = bool(mask & bit)
            line = json.dumps(doc, separators=(",", ":")).encode() + b"\n"
            out.write(line)
            docs += 1
            size += len(line)
    return docs, size


def report(path, docs, size):
    print(
        f'{os.path.basename(path)}: "document-count": {docs}, "compressed-bytes": {os.path.getsize(path)}, '
        f'"uncompressed-bytes": {size}',
        file=sys.stderr,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "input",
        nargs="?",
        default=DEFAULT_INPUT,
        help="path or URL of the OTel logs corpus, newline-delimited JSON (.json or .json.zst) (default: %(default)s)",
    )
    parser.add_argument("--output-dir", default=".", help="Where to write the corpora (default: current directory)")
    args = parser.parse_args()

    print(f"JSON parser: {loads.__module__}", file=sys.stderr)
    os.makedirs(args.output_dir, exist_ok=True)
    flags = {}
    stream, procs = open_corpus(args.input)
    with stream:
        for n, line in enumerate(stream, 1):
            update(flags, loads(line))
            if n % 10_000_000 == 0:
                print(f"{n:,} documents, {len(flags):,} traces", file=sys.stderr)
    for proc in procs:
        if proc.wait() != 0:
            sys.exit(f"{proc.args[0]} failed")

    path = os.path.join(args.output_dir, "trace_lookup.json.bz2")
    report(path, *write_corpus(flags, path))
    if len(flags) < TEST_MODE_DOCS:
        print(f"warning: only {len(flags)} traces, Rally's test mode needs {TEST_MODE_DOCS}", file=sys.stderr)
    path = os.path.join(args.output_dir, "trace_lookup-1k.json.bz2")
    report(path, *write_corpus(flags, path, TEST_MODE_DOCS))


if __name__ == "__main__":
    main()
