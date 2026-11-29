"""muatan mesin 7 kg dari mitra

Muatan sekali cuci dikonfirmasi mitra 7 kg (sama dengan satuan harga kiloan), bukan 8 kg.
Hanya nilai bawaan lama (8) yang diganti; nilai lain berarti sudah diubah pemilik.
Jumlah load pesanan lama tidak dihitung ulang.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        "UPDATE app_settings SET value = '7' WHERE key = 'machine_capacity_kg' AND value = '8'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "UPDATE app_settings SET value = '8' WHERE key = 'machine_capacity_kg' AND value = '7'"
    )
