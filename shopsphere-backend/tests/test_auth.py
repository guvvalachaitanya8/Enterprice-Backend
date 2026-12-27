"""Comprehensive tests for authentication, JWT rotation, reuse detection, and RBAC."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.refresh_token import RefreshToken
from app.models.user import UserRole
from app.services.token_service import TokenService, TokenType
from tests.conftest import seed_user

STRONG_PASSWORD = "ShopSphere!2026"


async def _register_and_login(
    client: AsyncClient,
    *,
    full_name: str = "Alice Customer",
    email: str = "alice@example.com",
    password: str = STRONG_PASSWORD,
) -> tuple[dict, dict]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"full_name": full_name, "email": email, "password": password},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return reg.json(), login.json()


async def test_register_customer_success_and_normalizes_email(
    client: AsyncClient,
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "  Alice   Shopper ",
            "email": "Alice.Shopper@EXAMPLE.COM",
            "password": STRONG_PASSWORD,
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["full_name"] == "Alice Shopper"
    assert body["email"] == "alice.shopper@example.com"
    assert body["role"] == "CUSTOMER"
    assert body["is_active"] is True
    assert body["is_verified"] is False
    assert "hashed_password" not in body
    assert "password" not in body
    uuid.UUID(body["id"])


async def test_register_rejects_role_escalation_field(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Mallory Attacker",
            "email": "mallory@example.com",
            "password": STRONG_PASSWORD,
            "role": "ADMIN",
        },
    )
    assert response.status_code == 422


async def test_register_duplicate_email_case_insensitive(client: AsyncClient) -> None:
    first = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Bob One",
            "email": "bob@example.com",
            "password": STRONG_PASSWORD,
        },
    )
    second = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Bob Two",
            "email": "BOB@EXAMPLE.COM",
            "password": STRONG_PASSWORD,
        },
    )

    assert first.status_code == 201
    assert second.status_code == 409


@pytest.mark.parametrize(
    "bad_email",
    ["not-an-email", "missing-domain@", "@example.com", ""],
)
async def test_register_invalid_email(client: AsyncClient, bad_email: str) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Invalid Email",
            "email": bad_email,
            "password": STRONG_PASSWORD,
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "weak_password",
    [
        "short1!",
        "alllowercase1!",
        "ALLUPPERCASE1!",
        "NoDigitsHere!",
        "NoSpecialChar123",
    ],
)
async def test_register_weak_password(
    client: AsyncClient,
    weak_password: str,
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Weak Pass",
            "email": "weak@example.com",
            "password": weak_password,
        },
    )
    assert response.status_code == 422


async def test_login_success_and_does_not_persist_raw_refresh_token(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    user_data, tokens = await _register_and_login(client)

    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 15 * 60

    access_payload = token_service.decode_token(
        tokens["access_token"],
        expected_type=TokenType.ACCESS,
    )
    refresh_payload = token_service.decode_token(
        tokens["refresh_token"],
        expected_type=TokenType.REFRESH,
    )
    assert str(access_payload.sub) == user_data["id"]
    assert str(refresh_payload.sub) == user_data["id"]
    assert access_payload.jti != refresh_payload.jti

    stored = (await db_session.execute(select(RefreshToken))).scalars().all()
    assert len(stored) == 1
    assert stored[0].jti == refresh_payload.jti
    assert tokens["refresh_token"] not in repr(stored[0].__dict__)


async def test_login_incorrect_password_and_unknown_email_return_generic_error(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Carol User",
            "email": "carol@example.com",
            "password": STRONG_PASSWORD,
        },
    )

    wrong_pw = await client.post(
        "/api/v1/auth/login",
        json={"email": "carol@example.com", "password": "WrongPassword!1"},
    )
    unknown = await client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!1"},
    )

    assert wrong_pw.status_code == 401
    assert unknown.status_code == 401
    assert wrong_pw.json() == unknown.json()


async def test_access_token_validation_and_rejects_wrong_token_type(
    client: AsyncClient,
) -> None:
    user_data, tokens = await _register_and_login(client)

    me_response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    users_me_response = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    wrong_type = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    missing_token = await client.get("/api/v1/auth/me")

    assert me_response.status_code == 200
    assert me_response.json()["id"] == user_data["id"]
    assert "hashed_password" not in me_response.json()
    assert users_me_response.status_code == 200
    assert users_me_response.json()["email"] == user_data["email"]
    assert wrong_type.status_code == 401
    assert missing_token.status_code == 401


async def test_expired_access_token_rejected(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    user_data, _ = await _register_and_login(client)
    now = datetime.now(UTC) - timedelta(hours=1)
    assert test_settings.jwt_secret_key is not None
    expired = jwt.encode(
        {
            "sub": user_data["id"],
            "type": "access",
            "iat": now - timedelta(minutes=15),
            "exp": now,
            "jti": uuid.uuid4().hex,
        },
        test_settings.jwt_secret_key.get_secret_value(),
        algorithm=test_settings.jwt_algorithm,
    )

    response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401


async def test_invalid_signature_access_token_rejected(client: AsyncClient) -> None:
    user_data, _ = await _register_and_login(client)
    now = datetime.now(UTC)
    forged = jwt.encode(
        {
            "sub": user_data["id"],
            "type": "access",
            "iat": now,
            "exp": now + timedelta(minutes=15),
            "jti": uuid.uuid4().hex,
        },
        "a-completely-different-secret-key-that-is-long-enough",
        algorithm="HS256",
    )

    response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert response.status_code == 401


async def test_refresh_token_rotation_and_reuse_detection(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    _, initial_tokens = await _register_and_login(client)
    old_refresh = initial_tokens["refresh_token"]
    old_jti = token_service.decode_token(
        old_refresh,
        expected_type=TokenType.REFRESH,
    ).jti

    rotated_resp = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": old_refresh},
    )
    assert rotated_resp.status_code == 200
    rotated_tokens = rotated_resp.json()
    new_refresh = rotated_tokens["refresh_token"]
    assert new_refresh != old_refresh

    new_jti = token_service.decode_token(
        new_refresh,
        expected_type=TokenType.REFRESH,
    ).jti

    old_record = (
        await db_session.execute(
            select(RefreshToken).where(RefreshToken.jti == old_jti)
        )
    ).scalar_one()
    assert old_record.revoked_at is not None
    assert old_record.replaced_by_jti == new_jti

    # Replay the already-rotated refresh token -> must fail AND revoke family.
    replay_resp = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": old_refresh},
    )
    assert replay_resp.status_code == 401

    # Even the legitimately rotated child token must now be revoked.
    child_after_reuse = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": new_refresh},
    )
    assert child_after_reuse.status_code == 401

    await db_session.refresh(old_record)
    new_record = (
        await db_session.execute(
            select(RefreshToken).where(RefreshToken.jti == new_jti)
        )
    ).scalar_one()
    assert new_record.revoked_at is not None


async def test_logout_revokes_refresh_token_idempotently(
    client: AsyncClient,
) -> None:
    _, tokens = await _register_and_login(client)

    first_logout = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": tokens["refresh_token"]},
    )
    second_logout = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": tokens["refresh_token"]},
    )
    refresh_after_logout = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )

    assert first_logout.status_code == 200
    assert second_logout.status_code == 200
    assert refresh_after_logout.status_code == 401


async def test_rbac_role_access_matrix(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await seed_user(
        db_session,
        full_name="Dana Customer",
        email="customer@example.com",
        password=STRONG_PASSWORD,
        role=UserRole.CUSTOMER,
    )
    await seed_user(
        db_session,
        full_name="Evan Manager",
        email="manager@example.com",
        password=STRONG_PASSWORD,
        role=UserRole.MANAGER,
    )
    await seed_user(
        db_session,
        full_name="Fiona Admin",
        email="admin@example.com",
        password=STRONG_PASSWORD,
        role=UserRole.ADMIN,
    )

    async def _token_for(email: str) -> str:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": STRONG_PASSWORD},
        )
        assert resp.status_code == 200
        return resp.json()["access_token"]

    customer_token = await _token_for("customer@example.com")
    manager_token = await _token_for("manager@example.com")
    admin_token = await _token_for("admin@example.com")

    customer_headers = {"Authorization": f"Bearer {customer_token}"}
    manager_headers = {"Authorization": f"Bearer {manager_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # CUSTOMER
    resp = await client.get("/api/v1/users/me", headers=customer_headers)
    assert resp.status_code == 200
    resp = await client.get("/api/v1/management/dashboard", headers=customer_headers)
    assert resp.status_code == 403
    resp = await client.get("/api/v1/admin/dashboard", headers=customer_headers)
    assert resp.status_code == 403

    # MANAGER
    resp = await client.get("/api/v1/users/me", headers=manager_headers)
    assert resp.status_code == 200
    mgmt_resp = await client.get(
        "/api/v1/management/dashboard",
        headers=manager_headers,
    )
    assert mgmt_resp.status_code == 200
    assert mgmt_resp.json()["role"] == "MANAGER"
    resp = await client.get("/api/v1/admin/dashboard", headers=manager_headers)
    assert resp.status_code == 403

    # ADMIN
    resp = await client.get("/api/v1/users/me", headers=admin_headers)
    assert resp.status_code == 200
    resp = await client.get("/api/v1/management/dashboard", headers=admin_headers)
    assert resp.status_code == 200
    admin_resp = await client.get("/api/v1/admin/dashboard", headers=admin_headers)
    assert admin_resp.status_code == 200
    assert admin_resp.json()["role"] == "ADMIN"


async def test_inactive_user_cannot_authenticate_or_use_tokens(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    inactive_user = await seed_user(
        db_session,
        full_name="Inactive User",
        email="inactive@example.com",
        password=STRONG_PASSWORD,
        role=UserRole.CUSTOMER,
        is_active=False,
    )
    inactive_user_id = inactive_user.id

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@example.com", "password": STRONG_PASSWORD},
    )
    assert login_resp.status_code == 401

    # Simulate an access token issued prior to account deactivation.
    stale_access = token_service.create_access_token(inactive_user_id).token
    me_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {stale_access}"},
    )
    assert me_resp.status_code == 403


async def test_openapi_documents_bearer_scheme_and_auth_routes(
    client: AsyncClient,
) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()

    assert "HTTPBearer" in spec["components"]["securitySchemes"]
    expected_paths = {
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
        "/api/v1/users/me",
        "/api/v1/admin/dashboard",
        "/api/v1/management/dashboard",
    }
    assert expected_paths.issubset(spec["paths"].keys())
