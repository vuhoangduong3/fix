"""Regression & exploit tests for DR - Findings!R22:
1. Public/authenticated endpoints must reject NUL byte (\\x00) with HTTP 400 (never HTTP 500 psycopg DataError).
2. users.address must be bounded (<= 500 chars) on register, PATCH /api/users/me, and DB CHECK constraint.
"""
import psycopg
import pytest


def _register_and_login(client, email="safe@example.com"):
    reg = client.post(
        "/api/auth/register",
        json={
            "fullName": "Nguyen Van An",
            "email": email,
            "password": "password123",
            "address": "Hai Ba Trung, Ha Noi",
        },
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "password123"},
    )
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_public_posts_search_nul_byte_returns_400_not_500(client):
    res = client.get("/api/posts?q=ao%00khoac")
    assert res.status_code == 400, f"Expected 400, got {res.status_code}: {res.text}"
    body = res.json()
    assert "errors" in body and "q" in body["errors"]


def test_patch_profile_nul_byte_returns_400_not_500(client):
    headers = _register_and_login(client, "nul_profile@example.com")
    res = client.patch(
        "/api/users/me",
        headers=headers,
        json={"address": "Ha Noi\x00Cau Giay"},
    )
    assert res.status_code == 400, f"Expected 400, got {res.status_code}: {res.text}"
    body = res.json()
    assert "errors" in body and "address" in body["errors"]


def test_address_max_length_500_enforced_in_api_and_db(client, db):
    # 501 chars on register -> 400
    too_long = "A" * 501
    res_reg = client.post(
        "/api/auth/register",
        json={
            "fullName": "Nguyen Van Binh",
            "email": "long_reg@example.com",
            "password": "password123",
            "address": too_long,
        },
    )
    assert res_reg.status_code == 400, f"Expected 400 on register, got {res_reg.status_code}: {res_reg.text}"
    assert "address" in res_reg.json().get("errors", {})

    # Valid 500 chars on PATCH /api/users/me -> 200
    exact_500 = "B" * 500
    headers = _register_and_login(client, "exact_500@example.com")
    res_ok = client.patch("/api/users/me", headers=headers, json={"address": exact_500})
    assert res_ok.status_code == 200, res_ok.text
    assert res_ok.json()["user"]["address"] == exact_500

    # 501 chars on PATCH /api/users/me -> 400
    res_patch = client.patch("/api/users/me", headers=headers, json={"address": too_long})
    assert res_patch.status_code == 400, f"Expected 400 on PATCH, got {res_patch.status_code}: {res_patch.text}"
    assert "address" in res_patch.json().get("errors", {})

    # DB constraint directly rejects >500 chars even on raw SQL UPDATE
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "UPDATE users SET address = %s WHERE email = %s",
            (too_long, "exact_500@example.com"),
        )
    db.rollback()
