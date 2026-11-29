"""setrika dari data mitra: 7 kg per jam, tanpa waktu persiapan

Konfirmasi mitra: setrika dikerjakan 7 kg per jam, jadi per kg tinggal dibagi (60/7 menit).
Angka 1 kg 15 menit dan waktu persiapan 7,5 menit per pesanan dari 0016 keliru, sehingga
pengaturan persiapan dihapus dan tarif per kg yang tersimpan diganti.

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-30 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0020'
down_revision: Union[str, Sequence[str], None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("DELETE FROM app_settings WHERE key = 'iron_base_minutes'")
    op.execute(f"UPDATE app_settings SET value = '{60 / 7:.15g}' WHERE key = 'iron_minutes_per_kg'")


def downgrade() -> None:
    """Downgrade schema."""
    # Tanpa baris persiapan tersimpan, versi lama memakai nilai bawaannya (7,5 menit).
    op.execute("UPDATE app_settings SET value = '7.5' WHERE key = 'iron_minutes_per_kg'")
