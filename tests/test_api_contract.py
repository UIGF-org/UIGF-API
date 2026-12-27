import hashlib
import inspect
import json
import unittest
from unittest.mock import Mock, patch

import pytest
from fastapi.responses import Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api_config import CORE_LANGUAGES, READABLE_GAMES, game_name_id_map
from db.models import I18nDict
from db.schemas import TranslateRequest
from main import (
    FetchResult,
    _advance_translation_cache_generation,
    _build_refresh_artifacts,
    _clear_translation_cache,
    _filter_unnamed_localization,
    _read_dictionary_metadata,
    _restore_published_artifacts,
    _translation_cache_get,
    _translation_cache_set,
    _validate_localization_payload,
    app,
    force_refresh_local_data,
    get_db,
    get_checksum,
    identify_item_in_i18n,
    translate,
)


class ApiContractTests(unittest.TestCase):
    def test_game_ids_and_translate_schema_include_genshin_packages(self):
        self.assertEqual(game_name_id_map["genshin"], 1)
        self.assertEqual(game_name_id_map["ugc"], 4)
        self.assertIn("genshinfull", READABLE_GAMES)
        for game in ("ugc", "genshinfull"):
            request = TranslateRequest(
                type="normal",
                lang="chs",
                game=game,
                item_name="测试",
            )
            self.assertEqual(request.game, game)

        regional_request = TranslateRequest(
            type="normal",
            lang="en-us",
            game="genshin",
            item_name="测试",
        )
        self.assertEqual(regional_request.lang, "en-us")

    def test_database_routes_are_sync_for_sync_sqlalchemy(self):
        self.assertFalse(inspect.iscoroutinefunction(translate))
        self.assertFalse(inspect.iscoroutinefunction(identify_item_in_i18n))

    def test_health_endpoint(self):
        with TestClient(app) as client:
            response = client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_openapi_hides_admin_routes_and_enumerates_game_paths(self):
        with TestClient(app) as client:
            schema = client.get("/openapi.json").json()

        self.assertTrue(schema["paths"])
        self.assertFalse(any(path.startswith("/admin") for path in schema["paths"]))
        tags = {
            tag
            for operations in schema["paths"].values()
            for operation in operations.values()
            for tag in operation.get("tags", [])
        }
        self.assertNotIn("admin", tags)

        readable_games = ["genshin", "starrail", "zzz", "ugc", "genshinfull"]
        refreshable_games = ["genshin", "starrail", "zzz"]
        self.assertEqual(
            schema["components"]["schemas"]["ReadableGame"]["enum"],
            readable_games,
        )
        self.assertEqual(
            schema["components"]["schemas"]["RefreshableGame"]["enum"],
            refreshable_games,
        )
        self.assertEqual(
            schema["components"]["schemas"]["LanguageCode"]["enum"],
            CORE_LANGUAGES,
        )
        self.assertEqual(
            schema["components"]["schemas"]["DictionaryLanguage"]["enum"],
            [*CORE_LANGUAGES, "all", "md5"],
        )
        for regional_code in ("zh-cn", "en-us"):
            self.assertNotIn(
                regional_code,
                schema["components"]["schemas"]["LanguageCode"]["enum"],
            )
            self.assertNotIn(
                regional_code,
                schema["components"]["schemas"]["DictionaryLanguage"]["enum"],
            )

    def test_root_serves_public_homepage(self):
        with patch("main.DOCS_URL", "/custom/docs"), TestClient(app) as client:
            response = client.get("/", follow_redirects=False)

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("数据收录", response.text)
        self.assertIn('href="/custom/docs"', response.text)
        self.assertNotIn('href="/api/v1/docs"', response.text)

    def test_stats_uses_metadata_and_database_fallback(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        I18nDict.__table__.create(engine)
        with Session(engine) as db:
            db.add_all([
                I18nDict(game_id=1, item_id=1001),
                I18nDict(game_id=1, item_id=1002),
                I18nDict(game_id=4, item_id=4001),
            ])
            db.commit()

        try:
            with (
                patch(
                    "main._read_dictionary_metadata",
                    side_effect=lambda game: (
                        {"item_count": 9, "updated_at": "2026-01-01T00:00:00+00:00"}
                        if game == "genshin"
                        else None
                    ),
                ),
                patch("main.SessionLocal", side_effect=lambda: Session(engine)),
                TestClient(app) as client,
            ):
                response = client.get("/stats")
        finally:
            engine.dispose()

        self.assertEqual(response.status_code, 200)
        games = {item["name"]: item for item in response.json()["games"]}
        self.assertEqual(games["genshin"]["item_count"], 9)
        self.assertEqual(games["genshin"]["updated_at"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(games["ugc"]["item_count"], 1)
        self.assertEqual(games["starrail"]["item_count"], 0)
        self.assertIsNone(games["zzz"]["updated_at"])

    def test_stats_keeps_metadata_when_database_fallback_fails(self):
        metadata = {
            "genshin": {"item_count": 9, "updated_at": "2026-01-01T00:00:00+00:00"},
            "ugc": None,
            "starrail": None,
            "zzz": None,
        }
        with (
            patch("main._read_dictionary_metadata", side_effect=metadata.get),
            patch("main.SessionLocal", side_effect=RuntimeError("database offline")),
            TestClient(app) as client,
        ):
            response = client.get("/stats")

        self.assertEqual(response.status_code, 200)
        games = {item["name"]: item for item in response.json()["games"]}
        self.assertEqual(games["genshin"]["item_count"], 9)
        self.assertIsNone(games["ugc"]["item_count"])
        self.assertIsNone(games["starrail"]["item_count"])
        self.assertIsNone(games["zzz"]["item_count"])

    def test_refresh_artifacts_include_publish_metadata(self):
        artifacts, checksums = _build_refresh_artifacts(
            "genshin",
            {"chs": {"测试": 1001}},
            {"测试": 1001},
            item_count=1,
            updated_at="2026-01-01T00:00:00+00:00",
        )

        self.assertEqual(
            json.loads(artifacts["metadata.json"]),
            {"item_count": 1, "updated_at": "2026-01-01T00:00:00+00:00"},
        )
        self.assertNotIn("metadata", checksums)

    def test_malformed_metadata_is_ignored(self):
        metadata_path = Mock()
        metadata_path.open.side_effect = json.JSONDecodeError("invalid", "{", 0)

        with patch("main._dictionary_metadata_path", return_value=metadata_path):
            self.assertIsNone(_read_dictionary_metadata("genshin"))

    def test_dictionary_rejects_unknown_game_before_file_access(self):
        with TestClient(app) as client:
            response = client.get("/dict/unknown/en.json")

        self.assertEqual(response.status_code, 403)

    def test_dictionary_keeps_regional_language_alias_compatibility(self):
        with (
            patch("main.os.path.exists", return_value=True),
            patch(
                "main.FileResponse",
                return_value=Response(content=b"{}"),
            ) as file_response,
            TestClient(app) as client,
        ):
            response = client.get("/dict/zzz/en-us.json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(file_response.call_args.kwargs["path"], "dict/zzz/en.json")

    def test_unpublished_genshin_package_dictionary_is_not_created_lazily(self):
        with (
            patch("main.os.path.exists", return_value=False),
            patch("main.SessionLocal") as session_local,
            patch("main._build_virtual_genshinfull_artifacts", side_effect=LookupError),
            TestClient(app) as client,
        ):
            responses = {
                game: client.get(f"/dict/{game}/en.json")
                for game in ("genshin", "ugc", "genshinfull")
            }

        for response in responses.values():
            self.assertEqual(response.status_code, 404)
            self.assertIn("refresh/genshin", response.json()["detail"])
        session_local.assert_called_once()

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

    def test_translation_routes_select_ugc_and_full_game_partitions(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        I18nDict.__table__.create(engine)
        db = Session(engine)
        db.add_all(
            [
                I18nDict(game_id=4, item_id=2001, chs_text="千星关卡"),
                I18nDict(game_id=1, item_id=3001, chs_text="组合条目"),
            ]
        )
        db.commit()

        app.dependency_overrides[get_db] = lambda: db
        _clear_translation_cache()
        try:
            with patch("main._redis_get", return_value=None), TestClient(app) as client:
                ugc = client.post(
                    "/translate",
                    json={
                        "type": "normal",
                        "lang": "chs",
                        "game": "ugc",
                        "item_name": "千星关卡",
                    },
                )
                full = client.post(
                    "/translate",
                    json={
                        "type": "normal",
                        "lang": "chs",
                        "game": "genshinfull",
                        "item_name": "组合条目",
                    },
                )
        finally:
            app.dependency_overrides.pop(get_db, None)
            db.close()
            engine.dispose()

        self.assertEqual(ugc.status_code, 200)
        self.assertEqual(ugc.json()["item_id"], 2001)
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.json()["item_id"], 3001)

    def test_virtual_full_dictionary_and_checksum_compose_persisted_packages(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        I18nDict.__table__.create(engine)
        with Session(engine) as db:
            db.add_all(
                [
                    I18nDict(game_id=1, item_id=1001, chs_text="本体条目"),
                    I18nDict(game_id=4, item_id=2001, chs_text="UGC 条目"),
                ]
            )
            db.commit()

        with (
            patch("main.SessionLocal", side_effect=lambda: Session(engine)),
            TestClient(app) as client,
        ):
            dictionary = client.get("/dict/genshinfull/chs.json")
            checksum = client.get("/md5/genshinfull")

        engine.dispose()
        self.assertEqual(dictionary.status_code, 200)
        self.assertEqual(dictionary.json(), {"本体条目": 1001, "UGC 条目": 2001})
        self.assertEqual(checksum.status_code, 200)
        self.assertEqual(
            checksum.json()["chs"],
            hashlib.md5(dictionary.content).hexdigest(),
        )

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

    def test_persisted_translation_cache_is_cleared_after_refresh_generation(self):
        _clear_translation_cache()
        generation = _advance_translation_cache_generation(1)
        _translation_cache_set(
            ("normal", 1, "chs", "旧值"),
            223,
            game_id=1,
            generation=generation,
        )

        _advance_translation_cache_generation(1)

        self.assertIsNone(_translation_cache_get(("normal", 1, "chs", "旧值")))

    def test_checksum_route_is_synchronous_for_database_work(self):
        self.assertFalse(inspect.iscoroutinefunction(get_checksum))

    def test_refresh_artifacts_include_source_record_without_hashing_it(self):
        language_dicts = {"chs": {"测试": 1001}, "en": {"Test": 1001}}
        artifacts, checksums = _build_refresh_artifacts(
            "starrail",
            language_dicts,
            dict(language_dicts),
            {"revision": "abc123"},
        )

        self.assertIn("source.json", artifacts)
        self.assertIn("md5.json", artifacts)
        self.assertNotIn("source", checksums)
        self.assertNotIn("source.json", checksums)
        self.assertEqual(checksums["chs"], hashlib.md5(artifacts["chs.json"]).hexdigest())

    def test_refresh_validation_rejects_empty_or_oversized_names(self):
        with self.assertRaises(ValueError):
            _validate_localization_payload({})
        with self.assertRaises(ValueError):
            _validate_localization_payload({1001: {"chs": "", "en": ""}})
        with self.assertRaises(ValueError):
            _validate_localization_payload({1001: {"chs": "x" * 256, "en": "Test"}})

    def test_zzz_refresh_filter_drops_unnamed_items_before_validation(self):
        filtered = _filter_unnamed_localization(
            {
                1001: {"chs": "", "en": ""},
                1002: {"chs": "测试", "en": "Test"},
            }
        )
        self.assertEqual(list(filtered), [1002])
        _validate_localization_payload(filtered)

    def test_refresh_rollback_restores_previous_files(self):
        with (
            patch("main.os.path.exists", return_value=True),
            patch("main.os.remove") as remove,
            patch("main.os.replace") as replace,
        ):
            _restore_published_artifacts(
                {"dict/starrail/en.json"},
                {"dict/starrail/en.json": "dict/starrail/en.json.previous"},
            )

        remove.assert_called_once_with("dict/starrail/en.json")
        replace.assert_called_once_with(
            "dict/starrail/en.json.previous", "dict/starrail/en.json"
        )

    def test_refresh_database_failure_restores_published_artifacts(self):
        class FakeLock:
            def acquire(self, blocking=False):
                return True

            def release(self):
                return None

        class FakeRedis:
            def lock(self, *_args, **_kwargs):
                return FakeLock()

        class FakeDatabase:
            def rollback(self):
                return None

            def commit(self):
                raise RuntimeError("database unavailable")

            def close(self):
                return None

        backups = {"dict/starrail/en.json": "dict/starrail/en.json.previous"}
        with (
            patch(
                "main.fetch_starrail_update_with_metadata",
                return_value=FetchResult(
                    {1001: {"chs": "测试", "en": "Test"}},
                    {"revision": "abc123"},
                ),
            ),
            patch("main.SessionLocal", return_value=FakeDatabase()),
            patch("main._publish_artifacts", return_value=backups),
            patch("main._restore_published_artifacts") as restore,
            patch("main.crud.clear_game_data"),
            patch("main.crud.insert_localization_data"),
        ):
            with self.assertRaises(RuntimeError):
                force_refresh_local_data("starrail", FakeRedis())

        restore.assert_called_once_with(set(backups), backups)

    def test_genshin_refresh_updates_two_persisted_packages_and_virtual_full(self):
        class FakeLock:
            def acquire(self, blocking=False):
                return True

            def release(self):
                return None

        class FakeRedis:
            def lock(self, *_args, **_kwargs):
                return FakeLock()

        class FakeDatabase:
            def rollback(self):
                return None

            def commit(self):
                return None

            def close(self):
                return None

        localization_sets = {
            "genshin": {1001: {"chs": "角色", "en": "Character"}},
            "ugc": {2001: {"chs": "关卡", "en": "Level"}},
            "genshinfull": {
                1001: {"chs": "角色", "en": "Character"},
                2001: {"chs": "关卡", "en": "Level"},
            },
        }
        with (
            patch("main.fetch_genshin_updates", return_value=localization_sets),
            patch("main.SessionLocal", return_value=FakeDatabase()),
            patch("main._publish_artifact_sets", return_value={}) as publish,
            patch("main.crud.clear_game_data") as clear,
            patch("main.crud.insert_localization_data") as insert,
            patch("main._advance_translation_cache_generation"),
            patch("main.crud.invalidate_game_cache", return_value=True),
            patch("main.crud.purge_game_cache", return_value=True),
            patch("main.crud.cache_localization_data"),
        ):
            result = force_refresh_local_data("genshin", FakeRedis())

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["item_count"], 2)
        self.assertEqual(result["package_item_counts"], {"genshin": 1, "ugc": 1, "genshinfull": 2})
        self.assertEqual(set(publish.call_args.args[0]), {"genshin", "ugc"})
        self.assertEqual(publish.call_args.kwargs["remove_games"], ("genshinfull",))
        self.assertEqual(
            [entry.args[1] for entry in clear.call_args_list],
            [5, 1, 4],
        )
        self.assertEqual(
            [entry.args[2] for entry in insert.call_args_list],
            [1, 4],
        )

    def test_genshin_refresh_does_not_commit_when_cache_invalidation_fails(self):
        class FakeLock:
            def acquire(self, blocking=False):
                return True

            def release(self):
                return None

        class FakeRedis:
            def lock(self, *_args, **_kwargs):
                return FakeLock()

        class FakeDatabase:
            def __init__(self):
                self.commit_called = False

            def rollback(self):
                return None

            def commit(self):
                self.commit_called = True

            def close(self):
                return None

        database = FakeDatabase()
        localization_sets = {
            "genshin": {1001: {"chs": "角色", "en": "Character"}},
            "ugc": {2001: {"chs": "关卡", "en": "Level"}},
            "genshinfull": {
                1001: {"chs": "角色", "en": "Character"},
                2001: {"chs": "关卡", "en": "Level"},
            },
        }
        with (
            patch("main.fetch_genshin_updates", return_value=localization_sets),
            patch("main.SessionLocal", return_value=database),
            patch("main._publish_artifact_sets", return_value={}),
            patch("main.crud.clear_game_data"),
            patch("main.crud.insert_localization_data"),
            patch("main._advance_translation_cache_generation"),
            patch("main.crud.invalidate_game_cache", return_value=False),
            patch("main.crud.purge_game_cache", return_value=True),
            patch("main.time.sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "cache invalidation failed"):
                force_refresh_local_data("genshin", FakeRedis())

        self.assertFalse(database.commit_called)

def test_genshin_refresh_rolls_back_all_package_files_on_insert_failure(tmp_path, monkeypatch):
    class FakeLock:
        def acquire(self, blocking=False):
            return True

        def release(self):
            return None

    class FakeRedis:
        def lock(self, *_args, **_kwargs):
            return FakeLock()

    class FakeDatabase:
        def __init__(self):
            self.commit_called = False

        def rollback(self):
            return None

        def commit(self):
            self.commit_called = True

        def close(self):
            return None

    database = FakeDatabase()
    localization_sets = {
        "genshin": {1001: {"chs": "角色", "en": "Character"}},
        "ugc": {2001: {"chs": "关卡", "en": "Level"}},
        "genshinfull": {
            1001: {"chs": "角色", "en": "Character"},
            2001: {"chs": "关卡", "en": "Level"},
        },
    }
    genshin_directory = tmp_path / "dict" / "genshin"
    genshin_directory.mkdir(parents=True)
    original_genshin_file = genshin_directory / "chs.json"
    original_genshin_file.write_bytes(b"old-genshin")

    def fail_on_ugc_insert(_db, _redis, game_id, _localization_dict, **_kwargs):
        if game_id == 4:
            raise RuntimeError("synthetic ugc insert failure")

    monkeypatch.chdir(tmp_path)
    with (
        patch("main.fetch_genshin_updates", return_value=localization_sets),
        patch("main.SessionLocal", return_value=database),
        patch("main.crud.clear_game_data"),
        patch("main.crud.insert_localization_data", side_effect=fail_on_ugc_insert),
        patch("main._advance_translation_cache_generation"),
        patch("main.crud.invalidate_game_cache", return_value=True),
        patch("main.crud.purge_game_cache", return_value=True),
    ):
        with pytest.raises(RuntimeError, match="synthetic ugc insert failure"):
            force_refresh_local_data("genshin", FakeRedis())

    assert not database.commit_called
    assert original_genshin_file.read_bytes() == b"old-genshin"
    for package in ("ugc", "genshinfull"):
        package_directory = tmp_path / "dict" / package
        if package_directory.exists():
            assert list(package_directory.iterdir()) == []


if __name__ == "__main__":
    unittest.main()
