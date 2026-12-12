"""Allow the settled 'closed' order status.

Revision ID: 7b0a1c0d2e3f
Revises: 509f59735bea
"""

from alembic import op

revision = "7b0a1c0d2e3f"
down_revision = "509f59735bea"
branch_labels = None
depends_on = None

OLD = (
    "status IN ('open','partially_reserved','reserved','partially_dispatched',"
    "'fulfilled','partially_cancelled','cancelled')"
)
NEW = (
    "status IN ('open','partially_reserved','reserved','partially_dispatched',"
    "'fulfilled','partially_cancelled','cancelled','closed')"
)


def upgrade() -> None:
    op.drop_constraint("ck_orders_status", "sales_orders", type_="check")
    op.create_check_constraint("ck_orders_status", "sales_orders", NEW)


def downgrade() -> None:
    op.drop_constraint("ck_orders_status", "sales_orders", type_="check")
    op.create_check_constraint("ck_orders_status", "sales_orders", OLD)
