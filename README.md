# ops-eval-sandbox

Mini Merchant & Payment Ledger Sandbox with an independent SQLite state grader.

## Quick Start (Docker)

1. **Build and run the API container:**
   ```bash
   docker build -t ops-eval-sandbox .
   docker run -d --name ops-sandbox -p 8000:8000 ops-eval-sandbox