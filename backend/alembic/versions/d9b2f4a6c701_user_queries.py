"""user_queries

Revision ID: d9b2f4a6c701
Revises: c4e8a12f9b03
Create Date: 2026-11-30 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd9b2f4a6c701'
down_revision: Union[str, None] = 'c4e8a12f9b03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'user_queries',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('submitted_by', sa.Uuid(), nullable=True),
        sa.Column('submitter_role', sa.String(length=32), nullable=False),
        sa.Column('department_id', sa.Uuid(), nullable=False),
        sa.Column('category', sa.String(length=32), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='open'),
        sa.Column('response', sa.Text(), nullable=True),
        sa.Column('responded_by', sa.Uuid(), nullable=True),
        sa.Column('responded_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("submitter_role IN ('teacher', 'student')", name='chk_user_query_role'),
        sa.CheckConstraint("status IN ('open', 'answered')", name='chk_user_query_status'),
        sa.ForeignKeyConstraint(['department_id'], ['departments.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['responded_by'], ['user_accounts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['submitted_by'], ['user_accounts.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_user_queries_submitted_by', 'user_queries', ['submitted_by'], unique=False)
    op.create_index('ix_user_queries_department_id', 'user_queries', ['department_id'], unique=False)
    op.create_index('idx_user_query_dept_status', 'user_queries', ['department_id', 'status'], unique=False)


def downgrade() -> None:
    op.drop_index('idx_user_query_dept_status', table_name='user_queries')
    op.drop_index('ix_user_queries_department_id', table_name='user_queries')
    op.drop_index('ix_user_queries_submitted_by', table_name='user_queries')
    op.drop_table('user_queries')
