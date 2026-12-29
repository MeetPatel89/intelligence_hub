"""Several servers starting together on a store that holds no catalog yet publish the first one once."""
import threading

import sqlalchemy as sa

from ihub_semantic import seed, store
from ihub_semantic.storage import tables as T


def test_servers_starting_together_publish_the_first_catalog_once():
    # A store that holds no catalog: on a server, one with no identity in its tables.
    with store.catalog_conn() as c:
        c.execute(sa.delete(T.meta).where(T.meta.c.key == "catalog_id"))
    if store.catalog_database().path is not None:
        store.catalog_database().path.unlink()
    assert not store.exists()

    failed = []

    def start():
        try:
            seed.ensure_seeded()
        except Exception as exc:  # pragma: no cover - shown by the assertion below
            failed.append(repr(exc))

    # One process owns a SQLite store's files, so there one server starts; on a server store, three do.
    servers = [threading.Thread(target=start) for _ in range(1 if store.catalog_database().path is not None else 3)]
    for server in servers:
        server.start()
    for server in servers:
        server.join(timeout=120)
    assert failed == []
    assert store.exists() and store.published_version() == 1
    sets = store.list_change_sets()
    assert [(one["title"], one["status"]) for one in sets] == [("Initial licensing model", "published")]
    # Whole, not what one server left while another emptied it.
    model = store.published_model()
    assert {"producers", "licenses", "contracts"} <= {dataset["name"] for dataset in model.datasets()}
