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

import importlib.util
import io
import pathlib
import random

import pytest
from esrally.utils import io as rally_io

_TOOL = pathlib.Path(__file__).resolve().parent.parent / "_tools" / "build_offset_file.py"
_spec = importlib.util.spec_from_file_location("build_offset_file", _TOOL)
build_offset_file = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_offset_file)


def _corpus(documents, final_newline=True):
    """JSON lines with multi-byte characters, so byte offsets differ from character offsets."""
    rnd = random.Random(documents)
    lines = [f'{{"i":{i},"body":"{"é€😀" * rnd.randint(0, 5)}{"x" * rnd.randint(0, 40)}"}}' for i in range(documents)]
    return ("\n".join(lines) + ("\n" if final_newline else "")).encode("utf-8")


def _rally_offsets(tmp_path, data):
    """The offset file that Rally builds for the data itself."""
    corpus = tmp_path / "docs.json"
    corpus.write_bytes(data)
    lines = rally_io.prepare_file_offset_table(str(corpus), None)
    return lines, (tmp_path / "docs.json.offset").read_text()


def _offset_file_content(offsets):
    return "".join(f"{line};{byte}\n" for line, byte in offsets)


@pytest.mark.parametrize(
    "documents, final_newline",
    [
        (0, True),
        (10, True),
        (49_999, True),
        (50_000, True),
        (50_000, False),
        (50_001, False),
        (170_000, True),
        (100_000, False),
    ],
)
@pytest.mark.parametrize("chunk_size", [4096, 1 << 20, 1 << 26])
def test_matches_offset_file_built_by_rally(tmp_path, documents, final_newline, chunk_size):
    data = _corpus(documents, final_newline)
    expected_lines, expected_content = _rally_offsets(tmp_path, data)

    offsets, lines, size = build_offset_file.build_offsets(io.BytesIO(data), chunk_size=chunk_size)

    assert _offset_file_content(offsets) == expected_content
    assert lines == expected_lines
    assert size == len(data)


@pytest.mark.parametrize("chunk_size", [1, 7, 64])
def test_boundaries_and_chunks_that_do_not_line_up(chunk_size):
    data = _corpus(30)

    offsets, lines, size = build_offset_file.build_offsets(io.BytesIO(data), interval=4, chunk_size=chunk_size)

    expected_ends = [i + 1 for i, byte in enumerate(data) if byte == ord("\n")]
    assert offsets == [(line, expected_ends[line - 1]) for line in range(4, 31, 4)]
    assert lines == 30
    assert size == len(data)


def test_rejects_carriage_return():
    # Rally reads the corpus in text mode, where a bare "\r" ends a line too
    with pytest.raises(ValueError, match="'\\\\r'"):
        build_offset_file.build_offsets(io.BytesIO(b'{"a":1}\r\n{"a":2}\n'))
