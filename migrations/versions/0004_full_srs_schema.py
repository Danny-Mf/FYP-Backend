"""full srs schema"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

BRANCH_MATCHES_ROLE = (
    "(role = 'system_admin' AND organisation_id IS NULL AND branch_id IS NULL)"
    " OR (role <> 'system_admin' AND organisation_id IS NOT NULL AND ("
    "(role = 'admin' AND branch_id IS NULL)"
    " OR role = 'manager'"
    " OR (role IN ('stock_keeper', 'cashier') AND branch_id IS NOT NULL)))"
)
SETTINGS_IN_RANGE = (
    "default_alert_days BETWEEN 1 AND 365"
    " AND critical_days BETWEEN 0 AND default_alert_days"
    " AND slow_moving_days BETWEEN 1 AND 3650"
    " AND max_discount_pct BETWEEN 0 AND 100"
)


def upgrade() -> None:
    op.create_table('categories',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('alert_days', sa.Integer(), nullable=True),
    sa.Column('storage_type', sa.Enum('ambient', 'chilled', 'frozen', name='storage', native_enum=False, create_constraint=True, length=11), server_default='ambient', nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('alert_days IS NULL OR alert_days BETWEEN 1 AND 365', name=op.f('ck_categories_alert_days')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_categories_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_categories'))
    )
    op.create_index('uq_categories_org_name', 'categories', ['organisation_id', sa.literal_column('lower(name)')], unique=True)
    op.create_table('job_runs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_job_runs_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_job_runs'))
    )
    op.create_table('outbox_messages',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=True),
    sa.Column('channel', sa.Enum('email', 'sms', name='channel', native_enum=False, create_constraint=True, length=9), nullable=False),
    sa.Column('recipient', sa.String(length=254), nullable=False),
    sa.Column('subject', sa.String(length=200), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'sent', 'failed', 'not_configured', name='status', native_enum=False, create_constraint=True, length=18), nullable=False),
    sa.Column('error', sa.String(length=500), nullable=True),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_outbox_messages_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_outbox_messages'))
    )
    op.create_index(op.f('ix_outbox_messages_organisation_id'), 'outbox_messages', ['organisation_id'], unique=False)
    op.create_index(op.f('ix_outbox_messages_status_created_at'), 'outbox_messages', ['status', 'created_at'], unique=False)
    op.create_table('special_days',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_special_days_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_special_days'))
    )
    op.create_index('uq_special_days_org_day', 'special_days', ['organisation_id', 'day'], unique=True)
    op.create_table('suppliers',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('contact_person', sa.String(length=200), nullable=True),
    sa.Column('phone', sa.String(length=30), nullable=True),
    sa.Column('email', sa.String(length=254), nullable=True),
    sa.Column('tin', sa.String(length=20), nullable=True),
    sa.Column('accepts_returns', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('min_return_days', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('lead_time_days', sa.Integer(), server_default=sa.text('7'), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('min_return_days >= 0 AND lead_time_days BETWEEN 0 AND 365', name=op.f('ck_suppliers_days')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_suppliers_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_suppliers'))
    )
    op.create_index(op.f('ix_suppliers_organisation_id'), 'suppliers', ['organisation_id'], unique=False)
    op.create_table('zones',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('code', sa.String(length=6), nullable=False),
    sa.Column('storage_type', sa.Enum('ambient', 'chilled', 'frozen', name='storage', native_enum=False, create_constraint=True, length=11), nullable=False),
    sa.Column('is_sales_floor', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("code ~ '^[A-Za-z0-9]{1,6}$'", name=op.f('ck_zones_code_format')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_zones_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_zones_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_zones'))
    )
    op.create_index(op.f('ix_zones_organisation_id'), 'zones', ['organisation_id'], unique=False)
    op.create_index('uq_zones_branch_code', 'zones', ['branch_id', sa.literal_column('upper(code)')], unique=True)
    op.create_table('audit_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=True),
    sa.Column('user_id', sa.BigInteger(), nullable=True),
    sa.Column('action', sa.String(length=60), nullable=False),
    sa.Column('entity_type', sa.String(length=40), nullable=False),
    sa.Column('entity_id', sa.String(length=40), nullable=True),
    sa.Column('old_values', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('new_values', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_audit_log_organisation_id')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_audit_log_user_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_log'))
    )
    op.create_index(op.f('ix_audit_log_organisation_id_created_at'), 'audit_log', ['organisation_id', 'created_at'], unique=False)
    op.create_table('deliveries',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('supplier_id', sa.BigInteger(), nullable=True),
    sa.Column('note_number', sa.String(length=60), nullable=True),
    sa.Column('received_by', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_deliveries_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_deliveries_organisation_id')),
    sa.ForeignKeyConstraint(['received_by'], ['users.id'], name=op.f('fk_deliveries_received_by')),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], name=op.f('fk_deliveries_supplier_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_deliveries'))
    )
    op.create_index(op.f('ix_deliveries_organisation_id'), 'deliveries', ['organisation_id'], unique=False)
    op.create_table('notification_preferences',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(length=40), nullable=False),
    sa.Column('in_app', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('email', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('sms', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_notification_preferences_user_id')),
    sa.PrimaryKeyConstraint('user_id', 'kind', name=op.f('pk_notification_preferences'))
    )
    op.create_table('notifications',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=True),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(length=40), nullable=False),
    sa.Column('severity', sa.Enum('info', 'warning', 'critical', name='severity', native_enum=False, create_constraint=True, length=12), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('link', sa.String(length=200), nullable=True),
    sa.Column('dedupe_key', sa.String(length=120), nullable=False),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_notifications_organisation_id')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_notifications_user_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_notifications'))
    )
    op.create_index(op.f('ix_notifications_user_id_read_at'), 'notifications', ['user_id', 'read_at'], unique=False)
    op.create_index('uq_notifications_user_key', 'notifications', ['user_id', 'dedupe_key'], unique=True)
    op.create_table('password_reset_codes',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('code_hash', sa.String(length=64), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_password_reset_codes_user_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_password_reset_codes'))
    )
    op.create_index(op.f('ix_password_reset_codes_user_id'), 'password_reset_codes', ['user_id'], unique=False)
    op.create_table('shelf_rows',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('zone_id', sa.BigInteger(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('description', sa.String(length=100), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('number BETWEEN 1 AND 999', name=op.f('ck_shelf_rows_number_range')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_shelf_rows_organisation_id')),
    sa.ForeignKeyConstraint(['zone_id'], ['zones.id'], name=op.f('fk_shelf_rows_zone_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_shelf_rows'))
    )
    op.create_index(op.f('ix_shelf_rows_organisation_id'), 'shelf_rows', ['organisation_id'], unique=False)
    op.create_index('uq_shelf_rows_zone_number', 'shelf_rows', ['zone_id', 'number'], unique=True)
    op.create_table('shifts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('cashier_id', sa.BigInteger(), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('opening_float', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('counted_cash', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('opening_float >= 0', name=op.f('ck_shifts_float')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_shifts_branch_id')),
    sa.ForeignKeyConstraint(['cashier_id'], ['users.id'], name=op.f('fk_shifts_cashier_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_shifts_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_shifts'))
    )
    op.create_index(op.f('ix_shifts_organisation_id'), 'shifts', ['organisation_id'], unique=False)
    op.create_index('uq_shifts_open_cashier', 'shifts', ['cashier_id'], unique=True, postgresql_where=sa.text('closed_at IS NULL'))
    op.create_table('cells',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('row_id', sa.BigInteger(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('code', sa.String(length=30), nullable=False),
    sa.Column('capacity', sa.Integer(), nullable=True),
    sa.Column('is_prime', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('capacity IS NULL OR capacity > 0', name=op.f('ck_cells_capacity_positive')),
    sa.CheckConstraint('number BETWEEN 1 AND 999', name=op.f('ck_cells_number_range')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_cells_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_cells_organisation_id')),
    sa.ForeignKeyConstraint(['row_id'], ['shelf_rows.id'], name=op.f('fk_cells_row_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cells'))
    )
    op.create_index(op.f('ix_cells_organisation_id'), 'cells', ['organisation_id'], unique=False)
    op.create_index('uq_cells_branch_code', 'cells', ['branch_id', 'code'], unique=True)
    op.create_index('uq_cells_row_number', 'cells', ['row_id', 'number'], unique=True)
    op.create_table('sales',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('shift_id', sa.BigInteger(), nullable=True),
    sa.Column('cashier_id', sa.BigInteger(), nullable=False),
    sa.Column('client_id', sa.String(length=40), nullable=False),
    sa.Column('sold_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.Enum('completed', 'void_pending', 'voided', name='status', native_enum=False, create_constraint=True, length=16), server_default='completed', nullable=False),
    sa.Column('subtotal', sa.Integer(), nullable=False),
    sa.Column('discount_total', sa.Integer(), nullable=False),
    sa.Column('total', sa.Integer(), nullable=False),
    sa.Column('vat_total', sa.Integer(), nullable=False),
    sa.Column('payment_method', sa.Enum('cash', 'momo', 'airtel', 'card', name='payment', native_enum=False, create_constraint=True, length=10), nullable=False),
    sa.Column('amount_received', sa.Integer(), nullable=False),
    sa.Column('change_given', sa.Integer(), nullable=False),
    sa.Column('recorded_offline', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('void_reason', sa.String(length=300), nullable=True),
    sa.Column('void_requested_by', sa.BigInteger(), nullable=True),
    sa.Column('voided_by', sa.BigInteger(), nullable=True),
    sa.Column('voided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount_received >= total', name=op.f('ck_sales_paid')),
    sa.CheckConstraint('total >= 0 AND subtotal >= 0 AND discount_total >= 0 AND vat_total >= 0', name=op.f('ck_sales_amounts')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_sales_branch_id')),
    sa.ForeignKeyConstraint(['cashier_id'], ['users.id'], name=op.f('fk_sales_cashier_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_sales_organisation_id')),
    sa.ForeignKeyConstraint(['shift_id'], ['shifts.id'], name=op.f('fk_sales_shift_id')),
    sa.ForeignKeyConstraint(['void_requested_by'], ['users.id'], name=op.f('fk_sales_void_requested_by')),
    sa.ForeignKeyConstraint(['voided_by'], ['users.id'], name=op.f('fk_sales_voided_by')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sales'))
    )
    op.create_index(op.f('ix_sales_organisation_id_branch_id_sold_at'), 'sales', ['organisation_id', 'branch_id', 'sold_at'], unique=False)
    op.create_index(op.f('ix_sales_shift_id'), 'sales', ['shift_id'], unique=False)
    op.create_index('uq_sales_org_client', 'sales', ['organisation_id', 'client_id'], unique=True)
    op.create_table('stock_counts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('scope', sa.Enum('branch', 'zone', 'row', 'category', name='scope', native_enum=False, create_constraint=True, length=12), nullable=False),
    sa.Column('zone_id', sa.BigInteger(), nullable=True),
    sa.Column('row_id', sa.BigInteger(), nullable=True),
    sa.Column('category_id', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.Enum('counting', 'submitted', 'approved', 'rejected', name='status', native_enum=False, create_constraint=True, length=13), nullable=False),
    sa.Column('started_by', sa.BigInteger(), nullable=False),
    sa.Column('submitted_by', sa.BigInteger(), nullable=True),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.String(length=300), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_stock_counts_branch_id')),
    sa.ForeignKeyConstraint(['category_id'], ['categories.id'], name=op.f('fk_stock_counts_category_id')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_stock_counts_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_stock_counts_organisation_id')),
    sa.ForeignKeyConstraint(['row_id'], ['shelf_rows.id'], name=op.f('fk_stock_counts_row_id')),
    sa.ForeignKeyConstraint(['started_by'], ['users.id'], name=op.f('fk_stock_counts_started_by')),
    sa.ForeignKeyConstraint(['submitted_by'], ['users.id'], name=op.f('fk_stock_counts_submitted_by')),
    sa.ForeignKeyConstraint(['zone_id'], ['zones.id'], name=op.f('fk_stock_counts_zone_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stock_counts'))
    )
    op.create_index(op.f('ix_stock_counts_organisation_id'), 'stock_counts', ['organisation_id'], unique=False)
    op.create_table('products',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('code', sa.String(length=30), nullable=False),
    sa.Column('code_is_generated', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('brand', sa.String(length=60), nullable=True),
    sa.Column('category_id', sa.BigInteger(), nullable=False),
    sa.Column('unit', sa.String(length=20), nullable=False),
    sa.Column('pack_size', sa.String(length=30), nullable=True),
    sa.Column('selling_price', sa.Integer(), nullable=False),
    sa.Column('vat_applicable', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('is_perishable', sa.Boolean(), nullable=False),
    sa.Column('min_stock', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('shelf_min', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('default_cell_id', sa.BigInteger(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('min_stock >= 0 AND shelf_min >= 0', name=op.f('ck_products_minimums')),
    sa.CheckConstraint('selling_price > 0', name=op.f('ck_products_price_positive')),
    sa.ForeignKeyConstraint(['category_id'], ['categories.id'], name=op.f('fk_products_category_id')),
    sa.ForeignKeyConstraint(['default_cell_id'], ['cells.id'], name=op.f('fk_products_default_cell_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_products_organisation_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_products'))
    )
    op.create_index(op.f('ix_products_category_id'), 'products', ['category_id'], unique=False)
    op.create_index(op.f('ix_products_organisation_id_name'), 'products', ['organisation_id', 'name'], unique=False)
    op.create_index('uq_products_org_code', 'products', ['organisation_id', sa.literal_column('lower(code)')], unique=True)
    op.create_table('batches',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('delivery_id', sa.BigInteger(), nullable=True),
    sa.Column('supplier_id', sa.BigInteger(), nullable=True),
    sa.Column('supplier_lot', sa.String(length=40), nullable=True),
    sa.Column('qty_received', sa.Integer(), nullable=False),
    sa.Column('qty_remaining', sa.Integer(), nullable=False),
    sa.Column('cost_price', sa.Integer(), nullable=False),
    sa.Column('selling_price', sa.Integer(), nullable=False),
    sa.Column('received_date', sa.Date(), nullable=False),
    sa.Column('mfg_date', sa.Date(), nullable=True),
    sa.Column('expiry_date', sa.Date(), nullable=True),
    sa.Column('status', sa.Enum('safe', 'near_expiry', 'critical', 'expired', 'no_expiry', 'cleared', name='status', native_enum=False, create_constraint=True, length=15), nullable=False),
    sa.Column('acceptance', sa.Enum('accepted', 'pending', 'rejected', name='acceptance', native_enum=False, create_constraint=True, length=12), server_default='accepted', nullable=False),
    sa.Column('received_by', sa.BigInteger(), nullable=False),
    sa.Column('removal_confirmed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('removal_confirmed_by', sa.BigInteger(), nullable=True),
    sa.Column('source_batch_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('cost_price > 0 AND selling_price > 0', name=op.f('ck_batches_prices')),
    sa.CheckConstraint('expiry_date IS NULL OR expiry_date > received_date', name=op.f('ck_batches_expiry_after')),
    sa.CheckConstraint('mfg_date IS NULL OR mfg_date <= received_date', name=op.f('ck_batches_mfg_before')),
    sa.CheckConstraint('qty_received > 0', name=op.f('ck_batches_received_positive')),
    sa.CheckConstraint('qty_remaining >= 0 AND qty_remaining <= qty_received', name=op.f('ck_batches_remaining')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_batches_branch_id')),
    sa.ForeignKeyConstraint(['delivery_id'], ['deliveries.id'], name=op.f('fk_batches_delivery_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_batches_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_batches_product_id')),
    sa.ForeignKeyConstraint(['received_by'], ['users.id'], name=op.f('fk_batches_received_by')),
    sa.ForeignKeyConstraint(['removal_confirmed_by'], ['users.id'], name=op.f('fk_batches_removal_confirmed_by')),
    sa.ForeignKeyConstraint(['source_batch_id'], ['batches.id'], name=op.f('fk_batches_source_batch_id')),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], name=op.f('fk_batches_supplier_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_batches'))
    )
    op.create_index(op.f('ix_batches_organisation_id_branch_id_product_id_status'), 'batches', ['organisation_id', 'branch_id', 'product_id', 'status'], unique=False)
    op.create_index(op.f('ix_batches_organisation_id_expiry_date'), 'batches', ['organisation_id', 'expiry_date'], unique=False)
    op.create_index(op.f('ix_batches_product_id'), 'batches', ['product_id'], unique=False)
    op.create_table('forecast_summaries',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('model', sa.String(length=60), nullable=False),
    sa.Column('history_days', sa.Integer(), nullable=False),
    sa.Column('mape', sa.Float(), nullable=True),
    sa.Column('confidence', sa.Enum('high', 'medium', 'low', 'not_enough_data', name='confidence', native_enum=False, create_constraint=True, length=19), nullable=False),
    sa.Column('daily_average', sa.Float(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_forecast_summaries_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_forecast_summaries_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_forecast_summaries_product_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_forecast_summaries'))
    )
    op.create_index(op.f('ix_forecast_summaries_organisation_id'), 'forecast_summaries', ['organisation_id'], unique=False)
    op.create_index('uq_forecast_summaries', 'forecast_summaries', ['branch_id', 'product_id'], unique=True)
    op.create_table('forecasts',
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('quantity', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_forecasts_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_forecasts_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_forecasts_product_id')),
    sa.PrimaryKeyConstraint('branch_id', 'product_id', 'day', name=op.f('pk_forecasts'))
    )
    op.create_index(op.f('ix_forecasts_organisation_id'), 'forecasts', ['organisation_id'], unique=False)
    op.create_table('price_changes',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('old_price', sa.Integer(), nullable=False),
    sa.Column('new_price', sa.Integer(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.Enum('pending_approval', 'scheduled', 'applied', 'rejected', 'cancelled', name='status', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=True),
    sa.Column('requested_by', sa.BigInteger(), nullable=False),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('applied_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('new_price > 0 AND old_price > 0', name=op.f('ck_price_changes_prices_positive')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_price_changes_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_price_changes_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_price_changes_product_id')),
    sa.ForeignKeyConstraint(['requested_by'], ['users.id'], name=op.f('fk_price_changes_requested_by')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_changes'))
    )
    op.create_index(op.f('ix_price_changes_organisation_id'), 'price_changes', ['organisation_id'], unique=False)
    op.create_index(op.f('ix_price_changes_product_id_status'), 'price_changes', ['product_id', 'status'], unique=False)
    op.create_table('supplier_products',
    sa.Column('supplier_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_supplier_products_product_id')),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], name=op.f('fk_supplier_products_supplier_id')),
    sa.PrimaryKeyConstraint('supplier_id', 'product_id', name=op.f('pk_supplier_products'))
    )
    op.create_index(op.f('ix_supplier_products_product_id'), 'supplier_products', ['product_id'], unique=False)
    op.create_table('batch_locations',
    sa.Column('batch_id', sa.BigInteger(), nullable=False),
    sa.Column('cell_id', sa.BigInteger(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('quantity >= 0', name=op.f('ck_batch_locations_quantity')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_batch_locations_batch_id')),
    sa.ForeignKeyConstraint(['cell_id'], ['cells.id'], name=op.f('fk_batch_locations_cell_id')),
    sa.PrimaryKeyConstraint('batch_id', 'cell_id', name=op.f('pk_batch_locations'))
    )
    op.create_index(op.f('ix_batch_locations_cell_id'), 'batch_locations', ['cell_id'], unique=False)
    op.create_table('count_lines',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('count_id', sa.BigInteger(), nullable=False),
    sa.Column('batch_id', sa.BigInteger(), nullable=False),
    sa.Column('cell_id', sa.BigInteger(), nullable=False),
    sa.Column('expected', sa.Integer(), nullable=False),
    sa.Column('counted', sa.Integer(), nullable=True),
    sa.Column('reason', sa.String(length=300), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('counted IS NULL OR counted >= 0', name=op.f('ck_count_lines_counted')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_count_lines_batch_id')),
    sa.ForeignKeyConstraint(['cell_id'], ['cells.id'], name=op.f('fk_count_lines_cell_id')),
    sa.ForeignKeyConstraint(['count_id'], ['stock_counts.id'], name=op.f('fk_count_lines_count_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_count_lines'))
    )
    op.create_index('uq_count_lines_place', 'count_lines', ['count_id', 'batch_id', 'cell_id'], unique=True)
    op.create_table('promotions',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=True),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('type', sa.Enum('percent', 'amount', 'buy_x_get_y', 'bundle', name='type', native_enum=False, create_constraint=True, length=15), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=True),
    sa.Column('batch_id', sa.BigInteger(), nullable=True),
    sa.Column('value', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('buy_quantity', sa.Integer(), nullable=True),
    sa.Column('free_quantity', sa.Integer(), nullable=True),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('status', sa.Enum('pending_approval', 'active', 'rejected', 'ended', name='status', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('override_reason', sa.String(length=300), nullable=True),
    sa.Column('created_by', sa.BigInteger(), nullable=False),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('recommendation_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("type <> 'buy_x_get_y' OR (buy_quantity > 0 AND free_quantity > 0)", name=op.f('ck_promotions_buy_get')),
    sa.CheckConstraint("type <> 'percent' OR value <= 100", name=op.f('ck_promotions_percent')),
    sa.CheckConstraint('ends_at IS NULL OR ends_at > starts_at', name=op.f('ck_promotions_dates')),
    sa.CheckConstraint('value >= 0', name=op.f('ck_promotions_value')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_promotions_batch_id')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_promotions_branch_id')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_promotions_created_by')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_promotions_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_promotions_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_promotions_product_id')),
    sa.ForeignKeyConstraint(['recommendation_id'], ['recommendations.id'], name=op.f('fk_promotions_recommendation_id'), use_alter=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_promotions'))
    )
    op.create_index(op.f('ix_promotions_organisation_id_status'), 'promotions', ['organisation_id', 'status'], unique=False)
    op.create_table('recommendations',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('batch_id', sa.BigInteger(), nullable=True),
    sa.Column('type', sa.Enum('discount', 'bundle', 'move', 'feature_at_checkout', 'return_to_supplier', 'transfer_branch', 'donate', 'dispose', 'reduce_order', name='type', native_enum=False, create_constraint=True, length=23), nullable=False),
    sa.Column('status', sa.Enum('pending', 'approved', 'rejected', 'expired', 'completed', name='status', native_enum=False, create_constraint=True, length=13), nullable=False),
    sa.Column('days_left', sa.Integer(), nullable=True),
    sa.Column('quantity_at_risk', sa.Integer(), nullable=False),
    sa.Column('value_at_risk', sa.Integer(), nullable=False),
    sa.Column('expected_units_sold', sa.Integer(), nullable=False),
    sa.Column('expected_loss_avoided', sa.Integer(), nullable=False),
    sa.Column('discount_pct', sa.Integer(), nullable=True),
    sa.Column('target_cell_id', sa.BigInteger(), nullable=True),
    sa.Column('bundle_product_id', sa.BigInteger(), nullable=True),
    sa.Column('target_branch_id', sa.BigInteger(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('start_date', sa.Date(), nullable=True),
    sa.Column('end_date', sa.Date(), nullable=True),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.String(length=300), nullable=True),
    sa.Column('outcome_units_sold', sa.Integer(), nullable=True),
    sa.Column('outcome_loss_avoided', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('discount_pct IS NULL OR discount_pct BETWEEN 1 AND 100', name=op.f('ck_recommendations_discount')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_recommendations_batch_id')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_recommendations_branch_id')),
    sa.ForeignKeyConstraint(['bundle_product_id'], ['products.id'], name=op.f('fk_recommendations_bundle_product_id')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_recommendations_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_recommendations_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_recommendations_product_id')),
    sa.ForeignKeyConstraint(['target_branch_id'], ['branches.id'], name=op.f('fk_recommendations_target_branch_id')),
    sa.ForeignKeyConstraint(['target_cell_id'], ['cells.id'], name=op.f('fk_recommendations_target_cell_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recommendations'))
    )
    op.create_index(op.f('ix_recommendations_batch_id'), 'recommendations', ['batch_id'], unique=False)
    op.create_index(op.f('ix_recommendations_organisation_id_status_value_at_risk'), 'recommendations', ['organisation_id', 'status', 'value_at_risk'], unique=False)
    op.create_table('stock_movements',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('batch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.Enum('restock', 'sale', 'sale_void', 'transfer', 'branch_transfer_out', 'branch_transfer_in', 'customer_return', 'supplier_return', 'damage', 'disposal', 'adjustment', 'correction', name='type', native_enum=False, create_constraint=True, length=23), nullable=False),
    sa.Column('quantity_change', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('from_cell_id', sa.BigInteger(), nullable=True),
    sa.Column('to_cell_id', sa.BigInteger(), nullable=True),
    sa.Column('unit_cost', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('reference', sa.String(length=60), nullable=True),
    sa.Column('reason', sa.String(length=300), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_stock_movements_batch_id')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_stock_movements_branch_id')),
    sa.ForeignKeyConstraint(['from_cell_id'], ['cells.id'], name=op.f('fk_stock_movements_from_cell_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_stock_movements_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_stock_movements_product_id')),
    sa.ForeignKeyConstraint(['to_cell_id'], ['cells.id'], name=op.f('fk_stock_movements_to_cell_id')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_stock_movements_user_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stock_movements'))
    )
    op.create_index(op.f('ix_stock_movements_batch_id'), 'stock_movements', ['batch_id'], unique=False)
    op.create_index(op.f('ix_stock_movements_organisation_id_created_at'), 'stock_movements', ['organisation_id', 'created_at'], unique=False)
    op.create_table('stock_removals',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.Enum('damage', 'disposal', 'supplier_return', name='type', native_enum=False, create_constraint=True, length=19), nullable=False),
    sa.Column('batch_id', sa.BigInteger(), nullable=False),
    sa.Column('cell_id', sa.BigInteger(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('method', sa.Enum('destroyed', 'returned', 'donated', name='method', native_enum=False, create_constraint=True, length=13), nullable=True),
    sa.Column('witness', sa.String(length=200), nullable=True),
    sa.Column('supplier_id', sa.BigInteger(), nullable=True),
    sa.Column('credit_value', sa.Integer(), nullable=False),
    sa.Column('loss_value', sa.Integer(), nullable=False),
    sa.Column('removal_date', sa.Date(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'approved', 'rejected', name='status', native_enum=False, create_constraint=True, length=12), nullable=False),
    sa.Column('requested_by', sa.BigInteger(), nullable=False),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.String(length=300), nullable=True),
    sa.Column('recommendation_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("type <> 'disposal' OR (method IS NOT NULL AND witness IS NOT NULL)", name=op.f('ck_stock_removals_disposal_details')),
    sa.CheckConstraint("type <> 'supplier_return' OR supplier_id IS NOT NULL", name=op.f('ck_stock_removals_supplier')),
    sa.CheckConstraint('credit_value >= 0 AND loss_value >= 0', name=op.f('ck_stock_removals_values')),
    sa.CheckConstraint('quantity > 0', name=op.f('ck_stock_removals_quantity')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_stock_removals_batch_id')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_stock_removals_branch_id')),
    sa.ForeignKeyConstraint(['cell_id'], ['cells.id'], name=op.f('fk_stock_removals_cell_id')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_stock_removals_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_stock_removals_organisation_id')),
    sa.ForeignKeyConstraint(['recommendation_id'], ['recommendations.id'], name=op.f('fk_stock_removals_recommendation_id'), use_alter=True),
    sa.ForeignKeyConstraint(['requested_by'], ['users.id'], name=op.f('fk_stock_removals_requested_by')),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], name=op.f('fk_stock_removals_supplier_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stock_removals'))
    )
    op.create_index(op.f('ix_stock_removals_batch_id'), 'stock_removals', ['batch_id'], unique=False)
    op.create_index(op.f('ix_stock_removals_organisation_id_status'), 'stock_removals', ['organisation_id', 'status'], unique=False)
    op.create_table('promotion_items',
    sa.Column('promotion_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.CheckConstraint('quantity > 0', name=op.f('ck_promotion_items_quantity')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_promotion_items_product_id')),
    sa.ForeignKeyConstraint(['promotion_id'], ['promotions.id'], name=op.f('fk_promotion_items_promotion_id')),
    sa.PrimaryKeyConstraint('promotion_id', 'product_id', name=op.f('pk_promotion_items'))
    )
    op.create_table('sale_items',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('sale_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('batch_id', sa.BigInteger(), nullable=False),
    sa.Column('cell_id', sa.BigInteger(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('unit_price', sa.Integer(), nullable=False),
    sa.Column('unit_cost', sa.Integer(), nullable=False),
    sa.Column('discount', sa.Integer(), nullable=False),
    sa.Column('line_total', sa.Integer(), nullable=False),
    sa.Column('vat_applicable', sa.Boolean(), nullable=False),
    sa.Column('promotion_id', sa.BigInteger(), nullable=True),
    sa.Column('returned_quantity', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('discount >= 0 AND line_total >= 0', name=op.f('ck_sale_items_amounts')),
    sa.CheckConstraint('quantity > 0', name=op.f('ck_sale_items_quantity')),
    sa.CheckConstraint('returned_quantity >= 0 AND returned_quantity <= quantity', name=op.f('ck_sale_items_returned')),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_sale_items_batch_id')),
    sa.ForeignKeyConstraint(['cell_id'], ['cells.id'], name=op.f('fk_sale_items_cell_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_sale_items_product_id')),
    sa.ForeignKeyConstraint(['promotion_id'], ['promotions.id'], name=op.f('fk_sale_items_promotion_id')),
    sa.ForeignKeyConstraint(['sale_id'], ['sales.id'], name=op.f('fk_sale_items_sale_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sale_items'))
    )
    op.create_index(op.f('ix_sale_items_batch_id'), 'sale_items', ['batch_id'], unique=False)
    op.create_index(op.f('ix_sale_items_product_id'), 'sale_items', ['product_id'], unique=False)
    op.create_index(op.f('ix_sale_items_sale_id'), 'sale_items', ['sale_id'], unique=False)
    op.create_table('tasks',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('details', sa.Text(), nullable=True),
    sa.Column('batch_id', sa.BigInteger(), nullable=True),
    sa.Column('target_cell_id', sa.BigInteger(), nullable=True),
    sa.Column('recommendation_id', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.Enum('open', 'done', name='status', native_enum=False, create_constraint=True, length=8), nullable=False),
    sa.Column('done_by', sa.BigInteger(), nullable=True),
    sa.Column('done_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], name=op.f('fk_tasks_batch_id')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_tasks_branch_id')),
    sa.ForeignKeyConstraint(['done_by'], ['users.id'], name=op.f('fk_tasks_done_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_tasks_organisation_id')),
    sa.ForeignKeyConstraint(['recommendation_id'], ['recommendations.id'], name=op.f('fk_tasks_recommendation_id')),
    sa.ForeignKeyConstraint(['target_cell_id'], ['cells.id'], name=op.f('fk_tasks_target_cell_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tasks'))
    )
    op.create_index(op.f('ix_tasks_organisation_id_branch_id_status'), 'tasks', ['organisation_id', 'branch_id', 'status'], unique=False)
    op.create_table('customer_returns',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('sale_id', sa.BigInteger(), nullable=False),
    sa.Column('sale_item_id', sa.BigInteger(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('refund_amount', sa.Integer(), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('status', sa.Enum('pending', 'restocked', 'damaged', name='status', native_enum=False, create_constraint=True, length=13), server_default='pending', nullable=False),
    sa.Column('recorded_by', sa.BigInteger(), nullable=False),
    sa.Column('decided_by', sa.BigInteger(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('quantity > 0', name=op.f('ck_customer_returns_quantity')),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_customer_returns_branch_id')),
    sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_customer_returns_decided_by')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_customer_returns_organisation_id')),
    sa.ForeignKeyConstraint(['recorded_by'], ['users.id'], name=op.f('fk_customer_returns_recorded_by')),
    sa.ForeignKeyConstraint(['sale_id'], ['sales.id'], name=op.f('fk_customer_returns_sale_id')),
    sa.ForeignKeyConstraint(['sale_item_id'], ['sale_items.id'], name=op.f('fk_customer_returns_sale_item_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_customer_returns'))
    )
    op.create_index(op.f('ix_customer_returns_organisation_id'), 'customer_returns', ['organisation_id'], unique=False)
    op.add_column('organisations', sa.Column('mall', sa.String(length=200), nullable=True))
    op.add_column('organisations', sa.Column('floor_unit', sa.String(length=50), nullable=True))
    op.add_column('organisations', sa.Column('tin', sa.String(length=20), nullable=True))
    op.add_column('organisations', sa.Column('default_alert_days', sa.Integer(), server_default=sa.text('30'), nullable=False))
    op.add_column('organisations', sa.Column('critical_days', sa.Integer(), server_default=sa.text('7'), nullable=False))
    op.add_column('organisations', sa.Column('slow_moving_days', sa.Integer(), server_default=sa.text('90'), nullable=False))
    op.add_column('organisations', sa.Column('max_discount_pct', sa.Integer(), server_default=sa.text('50'), nullable=False))
    op.add_column('organisations', sa.Column('opening_hours', sa.String(length=100), nullable=True))
    op.add_column('organisations', sa.Column('receipt_text', sa.String(length=500), nullable=True))
    op.add_column('organisations', sa.Column('language', sa.String(length=2), server_default=sa.text("'en'"), nullable=False))
    op.add_column('organisations', sa.Column('summary_time', sa.String(length=5), server_default=sa.text("'07:00'"), nullable=False))
    op.add_column('sessions', sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('users', sa.Column('username', sa.String(length=50), nullable=True))
    op.add_column('users', sa.Column('phone', sa.String(length=30), nullable=True))
    op.add_column('users', sa.Column('language', sa.String(length=2), server_default=sa.text("'en'"), nullable=False))
    op.add_column('users', sa.Column('failed_logins', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('users', sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True))
    op.alter_column('users', 'organisation_id',
               existing_type=sa.BIGINT(),
               nullable=True)
    op.create_index(op.f('ix_users_phone'), 'users', ['phone'], unique=True)
    op.create_index('uq_users_username_lower', 'users', [sa.literal_column('lower(username)')], unique=True)

    # These tables refer to each other, so these links come after both exist.
    for table in ("promotions", "stock_removals"):
        op.create_foreign_key(
            op.f(f"fk_{table}_recommendation_id"),
            table, "recommendations", ["recommendation_id"], ["id"],
        )

    # Rules on existing tables, which Alembic does not detect.
    op.drop_constraint(op.f("ck_users_role"), "users", type_="check")
    op.create_check_constraint(
        "role", "users",
        "role IN ('admin', 'manager', 'stock_keeper', 'cashier', 'system_admin')",
    )
    op.drop_constraint(op.f("ck_users_branch_matches_role"), "users", type_="check")
    op.create_check_constraint("branch_matches_role", "users", BRANCH_MATCHES_ROLE)
    op.create_check_constraint("language", "users", "language IN ('en', 'rw')")
    op.create_check_constraint("language", "organisations", "language IN ('en', 'rw')")
    op.create_check_constraint("settings_in_range", "organisations", SETTINGS_IN_RANGE)

    # Shops that already exist get the same starting layout and categories as
    # new ones.
    op.execute(
        """
        INSERT INTO zones (organisation_id, branch_id, name, code, storage_type,
                           is_sales_floor)
        SELECT b.organisation_id, b.id, z.name, z.code, 'ambient', z.sales_floor
        FROM branches b
        CROSS JOIN (VALUES ('Shop floor', 'SF', true), ('Store room', 'SR', false))
            AS z(name, code, sales_floor)
        """
    )
    op.execute(
        """
        INSERT INTO categories (organisation_id, name, alert_days, storage_type)
        SELECT o.id, c.name, c.alert_days, c.storage
        FROM organisations o
        CROSS JOIN (VALUES
            ('Dairy', 7, 'chilled'), ('Bread and bakery', 3, 'ambient'),
            ('Fresh produce', 5, 'ambient'), ('Meat and fish', 3, 'frozen'),
            ('Beverages', 30, 'ambient'), ('Canned food', 90, 'ambient'),
            ('Dry food and grains', 60, 'ambient'),
            ('Snacks and sweets', 30, 'ambient'),
            ('Cosmetics and personal care', 60, 'ambient'),
            ('Medicine', 60, 'ambient'),
            ('Household and cleaning', NULL, 'ambient'),
            ('Utensils and electronics', NULL, 'ambient'),
            ('Stationery', NULL, 'ambient')
        ) AS c(name, alert_days, storage)
        """
    )

    # The audit log can be added to, but never changed or emptied (FR-95).
    op.execute(
        """
        CREATE FUNCTION audit_log_is_read_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'The audit log cannot be changed or deleted.';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER audit_log_read_only BEFORE UPDATE OR DELETE OR TRUNCATE"
        " ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION audit_log_is_read_only()"
    )


def downgrade() -> None:
    for table in ("promotions", "stock_removals"):
        op.execute(
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS fk_{table}_recommendation_id"
        )
    op.execute("DROP TRIGGER audit_log_read_only ON audit_log")
    op.execute("DROP FUNCTION audit_log_is_read_only()")
    op.drop_constraint(op.f("ck_organisations_settings_in_range"), "organisations", type_="check")
    op.drop_constraint(op.f("ck_organisations_language"), "organisations", type_="check")
    op.drop_constraint(op.f("ck_users_language"), "users", type_="check")
    op.drop_constraint(op.f("ck_users_branch_matches_role"), "users", type_="check")
    op.create_check_constraint(
        "branch_matches_role", "users",
        "(role = 'admin' AND branch_id IS NULL) OR role = 'manager'"
        " OR (role IN ('stock_keeper', 'cashier') AND branch_id IS NOT NULL)",
    )
    op.drop_constraint(op.f("ck_users_role"), "users", type_="check")
    op.create_check_constraint(
        "role", "users", "role IN ('admin', 'manager', 'stock_keeper', 'cashier')"
    )
    op.drop_index('uq_users_username_lower', table_name='users')
    op.drop_index(op.f('ix_users_phone'), table_name='users')
    op.alter_column('users', 'organisation_id',
               existing_type=sa.BIGINT(),
               nullable=False)
    op.drop_column('users', 'last_login_at')
    op.drop_column('users', 'locked_until')
    op.drop_column('users', 'failed_logins')
    op.drop_column('users', 'language')
    op.drop_column('users', 'phone')
    op.drop_column('users', 'username')
    op.drop_column('sessions', 'last_seen_at')
    op.drop_column('organisations', 'summary_time')
    op.drop_column('organisations', 'language')
    op.drop_column('organisations', 'receipt_text')
    op.drop_column('organisations', 'opening_hours')
    op.drop_column('organisations', 'max_discount_pct')
    op.drop_column('organisations', 'slow_moving_days')
    op.drop_column('organisations', 'critical_days')
    op.drop_column('organisations', 'default_alert_days')
    op.drop_column('organisations', 'tin')
    op.drop_column('organisations', 'floor_unit')
    op.drop_column('organisations', 'mall')
    op.drop_index(op.f('ix_customer_returns_organisation_id'), table_name='customer_returns')
    op.drop_table('customer_returns')
    op.drop_index(op.f('ix_tasks_organisation_id_branch_id_status'), table_name='tasks')
    op.drop_table('tasks')
    op.drop_index(op.f('ix_sale_items_sale_id'), table_name='sale_items')
    op.drop_index(op.f('ix_sale_items_product_id'), table_name='sale_items')
    op.drop_index(op.f('ix_sale_items_batch_id'), table_name='sale_items')
    op.drop_table('sale_items')
    op.drop_table('promotion_items')
    op.drop_index(op.f('ix_stock_removals_organisation_id_status'), table_name='stock_removals')
    op.drop_index(op.f('ix_stock_removals_batch_id'), table_name='stock_removals')
    op.drop_table('stock_removals')
    op.drop_index(op.f('ix_stock_movements_organisation_id_created_at'), table_name='stock_movements')
    op.drop_index(op.f('ix_stock_movements_batch_id'), table_name='stock_movements')
    op.drop_table('stock_movements')
    op.drop_index(op.f('ix_recommendations_organisation_id_status_value_at_risk'), table_name='recommendations')
    op.drop_index(op.f('ix_recommendations_batch_id'), table_name='recommendations')
    op.drop_table('recommendations')
    op.drop_index(op.f('ix_promotions_organisation_id_status'), table_name='promotions')
    op.drop_table('promotions')
    op.drop_index('uq_count_lines_place', table_name='count_lines')
    op.drop_table('count_lines')
    op.drop_index(op.f('ix_batch_locations_cell_id'), table_name='batch_locations')
    op.drop_table('batch_locations')
    op.drop_index(op.f('ix_supplier_products_product_id'), table_name='supplier_products')
    op.drop_table('supplier_products')
    op.drop_index(op.f('ix_price_changes_product_id_status'), table_name='price_changes')
    op.drop_index(op.f('ix_price_changes_organisation_id'), table_name='price_changes')
    op.drop_table('price_changes')
    op.drop_index(op.f('ix_forecasts_organisation_id'), table_name='forecasts')
    op.drop_table('forecasts')
    op.drop_index('uq_forecast_summaries', table_name='forecast_summaries')
    op.drop_index(op.f('ix_forecast_summaries_organisation_id'), table_name='forecast_summaries')
    op.drop_table('forecast_summaries')
    op.drop_index(op.f('ix_batches_product_id'), table_name='batches')
    op.drop_index(op.f('ix_batches_organisation_id_expiry_date'), table_name='batches')
    op.drop_index(op.f('ix_batches_organisation_id_branch_id_product_id_status'), table_name='batches')
    op.drop_table('batches')
    op.drop_index('uq_products_org_code', table_name='products')
    op.drop_index(op.f('ix_products_organisation_id_name'), table_name='products')
    op.drop_index(op.f('ix_products_category_id'), table_name='products')
    op.drop_table('products')
    op.drop_index(op.f('ix_stock_counts_organisation_id'), table_name='stock_counts')
    op.drop_table('stock_counts')
    op.drop_index('uq_sales_org_client', table_name='sales')
    op.drop_index(op.f('ix_sales_shift_id'), table_name='sales')
    op.drop_index(op.f('ix_sales_organisation_id_branch_id_sold_at'), table_name='sales')
    op.drop_table('sales')
    op.drop_index('uq_cells_row_number', table_name='cells')
    op.drop_index('uq_cells_branch_code', table_name='cells')
    op.drop_index(op.f('ix_cells_organisation_id'), table_name='cells')
    op.drop_table('cells')
    op.drop_index('uq_shifts_open_cashier', table_name='shifts', postgresql_where=sa.text('closed_at IS NULL'))
    op.drop_index(op.f('ix_shifts_organisation_id'), table_name='shifts')
    op.drop_table('shifts')
    op.drop_index('uq_shelf_rows_zone_number', table_name='shelf_rows')
    op.drop_index(op.f('ix_shelf_rows_organisation_id'), table_name='shelf_rows')
    op.drop_table('shelf_rows')
    op.drop_index(op.f('ix_password_reset_codes_user_id'), table_name='password_reset_codes')
    op.drop_table('password_reset_codes')
    op.drop_index('uq_notifications_user_key', table_name='notifications')
    op.drop_index(op.f('ix_notifications_user_id_read_at'), table_name='notifications')
    op.drop_table('notifications')
    op.drop_table('notification_preferences')
    op.drop_index(op.f('ix_deliveries_organisation_id'), table_name='deliveries')
    op.drop_table('deliveries')
    op.drop_index(op.f('ix_audit_log_organisation_id_created_at'), table_name='audit_log')
    op.drop_table('audit_log')
    op.drop_index('uq_zones_branch_code', table_name='zones')
    op.drop_index(op.f('ix_zones_organisation_id'), table_name='zones')
    op.drop_table('zones')
    op.drop_index(op.f('ix_suppliers_organisation_id'), table_name='suppliers')
    op.drop_table('suppliers')
    op.drop_index('uq_special_days_org_day', table_name='special_days')
    op.drop_table('special_days')
    op.drop_index(op.f('ix_outbox_messages_status_created_at'), table_name='outbox_messages')
    op.drop_index(op.f('ix_outbox_messages_organisation_id'), table_name='outbox_messages')
    op.drop_table('outbox_messages')
    op.drop_table('job_runs')
    op.drop_index('uq_categories_org_name', table_name='categories')
    op.drop_table('categories')
