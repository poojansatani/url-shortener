"""Lease a unique Snowflake worker ID (0-1023) from ZooKeeper.

znode layout:
    /url-shortener/worker-ids/0    (ephemeral, data = "shortener-1:pid")
    /url-shortener/worker-ids/1    (ephemeral, data = "shortener-2:pid")
    ...

Each process tries to *create* /worker-ids/<n> for n = 0, 1, 2, ... The first create that
succeeds is its ID. ZooKeeper creates are atomic, so two processes can never win the same n.
The node is EPHEMERAL: when the process dies (or its session expires) ZooKeeper deletes it
and the ID becomes free again.

If the session is lost (network partition), the node may already belong to someone else,
so the generator stops issuing IDs until we reconnect and lease an ID again.
"""
import logging
import os
import threading

from kazoo.client import KazooClient, KazooState
from kazoo.exceptions import NodeExistsError

from app.core.snowflake import MAX_WORKER_ID, SnowflakeGenerator

log = logging.getLogger(__name__)


class ZooKeeperWorkerIdAllocator:
    def __init__(self, hosts: str, root: str, generator: SnowflakeGenerator, instance: str):
        self._root = root.rstrip("/")
        self._generator = generator
        self._label = f"{instance}:{os.getpid()}".encode()
        self._client = KazooClient(hosts=hosts, timeout=10.0)
        self._lease_lock = threading.Lock()
        self.node_path: str | None = None

    def start(self, connect_timeout: float = 60.0) -> int:
        self._client.start(timeout=connect_timeout)
        self._client.add_listener(self._on_state_change)
        self._client.ensure_path(self._root)
        return self._lease()

    def _lease(self) -> int:
        with self._lease_lock:
            for candidate in range(MAX_WORKER_ID + 1):
                path = f"{self._root}/{candidate}"
                try:
                    self._client.create(path, self._label, ephemeral=True)
                except NodeExistsError:
                    continue
                self.node_path = path
                self._generator.set_worker_id(candidate)
                log.info("leased worker id %s from ZooKeeper (%s)", candidate, path)
                return candidate
        raise RuntimeError("all 1024 worker IDs are in use")

    def _on_state_change(self, state: str) -> None:
        # Runs on kazoo's thread. Never block here; hand work to another thread.
        if state == KazooState.LOST:
            log.warning("ZooKeeper session lost; pausing ID generation")
            self._generator.set_worker_id(None)
            self.node_path = None
            self._client.handler.spawn(self._relaunch)
        elif state == KazooState.SUSPENDED:
            log.warning("ZooKeeper connection suspended; pausing ID generation")
            self._generator.set_worker_id(None)
        elif state == KazooState.CONNECTED and self.node_path is not None:
            # Reconnected within the session timeout: our ephemeral node still exists.
            worker = int(self.node_path.rsplit("/", 1)[1])
            self._generator.set_worker_id(worker)
            log.info("ZooKeeper reconnected; resuming with worker id %s", worker)

    def _relaunch(self) -> None:
        try:
            self._client.ensure_path(self._root)
            self._lease()
        except Exception:  # noqa: BLE001 - keep retrying via kazoo's own reconnect loop
            log.exception("could not re-lease a worker id")

    def stop(self) -> None:
        try:
            if self.node_path:
                self._client.delete(self.node_path)
        finally:
            self._client.stop()
            self._client.close()
