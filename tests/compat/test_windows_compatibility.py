import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from qdrant_client import models

import private_gpt.components.vector_store.qdrant_client_builder as builder_module
import private_gpt.paths as paths_module
from private_gpt.celery.model import Task, TaskStatus
from private_gpt.components.vector_store.qdrant_client_builder import (
    QdrantClientBuilder,
)
from private_gpt.server.ingest import ingest_router


class _QdrantSettings:
    def __init__(self, parameters: dict[str, object]) -> None:
        self._parameters = parameters

    def get_parameters(
        self, client_type: type[object], *, exclude_none: bool
    ) -> dict[str, object]:
        del client_type, exclude_none
        return self._parameters.copy()


def _settings(**qdrant_parameters: object) -> object:
    return SimpleNamespace(qdrant=_QdrantSettings(qdrant_parameters))


@contextlib.contextmanager
def _writable_test_directory() -> Iterator[Path]:
    root = Path(os.environ.get("PGPT_TEST_TEMP_ROOT", Path.cwd() / ".test-runtime"))
    root.mkdir(mode=0o777, parents=True, exist_ok=True)
    directory = root / f"compat-{uuid4().hex}"
    directory.mkdir(mode=0o777)
    try:
        yield directory
    finally:
        shutil.rmtree(directory)
        with contextlib.suppress(OSError):
            root.rmdir()


def test_ingest_task_models_exist_when_celery_runtime_is_installed() -> None:
    assert ingest_router.Task is Task
    assert ingest_router.TaskStatus is TaskStatus


def test_ingest_router_imports_when_celery_is_not_installed() -> None:
    script = """
import builtins

original_import = builtins.__import__

def import_without_celery(name, *args, **kwargs):
    if name == "celery" or name.startswith("celery."):
        raise ModuleNotFoundError("blocked optional celery dependency")
    return original_import(name, *args, **kwargs)

builtins.__import__ = import_without_celery
from private_gpt.server.ingest import ingest_router
assert ingest_router._CELERY_AVAILABLE is False
assert ingest_router.Task.__name__ == "Task"
assert ingest_router.TaskStatus.__name__ == "TaskStatus"
"""
    with _writable_test_directory() as test_directory:
        result = subprocess.run(
            [sys.executable, "-P", "-c", script],
            cwd=test_directory,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    assert result.returncode == 0, result.stderr


async def test_local_qdrant_sync_and_async_interfaces_share_one_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _writable_test_directory() as test_directory:
        qdrant_path = test_directory / "qdrant"
        monkeypatch.setattr(
            paths_module,
            "resolve_data_path",
            lambda path: qdrant_path,
        )

        clients = QdrantClientBuilder.build_clients(
            _settings(path="local_data/qdrant")  # type: ignore[arg-type]
        )
        clients.client.create_collection(
            collection_name="documents",
            vectors_config=models.VectorParams(
                size=2,
                distance=models.Distance.COSINE,
            ),
        )
        clients.client.upsert(
            collection_name="documents",
            points=[models.PointStruct(id=1, vector=[1.0, 0.0])],
        )

        result = await clients.aclient.query_points(
            collection_name="documents",
            query=[1.0, 0.0],
            limit=1,
        )
        assert [point.id for point in result.points] == [1]

        await asyncio.gather(
            clients.aclient.upsert(
                collection_name="documents",
                points=[models.PointStruct(id=2, vector=[0.0, 1.0])],
            ),
            asyncio.to_thread(
                clients.client.upsert,
                collection_name="documents",
                points=[models.PointStruct(id=3, vector=[0.5, 0.5])],
            ),
        )
        result = clients.client.query_points(
            collection_name="documents",
            query=[0.0, 1.0],
            limit=1,
        )
        assert [point.id for point in result.points] == [2]

        result = await clients.aclient.query_points(
            collection_name="documents",
            query=[0.5, 0.5],
            limit=1,
        )
        assert [point.id for point in result.points] == [3]

        clients.close()


def test_remote_qdrant_still_builds_sync_and_async_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_factory = Mock(return_value=Mock())
    async_factory = Mock(return_value=Mock())
    monkeypatch.setattr(builder_module, "QdrantClient", sync_factory)
    monkeypatch.setattr(builder_module, "AsyncQdrantClient", async_factory)

    clients = QdrantClientBuilder.build_clients(  # type: ignore[arg-type]
        _settings(url="http://qdrant:6333")
    )

    sync_factory.assert_called_once_with(url="http://qdrant:6333")
    async_factory.assert_called_once_with(url="http://qdrant:6333")
    assert clients.client is sync_factory.return_value
    assert clients.aclient is async_factory.return_value
