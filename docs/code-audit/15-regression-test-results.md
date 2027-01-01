# 15 — Regression Test Results (`59978ff`)

| Suite | Result | Duration |
| --- | --- | ---: |
| `scripts/tests/test_review_receipt.py` | **`18/18 OK`** | `1.723s` |
| `scripts/portal_pre_push_check.py` (ruff, py_compile, CSP, BRD, grants, SECDEF, 16 root tests, 13 smoke routes) | **PASS** | — |
| `make -C hr-attendance check` | **`34/34 OK`** | `0.581s` |
| `tests/test_batch_b_regression.py` | **`6/6 OK`** | `0.743s` |
| `tests/test_batch_c1_security.py` + `PortalStartupSecurityTests` + `PortalStaticBoundaryTests` | **`16/16 OK`** | `0.066s` |
| `tests/test_batch_c2.py` | **`3/3 OK`** | `0.064s` |
| `tests/test_batch_c3.py` | **`3/3 OK`** | `0.053s` |
| `tests/test_batch_c4.py` | **`2/2 OK`** | `0.084s` |
| `tests/test_portal_app.py` (2 pre-existing local-seed assertions) | `2 FAIL` (known) | `2.361s` |
