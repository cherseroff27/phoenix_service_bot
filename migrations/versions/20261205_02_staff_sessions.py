"""Add revocable server-side staff sessions."""
from alembic import op
import sqlalchemy as sa

revision = '20261205_02'
down_revision = '20261205_01'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('staff_sessions',
        sa.Column('token_hash', sa.String(64), nullable=False),
        sa.Column('employee_id', sa.BigInteger(), nullable=False),
        sa.Column('fingerprint', sa.String(64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['employee_id'], ['employees.id'],
            name=op.f('fk_staff_sessions_employee_id_employees'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('token_hash', name=op.f('pk_staff_sessions')),
    )
    op.create_index(op.f('ix_staff_sessions_employee_id'), 'staff_sessions', ['employee_id'])
    op.create_index(op.f('ix_staff_sessions_expires_at'), 'staff_sessions', ['expires_at'])


def downgrade() -> None:
    op.drop_index(op.f('ix_staff_sessions_expires_at'), table_name='staff_sessions')
    op.drop_index(op.f('ix_staff_sessions_employee_id'), table_name='staff_sessions')
    op.drop_table('staff_sessions')
