import _guard

import copy

import pytest
from _spool_vectors import VECTORS
from aicomm import protocol
from pmo import _spool_protocol

# The same pure-data vectors, fed to both mirrors in one place (#677).  C-2 keeps the two
# implementations separate (pmo does not import aicomm), so this file is the third reader
# of _spool_vectors.py: it proves the pair of independent implementations still agree on
# every vector, and that the only disagreements are the ones listed as 'pmo-rejects'.

IMPLEMENTATIONS = (
    pytest.param('aicomm', protocol.read_envelope, id='aicomm'),
    pytest.param('pmo', _spool_protocol.read_envelope, id='pmo'),
)


def _accepts(read_envelope, envelope):
    try:
        read_envelope(envelope)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize('side,read_envelope', IMPLEMENTATIONS)
@pytest.mark.parametrize('vector', VECTORS, ids=lambda vector: vector['name'])
def test_vector_meets_stated_expectation(side, read_envelope, vector):
    envelope = copy.deepcopy(vector['envelope'])
    rejects = vector['expect'] == 'reject' or (
        vector['expect'] == 'pmo-rejects' and side == 'pmo')
    if rejects:
        with pytest.raises(ValueError):
            read_envelope(envelope)
    else:
        assert read_envelope(envelope) == envelope['message']


@pytest.mark.parametrize('vector', VECTORS, ids=lambda vector: vector['name'])
def test_only_intentional_divergence_between_sides(vector):
    envelope = copy.deepcopy(vector['envelope'])
    aicomm_accepts = _accepts(protocol.read_envelope, copy.deepcopy(envelope))
    pmo_accepts = _accepts(_spool_protocol.read_envelope, copy.deepcopy(envelope))
    if vector['expect'] == 'pmo-rejects':
        assert (aicomm_accepts, pmo_accepts) == (True, False), vector['note']
    else:
        # No vector may be refused by aicomm and accepted by pmo; aicomm is never the
        # stricter side (REPORT-661-arch-gate.md §①).
        assert aicomm_accepts == pmo_accepts == (vector['expect'] == 'accept'), vector['note']
