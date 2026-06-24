"""Standalone idempotency tests for the bone-betting place-bet dedup logic.

The full Flask server (main.py) imports flask/selenium/pytz, which aren't
installed in CI/dev here, so we can't `import main` directly. Instead we load
ONLY the two pure helper functions (`_extract_tx_ids`, `_record_tx_ids`) out of
main.py by AST and exec them against a tiny stub `session` module that mimics
`session.already_processed_txids`. This keeps the test pinned to the real source
(no duplicated copy of the logic) while staying importable without Flask.

Run:  python3 tests/test_idempotency.py
"""

import ast
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN_PY = os.path.join(HERE, "..", "main.py")


def _load_helpers():
    """Extract `_extract_tx_ids` and `_record_tx_ids` from main.py and exec them
    in a namespace with a stub `session` module, returning (extract, record,
    session_stub)."""
    with open(MAIN_PY, "r") as f:
        tree = ast.parse(f.read(), filename=MAIN_PY)

    wanted = {"_extract_tx_ids", "_record_tx_ids"}
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    missing = wanted - {n.name for n in funcs}
    if missing:
        raise RuntimeError(f"main.py is missing helper(s): {sorted(missing)}")

    session_stub = types.ModuleType("session")
    session_stub.already_processed_txids = []

    ns = {"session": session_stub}
    module = ast.Module(body=funcs, type_ignores=[])
    exec(compile(module, MAIN_PY, "exec"), ns)
    return ns["_extract_tx_ids"], ns["_record_tx_ids"], session_stub


_extract_tx_ids, _record_tx_ids, _session = _load_helpers()


def reset():
    _session.already_processed_txids[:] = []


# ── Replicates the immediate-path dedup/record decision so we can assert the
#    end-to-end semantics, not just the helpers in isolation. ──
def is_duplicate(payload):
    tx_ids = _extract_tx_ids(payload)
    return bool([t for t in tx_ids if t in _session.already_processed_txids])


def place(payload):
    """Returns 'duplicate' (rejected, not placed) or 'placed' (recorded)."""
    tx_ids = _extract_tx_ids(payload)
    if [t for t in tx_ids if t in _session.already_processed_txids]:
        return "duplicate"
    if tx_ids:
        _record_tx_ids(tx_ids)
    return "placed"


def test_extract_basic():
    assert _extract_tx_ids({"tx_id": "a"}) == ["a"]
    assert _extract_tx_ids({"tx_ids": ["a", "b"]}) == ["a", "b"]
    # union, singular first, deduplicated, order-preserving
    assert _extract_tx_ids({"tx_id": "a", "tx_ids": ["a", "b"]}) == ["a", "b"]
    # blanks / None dropped
    assert _extract_tx_ids({"tx_id": "  ", "tx_ids": ["a", None, "", "b"]}) == ["a", "b"]
    # no ids -> empty
    assert _extract_tx_ids({}) == []
    assert _extract_tx_ids({"tx_id": None, "tx_ids": []}) == []


def test_a_legacy_tx_ids_deduped_on_resend():
    reset()
    payload = {"tx_ids": ["m1"], "league": "NFL"}
    assert place(payload) == "placed"
    assert place(payload) == "duplicate"  # resend rejected


def test_b_all_ids_in_package_recorded():
    reset()
    pkg = {"tx_ids": ["p1", "p2", "p3"], "league": "NBA"}
    assert place(pkg) == "placed"
    # any single id from the package, resent alone, is rejected
    assert place({"tx_ids": ["p1"]}) == "duplicate"
    assert place({"tx_id": "p2"}) == "duplicate"
    assert place({"tx_ids": ["p3"]}) == "duplicate"


def test_c_singular_tx_id_still_works():
    reset()
    payload = {"tx_id": "s1", "is_aggregator_bet": True}
    assert place(payload) == "placed"
    assert place(payload) == "duplicate"


def test_d_empty_or_missing_ids_still_place():
    reset()
    # no ids at all -> always places, never deduped
    assert place({"bet_to_place": {}}) == "placed"
    assert place({"bet_to_place": {}}) == "placed"
    assert place({"tx_id": None, "tx_ids": []}) == "placed"
    assert place({"tx_id": "   "}) == "placed"


def test_e_partial_overlap_package_rejected():
    reset()
    assert place({"tx_ids": ["a", "b"]}) == "placed"
    # new package shares only "a" -> whole request rejected (any-overlap)
    assert place({"tx_ids": ["a", "c"]}) == "duplicate"
    # and "c" must NOT have been recorded by the rejected request
    assert place({"tx_ids": ["c"]}) == "placed"


def test_record_dedup_and_250_cap():
    reset()
    # inserting an already-present id doesn't duplicate it
    _record_tx_ids(["x"])
    _record_tx_ids(["x"])
    assert _session.already_processed_txids.count("x") == 1
    # 250-cap trimming preserved (newest-first)
    reset()
    _record_tx_ids([f"id{i}" for i in range(300)])
    assert len(_session.already_processed_txids) == 250
    assert _session.already_processed_txids[0] == "id299"  # newest first


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL {t.__name__}: {e!r}")
        except Exception as e:
            failures += 1
            print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
