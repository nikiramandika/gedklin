"""setrika dari data mitra: 7,5 menit + 7,5 menit/kg

- Data mitra: setrika 1 kg 15 menit, 7 kg 1 jam. Garis lurusnya 7,5 menit persiapan per pesanan
  + 7,5 menit/kg. Tarif ini dipakai untuk Setrika saja dan untuk bagian setrika/lipat kiloan
  CKS/CKL, jadi lama kerja katalog SETRIKA (9 menit/kg) dikosongkan.
- Tarif setrika per kg yang sudah tersimpan diganti 7,5. Persiapan memakai nilai default (7,5)
  sampai diubah pemilik.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-29 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("UPDATE service_catalog SET work_minutes = NULL WHERE code = 'SETRIKA'")
    op.execute("UPDATE app_settings SET value = '7.5' WHERE key = 'iron_minutes_per_kg'")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE service_catalog SET work_minutes = 9 WHERE code = 'SETRIKA'")
    op.execute("DELETE FROM app_settings WHERE key = 'iron_base_minutes'")
