"""sales history"""

import sqlalchemy as sa
from alembic import op


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    
    op.create_table('sales_history',
    sa.Column('organisation_id', sa.BigInteger(), nullable=False),
    sa.Column('branch_id', sa.BigInteger(), nullable=False),
    sa.Column('product_id', sa.BigInteger(), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], name=op.f('fk_sales_history_branch_id')),
    sa.ForeignKeyConstraint(['organisation_id'], ['organisations.id'], name=op.f('fk_sales_history_organisation_id')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_sales_history_product_id')),
    sa.PrimaryKeyConstraint('branch_id', 'product_id', 'day', name=op.f('pk_sales_history'))
    )
    op.create_index(op.f('ix_sales_history_organisation_id'), 'sales_history', ['organisation_id'], unique=False)



def downgrade() -> None:
    
    op.drop_index(op.f('ix_sales_history_organisation_id'), table_name='sales_history')
    op.drop_table('sales_history')

