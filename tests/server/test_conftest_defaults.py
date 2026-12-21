from tests.fakes.notifier import FakeNotifier
from tests.fakes.openers import FakeUrlOpener
from tests.server.conftest import ClientWith


def test_client_with_defaults_to_a_fake_notifier(client_with: ClientWith) -> None:
    _, services = client_with(None)
    assert isinstance(services.sender, FakeNotifier)


def test_client_with_override_wins(client_with: ClientWith) -> None:
    other = FakeNotifier(available=False)
    _, services = client_with(None, sender=other)
    assert services.sender is other


def test_client_with_defaults_to_a_fake_url_opener(client_with: ClientWith) -> None:
    _, services = client_with(None)
    assert isinstance(services.url_opener, FakeUrlOpener)
    assert services.calendar_accounts is None
