"""Penjadwalan antrean cucian: Least Slack Time (LST).

slack = sisa jam kerja sampai janji siap - taksiran waktu proses pesanan

Waktu proses memakai lama kerja dari katalog (ketetapan mitra) apa adanya, tidak dibagi ke
petugas: dikali jumlah (kemeja 1 jam/pcs), atau sekali per pesanan untuk layanan yang
waktunya tidak bergantung jumlah (gordyn 2 hari). Kiloan "per 7 kg" dan layanan per load
(sprei, selimut) dihitung per putaran mesin: load pesanan dibagi ke mesin cuci yang tersedia,
jadi 24 kg (3 load) dengan 4 mesin tetap 1 putaran, tapi bila mesin tinggal 2 menjadi 2 putaran.
Layanan tanpa lama kerja ditaksir dari berat: jumlah load -> siklus cuci/kering di mesin yang
tersedia, ditambah setrika manual per kg/pcs yang dibagi ke petugas yang bertugas.

Slack terkecil dikerjakan duluan, jadi pesanan berat yang janjinya sudah dekat naik ke atas,
sedangkan pesanan ringan yang janjinya masih jauh boleh menunggu. Express tidak diberi jalur
khusus: janjinya yang pendek otomatis membuat slack-nya kecil.

Mencuci tidak bisa disela di tengah siklus (non-preemptive), jadi pesanan yang sudah
diproses selalu tetap di depan dan tidak disalip pesanan baru.

Peringatan kapasitas (tidak mengubah urutan): pesanan yang sedang diproses memakai mesin cuci
dan pengeringnya sampai tahap mesinnya selesai (dihitung sejak mulai dikerjakan), dan pesanan tanpa
mesin (satuan, dry clean) memakai satu petugas sampai selesai. Untuk pesanan yang menunggu, waktu
sampai mesin atau petugas yang dibutuhkannya kosong dilaporkan sebagai waktu tunggu, dan pesanan
bisa telat bila waktu tunggu lebih besar dari slack-nya. Waktu tunggu sengaja tidak masuk ke slack:
pesanan yang mesinnya penuh tidak bisa dikerjakan sekarang, jadi tidak boleh naik ke nomor teratas
dan menyalip pesanan yang bisa langsung dikerjakan.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db import utcnow
from app.models import ACTIVE_STATUSES, CatalogUnit, Order, OrderStatus, ServiceCatalog
from app.services.app_settings import day_ops_lookup, load_app_config
from app.services.operations import (
    DEFAULT_WORK_RATES,
    DRYER_PROCESSES,
    HAND_KILOAN_PROCESSES,
    IRONING_PROCESSES,
    KILOAN_UNIT_KG,
    DayOps,
    DayOpsLookup,
    WorkRates,
    add_work_hours,
    local_date,
    subtract_work_hours,
    work_hours_between,
)


class ItemLike(Protocol):
    catalog_code: str
    process: str
    weight_kg: float | None
    qty_pcs: int | None
    machine_loads: int | None


@dataclass(frozen=True)
class ItemWork:
    """Lama kerja dari katalog: menit per satuan harga, atau per pesanan."""

    unit: CatalogUnit
    minutes: float
    per_order: bool = False

    def total_minutes(self, item: ItemLike) -> float:
        """Lama kerja di luar putaran mesin (kiloan/per load dihitung di work_parts)."""
        if self.per_order:
            return self.minutes
        if self.unit == CatalogUnit.PCS:
            qty = float(item.qty_pcs or 0)
        else:
            qty = float(item.weight_kg or 0)
        return qty * self.minutes


@dataclass(frozen=True)
class WorkParts:
    """Pekerjaan satu pesanan, dipisah per sumber daya."""

    wash_loads: int = 0
    dry_loads: int = 0
    # Setrika manual, dibagi ke petugas yang bertugas (menit untuk satu petugas).
    iron_minutes: float = 0.0
    # Lama kerja dari katalog, dipakai apa adanya (menit). Termasuk putaran mesin kiloan.
    catalog_minutes: float = 0.0
    # Putaran mesin dari lama kerja katalog (menit, sudah termasuk di catalog_minutes), dan
    # bagian cucinya saja (mesin cuci sudah kosong lagi saat cucian masuk pengering).
    round_minutes: float = 0.0
    wash_round_minutes: float = 0.0
    # Load yang butuh mesin cuci dan pengering: menentukan berapa mesin dipakai pesanan ini.
    machine_loads: int = 0
    dryer_loads: int = 0

    def hand_time(self, staff: int) -> float:
        """Menit kerja tangan: setrika dibagi petugas, lama kerja katalog tetap."""
        return self.iron_minutes / max(staff, 1) + self.catalog_minutes


def work_parts(
    items: Iterable[ItemLike],
    rates: WorkRates,
    item_work: Mapping[str, ItemWork] | None = None,
    washers: int = 1,
    dryers: int | None = None,
) -> WorkParts:
    wash_loads = dry_loads = 0
    iron = catalog = 0.0
    # Menit per load untuk layanan yang dihitung per putaran mesin. Load dari beberapa item dalam
    # satu pesanan berbagi mesin yang sama (CKL 7 kg + CKS 7 kg = 2 load, cukup 1 putaran).
    # Cucian yang dikeringkan dipecah: cuci di mesin cuci, sisanya di pengering. Data mitra:
    # Cuci saja 45 menit, CK 2 jam, jadi pengeringan 75 menit.
    wash_round: list[float] = []
    dry_round: list[float] = []
    for item in items:
        work = (item_work or {}).get(item.catalog_code)
        process = str(item.process)
        if work is not None and _per_round(work):
            minutes = work.minutes
            if process in HAND_KILOAN_PROCESSES and work.unit == CatalogUnit.KILOAN_7KG:
                # Lama kerja mitra per 7 kg = mesin + setrika/lipat 7 kg dengan tarif mitra.
                # Bagian mesin dipisah memakai tarif mitra itu (bukan tarif di pengaturan), supaya
                # mengubah kecepatan setrika tidak ikut memendekkan putaran mesin.
                minutes = max(minutes - DEFAULT_WORK_RATES.iron_minutes(KILOAN_UNIT_KG), 0.0)
                iron += rates.iron_minutes(float(item.weight_kg or 0))
            loads = max(int(item.machine_loads or 0), 1)
            if process in DRYER_PROCESSES:
                wash = min(rates.wash_minutes_per_load, minutes)
                wash_round += [wash] * loads
                dry_round += [minutes - wash] * loads
            else:
                wash_round += [minutes] * loads
            continue
        if work is not None:
            catalog += work.total_minutes(item)
            continue
        loads = int(item.machine_loads or 0)
        wash_loads += loads
        if process in DRYER_PROCESSES:
            dry_loads += loads
        # Satuan tanpa lama kerja tidak punya taksiran (ditandai "Lama kerja kosong" di katalog).
        if process in IRONING_PROCESSES and item.weight_kg:
            iron += rates.iron_minutes(float(item.weight_kg))
    # 4 load dicuci sekaligus di 4 mesin cuci (1 putaran cuci), lalu bergantian di 3 pengering
    # (2 putaran kering).
    washing = _rounds(wash_round, washers)
    drying = _rounds(dry_round, dryers if dryers is not None else washers)
    return WorkParts(
        wash_loads,
        dry_loads,
        iron,
        catalog + washing + drying,
        washing + drying,
        washing,
        machine_loads=wash_loads + len(wash_round),
        dryer_loads=dry_loads + len(dry_round),
    )


def _rounds(loads: list[float], machines: int) -> float:
    """Total menit bila load diputar bergantian di `machines` mesin; load terlama duluan, tiap
    putaran selama load terlama di dalamnya."""
    loads = sorted(loads, reverse=True)
    step = max(machines, 1)
    return sum(loads[i] for i in range(0, len(loads), step))


def _per_round(work: ItemWork) -> bool:
    return work.unit in (CatalogUnit.KILOAN_7KG, CatalogUnit.LOAD) and not work.per_order


@dataclass(frozen=True)
class Workload:
    """Lama kerja satu pesanan bila dikerjakan dengan semua mesin dan petugas (jam)."""

    hours: float
    # Bagian yang memakai mesin cuci dan pengering, dikerjakan lebih dulu; wash_hours bagian
    # mesin cucinya saja.
    machine_hours: float
    # Jumlah mesin cuci dan pengering yang dipakai bersamaan (0 = tanpa mesin, mis. satuan).
    washers_used: int
    dryers_used: int = 0
    wash_hours: float = 0.0


def workload(
    items: Iterable[ItemLike],
    day: DayOps,
    rates: WorkRates,
    item_work: Mapping[str, ItemWork] | None = None,
) -> Workload:
    parts = work_parts(items, rates, item_work, day.washers_available, day.dryers_available)
    # Load dibagi ke mesin yang tersedia; mesin rusak semua (0) dianggap 1 agar tidak membagi 0.
    washers = max(day.washers_available, 1)
    dryers = max(day.dryers_available, 1)
    wash = math.ceil(parts.wash_loads / washers) * rates.wash_minutes_per_load
    dry = math.ceil(parts.dry_loads / dryers) * rates.dry_minutes_per_load
    hand = parts.hand_time(day.staff_on_duty)
    return Workload(
        hours=(wash + dry + hand) / 60,
        machine_hours=(wash + dry + parts.round_minutes) / 60,
        washers_used=min(parts.machine_loads, washers),
        dryers_used=min(parts.dryer_loads, dryers),
        wash_hours=(wash + parts.wash_round_minutes) / 60,
    )


def processing_hours(
    items: Iterable[ItemLike],
    day: DayOps,
    rates: WorkRates,
    item_work: Mapping[str, ItemWork] | None = None,
) -> float:
    """Lama kerja bila pesanan ini dikerjakan sendirian dengan semua mesin dan petugas."""
    return workload(items, day, rates, item_work).hours


def load_item_work(db: Session) -> dict[str, ItemWork]:
    rows = db.execute(
        select(
            ServiceCatalog.code,
            ServiceCatalog.unit,
            ServiceCatalog.work_minutes,
            ServiceCatalog.work_per_order,
        ).where(ServiceCatalog.work_minutes.is_not(None))
    )
    return {code: ItemWork(unit, minutes, per_order) for code, unit, minutes, per_order in rows}


def hours_until(deadline: datetime, now: datetime, day_ops: DayOpsLookup) -> float:
    """Sisa jam kerja sampai deadline; negatif bila sudah lewat."""
    if deadline >= now:
        return work_hours_between(now, deadline, day_ops)
    return -work_hours_between(deadline, now, day_ops)


@dataclass(frozen=True)
class ScheduledOrder:
    order: Order
    processing_hours: float
    # None = pesanan lama tanpa janji, ditaruh paling belakang.
    slack_hours: float | None
    # Batas paling lambat mulai dikerjakan agar selesai tepat janji (janji - lama kerja, jam kerja).
    latest_start_at: datetime | None = None
    # Jam kerja menunggu mesin/petugas kosong dari pesanan yang sedang diproses.
    wait_hours: float = 0.0
    # Yang ditunggu: "mesin" atau "petugas" (None = bisa langsung dikerjakan).
    wait_for: str | None = None
    # Pesanan yang sedang diproses: target selesai = mulai dikerjakan + lama kerja (jam kerja).
    # Lewat dari target berarti kemungkinan sudah selesai tapi belum ditandai Siap.
    target_done_at: datetime | None = None

    @property
    def started(self) -> bool:
        return self.order.status == OrderStatus.PROCESSING

    def rank(self) -> tuple[int, float, datetime, int]:
        slack = math.inf if self.slack_hours is None else self.slack_hours
        return (0 if self.started else 1, slack, self.order.received_at, self.order.id)


def started_at(order: Order) -> datetime | None:
    history = getattr(order, "history", None) or []
    times = [h.changed_at for h in history if h.to_status == OrderStatus.PROCESSING]
    return max(times) if times else None


@dataclass(frozen=True)
class Busy:
    """Sumber daya yang dipakai pesanan yang sedang diproses, sampai `hours` jam kerja lagi."""

    hours: float
    units: int


def free_after(busy: Iterable[Busy], total: int, need: int) -> float:
    """Jam kerja sampai `need` unit kosong dari `total`; 0 bila sudah cukup sekarang."""
    need = min(need, max(total, 1))
    running = sorted((b for b in busy if b.hours > 0), key=lambda b: b.hours)
    free = total - sum(b.units for b in running)
    wait = 0.0
    for b in running:
        if free >= need:
            break
        free += b.units
        wait = b.hours
    return wait


class InUse:
    """Mesin cuci, pengering, dan petugas yang dipakai pesanan yang sedang diproses, ditambah
    pesanan menunggu di urutan atas yang akan memakainya lebih dulu."""

    def __init__(self, day: DayOps) -> None:
        self.washers = max(day.washers_available, 1)
        self.dryers = max(day.dryers_available, 1)
        self.staff = max(day.staff_on_duty, 1)
        self.machines: list[Busy] = []
        self.dryer_busy: list[Busy] = []
        self.hands: list[Busy] = []

    def add(self, load: Workload, spent: float) -> None:
        """Pesanan yang sudah berjalan `spent` jam kerja."""
        if load.washers_used:
            self.machines.append(Busy(load.wash_hours - spent, load.washers_used))
            if load.dryers_used:
                self.dryer_busy.append(Busy(load.machine_hours - spent, load.dryers_used))
        else:
            self.hands.append(Busy(load.hours - spent, 1))

    def reserve(self, load: Workload, start: float) -> None:
        """Pesanan menunggu yang akan mulai `start` jam lagi memakai mesin/petugasnya."""
        self.add(load, -start)

    def wait(self, load: Workload) -> tuple[float, str | None]:
        """Jam kerja sampai pesanan baru bisa mulai, dan apa yang ditunggu."""
        if load.washers_used:
            wait = free_after(self.machines, self.washers, load.washers_used)
            if load.dryers_used:
                # Pengering baru dipakai setelah cucinya selesai.
                dryer = free_after(self.dryer_busy, self.dryers, load.dryers_used)
                wait = max(wait, dryer - load.wash_hours)
            return wait, "mesin" if wait > 0 else None
        if load.hours > 0:
            wait = free_after(self.hands, self.staff, 1)
            return wait, "petugas" if wait > 0 else None
        return 0.0, None


def schedule(
    orders: Iterable[Order],
    now: datetime,
    day_ops: DayOpsLookup,
    rates: WorkRates,
    item_work: Mapping[str, ItemWork] | None = None,
) -> list[ScheduledOrder]:
    """Urutkan dengan LST murni; waktu tunggu mesin/petugas hanya dilaporkan sebagai peringatan.

    Waktu tunggu tiap pesanan menunggu memperhitungkan pesanan yang sedang diproses dan pesanan
    di atasnya dalam antrean: dua cucian 21 kg Express sama-sama butuh ketiga pengering, jadi yang
    kedua baru bisa mulai setelah tahap mesin yang pertama selesai.
    """
    day = day_ops(local_date(now))
    in_use = InUse(day)
    loads: dict[int, Workload] = {}
    entries: list[ScheduledOrder] = []

    for order in orders:
        load = workload(order.items, day, rates, item_work)
        loads[id(order)] = load
        if order.status != OrderStatus.PROCESSING:
            entries.append(_entry(order, load, now, day_ops))
            continue
        begun = started_at(order)
        spent = work_hours_between(begun, now, day_ops) if begun is not None else 0.0
        in_use.add(load, spent)
        target = add_work_hours(begun, load.hours, day_ops) if begun is not None else None
        entries.append(replace(_entry(order, load, now, day_ops), target_done_at=target))

    entries.sort(key=ScheduledOrder.rank)
    out: list[ScheduledOrder] = []
    for entry in entries:
        if not entry.started:
            load = loads[id(entry.order)]
            wait, what = in_use.wait(load)
            in_use.reserve(load, wait)
            entry = replace(entry, wait_hours=round(wait, 2), wait_for=what)
        out.append(entry)
    return out


def wait_for_new_order(
    db: Session, items: Iterable[ItemLike], promise_hours: float, now: datetime | None = None
) -> tuple[Workload, float, str | None]:
    """Lama kerja pesanan baru dan waktu tunggunya bila diterima sekarang.

    Pesanan baru masuk antrean di belakang pesanan yang slack-nya tidak lebih besar, jadi mesin
    yang akan dipakai pesanan-pesanan itu ikut dihitung.
    """
    now = now or utcnow()
    config = load_app_config(db)
    day_ops = day_ops_lookup(db, config)
    day = day_ops(local_date(now))
    work = load_item_work(db)
    load = workload(items, day, config.work_rates, work)
    slack = promise_hours - load.hours
    in_use = InUse(day)
    for entry in schedule(_active(db), now, day_ops, config.work_rates, work):
        if entry.started:
            begun = started_at(entry.order)
            spent = work_hours_between(begun, now, day_ops) if begun is not None else 0.0
            in_use.add(workload(entry.order.items, day, config.work_rates, work), spent)
        # Slack di antrean sudah dibulatkan 2 desimal, jadi dibandingkan dengan pembulatan sama.
        elif entry.slack_hours is not None and entry.slack_hours <= round(slack, 2):
            in_use.reserve(
                workload(entry.order.items, day, config.work_rates, work), entry.wait_hours
            )
    return (load, *in_use.wait(load))


def _entry(
    order: Order,
    load: Workload,
    now: datetime,
    day_ops: DayOpsLookup,
) -> ScheduledOrder:
    slack = latest_start = None
    if order.promised_ready_at is not None:
        slack = hours_until(order.promised_ready_at, now, day_ops) - load.hours
        latest_start = subtract_work_hours(order.promised_ready_at, load.hours, day_ops)
    return ScheduledOrder(
        order,
        round(load.hours, 2),
        None if slack is None else round(slack, 2),
        latest_start,
    )


def active_schedule(db: Session, now: datetime | None = None) -> list[ScheduledOrder]:
    now = now or utcnow()
    config = load_app_config(db)
    return schedule(
        _active(db), now, day_ops_lookup(db, config), config.work_rates, load_item_work(db)
    )


def _active(db: Session) -> list[Order]:
    return list(
        db.scalars(
            select(Order)
            .where(Order.status.in_(ACTIVE_STATUSES))
            .options(selectinload(Order.items), selectinload(Order.history))
        )
    )


def active_orders(db: Session, now: datetime | None = None) -> list[Order]:
    return [s.order for s in active_schedule(db, now)]
