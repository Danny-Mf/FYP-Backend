"""Shared steps for API tests: shops, staff, layout, products and stock."""

import uuid
from datetime import timedelta

from app import clock

PASSWORD = "temporary-1"
OWN_PASSWORD = "my own password"


class Api:
    """Calls the API as one logged-in person, failing loudly on surprises."""

    def __init__(self, client, token, branch_id=None):
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}
        self.branch_id = branch_id

    def __call__(self, method, path, body=None, **params):
        return self.client.request(method, path, json=body, headers=self.headers,
                                   params={k: v for k, v in params.items() if v is not None})

    def ok(self, method, path, body=None, expect=(200, 201), **params):
        response = self(method, path, body, **params)
        expect = (expect,) if isinstance(expect, int) else expect
        assert response.status_code in expect, f"{method} {path}: {response.status_code} {response.text}"
        return response.json() if response.content else None


def sign_up(client, name="first"):
    response = client.post("/auth/signup", json={
        "organisation_name": name, "contact_email": "info@example.com", "branch_name": "Main",
        "full_name": f"{name} Owner", "email": f"{name}@example.com", "password": PASSWORD,
    })
    assert response.status_code == 201, response.text
    api = Api(client, response.json()["token"])
    api.branch_id = api.ok("GET", "/branches")[0]["id"]
    return api


def log_in(client, login, password=PASSWORD):
    response = client.post("/auth/login", json={"login": login, "password": password})
    assert response.status_code == 200, response.text
    return Api(client, response.json()["token"])


def add_person(client, owner, role, branch_id=None, email=None):
    """Add a staff member who has already replaced the temporary password."""
    email = email or f"{role}-{uuid.uuid4().hex[:6]}@example.com"
    owner.ok("POST", "/staff", {"full_name": role.title(), "email": email, "role": role,
                                "branch_id": branch_id, "password": PASSWORD})
    person = log_in(client, email)
    person.ok("POST", "/auth/change-password",
              {"current_password": PASSWORD, "new_password": OWN_PASSWORD}, expect=204)
    person.branch_id = branch_id
    return person, email


def layout(api, cells=4):
    """Rows of cells in the default shop floor (SF) and store room (SR) zones."""
    zones = {z["code"]: z for z in api.ok("GET", "/layout/zones")}
    floor = api.ok("POST", f"/layout/zones/{zones['SF']['id']}/rows", {"cells": cells})
    store = api.ok("POST", f"/layout/zones/{zones['SR']['id']}/rows", {"cells": cells})
    return [c["id"] for c in floor["cells"]], [c["id"] for c in store["cells"]]


def category_id(api, name="Dairy"):
    return next(c["id"] for c in api.ok("GET", "/categories") if c["name"] == name)


def product(api, name="Milk", price=1000, perishable=True, code=None, **extra):
    return api.ok("POST", "/products", {
        "code": code, "name": name, "category_id": category_id(api, "Dairy" if perishable else "Stationery"),
        "unit": "piece", "selling_price": price, "is_perishable": perishable, **extra,
    })


def restock(api, product_id, cell_id, quantity=10, cost=600, price=1000, expiry_days=60,
            **line_extra):
    expiry = (clock.today() + timedelta(days=expiry_days)).isoformat() if expiry_days is not None else None
    result = api.ok("POST", "/restock", {
        "branch_id": api.branch_id,
        "lines": [{"product_id": product_id, "quantity": quantity, "cost_price": cost,
                   "selling_price": price, "expiry_date": expiry,
                   "placements": [{"cell_id": cell_id, "quantity": quantity}], **line_extra}],
    })
    assert result["saved"], result
    return result["batch_ids"][0]


def open_shift(api):
    api.ok("POST", "/pos/shifts/open", {"branch_id": api.branch_id, "opening_float": 0})


def sell(api, lines, method="cash", received=10**7, expect=201):
    return api(
        "POST", "/pos/sales",
        {"client_id": uuid.uuid4().hex, "branch_id": api.branch_id, "payment_method": method,
         "amount_received": received,
         "lines": [{"product_id": p, "quantity": q} for p, q in lines]},
    )


def batch(api, batch_id):
    return api.ok("GET", f"/batches/{batch_id}")
