"""add_transcript_raw_text

Revision ID: b3f1c7a90d21
Revises: 6aa507575a7d
Create Date: 2026-12-19 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b3f1c7a90d21'
down_revision: Union[str, None] = '6aa507575a7d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('consultation_note_transcripts', sa.Column('raw_text', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('consultation_note_transcripts', 'raw_text')
