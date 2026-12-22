import http.client
import socket
import sys
import threading
from urllib.parse import unquote_plus

import pytest

from scribe.providers._common.loopback import LoopbackListener, LoopbackResult

STATE = "s" * 40


def _get(
    base: str, query: str, *, host: str | None = None, path: str = "/", method: str = "GET"
) -> tuple[int, bytes]:
    port = int(base.rsplit(":", 1)[1].rstrip("/"))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Host": host} if host else {}
        conn.request(method, f"{path}?{query}" if query else path, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _waiter(listener: LoopbackListener) -> tuple[threading.Thread, list[LoopbackResult]]:
    out: list[LoopbackResult] = []
    t = threading.Thread(target=lambda: out.append(listener.wait()), daemon=True)
    t.start()
    return t, out


def _refused(base: str) -> bool:
    port = int(base.rsplit(":", 1)[1].rstrip("/"))
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return True
    return False


def test_binds_loopback_only() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    try:
        assert listener.address[0] == "127.0.0.1"
        assert base == f"http://127.0.0.1:{listener.address[1]}/"
    finally:
        listener.close()


def test_right_state_returns_code_and_closes() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    status, body = _get(base, f"code=abc123&state={STATE}")
    t.join(5)
    assert status == 200
    assert b"abc123" not in body and STATE.encode() not in body
    assert out == [LoopbackResult(code="abc123", error=None, outcome="code")]
    assert _refused(base)
    listener.close()
    listener.close()


def test_wrong_state_refused_and_keeps_waiting() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    status, body = _get(base, "code=evil&state=nope<script>")
    assert status == 400
    assert b"evil" not in body and b"script" not in body
    assert _get(base, "code=evil")[0] == 400
    assert t.is_alive()
    assert _get(base, f"code=good&state={STATE}")[0] == 200
    t.join(5)
    assert out[0].code == "good"


def test_wrong_path_and_method_do_not_end_wait() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    assert _get(base, f"code=x&state={STATE}", path="/other")[0] == 404
    assert _get(base, f"code=x&state={STATE}", method="POST")[0] == 405
    assert t.is_alive()
    listener.cancel()
    t.join(5)
    assert out[0].outcome == "cancelled"


def test_wrong_host_header_refused() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    assert _get(base, f"code=x&state={STATE}", host="evil.example:80")[0] == 400
    assert t.is_alive()
    assert _get(base, f"code=ok&state={STATE}")[0] == 200
    t.join(5)
    assert out[0].code == "ok"


def test_access_denied() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    _get(base, f"error=access_denied&state={STATE}")
    t.join(5)
    assert out == [LoopbackResult(code=None, error="access_denied", outcome="denied")]
    assert _refused(base)


def test_other_error_is_denied_with_text() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    status, body = _get(base, f"error=server_error&state={STATE}")
    t.join(5)
    assert status == 200
    assert b"server_error" not in body
    assert out[0].outcome == "denied" and out[0].error == "server_error"


def test_error_with_wrong_state_ignored() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, _ = _waiter(listener)
    assert _get(base, "error=access_denied&state=bad")[0] == 400
    assert t.is_alive()
    listener.cancel()
    t.join(5)


def test_timeout_closes() -> None:
    listener = LoopbackListener(STATE, timeout_s=0.2)
    base = listener.start()
    assert listener.wait() == LoopbackResult(code=None, error=None, outcome="timeout")
    assert _refused(base)


def test_cancel_from_another_thread() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    threading.Timer(0.1, listener.cancel).start()
    t.join(5)
    assert out == [LoopbackResult(code=None, error=None, outcome="cancelled")]
    assert _refused(base)


def test_second_request_after_success_not_served() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, _ = _waiter(listener)
    _get(base, f"code=one&state={STATE}")
    t.join(5)
    with pytest.raises(OSError):
        _get(base, f"code=two&state={STATE}")


def test_wait_before_start_is_an_error() -> None:
    with pytest.raises(RuntimeError):
        LoopbackListener(STATE).wait()


# --- fix round 1 -----------------------------------------------------------------------------


def _raw(base: str, payload: bytes, *, read: bool = True) -> bytes:
    port = int(base.rsplit(":", 1)[1].rstrip("/"))
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(payload)
        if not read:
            return b""
        chunks: list[bytes] = []
        while chunk := s.recv(4096):
            chunks.append(chunk)
        return b"".join(chunks)


def _status(raw: bytes) -> int:
    return int(raw.split(b" ", 2)[1])


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows drops a request still unread when the client resets the connection, so "
    "whether the code arrives is a race the app cannot win; a browser does not do this",
)
def test_client_disconnect_still_delivers_code() -> None:
    import struct

    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    port = listener.address[1]
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.sendall(f"GET /?code=abc&state={STATE} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    s.close()  # RST: the reply cannot be written
    t.join(2)
    assert not t.is_alive()
    assert out[0].code == "abc"
    assert _refused(base)


def test_close_from_another_thread_ends_wait_as_cancelled() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    threading.Timer(0.1, listener.close).start()
    t.join(2)
    assert out == [LoopbackResult(code=None, error=None, outcome="cancelled")]
    assert _refused(base)


def test_deadline_enforced_without_wait() -> None:
    listener = LoopbackListener(STATE, timeout_s=0.2)
    base = listener.start()
    for _ in range(100):
        if _refused(base):
            break
        threading.Event().wait(0.05)
    assert _refused(base)
    assert listener.wait().outcome == "timeout"


def test_start_after_close_raises_and_close_before_start_is_noop() -> None:
    listener = LoopbackListener(STATE)
    listener.close()
    listener.close()
    with pytest.raises(RuntimeError):
        listener.start()


def test_concurrent_close_both_return_after_port_closed() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    seen: list[bool] = []

    def closer() -> None:
        listener.close()
        seen.append(_refused(base))

    threads = [threading.Thread(target=closer) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(5)
    assert seen == [True, True]


def test_repr_hides_secrets() -> None:
    from scribe.providers._common.oauth import new_pkce

    r = LoopbackResult(code="topsecretcode", error="vendortext", outcome="code")
    assert "topsecretcode" not in repr(r) and "vendortext" not in repr(r)
    p = new_pkce()
    assert p.verifier not in repr(p)


@pytest.mark.parametrize(
    "host",
    [None, "localhost:{port}", "LOCALHOST:{port}", "127.0.0.1.:{port}", "127.0.0.1:{port}@evil"],
)
def test_bad_host_variants_refused_and_keep_waiting(host: str | None) -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, _ = _waiter(listener)
    port = listener.address[1]
    lines = f"GET /?code=x&state={STATE} HTTP/1.1\r\n"
    if host:
        lines += f"Host: {host.format(port=port)}\r\n"
    raw = _raw(base, (lines + "Connection: close\r\n\r\n").encode())
    assert _status(raw) == 400
    assert t.is_alive()
    listener.cancel()
    t.join(5)


def test_host_checked_before_method_and_path() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    try:
        assert _get(base, "", host="evil:1", path="/other")[0] == 400
        assert _get(base, "", host="evil:1", method="POST")[0] == 400
    finally:
        listener.close()


def test_second_valid_request_before_wait_returns_is_refused() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    assert _get(base, f"code=one&state={STATE}")[0] == 200
    try:
        status = _get(base, f"code=two&state={STATE}")[0]
        assert status == 400
    except OSError:
        pass  # already closed is also fine
    assert listener.wait().code == "one"


def test_duplicate_state_refused() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, _ = _waiter(listener)
    assert _get(base, f"code=x&state={STATE}&state={STATE}")[0] == 400
    assert t.is_alive()
    listener.cancel()
    t.join(5)


def test_right_state_without_code_or_error_keeps_waiting() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, _ = _waiter(listener)
    assert _get(base, f"state={STATE}")[0] == 400
    assert t.is_alive()
    listener.cancel()
    t.join(5)


def test_error_and_code_gives_denied_without_code() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    _get(base, f"code=abc&error=access_denied&state={STATE}")
    t.join(5)
    assert out == [LoopbackResult(code=None, error="access_denied", outcome="denied")]


def test_cancel_before_wait_and_after_success() -> None:
    a = LoopbackListener(STATE)
    a.start()
    a.cancel()
    assert a.wait().outcome == "cancelled"
    b = LoopbackListener(STATE)
    base = b.start()
    _get(base, f"code=k&state={STATE}")
    b.cancel()
    assert b.wait().code == "k"


def test_malformed_requests_get_static_page_without_banner() -> None:
    listener = LoopbackListener(STATE)
    base = listener.start()
    try:
        _, ref = _get(base, "", path="/other")
        for payload in (
            b"GET / HTTP/9.9\r\n\r\n",
            b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n",
            b"BREW /pot HTTP/1.1\r\n\r\n",
            b"G\x00\x01E T\r\n\r\n",
        ):
            raw = _raw(base, payload)
            head, _, body = raw.partition(b"\r\n\r\n")
            assert body == ref
            assert b"Python" not in head and b"BaseHTTP" not in head
            assert b"9.9" not in raw and b"BREW" not in raw
    finally:
        listener.close()


def test_state_can_be_given_after_start_and_nothing_is_accepted_before() -> None:
    listener = LoopbackListener(timeout_s=600.0)
    base = listener.start()
    try:
        t, out = _waiter(listener)
        status, _ = _get(base, f"code=early&state={STATE}")
        assert status == 400 and not out
        listener.expect_state(STATE)
        with pytest.raises(RuntimeError):
            listener.expect_state("other" * 10)
        status, _ = _get(base, f"code=abc123&state={STATE}")
        t.join(5)
        assert status == 200
        assert out == [LoopbackResult(code="abc123", error=None, outcome="code")]
    finally:
        listener.close()


def test_an_empty_expected_state_is_refused() -> None:
    listener = LoopbackListener()
    with pytest.raises(ValueError):
        listener.expect_state("")
    listener.close()


# --- What a redirect's error carries: its code and a leading detail code, never the text. ---


def _denied_with(query: str) -> tuple[LoopbackResult, bytes]:
    listener = LoopbackListener(STATE)
    base = listener.start()
    t, out = _waiter(listener)
    status, body = _get(base, f"{query}&state={STATE}")
    t.join(5)
    assert status == 200
    return out[0], body


@pytest.mark.parametrize(
    ("description", "subcode"),
    [
        ("AADSTS65001%3A+The+user+or+administrator+has+not+consented", "AADSTS65001"),
        ("AADSTS90094%3A+Admin+approval+required", "AADSTS90094"),
        ("+AADSTS53003%3A+Blocked+by+Conditional+Access", "AADSTS53003"),
        ("AADSTS53003", "AADSTS53003"),
        ("See+AADSTS65001+for+details", None),
        ("aadsts65001%3A+lower+case", None),
        ("AADSTS%3A+no+digits", None),
        ("AADSTS" + "9" * 11, None),
        ("AADSTS65001" + "x" * 5000, "AADSTS65001"),
        ("%00AADSTS65001", None),
        ("%0AAADSTS65001", None),
        ("AADSTS65001%0D%0ASet-Cookie%3A+a%3Db", "AADSTS65001"),
        ("%3Cscript%3EAADSTS65001%3C%2Fscript%3E", None),
        ("", None),
    ],
)
def test_only_a_leading_aadsts_code_is_kept_from_the_description(
    description: str, subcode: str | None
) -> None:
    result, body = _denied_with(f"error=access_denied&error_description={description}")
    kept = unquote_plus(description)[:500] or None
    assert result == LoopbackResult(None, "access_denied", "denied", subcode, kept)
    assert b"AADSTS" not in body and b"script" not in body and b"Cookie" not in body


def test_the_description_is_kept_cut_to_500_characters_and_out_of_repr() -> None:
    result, body = _denied_with(f"error=access_denied&error_description=user+cap{'x' * 1000}")
    assert result.error_description == ("user cap" + "x" * 1000)[:500]
    assert "user cap" not in repr(result) and "xxx" not in repr(result)
    assert b"user cap" not in body


def test_a_redirect_without_a_description_has_no_subcode() -> None:
    result, _ = _denied_with("error=consent_required")
    assert result == LoopbackResult(None, "consent_required", "denied", None)


@pytest.mark.parametrize(
    "error",
    [
        "%3Cb%3Ebold%3C%2Fb%3E",
        "access_denied%0D%0AX%3A+y",
        "a+b",
        "x" * 65,
        "caf%C3%A9",
        "",
    ],
)
def test_an_error_that_is_not_a_plain_code_is_dropped_but_still_ends_the_wait(error: str) -> None:
    result, body = _denied_with(f"error={error}&error_description=AADSTS65001")
    assert result == LoopbackResult(None, None, "denied", "AADSTS65001", "AADSTS65001")
    assert b"bold" not in body and b"access_denied" not in body


def test_the_error_and_its_subcode_are_kept_out_of_repr() -> None:
    result = LoopbackResult(None, "consent_required", "denied", "AADSTS65001")
    assert "consent_required" not in repr(result) and "AADSTS" not in repr(result)


def test_the_page_after_a_redirect_error_does_not_claim_the_user_cancelled() -> None:
    # The error may mean an administrator must approve the app: the app says which.
    _, body = _denied_with("error=access_denied&error_description=AADSTS65001")
    assert b"cancelled" not in body.lower()
    assert b"return to the app" in body
