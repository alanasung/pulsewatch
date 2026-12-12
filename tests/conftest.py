import pytest

from pulsewatch.store import Store


@pytest.fixture
def make_store(tmp_path):
    """Create throwaway Stores and close them after the test (no leaked connections)."""
    stores = []

    def _make():
        store = Store(str(tmp_path / f"t{len(stores)}.db"))
        stores.append(store)
        return store

    yield _make
    for store in stores:
        store.close()
