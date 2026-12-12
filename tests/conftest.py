import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from willhaben_dealbot import db as db_module
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile


@pytest.fixture
def now():
    return datetime(2025, 1, 10, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def profile():
    return SearchProfile(
        name="iphone",
        keywords="iphone 14",
        category_id="1234",
        price_min=100.0,
        price_max=800.0,
        exclude_keywords=["defekt", "gesperrt"],
        bundesland="wien",
    )


@pytest.fixture
def cfg():
    return Config(
        ntfy_topic="willhaben-test-topic",
        min_interval_seconds=180,
        db_path=":memory:",
        profiles=[SearchProfile(name="iphone", keywords="iphone 14")],
    )


@pytest.fixture
def conn(tmp_path):
    connection = db_module.connect(str(tmp_path / "test.db"))
    yield connection
    connection.close()


@pytest.fixture
def make_ad():
    def _make(ad_id="1", title="iPhone 14 128GB", price=499.0, minutes_ago=30):
        created = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        return Ad(
            ad_id=ad_id,
            title=title,
            price=price,
            created=created,
            url=f"https://www.willhaben.at/iad/{ad_id}",
        )
    return _make


@pytest.fixture
def search_payload():
    return {
        "adsListAd": [
            {
                "id": 1001,
                "title": "iPhone 14 128GB wie neu",
                "price": 499.0,
                "created": "2025-01-10T11:30:00Z",
                "url": "https://www.willhaben.at/iad/iphone-14/1001",
            },
            {
                "id": 1002,
                "title": "iPhone 14 defekt",
                "price": 99.0,
                "created": 1736500000,
            },
            {
                "id": 1003,
                "title": "iPhone 14 Pro",
                "priceDisplay": "749,00 €",
                "publishDate": 1736505600000,
            },
        ]
    }


@pytest.fixture
def seed_stats(conn, now):
    """Seedet n Anzeigen + price_stat mit sample_size=n fuer ein Profil (ab >= MIN_SAMPLE_FOR_SCORE)."""
    def _seed(profile_name="iphone", n=25, price=1000.0):
        for i in range(n):
            ad = Ad(ad_id=f"seed{i}", title=f"iPhone 14 seed {i}", price=price,
                    created=now, url="https://www.willhaben.at/iad/seed")
            db_module.insert_ad(conn, ad, profile_name, now)
        db_module.insert_price_stat(conn, profile_name, price, n, now)
    return _seed
