"""note_for_inpatient_stay

A consultation note may belong to an inpatient stay (an Encounter) instead of an
appointment: appointment_id becomes optional, and a stay has at most one note.

Revision ID: c4d8e2f61a35
Revises: b3f1c7a90d21
Create Date: 2026-12-30 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'c4d8e2f61a35'
down_revision: Union[str, None] = 'b3f1c7a90d21'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('consultation_notes', 'appointment_id', existing_type=sa.String(), nullable=True)
    op.create_index(
        'uq_consultation_notes_stay',
        'consultation_notes',
        ['tenant_id', 'encounter_id'],
        unique=True,
        postgresql_where=sa.text('appointment_id IS NULL'),
    )


def downgrade() -> None:
    op.drop_index('uq_consultation_notes_stay', table_name='consultation_notes')
    # Notes of inpatient stays have no appointment; they cannot exist in the old shape.
    op.execute('DELETE FROM consultation_notes WHERE appointment_id IS NULL')
    op.alter_column('consultation_notes', 'appointment_id', existing_type=sa.String(), nullable=False)
