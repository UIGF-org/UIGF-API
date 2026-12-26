import os
import unittest
from unittest.mock import patch

from sqlalchemy import BigInteger, String

from db.models import I18nDict
from db.mysql_db import _int_env


class DatabaseModelTests(unittest.TestCase):
    def test_i18n_dict_uses_composite_primary_key_and_expected_types(self):
        table = I18nDict.__table__

        self.assertEqual(
            [column.name for column in table.primary_key.columns],
            ["game_id", "item_id"],
        )
        self.assertIsInstance(table.c.item_id.type, BigInteger)
        self.assertIsInstance(table.c.en_text.type, String)
        self.assertEqual(table.c.en_text.type.length, 255)

        index_names = {index.name for index in table.indexes}
        self.assertIn("ix_i18n_dict_game_en_text", index_names)
        self.assertIn("ix_i18n_dict_game_chs_text", index_names)

    def test_invalid_pool_values_fall_back_to_defaults(self):
        with patch.dict(os.environ, {"TEST_POOL_VALUE": "invalid"}):
            self.assertEqual(_int_env("TEST_POOL_VALUE", 7), 7)

        with patch.dict(os.environ, {"TEST_POOL_VALUE": "0"}):
            self.assertEqual(_int_env("TEST_POOL_VALUE", 7), 7)

        with patch.dict(os.environ, {"TEST_POOL_VALUE": "11"}):
            self.assertEqual(_int_env("TEST_POOL_VALUE", 7), 11)


if __name__ == "__main__":
    unittest.main()
