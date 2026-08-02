import asyncio
import contextlib
import logging
import threading
from typing import Any, cast

from qdrant_client import (  # type: ignore[import-not-found]  # ty:ignore[unresolved-import]
    AsyncQdrantClient,
    QdrantClient,
)

from private_gpt.settings.settings import Settings

logger = logging.getLogger(__name__)


class _SynchronizedLocalQdrantAdapter:
    """Serialize every synchronous call made to a local Qdrant client."""

    def __init__(self, client: QdrantClient, lock: threading.RLock) -> None:
        self._client = client
        self._lock = lock

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._client, name)
        if not callable(attribute):
            return attribute

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                return attribute(*args, **kwargs)

        return call


class _LocalAsyncQdrantAdapter:
    """Expose the synchronized local client through the async interface."""

    def __init__(self, client: QdrantClient, lock: threading.RLock) -> None:
        self._client = client
        self._lock = lock

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._client, name)
        if not callable(attribute):
            return attribute

        async def call(*args: Any, **kwargs: Any) -> Any:
            def invoke() -> Any:
                with self._lock:
                    return attribute(*args, **kwargs)

            return await asyncio.to_thread(invoke)

        return call

    async def close(self) -> None:
        """The owning QdrantClients instance closes the shared sync client."""


class QdrantClients:
    client: QdrantClient
    aclient: AsyncQdrantClient

    def __init__(self, client: QdrantClient, aclient: AsyncQdrantClient) -> None:
        self.client = client
        self.aclient = aclient

    def close(self) -> None:
        """Close the sync and async clients."""
        if not self:
            return

        if self.client and hasattr(self.client, "close") and self.client:
            self.client.close()

        logger.debug("Closing Qdrant clients")
        if self.client:
            del self.client
        if self.aclient:
            del self.aclient

    async def aclose(self) -> None:
        """Close the async client."""
        if not self:
            return

        if hasattr(self.aclient, "close"):
            await self.aclient.close()

        logger.debug("Closing async Qdrant client")
        if self.aclient:
            del self.aclient

    def __del__(self) -> None:
        """Ensure the clients are closed when the instance is deleted."""
        with contextlib.suppress(Exception):
            self.close()
            del self


class QdrantClientBuilder:
    @staticmethod
    def build_clients(settings: Settings) -> QdrantClients:
        if settings.qdrant is None:
            client = QdrantClient()
            aclient = AsyncQdrantClient()

            return QdrantClients(
                client=client,
                aclient=aclient,
            )

        config = settings.qdrant.get_parameters(QdrantClient, exclude_none=True)

        if QdrantClientBuilder.is_local_path(config):
            from private_gpt.paths import resolve_data_path

            config = dict(config)
            config["path"] = str(resolve_data_path(config["path"]))
            # Async calls run in worker threads. Disabling SQLite's thread check
            # is safe here because both adapters share the same serialization lock.
            config["force_disable_check_same_thread"] = True
            local_client = QdrantClient(**config)
            local_lock = threading.RLock()
            # QdrantLocal permits only one client per storage path. The patched
            # vector store routes its async operations through this sync client
            # in local mode, so adapt it instead of opening the path twice.
            client = cast(
                QdrantClient,
                _SynchronizedLocalQdrantAdapter(local_client, local_lock),
            )
            aclient = cast(
                AsyncQdrantClient,
                _LocalAsyncQdrantAdapter(local_client, local_lock),
            )

        else:
            client = QdrantClient(**config)
            aclient = AsyncQdrantClient(**config)

        return QdrantClients(
            client=client,
            aclient=aclient,
        )

    @staticmethod
    def is_local_path(config: dict[str, Any]) -> bool:
        return config.get("path") is not None
