import _guard

import pytest
from _spool_vectors import ENVELOPE, MESSAGE
from aicomm import protocol


def test_shared_envelope_vectors_aicomm():
    assert protocol.read_envelope(ENVELOPE) == MESSAGE
    with pytest.raises(ValueError):
        protocol.read_envelope({**ENVELOPE, 'version': 2})
