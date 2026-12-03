import _guard

import copy

import pytest
from _spool_vectors import ENVELOPE, MESSAGE, VECTORS
from aicomm import protocol


def _cases(expect):
    return [
        pytest.param(copy.deepcopy(vector['envelope']), id=vector['name'])
        for vector in VECTORS
        if vector['expect'] == expect
    ]


def test_shared_envelope_vectors_aicomm():
    assert protocol.read_envelope(ENVELOPE) == MESSAGE
    with pytest.raises(ValueError):
        protocol.read_envelope({**ENVELOPE, 'version': 2})


@pytest.mark.parametrize('envelope', _cases('accept'))
def test_aicomm_accepts_shared_vector(envelope):
    assert protocol.read_envelope(envelope) == envelope['message']


@pytest.mark.parametrize('envelope', _cases('reject'))
def test_aicomm_rejects_shared_vector(envelope):
    with pytest.raises(ValueError):
        protocol.read_envelope(envelope)


@pytest.mark.parametrize('envelope', _cases('pmo-rejects'))
def test_aicomm_accepts_intentional_pmo_only_reject_vector(envelope):
    # Intentional (#677): pmo applies the frozen contract exactly; aicomm writes these
    # files itself and only validates the values it must produce.  See _spool_vectors.
    assert protocol.read_envelope(envelope) == envelope['message']
