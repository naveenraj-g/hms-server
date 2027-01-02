"""version_without_composition

The note of an inpatient stay has no SOAP note, so accepting it writes its orders and findings
but no Composition: consultation_note_versions.composition_id becomes optional.

Revision ID: d5e9f3a72b46
Revises: c4d8e2f61a35
Create Date: 2027-01-02 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd5e9f3a72b46'
down_revision: Union[str, None] = 'c4d8e2f61a35'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('consultation_note_versions', 'composition_id', existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    # A version without a Composition cannot exist in the old shape.
    op.execute("UPDATE consultation_note_versions SET composition_id = '' WHERE composition_id IS NULL")
    op.alter_column('consultation_note_versions', 'composition_id', existing_type=sa.String(), nullable=False)
