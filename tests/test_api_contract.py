import inspect
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from db.models import I18nDict
from main import (
    _advance_translation_cache_generation,
    _clear_translation_cache,
    _translation_cache_get,
    _translation_cache_set,
    app,
    get_db,
    identify_item_in_i18n,
    translate,
)


class ApiContractTests(unittest.TestCase):
    def test_database_routes_are_sync_for_sync_sqlalchemy(self):
        self.assertFalse(inspect.iscoroutinefunction(translate))
        self.assertFalse(inspect.iscoroutinefunction(identify_item_in_i18n))

    def test_health_endpoint(self):
        with TestClient(app) as client:
            response = client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_dictionary_rejects_unknown_game_before_file_access(self):
        with TestClient(app) as client:
            response = client.get("/dict/unknown/en.json")

        self.assertEqual(response.status_code, 403)

    def test_sentry_debug_is_hidden_without_debug_mode(self):
        with patch.dict(os.environ, {"DEBUG": "0"}, clear=False):
            with TestClient(app) as client:
                response = client.get("/sentry-debug")

        self.assertEqual(response.status_code, 404)

    def test_translation_contract_handles_duplicate_names_deterministically(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        I18nDict.__table__.create(engine)
        db = Session(engine)
        db.add_all([
            I18nDict(game_id=1, item_id=250006, chs_text="宜享星章", en_text="Star Seal"),
            I18nDict(game_id=1, item_id=250002, chs_text="宜享星章", en_text="Star Seal"),
        ])
        db.commit()

        app.dependency_overrides[get_db] = lambda: db
        _clear_translation_cache()
        try:
            with patch("main._redis_get", return_value=None):
                with TestClient(app) as client:
                    normal = client.post(
                        "/translate",
                        json={
                            "type": "normal",
                            "lang": "chs",
                            "game": "genshin",
                            "item_name": "宜享星章",
                        },
                    )
                    reverse = client.post(
                        "/translate",
                        json={
                            "type": "reverse",
                            "lang": "chs",
                            "game": "genshin",
                            "item_id": "250006",
                        },
                    )
                    identified = client.get("/identify/genshin/宜享星章")
        finally:
            app.dependency_overrides.pop(get_db, None)
            db.close()
            engine.dispose()

        self.assertEqual(normal.status_code, 200)
        self.assertEqual(normal.json()["item_id"], 250002)
        self.assertEqual(reverse.status_code, 200)
        self.assertEqual(reverse.json()["item_name"], "宜享星章")
        self.assertEqual(identified.status_code, 200)
        self.assertEqual(identified.json()["count"], 2)
        self.assertIsInstance(identified.json()["matched"][0]["item_id"], int)

    def test_cache_fill_from_an_earlier_generation_is_rejected(self):
        _clear_translation_cache()
        generation = _advance_translation_cache_generation(1)
        _advance_translation_cache_generation(1)

        self.assertFalse(
            _translation_cache_set(
                ("normal", 1, "chs", "旧值"),
                223,
                game_id=1,
                generation=generation,
            )
        )
        self.assertIsNone(_translation_cache_get(("normal", 1, "chs", "旧值")))


if __name__ == "__main__":
    unittest.main()
