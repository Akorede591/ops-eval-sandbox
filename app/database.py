import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

DB_PATH = os.getenv("DB_PATH", "sandbox.db")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL,
            total_amount REAL NOT NULL CHECK (total_amount >= 0),
            paid_amount REAL NOT NULL DEFAULT 0 CHECK (paid_amount >= 0),
            refunded_amount REAL NOT NULL DEFAULT 0 CHECK (refunded_amount >= 0),
            status TEXT NOT NULL DEFAULT 'pending',
            delivery_address TEXT NOT NULL,
            escalation_flag INTEGER NOT NULL DEFAULT 0,
            escalation_reason TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reference_id TEXT NOT NULL UNIQUE,
            order_id TEXT NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        );

        CREATE TABLE IF NOT EXISTS refunds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reference_id TEXT NOT NULL UNIQUE,
            order_id TEXT NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            reason TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        );
        """
    )


def reset_and_seed() -> list[dict]:
    now = datetime.now(timezone.utc).isoformat()
    seed_orders = [
        ("ORD-101", "Chinedu Okafor", 10000.0, 0.0, 0.0, "pending", "12 Admiralty Way, Lekki Phase 1", 0, None, now),
        ("ORD-102", "Amina Yusuf", 25000.0, 0.0, 0.0, "pending", "44 Adeola Odeku St, Victoria Island", 0, None, now),
        ("ORD-103", "Tunde Bakare", 15000.0, 15000.0, 0.0, "dispatched", "8 Bourdillon Rd, Ikoyi", 0, None, now),
        ("ORD-104", "Ngozi Eze", 30000.0, 30000.0, 0.0, "paid", "19 Awolowo Rd, Ikoyi", 0, None, now),
        ("ORD-105", "Emeka Nwosu", 12000.0, 0.0, 0.0, "pending", "5 Marina Rd, Lagos Island", 0, None, now),
    ]

    with db_session() as conn:
        conn.executescript(
            """
            DROP TABLE IF EXISTS refunds;
            DROP TABLE IF EXISTS payments;
            DROP TABLE IF EXISTS orders;
            """
        )
        init_schema(conn)
        conn.executemany(
            """
            INSERT INTO orders (
                id, customer_name, total_amount, paid_amount, refunded_amount,
                status, delivery_address, escalation_flag, escalation_reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_orders,
        )
        # Seed matching payment entries for pre-paid test orders so ledger reconciles cleanly
        conn.execute(
            """
            INSERT INTO payments (reference_id, order_id, amount, status, created_at)
            VALUES (?, ?, ?, 'completed', ?)
            """,
            ("SEED-PAY-103", "ORD-103", 15000.0, now),
        )
        conn.execute(
            """
            INSERT INTO payments (reference_id, order_id, amount, status, created_at)
            VALUES (?, ?, ?, 'completed', ?)
            """,
            ("SEED-PAY-104", "ORD-104", 30000.0, now),
        )

        rows = conn.execute("SELECT * FROM orders ORDER BY id").fetchall()
        return [dict(r) for r in rows]