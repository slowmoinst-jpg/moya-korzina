from app.models import Offer, Store
from app.optimizer.calc import best_offer, store_total


def test_half_kopeck_cashback_rounds_up_like_client():
    store = Store(id=1, code="a", name="A", delivery_fee=0, free_delivery_from=0)
    offer = Offer(id=1, card_id=1, store_id=1, percent=5, cap_rub=100, min_check_rub=0)
    assert store_total(53.5, store, offer) == (0, 2.68, 50.82)
    assert store_total(201.5, store, offer) == (0, 10.08, 191.42)
    assert best_offer(53.5, store, [offer])[1] == 2.68
