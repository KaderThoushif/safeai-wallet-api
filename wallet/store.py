import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

MAX_PAISE = 2**63 - 1


class AccountNotFound(Exception):
    def __init__(self, account_id: str):
        self.account_id = account_id


class InsufficientFunds(Exception):
    pass


class BalanceLimitExceeded(Exception):
    pass


class WalletStore:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with closing(self.connect()) as connection, connection:
            connection.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY NOT NULL,
                    balance_paise INTEGER NOT NULL DEFAULT 0
                        CHECK (typeof(balance_paise) = 'integer' AND balance_paise >= 0)
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY,
                    amount_paise INTEGER NOT NULL
                        CHECK (typeof(amount_paise) = 'integer' AND amount_paise > 0),
                    source_account_id TEXT REFERENCES accounts(id),
                    destination_account_id TEXT NOT NULL REFERENCES accounts(id),
                    CHECK (source_account_id IS NULL
                        OR source_account_id != destination_account_id)
                );
                CREATE INDEX IF NOT EXISTS transactions_source
                    ON transactions (source_account_id, id);
                CREATE INDEX IF NOT EXISTS transactions_destination
                    ON transactions (destination_account_id, id);
                COMMIT;
            """)

    @contextmanager
    def write_transaction(self):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    @staticmethod
    def balance(connection: sqlite3.Connection, account_id: str) -> int:
        row = connection.execute(
            "SELECT balance_paise FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if row is None:
            raise AccountNotFound(account_id)
        return row["balance_paise"]

    @staticmethod
    def credit(connection: sqlite3.Connection, account_id: str, amount: int) -> None:
        updated = connection.execute(
            """
            UPDATE accounts SET balance_paise = balance_paise + ?
            WHERE id = ? AND balance_paise <= ?
            """,
            (amount, account_id, MAX_PAISE - amount),
        )
        if updated.rowcount == 0:
            raise BalanceLimitExceeded

    @staticmethod
    def record(
        connection: sqlite3.Connection, amount: int, source: str | None, destination: str
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO transactions (amount_paise, source_account_id, destination_account_id)
            VALUES (?, ?, ?)
            """,
            (amount, source, destination),
        )
        return cursor.lastrowid

    def create_account(self) -> str:
        account_id = str(uuid4())
        with self.write_transaction() as connection:
            connection.execute("INSERT INTO accounts (id) VALUES (?)", (account_id,))
        return account_id

    def get_balance(self, account_id: str) -> int:
        with closing(self.connect()) as connection:
            return self.balance(connection, account_id)

    def deposit(self, account_id: str, amount: int) -> tuple[int, int]:
        with self.write_transaction() as connection:
            self.balance(connection, account_id)
            self.credit(connection, account_id, amount)
            transaction_id = self.record(connection, amount, None, account_id)
            return transaction_id, self.balance(connection, account_id)

    def transfer(self, source: str, destination: str, amount: int) -> int:
        with self.write_transaction() as connection:
            self.balance(connection, source)
            self.balance(connection, destination)
            debit = connection.execute(
                """
                UPDATE accounts SET balance_paise = balance_paise - ?
                WHERE id = ? AND balance_paise >= ?
                """,
                (amount, source, amount),
            )
            if debit.rowcount == 0:
                raise InsufficientFunds
            self.credit(connection, destination, amount)
            return self.record(connection, amount, source, destination)

    def history(self, account_id: str, after_id: int, limit: int) -> list[dict]:
        with closing(self.connect()) as connection:
            self.balance(connection, account_id)
            rows = connection.execute(
                """
                SELECT id, amount_paise, source_account_id, destination_account_id
                FROM transactions
                WHERE id > ? AND (source_account_id = ? OR destination_account_id = ?)
                ORDER BY id LIMIT ?
                """,
                (after_id, account_id, account_id, limit),
            )
            return [dict(row) for row in rows]
