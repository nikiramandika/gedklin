from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import (
    Notification,
    NotificationStatus,
    NotificationType,
    OrderStatus,
)
from app.services.orders import OrderError, create_order, mark_followups, normalize_phone
from app.services.pricing import ItemRequest
from app.workers.tasks import send_notification
from tests.conftest import new_order


def advance(client: TestClient, headers: dict, order_id: int, *statuses: str) -> dict:
    body: dict = {}
    for s in statuses:
        body_in: dict = {"to_status": s}
        if s == "PICKED_UP":
            body_in["payment_method"] = "CASH"
        res = client.post(f"/orders/{order_id}/status", json=body_in, headers=headers)
        assert res.status_code == 200, res.text
        body = res.json()
    return body


def test_create_order_with_items_prices_and_promise(
    client: TestClient, cashier: dict, db: Session
) -> None:
    items = [
        {"catalog_code": "CKS", "weight_kg": 8},
        {"catalog_code": "KEMEJA_PANJANG", "qty_pcs": 2},
    ]
    order = new_order(client, cashier, items=items, is_express=True)
    # Express hanya untuk CKS: 55.000 x 2 + kemeja tetap Reguler 34.000.
    assert order["price_total"] == 144_000
    assert [
        (i["catalog_code"], i["machine_loads"], i["extra_kg"], i["is_express"])
        for i in order["items"]
    ] == [
        ("CKS", 2, 1, True),
        ("KEMEJA_PANJANG", None, None, False),
    ]
    assert order["customer"]["phone_wa"] == "6281234567890"
    assert len(order["tracking_code"]) == 10
    assert order["next_status"] == "PROCESSING"
    assert order["promised_ready_at"] is not None
    assert "predicted_ready_at" not in order


def test_quote_endpoint_and_validation(client: TestClient, cashier: dict) -> None:
    body: dict = {"is_express": False, "items": [{"catalog_code": "SETRIKA", "weight_kg": 3}]}
    res = client.post("/orders/quote", json=body, headers=cashier)
    assert res.status_code == 200, res.text
    assert res.json()["total"] == 25_000  # minimal 5 kg

    express_c = {"is_express": True, "items": [{"catalog_code": "C", "weight_kg": 5}]}
    res = client.post("/orders/quote", json=express_c, headers=cashier)
    assert res.status_code == 422 and "Express hanya" in res.json()["detail"]

    # CKS Express janji 4 jam. Mesin 7 kg, 3 pengering: 21 kg = 3 load = 1 putaran (2 jam)
    # + setrika 21 x 60/7 = 180/2 menit = 3 jam 30 menit.
    express_cks = {"is_express": True, "items": [{"catalog_code": "CKS", "weight_kg": 21}]}
    assert client.post("/orders/quote", json=express_cks, headers=cashier).status_code == 200
    # 24 kg = 4 load: cuci sekaligus (45 menit), pengering hanya 3 -> 2 putaran kering (150 menit)
    # + setrika 24 x 60/7 / 2 = ±103 menit = 4 jam 58 menit.
    express_cks["items"][0]["weight_kg"] = 24
    res = client.post("/orders/quote", json=express_cks, headers=cashier)
    assert res.status_code == 422, res.text
    assert "4 jam 58 menit" in res.json()["detail"]
    assert "maksimal 21 kg" in res.json()["detail"]
    # CKL Express janji 3 jam: paling berat 14 kg (2 jam + lipat 14 x 60/7 / 2 = 60 menit).
    express_ckl = {"is_express": True, "items": [{"catalog_code": "CKL", "weight_kg": 24}]}
    res = client.post("/orders/quote", json=express_ckl, headers=cashier)
    assert res.status_code == 422 and "maksimal 14 kg" in res.json()["detail"]
    express_ckl["items"][0]["weight_kg"] = 14
    assert client.post("/orders/quote", json=express_ckl, headers=cashier).status_code == 200
    express_ckl["is_express"] = False
    express_ckl["items"][0]["weight_kg"] = 40
    assert client.post("/orders/quote", json=express_ckl, headers=cashier).status_code == 200

    body["items"] = [{"catalog_code": "CKS"}]
    res = client.post("/orders/quote", json=body, headers=cashier)
    assert res.status_code == 422 and "berat" in res.json()["detail"]
    order = {**body, "customer_name": "A", "customer_phone": "081234567890"}
    assert client.post("/orders", json=order, headers=cashier).status_code == 422


def test_promise_after_closing_moves_to_next_opening(db: Session) -> None:
    # Selasa 18.00 WIB + CKL 3 hari = Jumat 18.00, lewat jam tutup -> Sabtu 08.00 WIB.
    order = create_order(
        db,
        customer_name="Budi",
        customer_phone="081234567890",
        is_express=False,
        items=[ItemRequest("CKL", weight_kg=5)],
        user=None,
        now=datetime(2026, 10, 20, 11, 0, tzinfo=UTC),
    )
    assert order.promised_ready_at == datetime(2026, 10, 24, 1, 0, tzinfo=UTC)


def test_flow_and_ready_notification_sent_once(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier)
    res = client.post(f"/orders/{order['id']}/status", json={"to_status": "READY"}, headers=cashier)
    assert res.status_code == 409

    body = advance(client, cashier, order["id"], "PROCESSING")
    assert body["next_status"] == "READY"
    body = advance(client, cashier, order["id"], "READY")
    assert body["ready_at"] is not None
    assert body["ready_notif_sent"] is True

    notifs = list(
        db.scalars(
            select(Notification)
            .where(Notification.order_id == order["id"])
            .order_by(Notification.id)
        )
    )
    assert [(n.type, n.status) for n in notifs] == [
        (NotificationType.RECEIPT, NotificationStatus.SENT),
        (NotificationType.READY, NotificationStatus.SENT),
    ]

    assert send_notification.apply(args=[notifs[1].id]).get() == "already-sent"

    db.add(Notification(order_id=order["id"], type=NotificationType.READY))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    body = advance(client, cashier, order["id"], "PICKED_UP")
    assert body["picked_up_at"] is not None and body["next_status"] is None


def test_queue_endpoint_sorted_by_least_slack(client: TestClient, cashier: dict) -> None:
    a = new_order(client, cashier, customer_phone="081111111111")
    b = new_order(client, cashier, customer_phone="082222222222", is_express=True)
    c = new_order(client, cashier, customer_phone="083333333333")
    d = new_order(client, cashier, customer_phone="084444444444", is_express=True)
    queue = client.get("/orders/queue", headers=cashier).json()
    # Janji Express lebih pendek, jadi slack-nya lebih kecil; sisanya urut janji terdekat.
    assert [o["id"] for o in queue] == [b["id"], d["id"], a["id"], c["id"]]
    assert [o["queue_position"] for o in queue] == [1, 2, 3, 4]
    slacks = [o["slack_hours"] for o in queue]
    assert slacks == sorted(slacks)
    assert all(o["processing_hours"] > 0 for o in queue)
    # Di luar antrean, kolom penjadwalan tidak diisi.
    assert client.get(f"/orders/{a['id']}", headers=cashier).json()["slack_hours"] is None


def test_receipt_sent_automatically_once_on_create(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier)

    notifs = list(db.scalars(select(Notification).where(Notification.order_id == order["id"])))
    assert [(n.type, n.status) for n in notifs] == [
        (NotificationType.RECEIPT, NotificationStatus.SENT)
    ]
    assert notifs[0].provider_msg_id

    db.add(Notification(order_id=order["id"], type=NotificationType.RECEIPT))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_receipt_shows_promise_as_estimate(db: Session) -> None:
    from app.services.notifications import receipt_message
    from app.services.operations import DEFAULT_OUTLET

    order = create_order(
        db,
        customer_name="Budi",
        customer_phone="081234567890",
        is_express=False,
        items=[ItemRequest("CKL", weight_kg=5)],
        user=None,
        # Selasa 20/10/2026 09.00 WIB + 72 jam (CKL 3 hari).
        now=datetime(2026, 10, 20, 2, 0, tzinfo=UTC),
    )
    assert "Perkiraan siap: Jumat, 23/10/2026 09:00 WIB" in receipt_message(order, DEFAULT_OUTLET)


def test_legacy_delay_notification_is_not_sent(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier)
    notif = Notification(order_id=order["id"], type=NotificationType.DELAY)
    db.add(notif)
    db.commit()
    assert send_notification.apply(args=[notif.id]).get() == "obsolete"
    db.refresh(notif)
    assert notif.status == NotificationStatus.FAILED


def test_followup_marked_after_three_days_without_whatsapp(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier)
    advance(client, cashier, order["id"], "PROCESSING", "READY")

    assert mark_followups(db, utcnow() + timedelta(days=2)) == 0
    assert mark_followups(db, utcnow() + timedelta(days=4)) == 1

    followups = client.get("/followups", headers=cashier).json()
    assert [o["id"] for o in followups] == [order["id"]]
    types = set(db.scalars(select(Notification.type).where(Notification.order_id == order["id"])))
    assert types == {NotificationType.RECEIPT, NotificationType.READY}

    advance(client, cashier, order["id"], "PICKED_UP")
    assert client.get("/followups", headers=cashier).json() == []


def test_public_tracking_has_no_personal_data(client: TestClient, cashier: dict) -> None:
    order = new_order(client, cashier, customer_name="Siti Aminah")
    res = client.get(f"/public/track/{order['tracking_code'].lower()}")
    assert res.status_code == 200
    text = res.text
    # Nama hanya tampil samaran; nomor HP dan objek pelanggan tidak pernah dikirim.
    assert "Siti" not in text and "Aminah" not in text and "6281234567890" not in text
    assert res.json()["customer_name"] == "Si** A."
    assert "customer" not in res.json() and "phone_wa" not in text
    assert res.json()["history"][0]["to_status"] == OrderStatus.RECEIVED.value
    assert res.json()["items"] == [
        {"name": "Cuci + Kering + Lipat", "weight_kg": 5.0, "qty_pcs": None}
    ]

    assert client.get("/public/track/TIDAKADA00").status_code == 404


def test_role_access(client: TestClient, cashier: dict, staff: dict, owner: dict) -> None:
    assert client.get("/dashboard/summary", headers=cashier).status_code == 403
    assert client.get("/dashboard/summary", headers=owner).status_code == 200
    assert client.get("/settings", headers=cashier).status_code == 403
    assert client.post("/orders", json={}, headers=staff).status_code == 403
    assert client.get("/followups", headers=staff).status_code == 403
    assert client.get("/orders/queue").status_code == 401


def test_receipt_contains_whatsapp_link(client: TestClient, cashier: dict) -> None:
    order = new_order(client, cashier)
    res = client.get(f"/orders/{order['id']}/receipt", headers=cashier).json()
    assert res["whatsapp_link"].startswith("https://wa.me/6281234567890?text=")
    assert "Cuci + Kering + Lipat 5 kg: Rp25.000" in res["message"]
    assert "Total: Rp25.000" in res["message"]
    assert order["tracking_code"] in res["tracking_url"]


def test_owner_changes_price_and_express_multiplier(
    client: TestClient, owner: dict, cashier: dict
) -> None:
    body = {"is_express": True, "items": [{"catalog_code": "CKL", "weight_kg": 5}]}
    assert client.post("/orders/quote", json=body, headers=cashier).json()["total"] == 50_000

    res = client.put("/settings", json={"express_multiplier": 1.5}, headers=owner)
    assert res.status_code == 200 and res.json()["express_multiplier"] == 1.5
    res = client.put("/catalog/CKL", json={"price": 30_000}, headers=owner)
    assert res.status_code == 200
    assert client.post("/orders/quote", json=body, headers=cashier).json()["total"] == 45_000

    assert client.put("/catalog/CKL", json={"price": 1}, headers=cashier).status_code == 403

    res = client.put("/catalog/DC_SONGKET", json={"is_active": True}, headers=owner)
    assert res.status_code == 422
    res = client.put(
        "/catalog/DC_SONGKET", json={"price": 50_000, "is_active": True}, headers=owner
    )
    assert res.status_code == 200 and res.json()["is_active"] is True
    client.put("/catalog/CKL", json={"is_active": False}, headers=owner)
    codes = [c["code"] for c in client.get("/catalog", headers=cashier).json()]
    assert "CKL" not in codes and "CKS" in codes


def test_daily_operations_capacity_and_promises(client: TestClient, owner: dict) -> None:
    body = {
        "is_open": True,
        "staff_on_duty": 1,
        "washers_available": 3,
        "dryers_available": 2,
        "open_time": "08:00",
        "close_time": "17:00",
        "machine_issue_note": "1 mesin cuci rusak",
    }
    res = client.put("/daily-operations/2026-10-20", json=body, headers=owner)
    assert res.status_code == 200, res.text
    assert res.json()["washers_available"] == 3

    catalog = {c["code"]: c for c in client.get("/catalog", headers=owner).json()}
    # Data mitra: CKS 3 hari, Express 4 jam.
    assert (catalog["CKS"]["promise_hours"], catalog["CKS"]["express_promise_hours"]) == (72, 4)
    express = {code for code, c in catalog.items() if c["express_promise_hours"] is not None}
    assert express == {"CK", "CKL", "CKS"}
    # Layanan tanpa Express tidak menyimpan janji Express.
    res = client.put(
        "/catalog/C", json={"promise_hours": 36, "express_promise_hours": 24}, headers=owner
    )
    assert res.status_code == 200
    assert (res.json()["promise_hours"], res.json()["express_promise_hours"]) == (36, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0812-3456-7890", "6281234567890"),
        ("+62 812-3456-789", "628123456789"),
        ("(0812) 3456 7890", "6281234567890"),
        ("812345678", "62812345678"),
    ],
)
def test_normalize_phone_accepts_mobile_numbers(raw: str, expected: str) -> None:
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "08abc123def4567",
        "021 5551234",
        "0812",
        "0899 9999 9999 99",
        "+1 415 555 0100",
        "0812-3456-7890 ext",
    ],
)
def test_normalize_phone_rejects_junk(raw: str) -> None:
    with pytest.raises(OrderError):
        normalize_phone(raw)


def test_create_order_rejects_invalid_phone(client: TestClient, cashier: dict) -> None:
    payload = {
        "customer_name": "Budi",
        "customer_phone": "08abc123def4567",
        "is_express": False,
        "items": [{"catalog_code": "CKL", "weight_kg": 5}],
    }
    res = client.post("/orders", json=payload, headers=cashier)
    assert res.status_code == 422 and "Nomor WhatsApp" in res.json()["detail"]


def test_customer_without_whatsapp_gets_no_wa_and_may_use_landline(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier, customer_phone="021-555-1234", customer_has_whatsapp=False)
    assert order["customer"]["has_whatsapp"] is False
    assert order["customer"]["phone_wa"] == "62215551234"
    advance(client, cashier, order["id"], "PROCESSING", "READY")
    notifs = db.scalars(select(Notification).where(Notification.order_id == order["id"]))
    assert list(notifs) == []

    found = client.get("/orders/customers/lookup?phone=021 555 1234", headers=cashier).json()
    assert found["has_whatsapp"] is False


def test_landline_still_rejected_when_customer_uses_whatsapp(
    client: TestClient, cashier: dict
) -> None:
    payload = {
        "customer_name": "Budi",
        "customer_phone": "021-555-1234",
        "items": [{"catalog_code": "CKL", "weight_kg": 5}],
    }
    assert client.post("/orders", json=payload, headers=cashier).status_code == 422


def test_queued_notification_skipped_after_customer_drops_whatsapp(
    client: TestClient, cashier: dict, db: Session
) -> None:
    order = new_order(client, cashier)
    res = client.patch(
        f"/customers/{order['customer']['id']}", json={"has_whatsapp": False}, headers=cashier
    )
    assert res.status_code == 200 and res.json()["has_whatsapp"] is False
    notif = Notification(order_id=order["id"], type=NotificationType.READY)
    db.add(notif)
    db.commit()
    assert send_notification.apply(args=[notif.id]).get() == "no-whatsapp"


def test_turning_whatsapp_on_requires_mobile_number(client: TestClient, cashier: dict) -> None:
    order = new_order(client, cashier, customer_phone="021-555-1234", customer_has_whatsapp=False)
    res = client.patch(
        f"/customers/{order['customer']['id']}", json={"has_whatsapp": True}, headers=cashier
    )
    assert res.status_code == 422


def test_quote_warns_when_express_must_wait_for_machines(client: TestClient, cashier: dict) -> None:
    express = {"is_express": True, "items": [{"catalog_code": "CKL", "weight_kg": 5}]}
    assert client.post("/orders/quote", json=express, headers=cashier).json()["warning"] is None
    # Tiga cucian sedang diproses: ketiga pengering terpakai sampai tahap mesinnya selesai.
    for phone in ("081111111111", "082222222222", "083333333333"):
        order = new_order(client, cashier, customer_phone=phone)
        advance(client, cashier, order["id"], "PROCESSING")
    res = client.post("/orders/quote", json=express, headers=cashier)
    assert res.status_code == 200, res.text
    warning = res.json()["warning"]
    # Pengering kosong 2 jam lagi; cucian baru masuk pengering setelah dicuci 45 menit.
    assert warning and "baru bisa mulai ±1 jam 15 menit" in warning and "bisa telat" in warning
    # Reguler masih longgar: tidak perlu peringatan.
    express["is_express"] = False
    assert client.post("/orders/quote", json=express, headers=cashier).json()["warning"] is None
    # Antrean menampilkan target selesai pesanan yang sedang diproses.
    queue = client.get("/orders/queue", headers=cashier).json()
    assert all(o["target_done_at"] for o in queue if o["status"] == "PROCESSING")


def test_second_express_warns_even_before_first_is_processed(
    client: TestClient, cashier: dict
) -> None:
    # Satu cucian CKS 21 kg Express (3 load) memakai ketiga pengering selama tahap mesin 2 jam.
    express = {"is_express": True, "items": [{"catalog_code": "CKS", "weight_kg": 21}]}
    assert client.post("/orders/quote", json=express, headers=cashier).json()["warning"] is None
    new_order(client, cashier, **express)
    # Yang pertama belum diproses, tapi sudah antre lebih dulu: yang kedua harus menunggu.
    res = client.post("/orders/quote", json=express, headers=cashier)
    warning = res.json()["warning"]
    # Pengering kosong 2 jam lagi; cucian baru masuk pengering setelah dicuci 45 menit.
    assert warning and "baru bisa mulai ±1 jam 15 menit" in warning and "bisa telat" in warning
    order = new_order(client, cashier, customer_phone="082222222222", **express)
    # Urutan tetap LST, tapi antrean memberi tahu yang kedua harus menunggu mesin.
    queue = client.get("/orders/queue", headers=cashier).json()
    second = next(o for o in queue if o["id"] == order["id"])
    assert (second["wait_hours"], second["wait_for"]) == (1.25, "mesin")
