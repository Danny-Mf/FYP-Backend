"""Staff accounts (FR-04), branches, and who may do what (FR-02, NFR-07)."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.helpers import OWN_PASSWORD, PASSWORD, add_person, log_in, sign_up


def person(role, branch_id=None, email="staff@example.com", **extra):
    return {"full_name": "Staff", "email": email, "role": role, "branch_id": branch_id, **extra}


@pytest.fixture
def owner(client):
    return sign_up(client)


def owner_id(api):
    return api.ok("GET", "/auth/me")["id"]


def test_branches(owner, client):
    new = owner.ok("POST", "/branches", {"name": " Kimironko ", "location": "Kigali"})
    assert new["name"] == "Kimironko"
    assert owner("POST", "/branches", {"name": "MAIN"}).status_code == 409
    zones = owner.ok("GET", "/layout/zones", branch_id=new["id"])
    assert {z["code"] for z in zones} == {"SF", "SR"}  # every branch starts with zones
    assert len(sign_up(client, "second").ok("GET", "/branches")) == 1


def test_branch_with_staff_or_stock_cannot_close(owner, client):
    cashier = owner.ok("POST", "/staff", person("cashier", owner.branch_id, password=PASSWORD))
    off = {"is_active": False}
    assert owner("PUT", f"/branches/{owner.branch_id}/active", off).status_code == 409
    owner.ok("PUT", f"/staff/{cashier['id']}/active", off)
    owner.ok("PUT", f"/branches/{owner.branch_id}/active", off)
    assert owner("PUT", f"/staff/{cashier['id']}/active", {"is_active": True}).status_code == 409


@pytest.mark.parametrize(("role", "has_branch", "code"), [
    ("admin", False, 201), ("admin", True, 422), ("manager", False, 201), ("manager", True, 201),
    ("stock_keeper", True, 201), ("stock_keeper", False, 422), ("cashier", True, 201),
    ("cashier", False, 422), ("system_admin", False, 422), ("owner", False, 422),
])
def test_role_and_branch_rules(owner, role, has_branch, code):
    body = person(role, owner.branch_id if has_branch else None, password=PASSWORD)
    assert owner("POST", "/staff", body).status_code == code


def test_username_and_phone_must_be_unique(owner):
    owner.ok("POST", "/staff", person("cashier", owner.branch_id, "a@example.com",
                                      username="ana", phone="0788000001", password=PASSWORD))
    for clash in ({"username": "ANA"}, {"phone": "+250788000001"}):
        body = person("cashier", owner.branch_id, "b@example.com", password=PASSWORD, **clash)
        assert owner("POST", "/staff", body).status_code == 409


def test_temporary_password_must_be_changed_first(client, owner):
    owner.ok("POST", "/staff", person("manager", password=PASSWORD))
    new = log_in(client, "staff@example.com")
    assert new.ok("GET", "/auth/me")["must_change_password"] is True
    assert new("GET", "/products").status_code == 403
    new.ok("POST", "/auth/change-password", {"current_password": PASSWORD, "new_password": OWN_PASSWORD}, expect=204)
    assert new("GET", "/products").status_code == 200


def test_reset_password_unlocks_and_logs_out(client, owner):
    cashier, email = add_person(client, owner, "cashier", owner.branch_id)
    for _ in range(3):
        client.post("/auth/login", json={"login": email, "password": "wrong"})
    assert client.post("/auth/login", json={"login": email, "password": OWN_PASSWORD}).status_code == 429
    staff_id = cashier.ok("GET", "/auth/me")["id"]
    owner.ok("PUT", f"/staff/{staff_id}/password", {"password": "temporary-2"}, expect=204)
    assert cashier("GET", "/auth/me").status_code == 401
    assert log_in(client, email, "temporary-2").ok("GET", "/auth/me")["must_change_password"]


def test_managers_manage_staff_but_not_owners(client, owner):
    """FR-04: the Manager manages staff accounts of their shop."""
    manager, _ = add_person(client, owner, "manager", owner.branch_id)
    created = manager.ok("POST", "/staff", person("cashier", owner.branch_id, password=PASSWORD))
    assert created["role"] == "cashier"
    assert manager("POST", "/staff", person("admin", None, "x@example.com", password=PASSWORD)).status_code == 403
    assert manager("PUT", f"/staff/{owner_id(owner)}", person("admin", None, "first@example.com")).status_code == 403
    other = owner.ok("POST", "/branches", {"name": "Second"})
    away = person("cashier", other["id"], "y@example.com", password=PASSWORD)
    assert manager("POST", "/staff", away).status_code == 403  # outside their branch


def test_one_active_owner_must_remain(client, owner):
    me = owner_id(owner)
    assert owner("PUT", f"/staff/{me}/active", {"is_active": False}).status_code == 409
    assert owner("PUT", f"/staff/{me}", person("manager", None, "first@example.com")).status_code == 409
    owner.ok("POST", "/staff", person("admin", password=PASSWORD))
    owner.ok("PUT", f"/staff/{me}", person("manager", None, "first@example.com"))


def test_two_owners_cannot_remove_each_other_at_once(client, owner):
    other, email = add_person(client, owner, "admin")
    other_id = other.ok("GET", "/auth/me")["id"]
    off = {"is_active": False}
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(owner, "PUT", f"/staff/{other_id}/active", off)
        second = pool.submit(other, "PUT", f"/staff/{owner_id(owner)}/active", off)
        codes = sorted([first.result().status_code, second.result().status_code])
    assert codes[0] == 200 and codes[1] in (401, 409)


# Who may call what (the permission matrix in section 3.1).
MATRIX = [
    # method, path, body, owner, manager, stock keeper, cashier
    ("GET", "/staff", None, 1, 1, 0, 0),
    ("POST", "/branches", {"name": "X"}, 1, 0, 0, 0),
    ("POST", "/categories", {"name": "Cat X"}, 1, 1, 0, 0),
    ("PUT", "/settings", None, 1, 0, 0, 0),  # this manager covers one branch only
    ("GET", "/forecasts", None, 1, 1, 0, 0),
    ("GET", "/recommendations", None, 1, 1, 0, 0),
    ("GET", "/approvals", None, 1, 1, 0, 0),
    ("GET", "/audit", None, 1, 1, 0, 0),
    ("GET", "/layout/zones", None, 1, 1, 1, 1),
    ("GET", "/stock/replenishment", None, 1, 1, 1, 0),
    ("GET", "/expiry/shelf-check", None, 1, 1, 1, 0),
    ("GET", "/counts", None, 1, 1, 1, 0),
    ("GET", "/sales", None, 1, 1, 0, 1),
    ("GET", "/reports/stock_on_hand", None, 1, 1, 1, 0),
    ("GET", "/reports/sales_by_day", None, 1, 1, 0, 0),
]


def test_permission_matrix(client, owner):
    settings = owner.ok("GET", "/settings")
    people = {"admin": owner}
    for role in ("manager", "stock_keeper", "cashier"):
        people[role], _ = add_person(client, owner, role, owner.branch_id)
    for method, path, body, *allowed in MATRIX:
        if path == "/settings":
            body = {k: v for k, v in settings.items() if k != "id"}
        for role, may in zip(("admin", "manager", "stock_keeper", "cashier"), allowed):
            code = people[role](method, path, body).status_code
            # A refusal is 403. Anything else (even a 409 for a repeated name) was allowed.
            assert (code != 403) == bool(may), (role, method, path, code)
        assert client.request(method, path, json=body).status_code == 401


def test_stock_keeper_adds_products_but_cannot_edit_them(client, owner):
    """Permission matrix: stock keepers 'add only'."""
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    category = owner.ok("GET", "/categories")[0]["id"]
    body = {"name": "Pens", "category_id": category, "selling_price": 100, "is_perishable": False}
    created = keeper.ok("POST", "/products", body)
    assert keeper("PUT", f"/products/{created['id']}", body).status_code == 403
    assert keeper("POST", f"/products/{created['id']}/price", {"new_price": 120}).status_code == 403
    owner.ok("PUT", f"/products/{created['id']}", {**body, "name": "Blue pens"})
