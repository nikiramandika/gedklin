from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta

import pytest

from app.models import CatalogUnit, OrderStatus
from app.services.operations import DEFAULT_DAY_OPS, DayOps, WorkRates
from app.services.queue import ItemWork, hours_until, processing_hours, schedule

RATES = WorkRates(
    wash_minutes_per_load=60,
    dry_minutes_per_load=60,
    iron_minutes_per_kg=10,
)
# Selasa 20/10/2026 09.00 WIB.
NOW = datetime(2026, 10, 20, 2, 0, tzinfo=UTC)


def always(ops: DayOps = DEFAULT_DAY_OPS):  # noqa: ANN201
    return lambda d: ops


@dataclass
class Item:
    process: str
    weight_kg: float | None = None
    qty_pcs: int | None = None
    machine_loads: int | None = None
    catalog_code: str = ""


def kiloan(process: str, kg: float) -> Item:
    return Item(process, weight_kg=kg, machine_loads=max(1, -(-int(kg) // 8)))


_ids = iter(range(1, 1000))


@dataclass
class FakeOrder:
    code: str
    items: list[Item]
    promised_ready_at: datetime | None
    status: OrderStatus = OrderStatus.RECEIVED
    received_at: datetime = NOW - timedelta(hours=1)
    id: int = field(default_factory=lambda: next(_ids))
    history: list["History"] = field(default_factory=list)


@dataclass
class History:
    to_status: OrderStatus
    changed_at: datetime


def codes(orders: list[FakeOrder]) -> list[str]:
    return [s.order.code for s in schedule(orders, NOW, always(), RATES)]


def test_processing_hours_from_weight_loads_and_ironing() -> None:
    # 20 kg CKL = 3 load: muat di 4 mesin cuci & 3 pengering, jadi 1 siklus cuci + 1 kering.
    assert processing_hours([kiloan("CKL", 20)], DEFAULT_DAY_OPS, RATES) == 2
    # 10 kg CKS = 2 load + setrika 10 kg x 10 menit dibagi 2 petugas = 50 menit.
    assert processing_hours([kiloan("CKS", 10)], DEFAULT_DAY_OPS, RATES) == pytest.approx(170 / 60)
    # Cuci saja tanpa pengering. Satuan tanpa lama kerja di katalog tidak punya taksiran.
    assert processing_hours([kiloan("C", 5)], DEFAULT_DAY_OPS, RATES) == 1
    assert processing_hours([Item("SATUAN", qty_pcs=4)], DEFAULT_DAY_OPS, RATES) == 0


def test_fewer_machines_make_heavy_orders_take_longer() -> None:
    one_washer = DayOps(washers_available=1, dryers_available=1)
    assert processing_hours([kiloan("CKL", 20)], one_washer, RATES) == 6


def test_heavy_order_near_promise_goes_before_lighter_order_with_earlier_promise() -> None:
    # Ringan: janji 3 jam lagi, proses 2 jam -> slack 1 jam.
    light = FakeOrder("RINGAN", [kiloan("CKL", 4)], NOW + timedelta(hours=3))
    # Berat: janji 4,5 jam lagi, proses 4 jam (cuci, kering, setrika 24 kg) -> slack 0,5 jam.
    heavy = FakeOrder("BERAT", [kiloan("CKS", 24)], NOW + timedelta(hours=4.5))
    entries = schedule([light, heavy], NOW, always(), RATES)
    assert [e.order.code for e in entries] == ["BERAT", "RINGAN"]
    assert [e.slack_hours for e in entries] == [0.5, 1.0]
    assert [e.processing_hours for e in entries] == [4.0, 2.0]


def test_express_needs_no_special_lane_because_its_promise_is_shorter() -> None:
    regular = FakeOrder("REG", [kiloan("CKL", 5)], NOW + timedelta(hours=47))
    express = FakeOrder("EXP", [kiloan("CKL", 5)], NOW + timedelta(hours=23))
    assert codes([regular, express]) == ["EXP", "REG"]


def test_regular_close_to_promise_goes_before_new_express() -> None:
    regular = FakeOrder("REGMEPET", [kiloan("CKL", 5)], NOW + timedelta(hours=3))
    express = FakeOrder("EXPBARU", [kiloan("CKL", 5)], NOW + timedelta(hours=24))
    assert codes([express, regular]) == ["REGMEPET", "EXPBARU"]


def test_processing_order_is_not_overtaken() -> None:
    started = FakeOrder(
        "PROSES", [kiloan("CKL", 5)], NOW + timedelta(hours=40), status=OrderStatus.PROCESSING
    )
    urgent = FakeOrder("MENDESAK", [kiloan("CKL", 5)], NOW + timedelta(hours=1))
    assert codes([urgent, started]) == ["PROSES", "MENDESAK"]


def test_overdue_orders_have_negative_slack_and_most_late_first() -> None:
    late = FakeOrder("TELAT2", [kiloan("CKL", 5)], NOW - timedelta(minutes=30))
    later = FakeOrder("TELAT1", [kiloan("CKL", 5)], NOW - timedelta(minutes=10))
    entries = schedule([later, late], NOW, always(), RATES)
    assert [e.order.code for e in entries] == ["TELAT2", "TELAT1"]
    assert entries[0].slack_hours == pytest.approx(-2.5)


def test_orders_without_promise_go_last_and_ties_are_fifo() -> None:
    legacy = FakeOrder("LAMA", [kiloan("CKL", 5)], None, received_at=NOW - timedelta(days=2))
    first = FakeOrder("A", [kiloan("CKL", 5)], NOW + timedelta(hours=10), received_at=NOW)
    second = FakeOrder("B", [kiloan("CKL", 5)], NOW + timedelta(hours=10), received_at=NOW)
    second.received_at = NOW + timedelta(minutes=1)
    assert codes([legacy, second, first]) == ["A", "B", "LAMA"]


def test_slack_counts_only_open_hours() -> None:
    # Selasa 16.00 -> Rabu 09.00: 1 jam (16-17) + 1 jam (08-09).
    tuesday_4pm = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    wednesday_9am = datetime(2026, 10, 21, 2, 0, tzinfo=UTC)
    assert hours_until(wednesday_9am, tuesday_4pm, always()) == 2
    assert hours_until(tuesday_4pm, wednesday_9am, always()) == -2
    short = DayOps(close_time=time(12, 0))
    assert hours_until(wednesday_9am, tuesday_4pm, always(short)) == 1


def test_latest_start_steps_back_over_closed_hours() -> None:
    # Janji Rabu 09.00, lama kerja 2 jam (CKL 5 kg): mundur ke 08.00, lalu ke Selasa 16.00.
    wednesday_9am = datetime(2026, 10, 21, 2, 0, tzinfo=UTC)
    order = FakeOrder("BESOK", [kiloan("CKL", 5)], wednesday_9am)
    (entry,) = schedule([order], NOW, always(), RATES)
    assert entry.latest_start_at == datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    # Slack = jarak jam kerja dari sekarang sampai batas mulai itu.
    assert entry.slack_hours == hours_until(entry.latest_start_at, NOW, always()) == 7


def test_catalog_work_minutes_are_used_as_is() -> None:
    work = {
        "BEDCOVER": ItemWork(CatalogUnit.PCS, 150),
        "GORDYN": ItemWork(CatalogUnit.KG, 20),
        "SPREI": ItemWork(CatalogUnit.LOAD, 90),
        "BONEKA": ItemWork(CatalogUnit.PCS, 60),
    }
    bedcover = Item("CKL", qty_pcs=2, catalog_code="BEDCOVER")
    gordyn = Item("CKL", weight_kg=6, catalog_code="GORDYN")
    sprei = Item("CKL", weight_kg=10, machine_loads=2, catalog_code="SPREI")
    boneka = Item("SATUAN", qty_pcs=1, catalog_code="BONEKA")
    # Dulu bed cover dan gordyn terhitung 0 jam karena tidak menghasilkan load mesin.
    assert processing_hours([bedcover], DEFAULT_DAY_OPS, RATES) == 0
    # Lama kerja katalog x jumlah, tidak dibagi ke petugas.
    assert processing_hours([bedcover], DEFAULT_DAY_OPS, RATES, work) == 5
    assert processing_hours([gordyn], DEFAULT_DAY_OPS, RATES, work) == 2
    # Per load dihitung per putaran: 2 load di 4 mesin = 1 putaran (cuci 60 + kering 30 menit).
    assert processing_hours([sprei], DEFAULT_DAY_OPS, RATES, work) == 1.5
    # 1 mesin cuci: 2 putaran cuci (2 x 60), keringnya tetap 1 putaran di 3 pengering (30).
    assert processing_hours([sprei], DayOps(washers_available=1), RATES, work) == 2.5
    assert processing_hours([boneka], DEFAULT_DAY_OPS, RATES, work) == 1
    assert processing_hours([boneka], DayOps(staff_on_duty=4), RATES, work) == 1
    # Item kiloan tanpa lama kerja sendiri tetap dihitung dari mesin, lalu dijumlah.
    mixed = [boneka, kiloan("CKL", 5)]
    assert processing_hours(mixed, DEFAULT_DAY_OPS, RATES, work) == 3


def test_kiloan_counts_machine_rounds_and_per_order_is_fixed() -> None:
    work = {
        "CKL": ItemWork(CatalogUnit.KILOAN_7KG, 180),
        "GORDYN": ItemWork(CatalogUnit.KG, 1080, per_order=True),
    }

    def ckl(kg: float) -> Item:
        return Item("CKL", weight_kg=kg, machine_loads=max(1, -(-int(kg) // 8)), catalog_code="CKL")

    # Data mitra: CKL 3 jam per 7 kg = mesin 2 jam + lipat 7 kg 1 jam (7 kg per jam).
    mitra = MITRA
    one_staff = DayOps(staff_on_duty=1)
    assert processing_hours([ckl(7)], one_staff, mitra, work) == 3
    # 2 petugas berbagi lipat: 2 jam + 60/2 menit.
    assert processing_hours([ckl(7)], DEFAULT_DAY_OPS, mitra, work) == 2.5
    # 24 kg = 3 load, 1 putaran (2 jam) + lipat 24 x 60/7 menit dibagi 2 petugas.
    assert processing_hours([ckl(24)], DEFAULT_DAY_OPS, mitra, work) == pytest.approx(
        (120 + 24 * 60 / 7 / 2) / 60
    )
    # 40 kg = 5 load: 2 putaran cuci (2 x 45) + 2 putaran kering (2 x 75) + lipat 40 x 60/7 / 2.
    assert processing_hours([ckl(40)], DEFAULT_DAY_OPS, mitra, work) == pytest.approx(
        (240 + 40 * 60 / 7 / 2) / 60
    )
    # Mesin cuci tinggal 2: 3 load jadi 2 putaran cuci, keringnya tetap 1 putaran.
    two_washers = DayOps(washers_available=2)
    assert processing_hours([ckl(24)], two_washers, mitra, work) == pytest.approx(
        (165 + 24 * 60 / 7 / 2) / 60
    )
    # Cuci + Kering tanpa kerja tangan: murni per putaran.
    ck = {"CK": ItemWork(CatalogUnit.KILOAN_7KG, 120)}
    ck24 = Item("CK", weight_kg=24, machine_loads=3, catalog_code="CK")
    assert processing_hours([ck24], DEFAULT_DAY_OPS, mitra, ck) == 2
    # Gordyn 2 hari kerja (18 jam) per pesanan, berapa pun beratnya.
    for kg in (2, 9):
        gordyn = Item("CKL", weight_kg=kg, catalog_code="GORDYN")
        assert processing_hours([gordyn], DEFAULT_DAY_OPS, RATES, work) == 18


# ---------- Mesin bersama dan kapasitas yang sedang dipakai ----------

# Data mitra: cuci 45 menit + kering 75 menit, setrika 7 kg per jam.
MITRA = replace(
    RATES,
    wash_minutes_per_load=45,
    dry_minutes_per_load=75,
    iron_minutes_per_kg=60 / 7,
)
WORK = {
    "C": ItemWork(CatalogUnit.KILOAN_7KG, 45),
    "CK": ItemWork(CatalogUnit.KILOAN_7KG, 120),
    "CKL": ItemWork(CatalogUnit.KILOAN_7KG, 180),
    "CKS": ItemWork(CatalogUnit.KILOAN_7KG, 180),
    "KEMEJA": ItemWork(CatalogUnit.PCS, 60),
}


def item(code: str, kg: float = 0, pcs: int | None = None) -> Item:
    if pcs is not None:
        return Item("SATUAN", qty_pcs=pcs, catalog_code=code)
    return Item(code, weight_kg=kg, machine_loads=max(1, -(-int(kg) // 8)), catalog_code=code)


def test_dryers_limit_loads_per_round() -> None:
    # 4 load CK: dicuci sekaligus di 4 mesin (45 menit), lalu 3 pengering -> 2 putaran kering
    # (2 x 75 menit). Cuci saja (C) tidak butuh pengering.
    ck = Item("CK", weight_kg=28, machine_loads=4, catalog_code="CK")
    assert processing_hours([ck], DEFAULT_DAY_OPS, MITRA, WORK) == 3.25
    c = Item("C", weight_kg=28, machine_loads=4, catalog_code="C")
    assert processing_hours([c], DEFAULT_DAY_OPS, MITRA, WORK) == 0.75


def test_kiloan_items_in_one_order_share_machines() -> None:
    # CKL 7 kg + CKS 7 kg = 2 load, 1 putaran (2 jam) + lipat & setrika (60 + 60) / 2 petugas.
    both = [item("CKL", 7), item("CKS", 7)]
    assert processing_hours(both, DEFAULT_DAY_OPS, MITRA, WORK) == 3
    # Cuci 40 kg (5 load x 45 menit) + CK 7 kg (1 load x 120 menit) di 4 mesin: putaran pertama
    # selama load terlama (120), putaran kedua sisa 2 load cuci (45).
    mixed = [item("C", 40), item("CK", 7)]
    assert processing_hours(mixed, DEFAULT_DAY_OPS, MITRA, WORK) == pytest.approx(165 / 60)


def started(code: str, items: list[Item], minutes_ago: float) -> FakeOrder:
    return FakeOrder(
        code,
        items,
        NOW + timedelta(hours=40),
        status=OrderStatus.PROCESSING,
        history=[History(OrderStatus.PROCESSING, NOW - timedelta(minutes=minutes_ago))],
    )


def test_waiting_order_waits_for_machines_in_use() -> None:
    new = FakeOrder("BARU", [item("CKL", 7)], NOW + timedelta(hours=3))
    (alone,) = schedule([new], NOW, always(), MITRA, WORK)
    # Mesin kosong: 3 jam - 2,5 jam kerja.
    assert (alone.wait_hours, alone.wait_for, alone.slack_hours) == (0, None, 0.5)

    # Empat pesanan mulai 30 menit lalu: mesin cuci kosong 15 menit lagi (cuci 45 menit), tapi
    # ketiga pengering baru kosong 1,5 jam lagi; cucian baru masuk pengering setelah dicuci 45
    # menit, jadi harus menunggu 1,5 - 0,75 = 0,75 jam.
    busy = [started(f"P{i}", [item("CKL", 7)], 30) for i in range(4)]
    entries = schedule([new, *busy], NOW, always(), MITRA, WORK)
    waiting = entries[-1]
    assert waiting.order.code == "BARU"
    # Target selesai pesanan yang sedang diproses: mulai 08.30 + 2,5 jam kerja = 11.00.
    assert entries[0].target_done_at == NOW + timedelta(hours=2)
    assert (waiting.wait_hours, waiting.wait_for) == (0.75, "mesin")
    # Slack tetap LST murni; waktu tunggu 0,75 jam > slack 0,5 jam berarti bisa telat ±0,25 jam.
    assert waiting.slack_hours == 0.5
    # Batas mulai tetap janji - lama kerja.
    assert waiting.latest_start_at == alone.latest_start_at

    # Tiga pesanan: masih ada 1 mesin cuci kosong, tapi ketiga pengering terpakai.
    entries = schedule([new, *busy[:3]], NOW, always(), MITRA, WORK)
    assert (entries[-1].wait_hours, entries[-1].wait_for) == (0.75, "mesin")
    # Dua pesanan: mesin cuci dan pengering masih ada yang kosong, tidak perlu menunggu.
    entries = schedule([new, *busy[:2]], NOW, always(), MITRA, WORK)
    assert entries[-1].wait_hours == 0

    # Tahap mesin pesanan yang mulai kemarin sudah selesai, mesinnya dianggap kosong.
    done = [started(f"L{i}", [item("CKL", 7)], 24 * 60) for i in range(4)]
    assert schedule([new, *done], NOW, always(), MITRA, WORK)[-1].wait_hours == 0


def test_waiting_for_machines_does_not_change_order() -> None:
    # Kiloan yang mesinnya penuh tidak menyalip kemeja yang bisa langsung dikerjakan.
    busy = [started(f"P{i}", [item("CKL", 7)], 0) for i in range(4)]
    ckl = FakeOrder("CKL", [item("CKL", 7)], NOW + timedelta(hours=5.5))
    kemeja = FakeOrder("KEMEJA", [item("KEMEJA", pcs=3)], NOW + timedelta(hours=4.5))
    entries = schedule([ckl, kemeja, *busy], NOW, always(), MITRA, WORK)
    waiting = [e for e in entries if not e.started]
    assert [e.order.code for e in waiting] == ["KEMEJA", "CKL"]
    assert [(e.slack_hours, e.wait_hours) for e in waiting] == [(1.5, 0), (3, 1.25)]


def test_order_without_machine_waits_for_staff() -> None:
    # Janji 17.00: sisa 8 jam kerja.
    kemeja = FakeOrder("KEMEJA", [item("KEMEJA", pcs=1)], NOW + timedelta(hours=8))
    # Dua petugas masing-masing mengerjakan 2 kemeja (2 jam) yang baru dimulai.
    staff_busy = [started(f"S{i}", [item("KEMEJA", pcs=2)], 0) for i in range(2)]
    entry = schedule([kemeja, *staff_busy], NOW, always(), MITRA, WORK)[-1]
    assert (entry.wait_hours, entry.wait_for, entry.slack_hours) == (2, "petugas", 7)
    # Cucian kiloan yang sedang diproses memakai mesin, bukan menahan petugas satuan.
    machine_busy = [started("K", [item("CKL", 30)], 0)]
    assert schedule([kemeja, *machine_busy], NOW, always(), MITRA, WORK)[-1].wait_hours == 0
