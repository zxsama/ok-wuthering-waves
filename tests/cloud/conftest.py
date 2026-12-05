import pytest


@pytest.fixture
def isolated_ok_globals(monkeypatch):
    from ok import og

    # CloudOK publishes its runtime on this shared object during startup.
    monkeypatch.setattr(og, "__dict__", vars(og).copy())
