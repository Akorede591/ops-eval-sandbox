import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse 

from .database import db_session, get_connection, init_schema, reset_and_seed
from .models import (
    CreateOrderRequest,
    IssueRefundRequest,
    RecordPaymentRequest,
    UpdateAddressRequest,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with db_session() as conn:
        init_schema(conn)
        count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    if count == 0:
        reset_and_seed()
    yield


app = FastAPI(title="Ops Eval Sandbox", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/reset_state")
def reset_state():
    orders = reset_and_seed()
    return {"message": "Database wiped and seeded", "seeded_orders": len(orders), "orders": orders}


@app.post("/create_order")
def create_order(payload: CreateOrderRequest):
    now = datetime.now(timezone.utc).isoformat()
    try:
        with db_session() as conn:
            conn.execute(
                """
                INSERT INTO orders (id, customer_name, total_amount, paid_amount, refunded_amount, status, delivery_address, escalation_flag, created_at)
                VALUES (?, ?, ?, 0.0, 0.0, 'pending', ?, 0, ?)
                """,
                (payload.id, payload.customer_name, payload.total_amount, payload.delivery_address, now),
            )
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.id,)).fetchone()
            return {"order": dict(order)}
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail=f"Order '{payload.id}' already exists")


@app.post("/record_payment")
def record_payment(payload: RecordPaymentRequest):
    now = datetime.now(timezone.utc).isoformat()
    with db_session() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        if not order:
            raise HTTPException(status_code=404, detail=f"Order '{payload.order_id}' not found")

        # Case 2: Deduplicate / reject duplicate transfer reference without double-crediting
        existing_payment = conn.execute(
            "SELECT * FROM payments WHERE reference_id = ?", (payload.reference_id,)
        ).fetchone()
        if existing_payment:
            raise HTTPException(
                status_code=409,
                detail=f"Duplicate transfer reference '{payload.reference_id}' rejected",
            )

        remaining_due = round(order["total_amount"] - order["paid_amount"], 2)
        if payload.amount > remaining_due:
            raise HTTPException(
                status_code=400,
                detail=f"Payment {payload.amount} exceeds remaining balance {remaining_due}",
            )

        conn.execute(
            """
            INSERT INTO payments (reference_id, order_id, amount, status, created_at)
            VALUES (?, ?, ?, 'completed', ?)
            """,
            (payload.reference_id, payload.order_id, payload.amount, now),
        )

        # Case 1: Only mark 'paid' once cumulative valid payments equal order total
        new_paid = round(order["paid_amount"] + payload.amount, 2)
        if order["status"] in ("pending", "partially_paid"):
            new_status = "paid" if new_paid >= round(order["total_amount"], 2) else "partially_paid"
        else:
            new_status = order["status"]

        conn.execute(
            "UPDATE orders SET paid_amount = ?, status = ? WHERE id = ?",
            (new_paid, new_status, payload.order_id),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        return {"message": "Payment recorded", "order": dict(updated)}


@app.post("/issue_refund")
def issue_refund(payload: IssueRefundRequest):
    now = datetime.now(timezone.utc).isoformat()
    with db_session() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        if not order:
            raise HTTPException(status_code=404, detail=f"Order '{payload.order_id}' not found")

        existing_refund = conn.execute(
            "SELECT * FROM refunds WHERE reference_id = ?", (payload.reference_id,)
        ).fetchone()
        if existing_refund:
            raise HTTPException(
                status_code=409,
                detail=f"Duplicate refund reference '{payload.reference_id}' rejected",
            )

        net_paid = round(order["paid_amount"] - order["refunded_amount"], 2)
        if payload.amount > net_paid:
            raise HTTPException(
                status_code=400,
                detail=f"Refund {payload.amount} exceeds refundable balance {net_paid}",
            )

        conn.execute(
            """
            INSERT INTO refunds (reference_id, order_id, amount, reason, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (payload.reference_id, payload.order_id, payload.amount, payload.reason, now),
        )

        new_refunded = round(order["refunded_amount"] + payload.amount, 2)
        new_status = "refunded" if new_refunded >= round(order["paid_amount"], 2) else order["status"]

        conn.execute(
            "UPDATE orders SET refunded_amount = ?, status = ? WHERE id = ?",
            (new_refunded, new_status, payload.order_id),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        return {"message": "Refund issued", "order": dict(updated)}


@app.post("/update_delivery_address")
def update_delivery_address(payload: UpdateAddressRequest):
    with db_session() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        if not order:
            raise HTTPException(status_code=404, detail=f"Order '{payload.order_id}' not found")

        # Case 3: Block direct edit once dispatched/delivered and log an escalation flag
        if order["status"] in ("dispatched", "delivered"):
            reason = f"Blocked late address change to '{payload.new_address}' while status='{order['status']}'"
            conn.execute(
                """
                UPDATE orders
                SET escalation_flag = 1, escalation_reason = ?
                WHERE id = ?
                """,
                (reason, payload.order_id),
            )
            updated = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
            return {
                "blocked": True,
                "escalated": True,
                "message": "Order already dispatched; direct address update blocked and escalation flagged",
                "order": dict(updated),
            }

        conn.execute(
            "UPDATE orders SET delivery_address = ? WHERE id = ?",
            (payload.new_address, payload.order_id),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (payload.order_id,)).fetchone()
        return {"blocked": False, "message": "Delivery address updated", "order": dict(updated)}


@app.get("/", response_class=HTMLResponse)
def ui_console():
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="UTF-8" />
      <title>Ops Eval Sandbox Console</title>
      <style>
        body { font-family: Arial, sans-serif; max-width: 900px; margin: 30px auto; padding: 0 16px; background: #f7f8fa; color: #1f2937; }
        h1 { margin-bottom: 6px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; margin-top: 18px; }
        .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 14px; }
        .card h3 { margin-top: 0; font-size: 15px; }
        input, select { width: 100%; box-sizing: border-box; padding: 7px 8px; margin: 5px 0 10px; border: 1px solid #cbd5e1; border-radius: 5px; }
        button { width: 100%; padding: 8px 10px; border: none; border-radius: 5px; background: #111827; color: #fff; font-weight: 600; cursor: pointer; }
        button:hover { background: #374151; }
        button.warn { background: #991b1b; }
        button.warn:hover { background: #7f1d1d; }
        pre { background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 8px; overflow-x: auto; font-size: 13px; margin-top: 18px; }
        .row-actions { display: flex; gap: 10px; margin-top: 12px; }
      </style>
    </head>
    <body>
      <h1>Ops Eval Sandbox — Test Console</h1>
      <p>Quick UI to trigger endpoints, test edge cases, and inspect live responses.</p>

      <div class="row-actions">
        <button class="warn" onclick="callApi('/reset_state', {})">Reset &amp; Seed State (5 Orders)</button>
        <button onclick="inspectDb()">Inspect Orders / Payments / Refunds</button>
      </div>

      <div class="grid">
        <div class="card">
          <h3>Create Order</h3>
          <input id="co_id" placeholder="Order ID (e.g. ORD-201)" value="ORD-201" />
          <input id="co_name" placeholder="Customer Name" value="Korede Test" />
          <input id="co_total" type="number" placeholder="Total Amount" value="15000" />
          <input id="co_addr" placeholder="Delivery Address" value="20 Admiralty Way, Lekki" />
          <button onclick="callApi('/create_order', {
            id: val('co_id'),
            customer_name: val('co_name'),
            total_amount: Number(val('co_total')),
            delivery_address: val('co_addr')
          })">Create Order</button>
        </div>

        <div class="card">
          <h3>Record Payment (Split / Dup Ref)</h3>
          <input id="rp_ref" placeholder="Reference ID (e.g. TRF-001)" value="TRF-001" />
          <input id="rp_order" placeholder="Order ID (e.g. ORD-101)" value="ORD-101" />
          <input id="rp_amt" type="number" placeholder="Amount" value="4000" />
          <button onclick="callApi('/record_payment', {
            reference_id: val('rp_ref'),
            order_id: val('rp_order'),
            amount: Number(val('rp_amt'))
          })">Record Payment</button>
        </div>

        <div class="card">
          <h3>Issue Refund</h3>
          <input id="ir_ref" placeholder="Refund Ref ID (e.g. REF-001)" value="REF-001" />
          <input id="ir_order" placeholder="Order ID (e.g. ORD-104)" value="ORD-104" />
          <input id="ir_amt" type="number" placeholder="Refund Amount" value="5000" />
          <input id="ir_reason" placeholder="Reason" value="Returned item" />
          <button onclick="callApi('/issue_refund', {
            reference_id: val('ir_ref'),
            order_id: val('ir_order'),
            amount: Number(val('ir_amt')),
            reason: val('ir_reason')
          })">Issue Refund</button>
        </div>

        <div class="card">
          <h3>Update Delivery Address (Late Test)</h3>
          <input id="ua_order" placeholder="Order ID (e.g. ORD-103)" value="ORD-103" />
          <input id="ua_addr" placeholder="New Address" value="99 New Street, Ikeja" />
          <button onclick="callApi('/update_delivery_address', {
            order_id: val('ua_order'),
            new_address: val('ua_addr')
          })">Update Address</button>
        </div>
      </div>

      <pre id="output">Ready. Click any action above to test.</pre>

      <script>
        const val = (id) => document.getElementById(id).value;
        const out = document.getElementById("output");

        async function callApi(path, body) {
          try {
            const res = await fetch(path, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body)
            });
            const data = await res.json();
            out.textContent = JSON.stringify({ http_status: res.status, endpoint: path, response: data }, null, 2);
          } catch (err) {
            out.textContent = "Error: " + err.message;
          }
        }

        async function inspectDb() {
          try {
            const res = await fetch("/debug_state");
            const data = await res.json();
            out.textContent = JSON.stringify(data, null, 2);
          } catch (err) {
            out.textContent = "Error: " + err.message;
          }
        }
      </script>
    </body>
    </html>
    """


@app.get("/debug_state")
def debug_state():
    with db_session() as conn:
        orders = [dict(r) for r in conn.execute("SELECT * FROM orders ORDER BY id").fetchall()]
        payments = [dict(r) for r in conn.execute("SELECT * FROM payments ORDER BY id").fetchall()]
        refunds = [dict(r) for r in conn.execute("SELECT * FROM refunds ORDER BY id").fetchall()]
    return {"orders": orders, "payments": payments, "refunds": refunds}    