"""Add independent staff archive history without changing existing request rows."""
from alembic import op
import sqlalchemy as sa

revision = '20261207_02'
down_revision = '20261207_01'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('request_archive_events',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('request_id', sa.BigInteger(), sa.ForeignKey('requests.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('actor_id', sa.BigInteger(), sa.ForeignKey('employees.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('action', sa.String(12), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("action IN ('archive', 'restore')", name=op.f('ck_request_archive_events_action')))
    op.create_index('ix_request_archive_events_request_id_id', 'request_archive_events', ['request_id', 'id'])


def downgrade():
    raise RuntimeError('Archive history must not be dropped automatically')
