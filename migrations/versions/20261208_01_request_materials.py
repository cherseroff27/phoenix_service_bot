"""Add optional request media references; existing requests have no attachments."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '20261208_01'
down_revision = '20261207_04'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('requests', sa.Column('materials', JSONB(), nullable=False,
                                        server_default=sa.text("'[]'::jsonb")))
    op.create_check_constraint(op.f('ck_requests_materials_array'), 'requests',
        "CASE WHEN jsonb_typeof(materials) = 'array' THEN jsonb_array_length(materials) <= 5 ELSE false END")


def downgrade():
    raise RuntimeError('Do not discard client attachments automatically')
