import io
import json
import zipfile
import unittest
from unittest.mock import patch

import fetcher
from fetcher import (
    STARRAIL_LANGUAGES,
    SourceDataError,
    _build_starrail_localization,
    _collect_genshin_language_items,
    _fetch_starrail_text_map,
    _read_named_items_from_zip,
    _validate_starrail_config,
    fetch_starrail_update_with_metadata,
)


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

    def test_starrail_config_validation_requires_ids_and_hashes(self):
        valid = [{"AvatarID": 1001, "AvatarName": {"Hash": 12345}}]
        self.assertEqual(_validate_starrail_config(valid, "AvatarID", "AvatarName"), [(1001, "12345")])

        with self.assertRaises(SourceDataError):
            _validate_starrail_config([{"AvatarID": 0, "AvatarName": {"Hash": 12345}}], "AvatarID", "AvatarName")
        with self.assertRaises(SourceDataError):
            _validate_starrail_config([{"AvatarID": 1001, "AvatarName": {}}], "AvatarID", "AvatarName")

    def test_starrail_text_map_merges_split_files(self):
        responses = {
            "TextMap/TextMapKR.json": None,
            "TextMap/TextMapKR_0.json": {"12345": "테스트"},
            "TextMap/TextMapKR_1.json": {"67890": "추가"},
            "TextMap/TextMapKR_2.json": None,
        }

        def fake_get_json_or_missing(_client, url):
            path = url.split("/raw/immutable-sha/")[-1]
            value = responses.get(path)
            return fetcher._MISSING_SOURCE_FILE if value is None else value

        with patch.object(fetcher, "_get_json_or_missing", side_effect=fake_get_json_or_missing):
            selected, files = _fetch_starrail_text_map(
                object(), "KR", {"12345"}, "https://example.test/raw/immutable-sha/"
            )

        self.assertEqual(selected, {"12345": "테스트"})
        self.assertEqual(len(files), 2)
        self.assertTrue(files[0].endswith("TextMapKR_0.json"))

    def test_starrail_localization_requires_chs_and_en(self):
        item_specs = [(1001, "12345")]
        language_maps = {
            language: {"12345": "测试" if language == "CHS" else "Test"}
            for language in STARRAIL_LANGUAGES
        }
        result = _build_starrail_localization(item_specs, language_maps)
        self.assertEqual(result[1001]["chs"], "测试")
        self.assertEqual(result[1001]["en"], "Test")

        language_maps["EN"] = {}
        with self.assertRaises(SourceDataError):
            _build_starrail_localization(item_specs, language_maps)

    def test_starrail_fetch_records_source_revision(self):
        config = [{"AvatarID": 1001, "AvatarName": {"Hash": 12345}}]
        equipment = [{"EquipmentID": 20000, "EquipmentName": {"Hash": 67890}}]
        revision = {
            "id": "a" * 40,
            "short_id": "a" * 8,
            "title": "HSR 4.8.0",
            "committed_date": "2026-12-24T10:55:21Z",
            "web_url": "https://gitlab.com/example/commit/abc",
        }

        def fake_get_json(_client, url):
            if url.endswith("AvatarConfig.json"):
                return config
            if url.endswith("EquipmentConfig.json"):
                return equipment
            if url.endswith("commits/main"):
                return revision
            raise AssertionError(url)

        def fake_text_map(_client, language, _required_hashes, source_base_url):
            chs_value = "测试" if language == "CHS" else "Test" if language == "EN" else "Name"
            return (
                {"12345": chs_value, "67890": chs_value},
                [f"{source_base_url}TextMap/TextMap{language}.json"],
            )

        fake_client = object()
        with (
            patch.object(fetcher, "_create_http_client") as create_client,
            patch.object(fetcher, "_get_json", side_effect=fake_get_json),
            patch.object(fetcher, "_fetch_starrail_text_map", side_effect=fake_text_map),
        ):
            create_client.return_value.__enter__.return_value = fake_client
            create_client.return_value.__exit__.return_value = False
            result = fetch_starrail_update_with_metadata()

        self.assertEqual(result.localization_dict[1001]["chs"], "测试")
        self.assertEqual(result.source_metadata["revision"], "a" * 40)
        self.assertEqual(result.source_metadata["item_count"], 2)
        self.assertEqual(result.source_metadata["languages"], [language.lower() for language in STARRAIL_LANGUAGES])
        self.assertIn("/raw/" + "a" * 40 + "/", result.source_metadata["source_url"])

    def test_starrail_rejects_successful_json_null(self):
        class Response:
            status_code = 200
            headers = {}

            def json(self):
                return None

            def raise_for_status(self):
                return None

        with patch.object(fetcher, "_get_with_retries", return_value=Response()):
            with self.assertRaises(SourceDataError):
                fetcher._get_json_or_missing(object(), "https://example.test/null.json")

    def test_starrail_rejects_fractional_ids_and_hashes(self):
        with self.assertRaises(SourceDataError):
            _validate_starrail_config(
                [{"AvatarID": 1001.9, "AvatarName": {"Hash": 12345}}],
                "AvatarID",
                "AvatarName",
            )
        with self.assertRaises(SourceDataError):
            _validate_starrail_config(
                [{"AvatarID": 1001, "AvatarName": {"Hash": 12345.9}}],
                "AvatarID",
                "AvatarName",
            )

    def test_http_fetch_retries_rate_limit_and_honors_retry_after(self):
        class Response:
            def __init__(self, status_code, headers=None):
                self.status_code = status_code
                self.headers = headers or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise AssertionError("the successful response should be returned")

        class Client:
            def __init__(self):
                self.calls = 0

            def get(self, _url):
                self.calls += 1
                if self.calls == 1:
                    return Response(429, {"Retry-After": "0"})
                return Response(200)

        client = Client()
        with patch.object(fetcher.time, "sleep") as sleep:
            response = fetcher._get_with_retries(client, "https://example.test/data.json")

        self.assertEqual(response.status_code, 200)
        sleep.assert_called_once_with(fetcher.FETCH_RETRY_BACKOFF_SECONDS)


if __name__ == "__main__":
    unittest.main()
