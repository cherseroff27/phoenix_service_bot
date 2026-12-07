"""Add an optional paid urgent visit without reclassifying old requests."""
from alembic import op
import sqlalchemy as sa

revision = '20261207_03'
down_revision = '20261207_02'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('urgent_call_settings',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('fee', sa.Numeric(12, 2), nullable=True),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('updated_by_id', sa.BigInteger(), sa.ForeignKey('employees.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('id = 1', name=op.f('ck_urgent_call_settings_singleton')),
        sa.CheckConstraint('fee IS NULL OR fee > 0', name=op.f('ck_urgent_call_settings_fee_positive')),
        sa.CheckConstraint('revision > 0', name=op.f('ck_urgent_call_settings_revision_positive')))
    op.add_column('requests', sa.Column('urgent_call_fee', sa.Numeric(12, 2), nullable=True))
    op.create_check_constraint(op.f('ck_requests_urgent_call_fee'), 'requests',
        "urgent_call_fee IS NULL OR (urgent_call_fee > 0 AND priority = 'urgent')")


def downgrade():
    raise RuntimeError('Do not discard customer-selected urgent call fees automatically')
