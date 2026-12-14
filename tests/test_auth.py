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
