"""Login, sessions and passwords (section 3.1, NFR-05, NFR-06)."""

import re
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app import clock
from app.models import Branch, Category, Organisation, OutboxMessage, User, UserRole, UserSession, Zone
from tests.helpers import PASSWORD, add_person, log_in, sign_up

SIGNUP = {
    "organisation_name": "Test Market", "contact_email": "info@example.com",
    "phone": "0780000000", "mall": "Kigali Heights", "floor_unit": "G-12", "tin": "123456789",
    "branch_name": "Main", "full_name": "Test Owner", "email": "owner@example.com",
    "username": "owner1", "user_phone": "0788 123 456", "password": "correct horse",
}


@pytest.fixture
def token(client):
    response = client.post("/auth/signup", json=SIGNUP)
    assert response.status_code == 201, response.text
    return response.json()["token"]


def me(client, token):
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


def login(client, name, password="correct horse"):
    return client.post("/auth/login", json={"login": name, "password": password})


def test_signup_creates_shop_with_starting_layout(client, session, token):
    user = session.scalars(select(User)).one()
    assert user.role is UserRole.ADMIN and user.phone == "250788123456"
    org = session.scalars(select(Organisation)).one()
    assert (org.mall, org.floor_unit, org.tin) == ("Kigali Heights", "G-12", "123456789")
    assert session.scalar(select(func.count()).select_from(Branch)) == 1
    assert {z.code for z in session.scalars(select(Zone))} == {"SF", "SR"}
    assert session.scalar(select(func.count()).select_from(Category)) >= 10
    assert me(client, token).json()["organisation_name"] == "Test Market"


@pytest.mark.parametrize("name", ["OWNER@example.com", "owner1", "Owner1", "0788123456", "+250 788 123 456"])
def test_login_with_email_username_or_phone(client, token, name):
    """FR-01: log in with a username or phone number."""
    assert login(client, name).status_code == 200


def test_passwords_are_hashed_with_argon2(session, token):
    """NFR-05."""
    assert session.scalars(select(User.password_hash)).one().startswith("$argon2id$")


def test_wrong_password_and_unknown_login_look_the_same(client, token):
    wrong = login(client, "owner1", "wrong")
    unknown = login(client, "nobody", "wrong")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_three_failures_lock_the_account_for_15_minutes(client, session, token):
    """FR-05: three wrong passwords in a row lock the account."""
    codes = [login(client, "owner1", "wrong").status_code for _ in range(3)]
    assert codes == [401, 401, 401]
    assert login(client, "owner1").status_code == 429  # even the right password
    user = session.scalars(select(User)).one()
    session.refresh(user)
    assert timedelta(minutes=14) < user.locked_until - clock.now() <= timedelta(minutes=15)
    session.execute(update(User).values(locked_until=clock.now() - timedelta(seconds=1)))
    session.commit()
    assert login(client, "owner1").status_code == 200


def test_success_resets_the_failure_count(client, token):
    for _ in range(2):
        login(client, "owner1", "wrong")
    assert login(client, "owner1").status_code == 200
    for _ in range(2):
        login(client, "owner1", "wrong")
    assert login(client, "owner1").status_code == 200


def test_idle_session_ends_after_30_minutes(client, session, token):
    """NFR-06: 30 minutes of inactivity end a login."""
    session.execute(update(UserSession).values(last_seen_at=clock.now() - timedelta(minutes=29)))
    session.commit()
    assert me(client, token).status_code == 200  # and this refreshes it
    session.execute(update(UserSession).values(last_seen_at=clock.now() - timedelta(minutes=31)))
    session.commit()
    assert me(client, token).status_code == 401


def test_open_shift_keeps_the_till_logged_in_for_8_hours(client, session):
    """NFR-06: 8 hours for the POS screen while a shift is open."""
    owner = sign_up(client)
    cashier, _ = add_person(client, owner, "cashier", owner.branch_id)
    cashier.ok("POST", "/pos/shifts/open", {"branch_id": owner.branch_id})
    session.execute(update(UserSession).values(last_seen_at=clock.now() - timedelta(hours=7)))
    session.commit()
    assert cashier("GET", "/auth/me").status_code == 200
    session.execute(update(UserSession).values(last_seen_at=clock.now() - timedelta(hours=9)))
    session.commit()
    assert cashier("GET", "/auth/me").status_code == 401


def test_logout_ends_only_that_login(client, token):
    other = login(client, "owner1").json()["token"]
    client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert me(client, token).status_code == 401
    assert me(client, other).status_code == 200


@pytest.mark.parametrize("model", [User, Organisation])
def test_deactivation_ends_access_immediately(client, session, token, model):
    session.execute(update(model).values(is_active=False))
    session.commit()
    assert me(client, token).status_code == 401
    assert login(client, "owner1").status_code == 401


def change(client, token, current, new):
    return client.post("/auth/change-password", headers={"Authorization": f"Bearer {token}"},
                       json={"current_password": current, "new_password": new})


def test_change_password_logs_out_other_devices(client, token):
    other = login(client, "owner1").json()["token"]
    assert change(client, token, "correct horse", "a new one").status_code == 204
    assert me(client, token).status_code == 200
    assert me(client, other).status_code == 401
    assert login(client, "owner1", "a new one").status_code == 200


def test_change_password_rejects_wrong_or_same(client, token):
    assert change(client, token, "wrong", "a new one").status_code == 409
    assert change(client, token, "correct horse", "correct horse").status_code == 409
    assert change(client, token, "correct horse", "short").status_code == 422


def test_forgotten_password_reset_by_one_time_code(client, session, token):
    """FR-06: a code by SMS or email."""
    assert client.post("/auth/forgot-password", json={"login": "owner1"}).status_code == 202
    messages = session.scalars(select(OutboxMessage)).all()
    assert {m.channel.value for m in messages} == {"email", "sms"}
    code = re.search(r"\b(\d{6})\b", messages[0].body).group(1)
    reset = {"login": "owner1", "code": code, "new_password": "brand new pass"}
    wrong = {**reset, "code": "000000" if code != "000000" else "111111"}
    assert client.post("/auth/reset-password", json=wrong).status_code == 409
    assert client.post("/auth/reset-password", json=reset).status_code == 204
    assert me(client, token).status_code == 401  # every device logged out
    assert login(client, "owner1", "brand new pass").status_code == 200
    assert client.post("/auth/reset-password", json=reset).status_code == 409  # used once


def test_forgot_password_does_not_reveal_accounts(client, session, token):
    known = client.post("/auth/forgot-password", json={"login": "owner1"})
    unknown = client.post("/auth/forgot-password", json={"login": "nobody"})
    assert known.json() == unknown.json()


def test_preferred_language(client, token):
    """FR-07."""
    headers = {"Authorization": f"Bearer {token}"}
    assert client.put("/auth/me", json={"language": "rw"}, headers=headers).status_code == 204
    assert me(client, token).json()["language"] == "rw"
    assert client.put("/auth/me", json={"language": "fr"}, headers=headers).status_code == 422


def test_system_admin_belongs_to_no_shop(client, session):
    from app.security import hash_password

    session.add(User(full_name="Platform", email="root@example.com", password_hash=hash_password(PASSWORD),
                     role=UserRole.SYSTEM_ADMIN))
    session.commit()
    root = log_in(client, "root@example.com")
    assert root.ok("GET", "/auth/me")["organisation_id"] is None
    assert root("GET", "/products").status_code == 403  # not a shop user
    assert root("GET", "/platform/shops").status_code == 200
    owner = sign_up(client)
    assert owner("GET", "/platform/shops").status_code == 403


def test_system_admin_registers_a_shop(client, session):
    """FR-03: name, mall, floor/unit, TIN, phone and email."""
    from app.security import hash_password

    session.add(User(full_name="Platform", email="root@example.com", password_hash=hash_password(PASSWORD),
                     role=UserRole.SYSTEM_ADMIN))
    session.commit()
    root = log_in(client, "root@example.com")
    shop = root.ok("POST", "/platform/shops", {**SIGNUP, "password": "temporary-9"})
    assert shop["mall"] == "Kigali Heights"
    owner = client.post("/auth/login", json={"login": "owner1", "password": "temporary-9"}).json()
    assert owner["must_change_password"] is True
    root.ok("PUT", f"/platform/shops/{shop['id']}/active", is_active=False)
    assert login(client, "owner1", "temporary-9").status_code == 401
