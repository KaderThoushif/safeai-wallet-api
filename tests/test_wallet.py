import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from wallet.api import create_app
from wallet.store import MAX_PAISE


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "wallet.sqlite3")) as test_client:
        yield test_client


def create_account(client):
    response = client.post("/accounts")
    assert response.status_code == 201
    account = response.json()
    assert account["balance_paise"] == 0
    assert balance(client, account["account_id"]) == 0
    return account["account_id"]


def balance(client, account):
    response = client.get(f"/accounts/{account}/balance")
    assert response.status_code == 200
    assert response.json()["account_id"] == account
    return response.json()["balance_paise"]


def deposit(client, account, amount):
    return client.post(f"/accounts/{account}/deposits", json={"amount_paise": amount})


def transfer(client, source, destination, amount):
    return client.post("/transfers", json={
        "source_account_id": source,
        "destination_account_id": destination,
        "amount_paise": amount,
    })


def history(client, account, **params):
    response = client.get(f"/accounts/{account}/transactions", params=params)
    assert response.status_code == 200
    return response.json()


def test_successful_transfer_and_history(client):
    source, destination = create_account(client), create_account(client)
    deposit_response = deposit(client, source, 1250)
    assert deposit_response.status_code == 201
    assert deposit_response.json()["balance_paise"] == 1250

    response = transfer(client, source, destination, 1250)
    assert response.status_code == 201
    assert (balance(client, source), balance(client, destination)) == (0, 1250)
    entry = {
        "id": response.json()["transaction_id"],
        "source_account_id": source,
        "destination_account_id": destination,
        "amount_paise": 1250,
    }
    assert history(client, destination) == [entry]
    first_page = history(client, source, limit=1)
    assert first_page == [{
        "id": deposit_response.json()["transaction_id"],
        "source_account_id": None,
        "destination_account_id": source,
        "amount_paise": 1250,
    }]
    assert history(client, source, after_id=first_page[0]["id"]) == [entry]
    assert history(client, create_account(client)) == []


@pytest.mark.parametrize("amount", [0, -1, 1.0, 1.5, "1", True, None, MAX_PAISE + 1])
def test_invalid_amounts_leave_balances_unchanged(client, amount):
    source, destination = create_account(client), create_account(client)
    assert deposit(client, source, 100).status_code == 201
    assert deposit(client, source, amount).status_code == 422
    assert transfer(client, source, destination, amount).status_code == 422
    assert (balance(client, source), balance(client, destination)) == (100, 0)
    assert len(history(client, source)) == 1


def test_rejected_transfers(client):
    source, destination = create_account(client), create_account(client)
    missing = str(uuid4())
    assert deposit(client, source, 100).status_code == 201

    insufficient = transfer(client, source, destination, 101)
    assert insufficient.status_code == 409
    assert insufficient.json() == {"detail": "Insufficient funds"}
    assert transfer(client, source, source, 50).status_code == 422
    assert transfer(client, source, missing, 50).status_code == 404
    assert transfer(client, missing, destination, 50).status_code == 404
    assert transfer(client, "bad-id", destination, 50).status_code == 422
    assert deposit(client, missing, 50).status_code == 404
    assert client.get(f"/accounts/{missing}/balance").status_code == 404
    assert client.get(f"/accounts/{missing}/transactions").status_code == 404

    assert (balance(client, source), balance(client, destination)) == (100, 0)
    assert len(history(client, source)) == 1
    assert history(client, destination) == []


def test_recipient_overflow_rolls_back_debit(client):
    source, destination = create_account(client), create_account(client)
    assert deposit(client, source, 50).status_code == 201
    assert deposit(client, destination, MAX_PAISE).status_code == 201

    assert deposit(client, destination, 1).status_code == 409
    response = transfer(client, source, destination, 1)
    assert response.status_code == 409
    assert response.json() == {"detail": "Balance would exceed the maximum"}
    assert (balance(client, source), balance(client, destination)) == (50, MAX_PAISE)
    assert len(history(client, source)) == len(history(client, destination)) == 1


def test_history_write_failure_rolls_back_both_balances(tmp_path):
    database = tmp_path / "wallet.sqlite3"
    with TestClient(create_app(database), raise_server_exceptions=False) as client:
        source, destination = create_account(client), create_account(client)
        assert deposit(client, source, 100).status_code == 201
        connection = sqlite3.connect(database)
        try:
            connection.execute("""
                CREATE TRIGGER reject_transfer BEFORE INSERT ON transactions
                WHEN NEW.source_account_id IS NOT NULL
                BEGIN SELECT RAISE(ABORT, 'test transaction insertion failure'); END
            """)
        finally:
            connection.close()

        assert transfer(client, source, destination, 75).status_code == 500
        assert (balance(client, source), balance(client, destination)) == (100, 0)
        assert len(history(client, source)) == 1
        assert history(client, destination) == []


def test_concurrent_transfers_cannot_overspend(client):
    source = create_account(client)
    destinations = [create_account(client), create_account(client)]
    assert deposit(client, source, 100).status_code == 201
    barrier = Barrier(2, timeout=5)

    def compete(destination):
        barrier.wait()
        return transfer(client, source, destination, 75).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(compete, destinations))

    assert sorted(statuses) == [201, 409]
    assert balance(client, source) == 25
    assert sorted(balance(client, account) for account in destinations) == [0, 75]
    assert len(history(client, source)) == 2


def test_persistence_across_app_restarts(tmp_path):
    database = tmp_path / "wallet.sqlite3"
    with TestClient(create_app(database)) as client:
        source, destination = create_account(client), create_account(client)
        assert deposit(client, source, 200).status_code == 201
        result = transfer(client, source, destination, 75)
        assert result.status_code == 201
        transaction_id = result.json()["transaction_id"]

    with TestClient(create_app(database)) as restarted:
        assert (balance(restarted, source), balance(restarted, destination)) == (125, 75)
        assert history(restarted, destination)[0]["id"] == transaction_id
        assert deposit(restarted, destination, 25).json()["balance_paise"] == 100
