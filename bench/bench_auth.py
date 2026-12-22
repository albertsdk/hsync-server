# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""L1 — server auth micro-benchmark (pure: token parsing + secret verification).

Every REST/WS request resolves the Bearer account token through the two layers
measured here: the wire token is parsed (``hs_<id 21>_<secret 64>``) and the
secret is checked against the stored SHA-256 (constant-time comparison). The
account lookup is a SQLite read and is not part of this pure-CPU benchmark.

Measured ops assert the exact returned value so a silently wrong parse (accept
or reject) can never be reported as fast.

Usage:
    cd hsync-server && .venv/bin/python bench/bench_auth.py [--count N] [--json-out FILE]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow ``from common import ...`` when run from the bench/ directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (
    BenchResult,
    add_json_out,
    make_cid,
    make_hex,
    maybe_write_json,
    measure,
    print_table,
)

from hsync_server.auth_store import TOKEN_PREFIX, _hash_secret, _verify_secret, parse_token


def _token(n: int, *, secret: str | None = None, account_id: str | None = None) -> str:
    acc = account_id if account_id is not None else make_cid(n)
    sec = secret if secret is not None else make_hex(n)
    return f"{TOKEN_PREFIX}{acc}_{sec}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=2000)
    add_json_out(parser)
    args = parser.parse_args()
    count = args.count

    valid = _token(1)
    expected = (make_cid(1), make_hex(1))
    bad_prefix = "xx_" + valid[len(TOKEN_PREFIX) :]
    bad_id = _token(2, account_id="!" * 21)
    bad_secret = _token(3, secret="z" * 64)
    short_secret = _token(4, secret="a" * 63)
    stored_hash = _hash_secret(expected[1])

    assert parse_token(valid) == expected
    assert parse_token(bad_prefix) is None
    assert parse_token(bad_id) is None
    assert parse_token(bad_secret) is None
    assert parse_token(short_secret) is None
    assert _verify_secret(expected[1], stored_hash)
    assert not _verify_secret(make_hex(2), stored_hash)

    def op_parse_valid() -> None:
        assert parse_token(valid) == expected

    def op_parse_bad_prefix() -> None:
        assert parse_token(bad_prefix) is None

    def op_parse_bad_id() -> None:
        assert parse_token(bad_id) is None

    def op_parse_bad_secret() -> None:
        assert parse_token(bad_secret) is None

    def op_verify_secret() -> None:
        assert _verify_secret(expected[1], stored_hash)

    results: list[BenchResult] = [
        measure("parse_token(valid)", op_parse_valid, count=count),
        measure("parse_token(bad_prefix)", op_parse_bad_prefix, count=count),
        measure("parse_token(bad_id)", op_parse_bad_id, count=count),
        measure("parse_token(bad_secret)", op_parse_bad_secret, count=count),
        measure("verify_secret(sha256)", op_verify_secret, count=count),
    ]

    print(f"auth micro-benchmark (ops={count}, pure CPU, no I/O)")
    print_table(results)
    maybe_write_json(args.json_out, results)


if __name__ == "__main__":
    main()
