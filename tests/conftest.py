import pytest

from adn.generate import generate_dataset


@pytest.fixture(scope="session")
def small_dataset(tmp_path_factory):
    out = tmp_path_factory.mktemp("ds")
    manifest = generate_dataset(out, n_sites=40, days=2, n_faults=13, seed=3, verbose=False)
    return out, manifest
