"""Add isolated Telegram interface drafts without changing live screens."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '20261207_04'
down_revision = '20261207_03'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('bot_ui_drafts',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('config', JSONB(), nullable=False),
        sa.Column('updated_by_id', sa.BigInteger(), sa.ForeignKey('employees.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('id = 1', name=op.f('ck_bot_ui_drafts_singleton')),
        sa.CheckConstraint('revision > 0', name=op.f('ck_bot_ui_drafts_revision_positive')),
        sa.CheckConstraint("jsonb_typeof(config) = 'object'", name=op.f('ck_bot_ui_drafts_config_object')))

    create_versions(op)


def create_versions(operations):
    # Also used by the narrowly scoped LOCAL test schema reconciliation script.
    operations.create_table('bot_ui_versions',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('config', JSONB(), nullable=False),
        sa.Column('content_hash', sa.String(64), nullable=False),
        sa.Column('action', sa.String(12), nullable=False),
        sa.Column('draft_revision', sa.Integer(), nullable=True),
        sa.Column('restored_from_id', sa.BigInteger(), sa.ForeignKey('bot_ui_versions.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('published_by_id', sa.BigInteger(), sa.ForeignKey('employees.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("jsonb_typeof(config) = 'object'", name=operations.f('ck_bot_ui_versions_config_object')),
        sa.CheckConstraint("action IN ('publish', 'restore', 'default')", name=operations.f('ck_bot_ui_versions_action')),
        sa.CheckConstraint("(action = 'publish' AND draft_revision IS NOT NULL AND draft_revision >= 0 AND restored_from_id IS NULL) OR (action = 'restore' AND draft_revision IS NULL AND restored_from_id IS NOT NULL) OR (action = 'default' AND draft_revision IS NULL AND restored_from_id IS NULL)", name=operations.f('ck_bot_ui_versions_source')))
    operations.execute("""CREATE FUNCTION phoenix_bot_ui_version_immutable() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Published UI versions are immutable'; END; $$""")
    operations.execute("""CREATE TRIGGER phoenix_bot_ui_version_immutable
    BEFORE UPDATE OR DELETE ON bot_ui_versions FOR EACH ROW
    EXECUTE FUNCTION phoenix_bot_ui_version_immutable()""")
    operations.execute("""CREATE TRIGGER phoenix_bot_ui_version_no_truncate
    BEFORE TRUNCATE ON bot_ui_versions FOR EACH STATEMENT
    EXECUTE FUNCTION phoenix_bot_ui_version_immutable()""")


def downgrade():
    raise RuntimeError('Do not discard interface drafts automatically')
