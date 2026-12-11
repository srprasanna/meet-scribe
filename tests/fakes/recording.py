"""A `RecordingState` that a test sets."""


class FakeRecording:
    def __init__(self, active: bool = False) -> None:
        self.active = active

    def is_recording(self) -> bool:
        return self.active
