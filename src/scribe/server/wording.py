"""What the user is told when their data cannot be used.

The database's own `problem` holds the technical reason and goes to the log only.
"""

from scribe.server.services import Services
from scribe.storage.database import DataState


def data_problem(services: Services) -> str | None:
    """None when the data can be used."""
    state, paths = services.db.state, services.paths
    if state is DataState.OK:
        return None
    if paths is None:
        return (
            "Meet Scribe has no data folder, so nothing can be saved. Restart the app, and "
            "reinstall it if this continues."
        )
    match state:
        case DataState.UNWRITABLE:
            return (
                f"Meet Scribe cannot create, read or write its data in {paths.root}. Check that "
                "you have permission to use the folder, that the disk is not full and that no "
                "other program is using the data, then restart the app."
            )
        case DataState.NEWER:
            return (
                f"The data in {paths.root} was written by a newer version of Meet Scribe. "
                "Install the latest version to use it. Your data has not been changed."
            )
        case DataState.DAMAGED:
            return (
                f"The database {paths.database} is damaged or missing, so Meet Scribe cannot "
                "use it. It has not been replaced or deleted."
            )
        case DataState.UPGRADE_FAILED:
            return (
                f"The data in {paths.root} could not be upgraded for this version of Meet "
                "Scribe. It has been left as it was. Check that the disk is not full, then "
                "restart the app."
            )
