# SafeAI Wallet API

A small wallet API built with Python, FastAPI and SQLite. Create accounts, deposit funds, transfer funds, and retrieve balances and transaction history. Request and response amounts are integers in paise. For example, ₹12.50 is `1250`.

## Setup and execution

Requires Python 3.11 or later. From the project directory, run:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn wallet.api:app
```

The API runs at `http://127.0.0.1:8000`. Interactive documentation is available at `http://127.0.0.1:8000/docs`. Startup initializes `wallet.sqlite3` in the working directory. Set `WALLET_DB_PATH` to use another file in an existing writable directory. To keep balances and history across restarts, reuse the same database file.

## API usage

| Method and path | Request | Success |
| --- | --- | --- |
| `POST /accounts` | Empty body | `201` with `account_id` and zero `balance_paise` |
| `POST /accounts/{account_id}/deposits` | `amount_paise` | `201` with `transaction_id` and updated `balance_paise` |
| `POST /transfers` | `source_account_id`, `destination_account_id`, `amount_paise` | `201` with `transaction_id` |
| `GET /accounts/{account_id}/balance` | | `200` with `account_id` and `balance_paise` |
| `GET /accounts/{account_id}/transactions` | Optional `after_id` and `limit` query parameters | `200` with matching entries in ascending ID order |

Create two accounts and set the variables to the account IDs returned by the requests.

```sh
BASE=http://127.0.0.1:8000
curl -s -X POST "$BASE/accounts"
curl -s -X POST "$BASE/accounts"
SOURCE=replace-with-first-account-id
DESTINATION=replace-with-second-account-id

curl -s -X POST "$BASE/accounts/$SOURCE/deposits" \
  -H 'Content-Type: application/json' -d '{"amount_paise":1250}'

curl -s -X POST "$BASE/transfers" -H 'Content-Type: application/json' \
  -d "{\"source_account_id\":\"$SOURCE\",\"destination_account_id\":\"$DESTINATION\",\"amount_paise\":500}"

curl -s "$BASE/accounts/$SOURCE/balance"
curl -s "$BASE/accounts/$DESTINATION/transactions"
```

The source balance is now `750` paise. Each history entry contains `id`, `amount_paise`, `source_account_id`, and `destination_account_id`. Deposits have a null source. History defaults to 50 entries and accepts a limit from 1 to 100. Pass the last returned `id` as `after_id` for the next page.

Invalid request data and self-transfers return `422`. A valid UUID for a missing account returns `404`. Insufficient funds and balances that would overflow SQLite's signed integer range return `409`. A database lock that outlasts the five-second wait returns `503`. Error bodies have a `detail` field. Each successful deposit or transfer request applies once per submission. Clients should check the balance or history before resubmitting after an ambiguous timeout.

## Design decisions

- **Integer paise.** The API accepts positive JSON integers up to SQLite's signed integer maximum. Conversion to and from rupees belongs at the client boundary.
- **Atomic writes.** The wallet store opens a fresh SQLite connection per operation. `BEGIN IMMEDIATE` serializes writers before the transfer checks either account. The conditional debit checks available funds, the credit checks the destination's remaining capacity, and history is recorded before commit. Any exception rolls back all changes. A database constraint also enforces nonnegative balances.
- **Transaction history.** A transfer records one entry shared by both accounts. Deposits and transfers update the balance and history in the same transaction.
- **Scope.** The API is intended for local assessment use. It has no authentication or request deduplication.

## Testing

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

The tests use temporary SQLite files and exercise the FastAPI endpoints. They cover successful transfers, malformed requests, missing accounts, insufficient funds, recipient overflow, rollback after a history write fails, concurrent spending, history pagination, and persistence after a fresh application startup.
