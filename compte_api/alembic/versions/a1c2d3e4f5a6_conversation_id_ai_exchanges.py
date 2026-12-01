"""ajoute conversation_id a ai_exchanges

Revision ID: a1c2d3e4f5a6
Revises: f32f18b9848f
Create Date: 2026-12-01 21:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1c2d3e4f5a6'
down_revision: Union[str, Sequence[str], None] = 'f32f18b9848f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('ai_exchanges', sa.Column('conversation_id', sa.String(length=64), nullable=True))
    op.create_index(op.f('ix_ai_exchanges_conversation_id'), 'ai_exchanges', ['conversation_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_ai_exchanges_conversation_id'), table_name='ai_exchanges')
    op.drop_column('ai_exchanges', 'conversation_id')
