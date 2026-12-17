import threading

import pytest

from scribe.core.shell_link import LineWriter, ShellLink
from scribe.core.tray import TrayMenu


def _link() -> tuple[ShellLink, list[str]]:
    lines: list[str] = []
    return ShellLink(LineWriter(lines.append).write), lines


def test_show_line_exact() -> None:
    link, lines = _link()
    link.show("/settings/updates?install=1")
    assert lines == ['SHOW {"page": "/settings/updates?install=1"}']


def test_show_without_page() -> None:
    link, lines = _link()
    link.show()
    link.show(None)
    assert lines == ["SHOW {}", "SHOW {}"]


@pytest.mark.parametrize(
    "page", ["https://x", "//evil", "settings", "/a\n", "/a\x7f", "/" + "a" * 200, ""]
)
def test_invalid_pages_not_sent(page: str, caplog: pytest.LogCaptureFixture) -> None:
    link, lines = _link()
    with caplog.at_level("WARNING"):
        link.show(page)
    assert lines == []
    assert not page.strip() or page not in caplog.text


def test_page_with_colon_after_slash_is_valid() -> None:
    link, lines = _link()
    link.show("/a:b")
    assert lines == ['SHOW {"page": "/a:b"}']


def test_page_of_200_chars_is_valid() -> None:
    link, lines = _link()
    link.show("/" + "a" * 199)
    assert len(lines) == 1


def test_write_swallows_os_error() -> None:
    def boom(_: str) -> None:
        raise OSError

    ShellLink(LineWriter(boom).write).show("/x")


def test_tray_and_show_lines_do_not_interleave() -> None:
    chunks: list[str] = []

    def emit(line: str) -> None:
        # Two steps, so an unlocked writer would interleave the halves.
        chunks.append(line[:5])
        chunks.append(line[5:])

    writer = LineWriter(emit)
    tray = TrayMenu(writer.write)
    link = ShellLink(writer.write)

    def tray_loop() -> None:
        for _ in range(200):
            tray.publish()

    def show_loop() -> None:
        for _ in range(200):
            link.show("/settings")

    threads = [threading.Thread(target=tray_loop), threading.Thread(target=show_loop)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = ["".join(chunks[i : i + 2]) for i in range(0, len(chunks), 2)]
    assert len(lines) == 400
    assert all(
        line.startswith(("TRAY {", "SHOW {")) and line.endswith("}") and "\n" not in line
        for line in lines
    )
    assert sum(line.startswith("SHOW") for line in lines) == 200


def test_build_services_wires_show_window_to_the_shell() -> None:
    from scribe.server.services import build_services

    lines: list[str] = []
    services = build_services({}, emit=lines.append)
    services.show_window("/settings")
    services.show_window(None)
    assert lines == ['SHOW {"page": "/settings"}', "SHOW {}"]
