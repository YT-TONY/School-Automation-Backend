"""add_batch_payment_and_parent_enum_values

Revision ID: 9204d574278f
Revises: e1d8631b1618
Create Date: 2026-11-16 12:46:04.429596

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9204d574278f'
down_revision: Union[str, None] = 'e1d8631b1618'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE paymenttype ADD VALUE IF NOT EXISTS 'BATCH_SCHOOL_FEES'")
        op.execute("ALTER TYPE user_role_enum ADD VALUE IF NOT EXISTS 'PARENT'")


def downgrade() -> None:
    pass