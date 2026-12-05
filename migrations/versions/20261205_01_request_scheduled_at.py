"""Add negotiated service time to requests."""
from alembic import op
import sqlalchemy as sa

revision = "20261205_01"
down_revision = "20261204_01"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.add_column("requests", sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True))

def downgrade() -> None:
    op.drop_column("requests", "scheduled_at")
