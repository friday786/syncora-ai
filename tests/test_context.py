import time

import pytest

from syncora_ai.context import ContextError, sign, verify

from .conftest import SECRET, make_token


def test_valid_token_round_trips():
    ctx = verify(make_token(role="Doctor", domains=("opd", "patients")), SECRET)
    assert ctx.role == "Doctor" and ctx.company_id == 1 and ctx.can("opd") and not ctx.can("financial")


def test_tampered_payload_is_rejected():
    token = make_token(role="Reception", domains=("appointments",))
    body, mac = token.split(".")
    forged = sign({"sub": "u1", "role": "Admin", "domains": ["*"], "exp": int(time.time()) + 300}, "other-secret-xxxxxxxxxxxxxxxxxxxxxxxx")
    with pytest.raises(ContextError):
        verify(forged.split(".")[0] + "." + mac, SECRET)


def test_wrong_secret_is_rejected():
    with pytest.raises(ContextError):
        verify(make_token(), "another-secret-another-secret-another-1")


def test_expired_token_is_rejected():
    with pytest.raises(ContextError):
        verify(make_token(exp_in=-120), SECRET)


@pytest.mark.parametrize("bad", [None, "", "abc", "a.b"])
def test_garbage_is_rejected(bad):
    with pytest.raises(ContextError):
        verify(bad, SECRET)
