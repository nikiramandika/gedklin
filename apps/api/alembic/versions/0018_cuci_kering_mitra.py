"""lama cuci dan pengeringan dari data mitra: 45 + 75 menit

Data mitra: Cuci saja 45 menit, Cuci + Kering 2 jam per putaran, jadi pengeringan 75 menit.
Angka ini memecah lama kerja kiloan menjadi tahap mesin cuci dan tahap pengering, supaya 4 load
dicuci sekaligus di 4 mesin lalu bergantian di 3 pengering (bukan 2 putaran cuci + kering penuh).
Hanya nilai bawaan lama (60) yang diganti; nilai lain berarti sudah diubah pemilik.

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-30 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0018'
down_revision: Union[str, Sequence[str], None] = '0017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        "UPDATE app_settings SET value = '45' WHERE key = 'wash_minutes_per_load' AND value = '60'"
    )
    op.execute(
        "UPDATE app_settings SET value = '75' WHERE key = 'dry_minutes_per_load' AND value = '60'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "UPDATE app_settings SET value = '60' WHERE key = 'wash_minutes_per_load' AND value = '45'"
    )
    op.execute(
        "UPDATE app_settings SET value = '60' WHERE key = 'dry_minutes_per_load' AND value = '75'"
    )
