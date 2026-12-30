"""Подписи фасовки в поиске: объём только при явном подтверждении."""
from __future__ import annotations

import pytest

from app import config, repo, users
from app.catalog import store as catalog_store
from app.matcher.normalize import pack_size_label, volume_only
from app.models import Product
from app.web import spa_api


@pytest.mark.parametrize(
    ("name", "title", "weight", "unit", "expected"),
    [
        ("Майонез 200мл", None, 200, "pcs", "200 мл"),
        ("Напиток 1,4 л", None, 1400, "pcs", "1,4 л"),
        ("Напиток 1L", None, 1000, "pcs", "1 л"),
        ("Напиток 0.5 l", None, 500, "pcs", "500 мл"),
        ("Напиток 200\u00a0МЛ", None, 200, "pcs", "200 мл"),
        ("Напиток", "Напиток 1,4 л", 1400, "pcs", "1,4 л"),
        ("Напиток 200 мл", None, 250, "pcs", "шт"),
        ("Напиток 200 мл 200 г", None, 200, "pcs", "шт"),
        ("Напиток 200 г", "Напиток 200 мл", 200, "pcs", "шт"),
        ("Напиток 2×200мл", None, 200, "pcs", "шт"),
        ("Напиток 2 x 200ml", None, 400, "pcs", "шт"),
        ("Напиток 200мл × 2", None, 200, "pcs", "шт"),
        ("Напиток 2 шт по 200 мл", None, 200, "pcs", "шт"),
        ("Напиток 2 шт. x 200 мл", None, 200, "pcs", "шт"),
        ("Вода 0,5 литра", None, 500, "pcs", "500 мл"),
        ("Сок 1\u202f000 мл", None, 1000, "pcs", "1 л"),
        ("Тоник 200 миллилитров", None, 200, "pcs", "200 мл"),
        ("Напиток 200 мл", None, None, "pcs", "шт"),
        ("Сыр 200 г", None, 200, "pcs", "200 г"),
        ("Хлеб", None, 400, "pcs", "400 г"),
        ("Яблоки", None, None, "pcs", "шт"),
        ("Сыр весовой", None, 1000, "kg", "на вес"),
    ],
)
def test_pack_size_label(name, title, weight, unit, expected):
    assert pack_size_label(weight, unit, name, title) == expected


def test_volume_requires_an_explicit_measure_and_no_declared_mass():
    assert volume_only("Вода 1 л")
    assert volume_only("2x0.5 L")
    assert volume_only("Вода", "Вода 350 мл")
    assert not volume_only(None, "Вода")
    assert not volume_only("Напиток 500 мл", "Нетто 520 г")
    assert not volume_only("Сыр 1 кг")
    assert not volume_only("Урожай 2026 года")
    assert not volume_only("Набор 5 листов")
    assert volume_only("Масло 500 г, 0,75 л", size=750)
    assert not volume_only("Масло 500 г, 0,75 л", size=500)
    assert volume_only("Соус 200 мл, цена за 100 г", size=200)
    assert volume_only("Бутылка 0,5 л 2 × 250 г", size=250)
    assert not volume_only("Вода 1 л, масса 1 кг", size=1000)


def test_search_uses_name_and_final_title_for_personal_and_catalog_products(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(catalog_store, "path", lambda: str(tmp_path / "catalog.db"))
    users.open_workspace("79990000129")
    try:
        catalog_store.init()
        personal = repo.upsert_product(Product(id=None, name="Напиток личный", weight_g=200, unit="pcs"))
        conflict = repo.upsert_product(Product(id=None, name="Напиток 200 г", weight_g=200, unit="pcs"))
        monkeypatch.setattr(spa_api, "_bought_ids", lambda: (set(), set()))
        monkeypatch.setattr(spa_api, "_bulk_latest_prices", lambda: {})
        monkeypatch.setattr(catalog_store, "search_items", lambda *args, **kwargs: [
            {"id": 101, "name": "Напиток каталога 1L", "weight_g": 1000, "unit": "pcs"},
            {"id": 102, "name": "Напиток каталога 2×200мл", "weight_g": 200, "unit": "pcs"},
        ])
        monkeypatch.setattr(catalog_store, "batch_item_rows", lambda ids, **kwargs: {
            mid: [{"chain": "magnit", "sku": str(mid), "name": "Напиток", "price": 100,
                   "unit": "pcs", "in_stock": True}]
            for mid in ids
        })
        monkeypatch.setattr(catalog_store, "request_details", lambda cards: None)

        def photos(_ids, titles):
            titles.update({personal: "Напиток личный 200мл", conflict: "Напиток 200 мл"})
            return {}

        monkeypatch.setattr(spa_api, "_product_photos", photos)
        rows = {row["product"]["id"]: row for row in spa_api._search_products("напиток")}
        assert rows[personal]["small"].startswith("200 мл ·")
        assert rows[conflict]["small"].startswith("шт ·")
        assert rows[-101]["small"].startswith("1 л ·")
        assert rows[-102]["small"].startswith("шт ·")
        assert (rows[personal]["product"]["weight_g"], rows[personal]["product"]["unit"]) == (200, "pcs")
    finally:
        users.deactivate()
