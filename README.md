# SmartStock SAP – Intelligent Inventory Optimization

A college-level inventory planning prototype built around SAP Materials Management (MM) concepts. It runs locally with React, FastAPI, SQLite and Pandas. **It does not connect to a live SAP system.** The included inventory and sales are demonstration data.

## Architecture

```text
React + Vite (localhost:5173)
       │ JSON REST /api
FastAPI (localhost:8000) ── SQLAlchemy ── SQLite (backend/smartstock.db)
       │
Pandas trailing-average demand calculation
```

The frontend has dashboard, inventory, demand forecast, replenishment, stock control, suppliers, reports and SAP alignment views. FastAPI owns validation and business logic; SQLite stores material, supplier, sales, purchasing and stock-movement records. The database and sample dataset are initialized automatically on first API startup.

## Run locally

Prerequisites: Python 3.10+ and Node.js 18+.

1. In a terminal, start the backend:

   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   uvicorn app.main:app --reload
   ```

   API documentation is available at `http://localhost:8000/docs`.

2. In another terminal, start the frontend:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

3. Open `http://localhost:5173`. The UI will report an API connection error if the backend is not running.

The SQLite file is created as `backend/smartstock.db`. To reset the demo, stop the backend, delete that generated database file, and start the API again; it will seed fresh sample data. Do not delete a database that contains work you want to keep.

## Features

- Inventory dashboard with active materials, stock valuation, low stock, out of stock and pending PR KPIs.
- Searchable/filterable material list with add, edit and delete actions and input validation.
- Supplier directory and supplier creation, including lead time.
- Demand forecast from 90 days of sample sales, with daily average, estimated demand over lead time, safety stock and reorder point.
- Replenishment proposals that can be converted into local purchase requisitions; PR statuses can be updated and a Received status adds the requested quantity to on-hand stock.
- Reports for 30-day movement, material demand, stock value and recorded PR cost; browser print-to-PDF is available from Reports.
- Inventory assistant with SQLite-persisted chat sessions. It uses the OpenAI Responses API when configured and a clearly labeled local inventory-answer mode otherwise.
- Low-stock and out-of-stock status badges on relevant pages.

## Planning formulas

For product `p`, let `qᵢ` be the recorded quantity sold on each day in the trailing 90-day sample and `L` be its supplier lead time in days:

1. **Average daily demand** = sum of recorded sales quantities in the trailing 90 days ÷ number of recorded sales days (up to 90).
2. **Lead-time demand** = average daily demand × lead time days.
3. **Safety stock** = max(1, round(average daily demand × 3 days)). This prototype uses a fixed three-day buffer for teaching clarity.
4. **Reorder point** = round(lead-time demand + safety stock). A material is flagged when on-hand stock is at or below the greater of its configured minimum stock and the calculated reorder point.
5. **Suggested quantity** = max(0, min(maximum stock, reorder point − current stock)). This recommends enough to restore lead-time coverage plus the safety buffer, capped at the material's maximum stock setting.
6. **Estimated PR cost** = requested quantity × material unit price. It is an estimate, not a vendor quote.

The supplied 90-day series is generated deterministically at initialization. This is a beginner-friendly baseline, not a statistical time-series model; it does not model seasonality, promotions, uncertainty, or changing lead times.

## SAP MM alignment and future integration

| Prototype | SAP MM concept |
|---|---|
| Product record and material ID | Material master data (for example, material create/change concepts) |
| Current stock and receipts | Inventory management and goods movements |
| Demand, lead time and reorder point | Reorder planning / MRP concepts |
| Local requisition and status | Purchase requisition and purchasing approval flow |
| Supplier and lead time | Supplier/business partner and purchasing master data |

For a future integration, a backend-only SAP adapter could use SAP S/4HANA APIs exposed by the target system or SAP BTP destinations, subject to tenant API availability, authorization, organization data and approval. The adapter should map plant, storage location, base unit of measure, purchasing organization/group, supplier/business partner and release workflow. Store credentials in a server-side secret store, use a development tenant first, and keep the SQLite demo mode available. No SAP credentials, APIs or connection are configured in this project.

## API overview

- `GET /api/health`, `GET /api/dashboard`
- `GET/POST /api/products`, `PUT/DELETE /api/products/{id}`
- `GET/POST /api/suppliers`
- `GET /api/forecast`, `GET /api/reports`
- `GET/POST /api/requisitions`, `PATCH /api/requisitions/{id}`
- `GET /api/chat/status` (reports whether hosted AI is configured)
- `GET/POST /api/chat/sessions`, `GET /api/chat/sessions/{id}/messages`, `POST /api/chat/sessions/{id}/messages`, `DELETE /api/chat/sessions/{id}`

Chat messages accept JSON `{ "content": "..." }` with a 1–2,000 character limit. Sessions and message history are persisted in the same local SQLite database as inventory.

## Inventory chatbot setup

The chatbot is usable in **Local mode** without credentials and can answer common questions using current SQLite inventory, supplier, forecast and replenishment data. To enable generated AI answers, copy `backend/.env.example` to `backend/.env`, add an OpenAI API key, and restart FastAPI. The key stays on the backend; the chat endpoint sends the user's message and the current demo inventory context to the OpenAI Responses API. `OPENAI_MODEL` can select another model available to the configured API project. Do not commit `.env` or place the key in frontend code.

## Verification checklist

Use this demo checklist after starting both servers. The backend automated tests and frontend production build have also been run; see the Tests section below.

1. Start both servers and confirm the dashboard loads seeded materials and non-zero stock value.
2. Search for `IT-5002`, filter a category, then clear the filters.
3. Add a material with valid values; verify it appears in the list and dashboard count. Try duplicate material ID and maximum below minimum; expect validation errors.
4. Edit the added material and verify changes persist after refresh. Delete a material without requisition history; verify it disappears.
5. Open Demand Forecast and verify each material shows average/day, lead-time demand, safety stock, reorder point and 30-day forecast.
6. Create a requisition from a recommendation; verify the local PR, supplier, estimated cost and Pending status.
7. Update a PR to Approved and Received; verify the status changes and on-hand stock increases on receipt.
8. Open Reports and verify 30-day movement, demand and stock value are populated; use Export report to print/save.
9. Stop the API and refresh the web app; verify a readable connection error appears.

## Known limitations

This is a local teaching prototype. There is no authentication, role-based approval, supplier quote integration or live SAP connection. SQLite serializes local writes and the WebSocket broadcaster is in-process; this setup is for a single backend process, not a multi-instance production deployment. Sample sales are illustrative, not real business history. Local PO/PR receipt updates the demo database; it is not an SAP goods receipt transaction.

## Live inventory and order-control enhancement

The prototype models three warehouse locations (`WH-NORTH`, `WH-CENTRAL`, `WH-SOUTH`) and keeps stock by product and location. On first startup, existing aggregate product stock is placed in Central Warehouse without changing demo totals. The React Stock Control page is backed by FastAPI routes and refreshes on backend WebSocket events.

### Inventory rules and formulas

- Physical stock is counted at each location. Reserved stock is promised to active orders or pending transfers. Available stock = physical stock − reserved stock.
- Inventory position = available stock + open/delayed incoming purchase order quantity. Received and cancelled POs are excluded.
- Average daily demand is the mean of recorded daily sales quantities in the trailing 90-day window. Safety stock = max(1, round(average daily demand × 3 days)). Reorder point = round(average daily demand × supplier lead time + safety stock).
- When inventory position reaches the reorder point, suggested quantity = max(0, min(max stock, 30-day demand + safety stock) − inventory position). Buyers review this estimate before creating a purchase requisition.
- Order reservations use a conditional SQL update to prevent two concurrent requests promising the same available units. Clients submit an `idempotency_key`; retrying the same key and order returns its original record. Reusing it for different order data returns HTTP 409. Unfulfilled reservations expire after 15 minutes and are released when an order or order-list request performs expiry cleanup.
- Only `Reserved → Confirmed → Fulfilled` issues physical stock. Cancelling a Reserved or Confirmed order releases its reservation. Rejected orders remain available for review.
- A transfer reserves source availability. Receiving it deducts source physical stock and adds the same quantity at the destination; total physical stock stays constant.

### Added API endpoints

All JSON routes use the `/api` prefix:

| Method and route | Purpose |
| --- | --- |
| `GET /locations` | List warehouse/storage locations |
| `GET /locations/{location_id}/inventory` | Physical, reserved, and available stock by location |
| `GET /orders`, `POST /orders`, `PATCH /orders/{id}` | Order reservations, idempotent retries, confirmation, cancellation and fulfillment |
| `GET /stock-movements` | Reservation, goods issue/receipt and transfer audit events |
| `GET /purchase-orders`, `POST /purchase-orders`, `PATCH /purchase-orders/{id}` | Track incoming quantities, delay/cancel POs and post local goods receipts |
| `GET /transfers`, `POST /transfers`, `PATCH /transfers/{id}` | Request, receive or cancel location transfers |
| `GET /alerts` | Derived low/out-of-stock and rejected-reservation alerts |
| `WS /ws/inventory` | Local live-update event stream (`inventory.changed`) |

For example, call `POST /api/orders` with `{"product_id": 1, "quantity": 2, "idempotency_key": "order-unique-001", "location_id": 1}`. The preferred location is attempted first, then other locations. FastAPI docs are at `http://127.0.0.1:8000/docs` when running.

### SAP MM alignment and integration boundary

Location balances and movements model plant/storage-location inventory and goods movements. Order reservations model an availability promise. Incoming POs and receipt model purchasing and goods receipt. These are training records in SQLite only: a successful local reservation does not reserve SAP ATP or post an SAP movement. The app continues to report `sap_connected: false` and must not be used as an operational SAP interface.

For a future SAP-enabled environment, keep React calling this backend and add a server-side SAP adapter/service layer. Configure an approved SAP BTP destination and OAuth flow in a sandbox, then use the target S/4HANA tenant's released material, stock, supplier, purchase requisition, purchase order and goods-movement APIs. Confirm each API and scope against that tenant. Before treating an order reservation as committed, obtain SAP-authoritative availability (ATP or the tenant's supported inventory API) and an SAP-backed concurrency/commit mechanism. Use SAP as the system of record and retain correlation/idempotency keys for retries. Keep credentials out of React and do not silently fall back to local SQLite for production writes. This project has no SAP system, credentials, BTP destination or external integration configured.

### Tests

Run from `backend/` with `python -m unittest discover -s tests -v`. Tests use a temporary isolated SQLite database and cover planning formulas plus thirteen inventory workflows: location balances, reservation success, duplicate retry, idempotency conflict, insufficient-stock rejection, concurrent reservations without overselling, confirm/fulfill with stock invariants, cancellation release, reservation expiry, transfer receipt, incoming PO receipt, idempotent requisition receipt, and movement/alert visibility. The frontend has no unit-test script; run `npm run build` to verify its production bundle.

## GitHub preparation and CI

GitHub Actions runs the backend test suite and frontend production build on pushes and pull requests (`.github/workflows/ci.yml`). Before committing, check that `.env`, the SQLite demo database, server logs, virtual environments and `node_modules` are excluded by `.gitignore`. Create an empty repository in your GitHub account, then from this project folder use:

```powershell
git init
git add .
git commit -m "Complete SmartStock SAP inventory prototype"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/YOUR-REPOSITORY.git
git push -u origin main
```

Pushing source code to GitHub does not host the FastAPI service or make the app publicly accessible. A live hosted version needs a separately configured frontend and backend host, a reachable database, CORS settings and environment variables. No GitHub remote or hosting provider is configured in this workspace.
