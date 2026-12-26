import io
import json
import zipfile
import unittest
from unittest.mock import patch

import fetcher
from fetcher import _collect_genshin_language_items, _read_named_items_from_zip


ZIP_PREFIX = "Snap.Metadata-main"


def _make_metadata_zip() -> zipfile.ZipFile:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/Weapon.json",
            json.dumps([{"Id": 11501, "Name": "测试武器"}]),
        )
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/BeyondItem.json",
            json.dumps(
                [
                    {"Id": 250001, "Name": "强曜片形"},
                    {"Id": 250002, "Name": "宜享星章"},
                    {"Id": 265587, "Name": "女性装扮·「权冠角弈」"},
                    {"Id": 275579, "Name": "套装形录·「跃动甜橙」"},
                    {"Id": "not-an-id", "Name": "无效条目"},
                    {"Id": 250003},
                ]
            ),
        )
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/Avatar/10000001.json",
            json.dumps({"Id": 10000001, "Name": "测试角色"}),
        )

    archive.seek(0)
    return zipfile.ZipFile(archive)


def _make_metadata_zip_bytes() -> bytes:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/Meta.json",
            json.dumps({"Avatar/10000001": {}}),
        )
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/Weapon.json",
            json.dumps([{"Id": 11501, "Name": "测试武器"}]),
        )
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/BeyondItem.json",
            json.dumps([{"Id": 250001, "Name": "强曜片形"}]),
        )
        zf.writestr(
            f"{ZIP_PREFIX}/Genshin/CHS/Avatar/10000001.json",
            json.dumps({"Id": 10000001, "Name": "测试角色"}),
        )
    return archive.getvalue()


class FetcherTests(unittest.TestCase):
    def test_named_item_reader_skips_invalid_entries(self):
        with _make_metadata_zip() as zf:
            items = _read_named_items_from_zip(
                zf, f"{ZIP_PREFIX}/Genshin/CHS/BeyondItem.json"
            )

        self.assertEqual(
            items,
            {
                250001: "强曜片形",
                250002: "宜享星章",
                265587: "女性装扮·「权冠角弈」",
                275579: "套装形录·「跃动甜橙」",
            },
        )

    def test_genshin_language_collection_includes_beyond_items(self):
        with _make_metadata_zip() as zf:
            items = _collect_genshin_language_items(zf, "CHS", ["10000001"])

        self.assertEqual(items[250001], "强曜片形")
        self.assertEqual(items[250002], "宜享星章")
        self.assertEqual(items[265587], "女性装扮·「权冠角弈」")
        self.assertEqual(items[275579], "套装形录·「跃动甜橙」")
        self.assertEqual(items[11501], "测试武器")
        self.assertEqual(items[10000001], "测试角色")

    def test_genshin_update_returns_beyond_items(self):
        class FakeResponse:
            content = _make_metadata_zip_bytes()

            def raise_for_status(self):
                return None

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return FakeResponse()

        with (
            patch.object(fetcher, "GITHUB_TOKEN", "test-token"),
            patch.object(fetcher, "SNAP_METADATA_LANGS", ["CHS"]),
            patch.object(fetcher.httpx, "Client", FakeClient),
        ):
            items = fetcher.fetch_genshin_impact_update()

        self.assertEqual(items[250001], {"chs": "强曜片形"})
        self.assertEqual(items[11501], {"chs": "测试武器"})
        self.assertEqual(items[10000001], {"chs": "测试角色"})


if __name__ == "__main__":
    unittest.main()
