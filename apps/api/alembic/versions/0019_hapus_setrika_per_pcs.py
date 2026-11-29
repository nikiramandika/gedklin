"""hapus pengaturan setrika per potong

Tarif setrika per potong (5 menit) hanya asumsi awal, bukan data mitra, dan tidak terpakai lagi:
semua layanan satuan sudah punya lama kerja sendiri di katalog.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-30 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0019'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("DELETE FROM app_settings WHERE key = 'iron_minutes_per_pcs'")


def downgrade() -> None:
    """Downgrade schema."""
    # Tanpa baris tersimpan, versi lama memakai nilai bawaannya (5 menit).
    pass
