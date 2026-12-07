"""Add legal document drafts, snapshots and consent event storage."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '20261207_01'
down_revision = '20261205_02'
branch_labels = None
depends_on = None


def upgrade():
    # Additive schema only; existing tables and rows are untouched.
    op.create_table('legal_company',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('fields', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('updated_by_id', sa.BigInteger(), nullable=False),
    sa.CheckConstraint('id = 1', name=op.f('ck_legal_company_singleton')),
    sa.CheckConstraint('revision > 0', name=op.f('ck_legal_company_revision_positive')),
    sa.ForeignKeyConstraint(['updated_by_id'], ['employees.id'], name=op.f('fk_legal_company_updated_by_id_employees'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_company'))
    )
    op.create_table('legal_drafts',
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('template', sa.Text(), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('updated_by_id', sa.BigInteger(), nullable=False),
    sa.CheckConstraint("kind IN ('terms', 'privacy', 'consent')", name=op.f('ck_legal_drafts_kind')),
    sa.CheckConstraint('revision > 0', name=op.f('ck_legal_drafts_revision_positive')),
    sa.ForeignKeyConstraint(['updated_by_id'], ['employees.id'], name=op.f('fk_legal_drafts_updated_by_id_employees'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('kind', name=op.f('pk_legal_drafts'))
    )
    op.create_table('legal_versions',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('company_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('template_snapshot', sa.Text(), nullable=False),
    sa.Column('published_by_id', sa.BigInteger(), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('terms', 'privacy', 'consent')", name=op.f('ck_legal_versions_kind')),
    sa.CheckConstraint('number > 0', name=op.f('ck_legal_versions_number_positive')),
    sa.ForeignKeyConstraint(['published_by_id'], ['employees.id'], name=op.f('fk_legal_versions_published_by_id_employees'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_versions'))
    )
    op.create_index('uq_legal_versions_kind_number', 'legal_versions', ['kind', 'number'], unique=True)
    op.create_table('legal_events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('telegram_id', sa.BigInteger(), nullable=False),
    sa.Column('document_version_id', sa.BigInteger(), nullable=False),
    sa.Column('event_type', sa.String(length=20), nullable=False),
    sa.Column('method', sa.String(length=30), nullable=False),
    sa.Column('idempotency_key', sa.String(length=128), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("event_type IN ('accept', 'acknowledge', 'decline', 'withdraw')", name=op.f('ck_legal_events_event_type')),
    sa.CheckConstraint('telegram_id > 0', name=op.f('ck_legal_events_telegram_id_positive')),
    sa.ForeignKeyConstraint(['document_version_id'], ['legal_versions.id'], name=op.f('fk_legal_events_document_version_id_legal_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_events')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_legal_events_idempotency_key'))
    )
    op.create_index('ix_legal_events_telegram_version', 'legal_events', ['telegram_id', 'document_version_id', 'id'], unique=False)
    op.execute("""CREATE FUNCTION phoenix_legal_version_immutable() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Published legal versions are immutable'; END; $$""")
    op.execute("""CREATE TRIGGER phoenix_legal_version_immutable
    BEFORE UPDATE OR DELETE ON legal_versions FOR EACH ROW
    EXECUTE FUNCTION phoenix_legal_version_immutable()""")

def downgrade():
    # Deliberately refuse destructive downgrade of legal evidence.
    raise RuntimeError("Legal documents and evidence must not be dropped automatically")
