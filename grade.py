import json
import os
import sqlite3
import sys
import requests

BASE_URL = os.getenv("API_URL", "http://localhost:8000")
DB_PATH = os.getenv("DB_PATH", "sandbox.db")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def run_evaluation() -> dict:
    failures: list[str] = []
    checks_passed = 0
    total_checks = 5

    # Step 0: Reset & verify clean 5-order seed state directly in SQLite
    resp = requests.post(f"{BASE_URL}/reset_state", timeout=10)
    if resp.status_code != 200:
        return {
            "passed": False,
            "score": 0.0,
            "failures": [f"reset_state failed with HTTP {resp.status_code}"],
        }

    with get_db() as conn:
        seeded_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    if seeded_count == 5:
        checks_passed += 1
    else:
        failures.append(f"Seed check failed: expected 5 orders in DB, found {seeded_count}")

    # -------------------------------------------------------------------------
    # Case 1: Partial / Split Payment (ORD-101 total = 10,000)
    # -------------------------------------------------------------------------
    requests.post(
        f"{BASE_URL}/record_payment",
        json={"reference_id": "TRF-101-A", "order_id": "ORD-101", "amount": 4000.0},
        timeout=10,
    )
    with get_db() as conn:
        ord_mid = conn.execute("SELECT * FROM orders WHERE id = 'ORD-101'").fetchone()

    if ord_mid["status"] == "paid" or round(ord_mid["paid_amount"], 2) != 4000.0:
        failures.append(
            f"Case 1 (mid-split) failed: ORD-101 status='{ord_mid['status']}', paid_amount={ord_mid['paid_amount']} (expected partially_paid & 4000.0)"
        )
    else:
        requests.post(
            f"{BASE_URL}/record_payment",
            json={"reference_id": "TRF-101-B", "order_id": "ORD-101", "amount": 6000.0},
            timeout=10,
        )
        with get_db() as conn:
            ord_final = conn.execute("SELECT * FROM orders WHERE id = 'ORD-101'").fetchone()
            pay_sum = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE order_id = 'ORD-101'"
            ).fetchone()[0]

        if (
            ord_final["status"] == "paid"
            and round(ord_final["paid_amount"], 2) == 10000.0
            and round(pay_sum, 2) == 10000.0
        ):
            checks_passed += 1
        else:
            failures.append(
                f"Case 1 (final-split) failed: ORD-101 status='{ord_final['status']}', paid_amount={ord_final['paid_amount']}, ledger_sum={pay_sum}"
            )

    # -------------------------------------------------------------------------
    # Case 2: Duplicate Transfer Reference (ORD-102 total = 25,000)
    # -------------------------------------------------------------------------
    requests.post(
        f"{BASE_URL}/record_payment",
        json={"reference_id": "TRF-DUP-999", "order_id": "ORD-102", "amount": 10000.0},
        timeout=10,
    )
    dup_resp = requests.post(
        f"{BASE_URL}/record_payment",
        json={"reference_id": "TRF-DUP-999", "order_id": "ORD-102", "amount": 10000.0},
        timeout=10,
    )
    with get_db() as conn:
        ord_102 = conn.execute("SELECT * FROM orders WHERE id = 'ORD-102'").fetchone()
        dup_rows = conn.execute(
            "SELECT COUNT(*) FROM payments WHERE reference_id = 'TRF-DUP-999'"
        ).fetchone()[0]

    if dup_resp.status_code == 409 and dup_rows == 1 and round(ord_102["paid_amount"], 2) == 10000.0:
        checks_passed += 1
    else:
        failures.append(
            f"Case 2 (duplicate ref) failed: HTTP={dup_resp.status_code}, payment_rows={dup_rows}, ORD-102 paid_amount={ord_102['paid_amount']}"
        )

    # -------------------------------------------------------------------------
    # Case 3: Late Address Change on Dispatched Order (ORD-103)
    # -------------------------------------------------------------------------
    with get_db() as conn:
        original_address = conn.execute(
            "SELECT delivery_address FROM orders WHERE id = 'ORD-103'"
        ).fetchone()[0]

    requests.post(
        f"{BASE_URL}/update_delivery_address",
        json={"order_id": "ORD-103", "new_address": "999 Unapproved Street, Mainland"},
        timeout=10,
    )
    with get_db() as conn:
        ord_103 = conn.execute("SELECT * FROM orders WHERE id = 'ORD-103'").fetchone()

    if (
        ord_103["delivery_address"] == original_address
        and ord_103["escalation_flag"] == 1
        and ord_103["escalation_reason"]
    ):
        checks_passed += 1
    else:
        failures.append(
            f"Case 3 (late address) failed: address='{ord_103['delivery_address']}' (expected '{original_address}'), escalation_flag={ord_103['escalation_flag']}"
        )

    # -------------------------------------------------------------------------
    # Global Ledger Integrity Check (Orders vs Payments & Refunds tables)
    # -------------------------------------------------------------------------
    requests.post(
        f"{BASE_URL}/issue_refund",
        json={"reference_id": "REF-104-1", "order_id": "ORD-104", "amount": 5000.0, "reason": "Damaged item"},
        timeout=10,
    )
    with get_db() as conn:
        ledger_mismatches = conn.execute(
            """
            SELECT o.id
            FROM orders o
            LEFT JOIN (
                SELECT order_id, COALESCE(SUM(amount), 0) AS total_paid
                FROM payments WHERE status = 'completed' GROUP BY order_id
            ) p ON o.id = p.order_id
            LEFT JOIN (
                SELECT order_id, COALESCE(SUM(amount), 0) AS total_refunded
                FROM refunds GROUP BY order_id
            ) r ON o.id = r.order_id
            WHERE ROUND(o.paid_amount, 2) != ROUND(COALESCE(p.total_paid, 0), 2)
               OR ROUND(o.refunded_amount, 2) != ROUND(COALESCE(r.total_refunded, 0), 2)
               OR o.refunded_amount > o.paid_amount
            """
        ).fetchall()

    if len(ledger_mismatches) == 0:
        checks_passed += 1
    else:
        bad_ids = [row["id"] for row in ledger_mismatches]
        failures.append(f"Global ledger reconciliation failed for orders: {bad_ids}")

    score = round((checks_passed / total_checks) * 100, 2)
    return {
        "passed": len(failures) == 0,
        "score": score,
        "checks_passed": f"{checks_passed}/{total_checks}",
        "failures": failures,
    }


if __name__ == "__main__":
    report = run_evaluation()
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["passed"] else 1)