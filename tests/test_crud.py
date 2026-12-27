import unittest
from fnmatch import fnmatch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from db import crud
from db.models import I18nDict


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.fail_scan = False

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value
        return True

    def setnx(self, key, value):
        if key in self.values:
            return False
        self.values[key] = value
        return True

    def scan_iter(self, match):
        if self.fail_scan:
            raise RuntimeError("scan unavailable")
        return (key for key in list(self.values) if fnmatch(key, match))

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return len(keys)

    def pipeline(self, transaction=False):
        raise AssertionError("pipeline is not used by this test")


class CrudTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        I18nDict.__table__.create(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_bulk_insert_allows_same_item_id_for_different_games(self):
        with Session(self.engine) as db:
            crud.insert_localization_data(
                db,
                None,
                1,
                {223: {"chs": "纠缠之缘"}},
                commit=False,
                cache=False,
            )
            crud.insert_localization_data(
                db,
                None,
                2,
                {223: {"chs": "星轨专票"}},
                commit=False,
                cache=False,
            )
            db.commit()

            rows = db.execute(select(I18nDict)).scalars().all()

        self.assertEqual(len(rows), 2)
        self.assertEqual({(row.game_id, row.item_id) for row in rows}, {(1, 223), (2, 223)})

    def test_failed_invalidation_switches_to_a_new_cache_namespace(self):
        redis_client = FakeRedis()
        redis_client.values["uigf:game-1:v0:item:223"] = "stale"
        redis_client.values["uigf:game-1:cache-generation"] = "0"
        redis_client.fail_scan = True

        self.assertFalse(crud.invalidate_game_cache(redis_client, 1))
        self.assertEqual(redis_client.get("uigf:game-1:cache-generation"), "1")
        self.assertEqual(crud.get_cache_key(redis_client, 1, "item:223"), "uigf:game-1:v1:item:223")
        self.assertNotEqual(crud.get_cache_key(redis_client, 1, "item:223"), "uigf:game-1:v0:item:223")

    def test_purge_game_cache_removes_retired_partition_keys(self):
        redis_client = FakeRedis()
        redis_client.values.update(
            {
                "uigf:game-5:cache-generation": "3",
                "uigf:game-5:v3:item:223": "legacy",
                "uigf:game-4:cache-generation": "2",
            }
        )

        self.assertTrue(crud.purge_game_cache(redis_client, 5))
        self.assertNotIn("uigf:game-5:cache-generation", redis_client.values)
        self.assertNotIn("uigf:game-5:v3:item:223", redis_client.values)
        self.assertIn("uigf:game-4:cache-generation", redis_client.values)


if __name__ == "__main__":
    unittest.main()
