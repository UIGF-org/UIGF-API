import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_refresh import REFRESH_LOG_INDEX_KEY, REFRESH_LOG_KEY_PREFIX, RefreshLogStore, utc_now
from main import _run_managed_refresh_job, app


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.sorted_values = {}

    def setex(self, key, _seconds, value):
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def zadd(self, key, mapping):
        self.sorted_values.setdefault(key, {}).update(mapping)
        return len(mapping)

    def zrevrangebyscore(self, key, maximum, minimum, start=0, num=None, withscores=False):
        entries = self._entries(key, maximum, minimum)
        selected = entries[start:] if num is None else entries[start:start + num]
        return selected if withscores else [member for member, _score in selected]

    def zrangebyscore(self, key, minimum, maximum):
        return [member for member, _score in self._entries(key, maximum, minimum, reverse=False)]

    def zrem(self, key, *members):
        values = self.sorted_values.get(key, {})
        removed = 0
        for member in members:
            if member in values:
                del values[member]
                removed += 1
        return removed

    def delete(self, *keys):
        removed = 0
        for key in keys:
            if key in self.values:
                del self.values[key]
                removed += 1
        return removed

    def _entries(self, key, maximum, minimum, reverse=True):
        values = self.sorted_values.get(key, {})
        minimum = float("-inf") if minimum == "-inf" else float(minimum)
        exclusive_maximum = isinstance(maximum, str) and maximum.startswith("(")
        maximum = float("inf") if maximum == "+inf" else float(maximum[1:] if exclusive_maximum else maximum)
        entries = [
            (member, score)
            for member, score in values.items()
            if minimum <= score and (score < maximum if exclusive_maximum else score <= maximum)
        ]
        return sorted(entries, key=lambda entry: entry[1], reverse=reverse)


class RefreshLogStoreTests(unittest.TestCase):
    def test_create_update_list_and_cleanup(self):
        redis_client = FakeRedis()
        store = RefreshLogStore(redis_client, retention_days=15)
        first = store.create_job("genshin")
        second = store.create_job("starrail")
        store.update_job(first["job_id"], status="succeeded", item_count=12)
        store.update_job(second["job_id"], status="failed", error_summary="upstream unavailable")

        successful, next_cursor = store.list_jobs(status="succeeded")

        self.assertEqual([job["job_id"] for job in successful], [first["job_id"]])
        self.assertIsNone(next_cursor)
        self.assertEqual(
            json.loads(redis_client.values[f"{REFRESH_LOG_KEY_PREFIX}{first['job_id']}"])["item_count"],
            12,
        )

        removed = store.cleanup_expired(now=utc_now() + timedelta(days=16))
        self.assertEqual(removed, 2)
        self.assertIsNone(store.get_job(first["job_id"]))


    def test_cursor_avoids_repeating_jobs_after_new_insert(self):
        redis_client = FakeRedis()
        store = RefreshLogStore(redis_client)
        first = store.create_job("genshin")
        second = store.create_job("genshin")
        third = store.create_job("genshin")
        redis_client.sorted_values[REFRESH_LOG_INDEX_KEY] = {
            first["job_id"]: 3.0,
            second["job_id"]: 2.0,
            third["job_id"]: 1.0,
        }

        page, cursor = store.list_jobs(limit=2)
        self.assertEqual([job["job_id"] for job in page], [first["job_id"], second["job_id"]])
        redis_client.sorted_values[REFRESH_LOG_INDEX_KEY]["new"] = 4.0
        redis_client.values[f"{REFRESH_LOG_KEY_PREFIX}new"] = json.dumps(
            {**third, "job_id": "new"}
        )

        next_page, _ = store.list_jobs(limit=2, cursor=cursor)
        self.assertEqual([job["job_id"] for job in next_page], [third["job_id"]])


    def test_reconcile_stale_jobs_marks_interrupted_work_failed(self):
        redis_client = FakeRedis()
        store = RefreshLogStore(redis_client)
        job = store.create_job("genshin")
        store.update_job(
            job["job_id"],
            status="running",
            heartbeat_at=(utc_now() - timedelta(hours=2)).isoformat(),
        )

        reconciled = store.reconcile_stale_jobs(stale_seconds=60)
        self.assertEqual(reconciled, 1)
        self.assertEqual(store.get_job(job["job_id"])["status"], "failed")


class AdminRouteTests(unittest.TestCase):
    def test_admin_refresh_returns_job_id_without_application_token(self):
        redis_client = FakeRedis()
        with (
            patch("main._admin_redis_client", return_value=redis_client),
            patch("main._run_managed_refresh_job"),
            TestClient(app) as client,
        ):
            response = client.post("/admin/api/refresh/genshin")
            self.assertEqual(response.status_code, 202)
            payload = response.json()
            self.assertEqual(payload["game"], "genshin")
            self.assertEqual(payload["status"], "queued")
            self.assertTrue(payload["job_id"])

            status = client.get(f"/admin/api/refresh/{payload['job_id']}")
            logs = client.get("/admin/api/refresh/logs?game=genshin")

        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["status"], "queued")
        self.assertEqual(logs.status_code, 200)
        self.assertEqual(logs.json()["items"][0]["job_id"], payload["job_id"])

    def test_admin_refresh_runs_to_terminal_state(self):
        redis_client = FakeRedis()
        with (
            patch("main._admin_redis_client", return_value=redis_client),
            patch("main.force_refresh_local_data", return_value={
                "status": "succeeded",
                "item_count": 7,
                "cache_invalidated": True,
            }),
            TestClient(app) as client,
        ):
            response = client.post("/admin/api/refresh/zzz")
            job = response.json()
            status = client.get(f"/admin/api/refresh/{job['job_id']}")

        self.assertEqual(response.status_code, 202)
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["status"], "succeeded")
        self.assertEqual(status.json()["item_count"], 7)

    def test_admin_refresh_rejects_unknown_game(self):
        with (
            patch("main._admin_redis_client", return_value=FakeRedis()),
            TestClient(app) as client,
        ):
            response = client.post("/admin/api/refresh/unknown")

        self.assertEqual(response.status_code, 404)

    def test_legacy_refresh_still_requires_token(self):
        with (
            patch("main.TOKEN", "expected-token"),
            TestClient(app) as client,
        ):
            response = client.get("/refresh/genshin")

        self.assertEqual(response.status_code, 403)

    def test_legacy_refresh_creates_a_log_while_preserving_response(self):
        redis_client = FakeRedis()
        with (
            patch("main.TOKEN", "expected-token"),
            patch("main._admin_redis_client", return_value=redis_client),
            patch("main._run_managed_refresh_job"),
            TestClient(app) as client,
        ):
            response = client.get(
                "/refresh/genshin",
                headers={"x-uigf-token": "expected-token"},
            )
            logs = client.get("/admin/api/refresh/logs?game=genshin")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "Background refresh task added"})
        self.assertEqual(logs.status_code, 200)
        self.assertEqual(logs.json()["items"][0]["request_source"], "legacy")

    def test_managed_job_records_success_and_failure(self):
        redis_client = FakeRedis()
        store = RefreshLogStore(redis_client)
        success = store.create_job("genshin")
        failure = store.create_job("zzz")

        with patch("main.force_refresh_local_data", return_value={
            "status": "succeeded",
            "item_count": 42,
            "cache_invalidated": True,
        }):
            _run_managed_refresh_job("genshin", success["job_id"], redis_client)

        with patch("main.force_refresh_local_data", side_effect=RuntimeError("fetch failed")):
            _run_managed_refresh_job("zzz", failure["job_id"], redis_client)

        success_payload = store.get_job(success["job_id"])
        failure_payload = store.get_job(failure["job_id"])
        self.assertEqual(success_payload["status"], "succeeded")
        self.assertEqual(success_payload["item_count"], 42)
        self.assertTrue(success_payload["cache_invalidated"])
        self.assertEqual(failure_payload["status"], "failed")
        self.assertIn("fetch failed", failure_payload["error_summary"])


if __name__ == "__main__":
    unittest.main()
