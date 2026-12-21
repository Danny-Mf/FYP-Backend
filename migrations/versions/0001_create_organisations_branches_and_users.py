"""Create organisations, branches and users"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def id_column() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False)


def active_and_time_columns() -> list[sa.Column]:
    return [
        sa.Column(
            "is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "organisations",
        id_column(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("contact_email", sa.String(254), nullable=False),
        sa.Column("phone", sa.String(30)),
        *active_and_time_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_organisations"),
    )
    op.create_table(
        "branches",
        id_column(),
        sa.Column("organisation_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("location", sa.String(300)),
        *active_and_time_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_branches"),
        sa.ForeignKeyConstraint(
            ["organisation_id"],
            ["organisations.id"],
            name="fk_branches_organisation_id",
        ),
        sa.UniqueConstraint(
            "organisation_id", "id", name="uq_branches_organisation_id_id"
        ),
    )
    op.create_table(
        "users",
        id_column(),
        sa.Column("organisation_id", sa.BigInteger(), nullable=False),
        sa.Column("branch_id", sa.BigInteger()),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        *active_and_time_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.ForeignKeyConstraint(
            ["organisation_id"], ["organisations.id"], name="fk_users_organisation_id"
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id", "branch_id"],
            ["branches.organisation_id", "branches.id"],
            name="fk_users_organisation_id_branch_id",
        ),
        sa.CheckConstraint(
            "role IN ('admin', 'manager', 'stock_keeper', 'cashier')",
            name=op.f("ck_users_role"),
        ),
        sa.CheckConstraint(
            "(role = 'admin' AND branch_id IS NULL)"
            " OR role = 'manager'"
            " OR (role IN ('stock_keeper', 'cashier') AND branch_id IS NOT NULL)",
            name=op.f("ck_users_branch_matches_role"),
        ),
    )
    op.create_index(
        "uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True
    )
    op.create_index(
        "ix_users_organisation_id_branch_id", "users", ["organisation_id", "branch_id"]
    )


def downgrade() -> None:
    op.drop_table("users")
    op.drop_table("branches")
    op.drop_table("organisations")
