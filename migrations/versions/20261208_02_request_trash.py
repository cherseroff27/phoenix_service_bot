"""Add reversible request trash and minimal test-purge receipts."""
from alembic import op
import sqlalchemy as sa

revision = '20261208_02'
down_revision = '20261208_01'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('requests', sa.Column('trashed_at', sa.DateTime(timezone=True)))
    op.add_column('requests', sa.Column('trashed_by_id', sa.BigInteger()))
    op.add_column('requests', sa.Column('purge_after', sa.DateTime(timezone=True)))
    op.create_foreign_key(op.f('fk_requests_trashed_by_id_employees'), 'requests', 'employees', ['trashed_by_id'], ['id'], ondelete='RESTRICT')
    op.create_check_constraint(op.f('ck_requests_trash_state'), 'requests', "(trashed_at IS NULL AND trashed_by_id IS NULL AND purge_after IS NULL) OR (trashed_at IS NOT NULL AND trashed_by_id IS NOT NULL AND (purge_after IS NULL OR purge_after > trashed_at))")
    op.create_index('ix_requests_purge_after', 'requests', ['purge_after'])
    op.create_table('purged_requests',
        sa.Column('request_id', sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column('key_digest', sa.String(64), nullable=False, unique=True),
        sa.Column('actor_id', sa.BigInteger(), sa.ForeignKey('employees.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('purged_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    raise RuntimeError('Do not discard deletion receipts or restore trashed requests automatically')
