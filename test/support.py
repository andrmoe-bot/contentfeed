"""Shared setup for tests that use the server's data files."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import server


@contextmanager
def temporary_data_dir():
    """Use normal data-directory setup and restore the previous configuration on exit."""
    names = (*server.DATA_FILES, "SOURCE_TABLE", "SOURCE_BY_NAME")
    previous = {name: getattr(server, name) for name in names}
    with TemporaryDirectory() as directory:
        try:
            server.set_data_dir(Path(directory))
            yield
        finally:
            vars(server).update(previous)
