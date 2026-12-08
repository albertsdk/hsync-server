# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The download endpoint describes and serves one version from one descriptor.

The checksum header and the bytes in the body must belong to the same content
version even while the bucket is being written: the endpoint `fstat`s the
descriptor it serves, hashes exactly that length, and streams the same range, so
a concurrent replace or append cannot make the two disagree (ADR-0063).
"""

import asyncio
import hashlib
import os

from hsync_server.api.files.download import (
    _digest_of_descriptor,
    _iter_descriptor,
    _open_serving_file,
)


def _collect(chunks) -> bytes:
    """Drain an async byte iterator (the response body) into one buffer."""

    async def _run() -> bytes:
        return b"".join([chunk async for chunk in chunks])

    return asyncio.run(_run())


class TestServeAndDescribe:
    def test_the_advertised_digest_matches_the_served_bytes(self, tmp_path):
        target = tmp_path / "f.bin"
        content = b"payload" * 100
        target.write_bytes(content)

        stream, st = _open_serving_file(str(target))
        digest = _digest_of_descriptor(stream, st.st_size)
        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == content
        assert digest == hashlib.sha256(body).hexdigest()

    def test_a_replace_after_the_open_serves_the_version_it_described(self, tmp_path):
        target = tmp_path / "f.bin"
        replaced = b"the version that will be replaced"
        target.write_bytes(replaced)
        stream, st = _open_serving_file(str(target))
        digest = _digest_of_descriptor(stream, st.st_size)

        replacement = tmp_path / "replacement.bin"
        replacement.write_bytes(b"a completely different version of the file")
        os.replace(replacement, target)

        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == replaced
        assert digest == hashlib.sha256(body).hexdigest()

    def test_an_append_after_the_open_never_changes_the_described_bytes(self, tmp_path):
        target = tmp_path / "growing.bin"
        target.write_bytes(b"prefix")
        stream, st = _open_serving_file(str(target))
        digest = _digest_of_descriptor(stream, st.st_size)

        with target.open("ab") as handle:
            handle.write(b"-appended-after-the-hash")

        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == b"prefix"
        assert digest == hashlib.sha256(body).hexdigest()

    def test_a_range_streams_exactly_the_requested_slice(self, tmp_path):
        target = tmp_path / "f.bin"
        content = bytes(range(256)) * 8
        target.write_bytes(content)
        stream, st = _open_serving_file(str(target))

        body = _collect(_iter_descriptor(stream, 40, 100))

        assert st.st_size == len(content)
        assert body == content[40:100]
