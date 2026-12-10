import json

from scribe.core.tray import TrayMenu


def test_default_menu() -> None:
    out: list[str] = []
    TrayMenu(out.append).publish()
    items = json.loads(out[0].removeprefix("TRAY "))["items"]
    assert [i["label"] for i in items] == ["Open", "Settings", "Quit"]
    assert items[1] == {
        "id": "settings",
        "label": "Settings",
        "action": "navigate",
        "page": "/settings",
    }


def test_default_menu_items_do_what_their_labels_say() -> None:
    out: list[str] = []
    TrayMenu(out.append).publish()
    items = json.loads(out[0].removeprefix("TRAY "))["items"]
    assert [(i["id"], i["action"]) for i in items] == [
        ("open", "open"),
        ("settings", "navigate"),
        ("quit", "quit"),
    ]


def test_update_adds_item_pointing_at_updates() -> None:
    out: list[str] = []
    TrayMenu(out.append).set_update("0.2.0")
    items = json.loads(out[-1].removeprefix("TRAY "))["items"]
    assert {
        "id": "update",
        "label": "Update available: 0.2.0",
        "action": "navigate",
        "page": "/settings/updates",
    } in items


def test_clearing_the_update_removes_its_item() -> None:
    out: list[str] = []
    menu = TrayMenu(out.append)
    menu.set_update("0.2.0")
    menu.set_update(None)
    items = json.loads(out[-1].removeprefix("TRAY "))["items"]
    assert [i["id"] for i in items] == ["open", "settings", "quit"]


def test_closed_stdout_does_not_raise() -> None:  # Review Focus 1
    def broken(_line: str) -> None:
        raise BrokenPipeError

    TrayMenu(broken).publish()
