import http.client
import socket
import threading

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
