from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from app.models import Branch, Organisation, User, UserRole, UserSession
from app.security import LoginLimiter

SIGNUP = {
    "organisation_name": "Test Market",
    "contact_email": "info@example.com",
    "phone": "0780000000",
    "branch_name": "Main",
    "full_name": "Test Admin",
    "email": "admin@example.com",
    "password": "correct horse",
}
LOGIN = {"email": SIGNUP["email"], "password": SIGNUP["password"]}


@pytest.fixture
def token(client):
    response = client.post("/auth/signup", json=SIGNUP)
    assert response.status_code == 201
    return response.json()["token"]


def get_me(client, token):
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_signup_creates_everything_and_logs_in(client, session, token):
    user = session.scalars(select(User)).one()
    branch = session.scalars(select(Branch)).one()
    organisation = session.scalars(select(Organisation)).one()
    assert user.role is UserRole.ADMIN
    assert user.branch_id is None
    assert user.organisation_id == branch.organisation_id == organisation.id
    assert get_me(client, token).json() == {
        "id": user.id,
        "full_name": "Test Admin",
        "email": "admin@example.com",
        "role": "admin",
        "organisation_name": "Test Market",
        "must_change_password": False,
    }


def test_password_and_token_are_not_stored_as_plain_text(session, token):
    assert session.scalars(select(User.password_hash)).one().startswith("$argon2id$")
    assert session.scalars(select(UserSession.token_hash)).one() != token


def test_signup_with_a_used_email_creates_nothing(client, session, token):
    response = client.post(
        "/auth/signup", json={**SIGNUP, "email": "Admin@Example.com"}
    )
    assert response.status_code == 409
    for model in (Organisation, Branch, User, UserSession):
        assert count(session, model) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("password", "7 chars"),
        ("organisation_name", "   "),
        ("full_name", "bad\x00name"),
        ("email", "not-an-email"),
    ],
)
def test_invalid_signup_is_rejected(client, session, field, value):
    response = client.post("/auth/signup", json={**SIGNUP, field: value})
    assert response.status_code == 422
    assert count(session, Organisation) == 0


def test_login_ignores_email_case(client, token):
    response = client.post("/auth/login", json={**LOGIN, "email": "ADMIN@example.com"})
    assert response.status_code == 200
    assert get_me(client, response.json()["token"]).status_code == 200


def test_login_lasts_12_hours(client, token):
    expires_at = datetime.fromisoformat(
        client.post("/auth/login", json=LOGIN).json()["expires_at"]
    )
    remaining = expires_at - datetime.now(UTC)
    assert timedelta(hours=11, minutes=59) < remaining <= timedelta(hours=12)


def test_wrong_password_and_unknown_email_look_the_same(client, token):
    wrong = client.post("/auth/login", json={**LOGIN, "password": "wrong"})
    unknown = client.post("/auth/login", json={**LOGIN, "email": "no@example.com"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


@pytest.mark.parametrize("email", ["admin@example.com", "no@example.com"])
def test_login_is_blocked_after_five_failures(client, token, email):
    attempt = {"email": email, "password": "wrong"}
    codes = [client.post("/auth/login", json=attempt).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    # The right password does not get past the block either.
    assert client.post("/auth/login", json={**LOGIN, "email": email}).status_code == 429


def test_successful_login_clears_earlier_failures(client, token):
    for _ in range(2):
        for _ in range(4):
            client.post("/auth/login", json={**LOGIN, "password": "wrong"})
        assert client.post("/auth/login", json=LOGIN).status_code == 200


def test_block_ends_after_the_period():
    now = 0.0
    limiter = LoginLimiter(2, 60, clock=lambda: now)
    assert limiter.try_attempt("a@example.com")
    assert limiter.try_attempt("A@example.com")
    assert not limiter.try_attempt("a@example.com")
    assert limiter.try_attempt("b@example.com")
    now = 60.0
    assert limiter.try_attempt("a@example.com")


def test_logout_ends_only_that_login(client, token):
    other = client.post("/auth/login", json=LOGIN).json()["token"]
    response = client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 204
    assert get_me(client, token).status_code == 401
    assert get_me(client, other).status_code == 200


def test_expired_login_is_rejected_then_cleaned_up(client, session, token):
    past = datetime.now(UTC) - timedelta(seconds=1)
    session.execute(update(UserSession).values(expires_at=past))
    session.commit()
    assert get_me(client, token).status_code == 401
    assert client.post("/auth/login", json=LOGIN).status_code == 200
    assert count(session, UserSession) == 1


@pytest.mark.parametrize("model", [User, Organisation])
def test_deactivating_ends_access_immediately(client, session, token, model):
    session.execute(update(model).values(is_active=False))
    session.commit()
    assert get_me(client, token).status_code == 401
    assert client.post("/auth/login", json=LOGIN).status_code == 401


def test_me_without_a_valid_login(client):
    assert client.get("/auth/me").status_code == 401
    assert get_me(client, "made-up").status_code == 401


def change_password(client, token, current, new):
    return client.post(
        "/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": current, "new_password": new},
    )


def test_change_password_logs_out_other_devices(client, token):
    other = client.post("/auth/login", json=LOGIN).json()["token"]
    changed = change_password(client, token, LOGIN["password"], "a new one")
    assert changed.status_code == 204
    assert get_me(client, token).status_code == 200
    assert get_me(client, other).status_code == 401
    assert client.post("/auth/login", json=LOGIN).status_code == 401
    new_login = {**LOGIN, "password": "a new one"}
    assert client.post("/auth/login", json=new_login).status_code == 200


@pytest.mark.parametrize(
    ("current", "new", "code"),
    [
        ("wrong", "a new one", 409),
        (LOGIN["password"], LOGIN["password"], 409),
        (LOGIN["password"], "short", 422),
    ],
)
def test_change_password_rejections(client, token, current, new, code):
    assert change_password(client, token, current, new).status_code == code
    assert client.post("/auth/login", json=LOGIN).status_code == 200


def test_change_password_guesses_are_limited(client, token):
    codes = [
        change_password(client, token, "wrong", "a new one").status_code
        for _ in range(6)
    ]
    assert codes == [409] * 5 + [429]
