import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from db import crud
from db.models import I18nDict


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


if __name__ == "__main__":
    unittest.main()
