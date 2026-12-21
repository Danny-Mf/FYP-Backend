import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import Branch, Organisation, User, UserRole


@pytest.fixture
def shop(session):
    """Two organisations with one branch each."""
    first = Organisation(name="First Market", contact_email="info@first.test")
    second = Organisation(name="Second Market", contact_email="info@second.test")
    session.add_all([first, second])
    session.flush()
    first_branch = Branch(organisation_id=first.id, name="Main")
    second_branch = Branch(organisation_id=second.id, name="Main")
    session.add_all([first_branch, second_branch])
    session.commit()
    return first, first_branch, second, second_branch


def make_user(organisation, branch, role, email="person@first.test"):
    return User(
        organisation_id=organisation.id,
        branch_id=branch.id if branch else None,
        full_name="Test Person",
        email=email,
        password_hash="not-a-real-hash",
        role=role,
    )


def assert_rejected(session, rule):
    with pytest.raises(IntegrityError) as error:
        session.flush()
    assert error.value.orig.diag.constraint_name == rule
    session.rollback()


@pytest.mark.parametrize(
    ("role", "has_branch"),
    [
        (UserRole.ADMIN, False),
        (UserRole.MANAGER, False),
        (UserRole.MANAGER, True),
        (UserRole.STOCK_KEEPER, True),
        (UserRole.CASHIER, True),
    ],
)
def test_allowed_role_and_branch(session, shop, role, has_branch):
    organisation, branch, *_ = shop
    user = make_user(organisation, branch if has_branch else None, role)
    session.add(user)
    session.commit()
    session.refresh(user)
    assert user.role is role
    assert user.is_active is True
    assert user.created_at is not None
    assert user.updated_at is not None


@pytest.mark.parametrize(
    ("role", "has_branch"),
    [
        (UserRole.ADMIN, True),
        (UserRole.STOCK_KEEPER, False),
        (UserRole.CASHIER, False),
    ],
)
def test_role_with_wrong_branch_setting_is_rejected(session, shop, role, has_branch):
    organisation, branch, *_ = shop
    session.add(make_user(organisation, branch if has_branch else None, role))
    assert_rejected(session, "ck_users_branch_matches_role")


def test_branch_of_another_organisation_is_rejected(session, shop):
    organisation, _, _, other_branch = shop
    session.add(make_user(organisation, other_branch, UserRole.CASHIER))
    assert_rejected(session, "fk_users_organisation_id_branch_id")


def test_unknown_role_is_rejected(session, shop):
    # Plain SQL, because the Python model already refuses unknown roles.
    organisation, *_ = shop
    with pytest.raises(IntegrityError) as error:
        session.execute(
            text(
                "INSERT INTO users"
                " (organisation_id, full_name, email, password_hash, role)"
                " VALUES (:organisation_id, 'X', 'x@first.test', 'x', 'owner')"
            ),
            {"organisation_id": organisation.id},
        )
    assert error.value.orig.diag.constraint_name in {
        "ck_users_role",
        "ck_users_branch_matches_role",
    }


def test_email_is_unique_across_organisations_ignoring_case(session, shop):
    first, _, second, _ = shop
    session.add(make_user(first, None, UserRole.ADMIN, "ana@shop.test"))
    session.commit()
    session.add(make_user(second, None, UserRole.ADMIN, "Ana@Shop.test"))
    assert_rejected(session, "uq_users_email_lower")


def test_branch_needs_an_existing_organisation(session):
    session.add(Branch(organisation_id=999, name="Nowhere"))
    assert_rejected(session, "fk_branches_organisation_id")


def test_organisation_with_branches_cannot_be_deleted(session, shop):
    organisation, *_ = shop
    session.delete(organisation)
    assert_rejected(session, "fk_branches_organisation_id")


def test_updated_at_changes_when_a_row_is_edited(session, shop):
    organisation, *_ = shop
    before = organisation.updated_at
    session.commit()
    organisation.name = "New Name"
    session.commit()
    assert organisation.updated_at > before
