from concurrent.futures import ThreadPoolExecutor

import pytest

PASSWORD = "temporary-1"


class Api:
    """Calls the API as one logged-in person."""

    def __init__(self, client, token):
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    def __call__(self, method, path, body=None):
        return self.client.request(method, path, json=body, headers=self.headers)


def sign_up(client, name):
    response = client.post(
        "/auth/signup",
        json={
            "organisation_name": name,
            "contact_email": "info@example.com",
            "branch_name": "Main",
            "full_name": f"{name} Admin",
            "email": f"{name}@example.com",
            "password": PASSWORD,
        },
    )
    return Api(client, response.json()["token"])


def log_in(client, email, password=PASSWORD):
    response = client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return Api(client, response.json()["token"])


def person(role, branch_id=None, email="staff@example.com", **extra):
    return {
        "full_name": "Staff",
        "email": email,
        "role": role,
        "branch_id": branch_id,
        **extra,
    }


def add(api, role, branch_id=None, email="staff@example.com"):
    response = api("POST", "/staff", person(role, branch_id, email, password=PASSWORD))
    assert response.status_code == 201, response.text
    return response.json()


def add_ready(client, api, role, branch_id=None, email="staff@example.com"):
    """Add someone who has already replaced the temporary password."""
    user = add(api, role, branch_id, email)
    login = log_in(client, email)
    change = {"current_password": PASSWORD, "new_password": "my own password"}
    assert login("POST", "/auth/change-password", change).status_code == 204
    return user, login


@pytest.fixture
def admin(client):
    return sign_up(client, "first")


@pytest.fixture
def main_branch(admin):
    return admin("GET", "/branches").json()[0]["id"]


@pytest.fixture
def admin_id(admin):
    return admin("GET", "/auth/me").json()["id"]


def test_add_and_edit_branches(admin, main_branch):
    new = admin("POST", "/branches", {"name": " Kimironko ", "location": "Kigali"})
    assert new.status_code == 201
    assert new.json()["name"] == "Kimironko"
    edited = admin("PUT", f"/branches/{main_branch}", {"name": "Airport"})
    assert edited.status_code == 200
    names = [branch["name"] for branch in admin("GET", "/branches").json()]
    assert names == ["Airport", "Kimironko"]


def test_branch_names_are_unique_within_an_organisation(client, admin, main_branch):
    assert admin("POST", "/branches", {"name": "MAIN"}).status_code == 409
    assert admin("PUT", f"/branches/{main_branch}", {"name": "main"}).status_code == 200
    # Another supermarket may use the same name.
    assert len(sign_up(client, "second")("GET", "/branches").json()) == 1


def test_branch_with_active_staff_cannot_be_deactivated(admin, main_branch):
    staff = add(admin, "cashier", main_branch)
    off, on = {"is_active": False}, {"is_active": True}
    assert admin("PUT", f"/branches/{main_branch}/active", off).status_code == 409
    assert admin("PUT", f"/staff/{staff['id']}/active", off).status_code == 200
    assert admin("PUT", f"/branches/{main_branch}/active", off).status_code == 200
    # Nobody can be active in a closed branch.
    assert admin("PUT", f"/staff/{staff['id']}/active", on).status_code == 409
    other = person("cashier", main_branch, "b@example.com", password=PASSWORD)
    assert admin("POST", "/staff", other).status_code == 409
    assert admin("PUT", f"/branches/{main_branch}/active", on).status_code == 200
    assert admin("PUT", f"/staff/{staff['id']}/active", on).status_code == 200


@pytest.mark.parametrize(
    ("role", "has_branch", "code"),
    [
        ("admin", False, 201),
        ("admin", True, 422),
        ("manager", False, 201),
        ("manager", True, 201),
        ("stock_keeper", True, 201),
        ("stock_keeper", False, 422),
        ("cashier", True, 201),
        ("cashier", False, 422),
        ("owner", False, 422),
    ],
)
def test_role_and_branch_rules(admin, main_branch, role, has_branch, code):
    branch_id = main_branch if has_branch else None
    response = admin("POST", "/staff", person(role, branch_id, password=PASSWORD))
    assert response.status_code == code
    if code == 422:
        field = "role" if role == "owner" else "branch_id"
        assert [e["loc"] for e in response.json()["detail"]] == [["body", field]]


def test_temporary_password_must_be_changed_first(client, admin):
    add(admin, "admin")
    login = {"email": "staff@example.com", "password": PASSWORD}
    assert client.post("/auth/login", json=login).json()["must_change_password"] is True
    new_admin = log_in(client, "staff@example.com")
    assert new_admin("GET", "/auth/me").json()["must_change_password"] is True
    assert new_admin("GET", "/staff").status_code == 403
    change = {"current_password": PASSWORD, "new_password": "my own password"}
    assert new_admin("POST", "/auth/change-password", change).status_code == 204
    assert new_admin("GET", "/auth/me").json()["must_change_password"] is False
    assert new_admin("GET", "/staff").status_code == 200


def test_password_reset(client, admin, main_branch):
    user, login = add_ready(client, admin, "cashier", main_branch)
    wrong = {"email": user["email"], "password": "wrong"}
    for _ in range(6):
        blocked = client.post("/auth/login", json=wrong)
    assert blocked.status_code == 429

    body = {"password": "temporary-2"}
    assert admin("PUT", f"/staff/{user['id']}/password", body).status_code == 204
    assert login("GET", "/auth/me").status_code == 401
    # The reset also lifts the block.
    again = log_in(client, user["email"], "temporary-2")
    assert again("GET", "/auth/me").json()["must_change_password"] is True


def test_admin_cannot_reset_their_own_password_here(admin, admin_id):
    body = {"password": "temporary-2"}
    assert admin("PUT", f"/staff/{admin_id}/password", body).status_code == 409


def test_edit_staff(admin, main_branch):
    user = add(admin, "cashier", main_branch)
    changed = person("manager", None, "new@example.com")
    response = admin("PUT", f"/staff/{user['id']}", changed)
    assert response.status_code == 200
    assert response.json().items() >= changed.items()


def test_used_email_is_rejected(admin, main_branch):
    add(admin, "cashier", main_branch, "a@example.com")
    other = add(admin, "cashier", main_branch, "b@example.com")
    taken = person("cashier", main_branch, "A@example.com")
    assert admin("PUT", f"/staff/{other['id']}", taken).status_code == 409
    assert admin("POST", "/staff", {**taken, "password": PASSWORD}).status_code == 409


def test_reactivated_staff_must_log_in_again(client, admin, main_branch):
    user, login = add_ready(client, admin, "cashier", main_branch)
    path = f"/staff/{user['id']}/active"
    assert admin("PUT", path, {"is_active": False}).status_code == 200
    assert login("GET", "/auth/me").status_code == 401
    assert admin("PUT", path, {"is_active": True}).status_code == 200
    assert login("GET", "/auth/me").status_code == 401
    log_in(client, user["email"], "my own password")


def test_one_active_admin_must_remain(admin, admin_id):
    off = {"is_active": False}
    demoted = person("manager", None, "first@example.com")
    assert admin("PUT", f"/staff/{admin_id}/active", off).status_code == 409
    assert admin("PUT", f"/staff/{admin_id}", demoted).status_code == 409
    assert admin("GET", "/staff").status_code == 200  # nothing changed
    add(admin, "admin")
    assert admin("PUT", f"/staff/{admin_id}", demoted).status_code == 200
    assert admin("GET", "/staff").status_code == 403


def test_two_admins_cannot_remove_each_other_at_once(client, admin, admin_id):
    other, other_login = add_ready(client, admin, "admin")
    off = {"is_active": False}
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(admin, "PUT", f"/staff/{other['id']}/active", off)
        second = pool.submit(other_login, "PUT", f"/staff/{admin_id}/active", off)
        codes = sorted([first.result().status_code, second.result().status_code])
    assert codes[0] == 200
    assert codes[1] in (401, 409)


ADMIN_ONLY = [
    ("GET", "/branches", None),
    ("POST", "/branches", {"name": "X"}),
    ("PUT", "/branches/{branch}", {"name": "X"}),
    ("PUT", "/branches/{branch}/active", {"is_active": False}),
    ("GET", "/staff", None),
    ("POST", "/staff", person("admin", email="x@example.com", password=PASSWORD)),
    ("PUT", "/staff/{user}", person("admin", email="x@example.com")),
    ("PUT", "/staff/{user}/active", {"is_active": False}),
    ("PUT", "/staff/{user}/password", {"password": "temporary-2"}),
]


def test_only_admins_are_allowed(client, admin, main_branch, admin_id):
    logins = [
        add_ready(client, admin, role, main_branch, f"{role}@example.com")[1]
        for role in ("manager", "stock_keeper", "cashier")
    ]
    for method, path, body in ADMIN_ONLY:
        path = path.format(branch=main_branch, user=admin_id)
        assert client.request(method, path, json=body).status_code == 401
        for login in logins:
            assert login(method, path, body).status_code == 403, (method, path)


def test_organisations_are_kept_apart(client, admin, main_branch):
    user = add(admin, "cashier", main_branch)
    before = admin("GET", "/staff").json(), admin("GET", "/branches").json()
    outsider = sign_up(client, "second")
    emails = [u["email"] for u in outsider("GET", "/staff").json()]
    assert emails == ["second@example.com"]
    assert main_branch not in [b["id"] for b in outsider("GET", "/branches").json()]
    for method, path, body in ADMIN_ONLY:
        if "{" in path:
            path = path.format(branch=main_branch, user=user["id"])
            assert outsider(method, path, body).status_code == 404, (method, path)
    # Nor can they place their own staff in another supermarket's branch.
    placed = person("cashier", main_branch, "x@example.com", password=PASSWORD)
    assert outsider("POST", "/staff", placed).status_code == 404
    assert (admin("GET", "/staff").json(), admin("GET", "/branches").json()) == before


def test_impossible_ids_are_rejected(admin):
    assert admin("PUT", f"/branches/{2**63}", {"name": "X"}).status_code == 422
