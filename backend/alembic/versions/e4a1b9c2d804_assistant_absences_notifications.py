"""assistant_absences_notifications

Revision ID: e4a1b9c2d804
Revises: d9b2f4a6c701
Create Date: 2026-12-02 09:02:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e4a1b9c2d804'
down_revision: Union[str, None] = 'd9b2f4a6c701'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'institutional_holidays',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('department_id', sa.Uuid(), nullable=False),
        sa.Column('holiday_date', sa.Date(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('is_full_day', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['department_id'], ['departments.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('department_id', 'holiday_date', name='uq_dept_holiday_date'),
    )
    op.create_index('ix_institutional_holidays_department_id', 'institutional_holidays', ['department_id'], unique=False)

    op.create_table(
        'assistant_conversations',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.Column('department_id', sa.Uuid(), nullable=True),
        sa.Column('title', sa.String(length=200), nullable=False, server_default='AI Assistant Chat'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['department_id'], ['departments.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['user_accounts.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_assistant_conversations_user_id', 'assistant_conversations', ['user_id'], unique=False)
    op.create_index('ix_assistant_conversations_department_id', 'assistant_conversations', ['department_id'], unique=False)

    op.create_table(
        'assistant_messages',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('conversation_id', sa.Uuid(), nullable=False),
        sa.Column('sender', sa.String(length=16), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('intent', sa.String(length=64), nullable=True),
        sa.Column('structured_payload', sa.JSON(), nullable=True),
        sa.Column('action_status', sa.String(length=32), nullable=False, server_default='none'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("sender IN ('user', 'assistant')", name='chk_assistant_msg_sender'),
        sa.CheckConstraint("action_status IN ('none', 'pending_confirmation', 'applied', 'rejected')", name='chk_assistant_action_status'),
        sa.ForeignKeyConstraint(['conversation_id'], ['assistant_conversations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_assistant_messages_conversation_id', 'assistant_messages', ['conversation_id'], unique=False)

    op.create_table(
        'absence_proposals',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('department_id', sa.Uuid(), nullable=False),
        sa.Column('source_version_id', sa.Uuid(), nullable=False),
        sa.Column('proposed_version_id', sa.Uuid(), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('approved_by', sa.Uuid(), nullable=True),
        sa.Column('unavailable_teacher_ids', sa.JSON(), nullable=False),
        sa.Column('unavailable_days', sa.JSON(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=True),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('impacted_session_ids', sa.JSON(), nullable=False),
        sa.Column('resolution_plan', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='pending_review'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('pending_review', 'approved_published', 'rejected')", name='chk_absence_proposal_status'),
        sa.ForeignKeyConstraint(['approved_by'], ['user_accounts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['user_accounts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['department_id'], ['departments.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['proposed_version_id'], ['timetable_versions.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['source_version_id'], ['timetable_versions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_absence_proposals_department_id', 'absence_proposals', ['department_id'], unique=False)
    op.create_index('ix_absence_proposals_source_version_id', 'absence_proposals', ['source_version_id'], unique=False)
    op.create_index('ix_absence_proposals_proposed_version_id', 'absence_proposals', ['proposed_version_id'], unique=False)

    op.create_table(
        'user_notifications',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('department_id', sa.Uuid(), nullable=True),
        sa.Column('notification_type', sa.String(length=48), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('related_entity_type', sa.String(length=64), nullable=True),
        sa.Column('related_entity_id', sa.Uuid(), nullable=True),
        sa.Column('is_read', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['department_id'], ['departments.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['user_accounts.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_user_notifications_user_id', 'user_notifications', ['user_id'], unique=False)
    op.create_index('ix_user_notifications_department_id', 'user_notifications', ['department_id'], unique=False)
    op.create_index('idx_user_notif_user_read', 'user_notifications', ['user_id', 'is_read', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('idx_user_notif_user_read', table_name='user_notifications')
    op.drop_index('ix_user_notifications_department_id', table_name='user_notifications')
    op.drop_index('ix_user_notifications_user_id', table_name='user_notifications')
    op.drop_table('user_notifications')

    op.drop_index('ix_absence_proposals_proposed_version_id', table_name='absence_proposals')
    op.drop_index('ix_absence_proposals_source_version_id', table_name='absence_proposals')
    op.drop_index('ix_absence_proposals_department_id', table_name='absence_proposals')
    op.drop_table('absence_proposals')

    op.drop_index('ix_assistant_messages_conversation_id', table_name='assistant_messages')
    op.drop_table('assistant_messages')

    op.drop_index('ix_assistant_conversations_department_id', table_name='assistant_conversations')
    op.drop_index('ix_assistant_conversations_user_id', table_name='assistant_conversations')
    op.drop_table('assistant_conversations')

    op.drop_index('ix_institutional_holidays_department_id', table_name='institutional_holidays')
    op.drop_table('institutional_holidays')
