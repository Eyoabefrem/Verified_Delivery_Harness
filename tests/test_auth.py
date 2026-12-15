from harness.auth import sign, verify

SECRET = "s3cret"
BODY = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}'


def _ok(t=1_700_000_000, body=BODY, now=None, secret=SECRET):
    return verify(SECRET, f"Bearer {secret}", sign(secret, t, body), body, 300,
                  now=t if now is None else now)


def test_valid():
    assert _ok() is None


def test_wrong_bearer():
    assert verify(SECRET, "Bearer nope", sign(SECRET, 1, BODY), BODY, 300, now=1) == "bad bearer"


def test_missing_signature():
    assert verify(SECRET, f"Bearer {SECRET}", None, BODY, 300) == "missing signature"


def test_tampered_body():
    t = 1_700_000_000
    sig = sign(SECRET, t, BODY)
    assert verify(SECRET, f"Bearer {SECRET}", sig, BODY + b" ", 300, now=t) == "bad signature"


def test_stale():
    assert _ok(now=1_700_000_000 + 301) == "stale signature"


def test_future_skew_within_tolerance():
    assert _ok(now=1_700_000_000 - 299) is None


def test_malformed():
    assert verify(SECRET, f"Bearer {SECRET}", "garbage", BODY, 300) == "malformed signature"


def test_multiple_v1_accepts_any_match():
    t = 1_700_000_000
    good = sign(SECRET, t, BODY).split("v1=")[1]
    hdr = f"t={t},v1={'0' * 64},v1={good}"
    assert verify(SECRET, f"Bearer {SECRET}", hdr, BODY, 300, now=t) is None


# ---- Standard Webhooks variant -------------------------------------------
import base64  # noqa: E402

from harness.auth import sign_standard, verify_request  # noqa: E402

WH = "whsec_" + base64.b64encode(b"k" * 24).decode()


def _sw_headers(t=1_700_000_000, body=BODY, secret=WH, bearer=True):
    h = {"webhook-id": "msg_1", "webhook-timestamp": str(t),
         "webhook-signature": sign_standard(secret, "msg_1", t, body)}
    if bearer:
        h["authorization"] = f"Bearer {WH}"
    return h


def test_standard_webhooks_valid_with_and_without_bearer():
    assert verify_request(WH, _sw_headers(), BODY, 300, now=1_700_000_000) is None
    assert verify_request(WH, _sw_headers(bearer=False), BODY, 300, now=1_700_000_000) is None


def test_standard_webhooks_rejects_tamper_stale_and_wrong_key():
    assert verify_request(WH, _sw_headers(), BODY + b"x", 300, now=1_700_000_000) == "bad signature"
    assert verify_request(WH, _sw_headers(), BODY, 300, now=1_700_000_400) == "stale signature"
    other = "whsec_" + base64.b64encode(b"z" * 24).decode()
    assert verify_request(WH, _sw_headers(secret=other, bearer=False), BODY, 300,
                          now=1_700_000_000) == "bad signature"


def test_no_signature_at_all_is_refused():
    assert verify_request(WH, {"authorization": f"Bearer {WH}"}, BODY, 300) == "missing signature"
