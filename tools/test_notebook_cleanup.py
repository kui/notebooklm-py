# /// script
# requires-python = ">=3.11"
# dependencies = ["notebooklm-py"]
# ///
"""notebook_cleanup.run_with() の待ち時間の判定のテスト。NotebookLM には接続しない。

実行: uv run --quiet --script tools/test_notebook_cleanup.py
"""

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import audio_overview
import notebook_cleanup
from notebooklm.exceptions import NotebookLimitError, RPCError

LIMIT = 100


class FakeClient:
    def __init__(self, owned: int, limit: int | None = LIMIT, shared: int = 0):
        self.items = [
            SimpleNamespace(
                id=str(i),
                title=str(i),
                is_owner=i < owned,
                created_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=i),
                sources_count=1,
            )
            for i in range(owned + shared)
        ]
        self.limit = limit
        self.deleted: list[str] = []
        self.notebooks = SimpleNamespace(list=self._list, delete=self._delete)
        self.settings = SimpleNamespace(get_account_limits=self._limits)
        self.artifacts = SimpleNamespace(list=self._artifacts)

    async def _list(self):
        return list(self.items)

    async def _delete(self, nb_id):
        self.deleted.append(nb_id)

    async def _limits(self):
        return SimpleNamespace(notebook_limit=self.limit)

    async def _artifacts(self, *_):
        return []


class CooldownTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in {"JOBS_DIR": root, "LOCK_PATH": root / ".lock", "STATE_PATH": root / ".state.json"}.items():
            patcher = mock.patch.object(notebook_cleanup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cleanup(self, client: FakeClient, dry_run: bool = False, played_only: bool = False) -> str:
        async def do(op):
            return await op(client)

        return asyncio.run(notebook_cleanup.run_with(do, 1, dry_run, played_only))["status"]

    def run_after_cleanup(self, client: FakeClient, **kwargs) -> str:
        notebook_cleanup.record_cleanup([])
        return self.run_cleanup(client, **kwargs)

    def test_cooldown_applies_only_to_limit_cleanup(self):
        self.assertEqual(self.run_cleanup(FakeClient(5)), "deleted")
        self.assertEqual(self.run_after_cleanup(FakeClient(5), dry_run=True), "dry_run")
        self.assertEqual(self.run_after_cleanup(FakeClient(5), played_only=True), "nothing_deletable")

    def test_deletes_within_cooldown_when_full(self):
        for owned in (LIMIT - 1, LIMIT):
            client = FakeClient(owned)
            self.assertEqual(self.run_after_cleanup(client), "deleted")
            self.assertEqual(client.deleted, ["0"])

    def test_skips_within_cooldown_when_room_left(self):
        client = FakeClient(LIMIT - 2, shared=5)
        self.assertEqual(self.run_after_cleanup(client), "recently_cleaned")
        self.assertEqual(client.deleted, [])

    def test_skips_within_cooldown_when_limit_unknown(self):
        client = FakeClient(LIMIT, limit=None)
        self.assertEqual(self.run_after_cleanup(client), "recently_cleaned")
        self.assertEqual(client.deleted, [])


class CreateNotebookTest(unittest.TestCase):
    def create(self, owned: int):
        client = FakeClient(owned, shared=5)

        async def reject(_title):
            raise RPCError("resource exhausted", rpc_code=8)

        client.notebooks.create = reject
        asyncio.run(audio_overview.create_notebook(client, ""))

    def test_rejection_at_limit_is_limit_error(self):
        with self.assertRaises(NotebookLimitError):
            self.create(LIMIT - 1)

    def test_rejection_with_room_stays_rpc_error(self):
        with self.assertRaises(RPCError) as caught:
            self.create(LIMIT - 2)
        self.assertNotIsInstance(caught.exception, NotebookLimitError)


if __name__ == "__main__":
    unittest.main()
