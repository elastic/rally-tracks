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
Builds the `.offset` file that Rally uses to let each bulk indexing client seek to its slice of a corpus.

Without a published offset file Rally scans the decompressed corpus on every run to build it. For the 1B document
`otel-logs` corpus that takes about 18 minutes. Rally downloads `<corpus file name>.offset` from the corpus location
if it exists, for example `https://rally-tracks.elastic.co/textbench/otel-logs.json.offset`.

The output is the same as what Rally builds itself: one `line;byte` entry for every 50,000th line, where `byte` is the
offset of the first byte after that line. This script reads the corpus as a stream, so the decompressed file (1.1 TB
for `otel-logs`) is never written to disk.

Usage: build_offset_file.py INPUT [--output FILE] [--expect-lines N] [--expect-bytes N]

INPUT is a path or an http(s) URL of the corpus (`.json`, `.json.zst` or `.json.bz2`), or `-` for decompressed data on
stdin. A URL is streamed. Needs `zstd` for `.zst`, `bzip2` for `.bz2` and `curl` for URLs. The default output file is
the input file name without the compression suffix plus `.offset`, in the current directory.

`--expect-lines` and `--expect-bytes` take the `document-count` and `uncompressed-bytes` from `track.json`. The script
exits with an error and writes no output file if the corpus does not have that many lines or bytes. Use them: they
show that the corpus read is the one the track describes.

Only `\\n` is supported as a line terminator. Rally also ends a line at a bare `\\r`, so the script stops if it finds one.
"""

import argparse
import os
import subprocess
import sys

# Must match esrally/utils/io.py: prepare_file_offset_table
INTERVAL = 50000
CHUNK_SIZE = 16 * 1024 * 1024


def open_corpus(source):
    """Returns (binary stream of the decompressed corpus, processes to check after reading)."""
    if source == "-":
        return sys.stdin.buffer, []
    is_url = source.startswith(("http://", "https://"))
    path = source.split("?", 1)[0]
    procs = []
    stream_in = None
    if is_url:
        procs.append(subprocess.Popen(["curl", "-fsSL", source], stdout=subprocess.PIPE))
        stream_in = procs[0].stdout
    for suffix, tool in ((".zst", "zstd"), (".bz2", "bzip2")):
        if path.endswith(suffix):
            procs.append(subprocess.Popen([tool, "-dc"] + ([] if is_url else [source]), stdin=stream_in, stdout=subprocess.PIPE))
            if is_url:
                stream_in.close()
            return procs[-1].stdout, procs
    if is_url:
        return stream_in, procs
    return open(source, "rb"), procs


def build_offsets(stream, interval=INTERVAL, chunk_size=CHUNK_SIZE):
    """
    Reads the stream and returns (offsets, lines, bytes). offsets is a list of (line number, byte offset) for every
    ``interval``-th line, built in the same way as Rally builds its offset table: the offset is that of the first byte
    after the line. A last line without a terminator counts as a line, like in Rally.
    """
    offsets = []
    lines = 0
    position = 0
    last_byte = b""
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        if b"\r" in chunk:
            raise ValueError("The corpus contains a '\\r' byte, which Rally treats as a line terminator. This script does not support it.")
        newlines = chunk.count(b"\n")
        start = 0
        next_boundary = (lines // interval + 1) * interval
        while lines + newlines >= next_boundary:
            index = start - 1
            for _ in range(next_boundary - lines):
                index = chunk.find(b"\n", index + 1)
            offsets.append((next_boundary, position + index + 1))
            newlines -= next_boundary - lines
            lines = next_boundary
            start = index + 1
            next_boundary += interval
        lines += newlines
        position += len(chunk)
        last_byte = chunk[-1:]
    if last_byte not in (b"", b"\n"):
        lines += 1
        if lines % interval == 0:
            offsets.append((lines, position))
    return offsets, lines, position


def main():
    parser = argparse.ArgumentParser(description="Builds a Rally offset file for a corpus without writing the decompressed corpus to disk.")
    parser.add_argument("input", help="path or URL of the corpus (.json, .json.zst or .json.bz2), or '-' for stdin")
    parser.add_argument("--output", help="offset file to write (default: <corpus file name without compression suffix>.offset)")
    parser.add_argument("--expect-lines", type=int, help="fail unless the corpus has this many lines (document-count in track.json)")
    parser.add_argument("--expect-bytes", type=int, help="fail unless the corpus has this many bytes (uncompressed-bytes in track.json)")
    args = parser.parse_args()

    stream, procs = open_corpus(args.input)
    offsets, lines, size = build_offsets(stream)
    for proc in procs:
        proc.wait()
        if proc.returncode != 0:
            sys.exit(f"{proc.args[0]} failed with exit code {proc.returncode}")

    print(f"lines: {lines}, bytes: {size}, entries: {len(offsets)}", file=sys.stderr)
    if args.expect_lines is not None and lines != args.expect_lines:
        sys.exit(f"Expected {args.expect_lines} lines but found {lines}")
    if args.expect_bytes is not None and size != args.expect_bytes:
        sys.exit(f"Expected {args.expect_bytes} bytes but found {size}")

    output = args.output
    if output is None:
        name = os.path.basename(args.input.split("?", 1)[0])
        for suffix in (".zst", ".bz2"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
        output = name + ".offset"
    with open(output, "w", encoding="utf-8") as f:
        for line_number, byte_offset in offsets:
            f.write(f"{line_number};{byte_offset}\n")
    print(f"wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main()
