"""Загрузка операций площадок: сырой слой → нормализация.

В прототипе ответы API Ozon и Wildberries имитируются файлами data/mock_api/*.json
(каждый файл — один запуск загрузчика за окно дат). Реальный загрузчик заменит
только чтение файла на HTTP-запросы; сырой слой и нормализация останутся теми же.

1. Сырой слой. Каждое событие сохраняется в raw_marketplace_events как есть.
   Ключ — (площадка, тип, внешний ID). Повтор того же события ничего не меняет;
   изменённое (другой payload_hash) — обновляется и снова ждёт нормализации.
2. Нормализация. Необработанные события превращаются в операции через upsert
   сервисного слоя: внешний ID товара → товар системы, внешний ID операции → запись.
   Ошибка (например, несопоставленный товар) сохраняется в событии; событие
   не теряется и обрабатывается повторно при следующей загрузке.
"""

import hashlib
import json
import sqlite3
from pathlib import Path

from app import services
from app.db import ROOT
from app.money import to_kopecks
from app.services import ValidationError

MOCK_API_DIR = ROOT / "data" / "mock_api"

# Порядок нормализации: возврат ссылается на продажу, поэтому продажи идут первыми.
_TYPE_ORDER = "CASE event_type WHEN 'sale' THEN 0 WHEN 'return' THEN 1 ELSE 2 END"


def list_batches() -> list[str]:
    return sorted(p.stem for p in MOCK_API_DIR.glob("*.json"))


def load_batch(name: str) -> dict:
    if name not in list_batches():
        raise ValidationError(f"Пакет {name!r} не найден")
    return json.loads((MOCK_API_DIR / f"{name}.json").read_text(encoding="utf-8"))


def import_batch(conn: sqlite3.Connection, name: str) -> dict:
    """Загружает пакет в сырой слой и нормализует необработанные события. Возвращает счётчики."""
    stats = save_raw_events(conn, load_batch(name)["marketplaces"])
    stats.update(normalize_pending(conn))
    return stats


def save_raw_events(conn: sqlite3.Connection, by_marketplace: dict[str, list[dict]]) -> dict:
    stats = {"new": 0, "changed": 0, "unchanged": 0}
    marketplaces = {r["code"]: r["id"] for r in conn.execute("SELECT id, code FROM marketplaces")}
    with conn:
        for code, events in by_marketplace.items():
            if code not in marketplaces:
                raise ValidationError(f"Неизвестная площадка {code!r}")
            for event in events:
                payload = json.dumps(event, ensure_ascii=False, sort_keys=True)
                payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                key = (marketplaces[code], event["type"], event["id"])
                existing = conn.execute(
                    "SELECT id, payload_hash FROM raw_marketplace_events "
                    "WHERE marketplace_id = ? AND event_type = ? AND external_id = ?",
                    key,
                ).fetchone()
                if existing is None:
                    conn.execute(
                        "INSERT INTO raw_marketplace_events "
                        "(marketplace_id, event_type, external_id, event_date, payload, payload_hash) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (*key, event.get("date"), payload, payload_hash),
                    )
                    stats["new"] += 1
                elif existing["payload_hash"] != payload_hash:
                    # Площадка изменила операцию задним числом: обновить и обработать заново.
                    conn.execute(
                        "UPDATE raw_marketplace_events SET event_date = ?, payload = ?, payload_hash = ?, "
                        "received_at = datetime('now'), processed_at = NULL, error = NULL WHERE id = ?",
                        (event.get("date"), payload, payload_hash, existing["id"]),
                    )
                    stats["changed"] += 1
                else:
                    stats["unchanged"] += 1
    return stats


def normalize_pending(conn: sqlite3.Connection) -> dict:
    stats = {"processed": 0, "errors": 0}
    pending = conn.execute(
        f"SELECT id, marketplace_id, event_type, payload FROM raw_marketplace_events "
        f"WHERE processed_at IS NULL ORDER BY {_TYPE_ORDER}, event_date, id"
    ).fetchall()
    for row in pending:
        try:
            _apply_event(conn, row["id"], row["marketplace_id"], row["event_type"], json.loads(row["payload"]))
        except (ValidationError, KeyError, ValueError) as e:
            message = f"Нет поля {e}" if isinstance(e, KeyError) else str(e)
            with conn:
                conn.execute("UPDATE raw_marketplace_events SET error = ? WHERE id = ?", (message, row["id"]))
            stats["errors"] += 1
            continue
        with conn:
            conn.execute(
                "UPDATE raw_marketplace_events SET processed_at = datetime('now'), error = NULL WHERE id = ?",
                (row["id"],),
            )
        stats["processed"] += 1
    return stats


def _apply_event(conn: sqlite3.Connection, event_id: int, marketplace_id: int, event_type: str,
                 event: dict) -> None:
    if event_type == "sale":
        product_id = services.resolve_product(conn, marketplace_id, event["sku"])
        services.upsert_sale(conn, marketplace_id, event["id"], product_id, event["date"],
                             event["qty"], to_kopecks(event["price"]), source_event_id=event_id)
    elif event_type == "return":
        services.upsert_return(conn, marketplace_id, event["id"], event["sale_id"], event["date"],
                               event["qty"], source_event_id=event_id)
    elif event_type == "expense":
        product_id = services.resolve_product(conn, marketplace_id, event["sku"])
        services.upsert_expense(conn, marketplace_id, event["id"], product_id, event["date"],
                                event["expense_type"], to_kopecks(event["amount"]),
                                source_event_id=event_id)
    else:
        raise ValidationError(f"Неизвестный тип события {event_type!r}")


def raw_events(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT e.id, m.name AS marketplace_name, e.event_type, e.external_id, e.event_date, "
        "e.received_at, e.processed_at, e.error "
        "FROM raw_marketplace_events e JOIN marketplaces m ON m.id = e.marketplace_id "
        "ORDER BY e.id"
    )]


def external_ids(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT pr.name AS product_name, m.name AS marketplace_name, x.external_id "
        "FROM product_marketplace_ids x "
        "JOIN products pr ON pr.id = x.product_id JOIN marketplaces m ON m.id = x.marketplace_id "
        "ORDER BY pr.name, m.name, x.external_id"
    )]
