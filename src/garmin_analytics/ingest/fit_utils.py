"""Small helpers for reading FIT files with fitdecode.

These are the building blocks the loader uses. They only read and convert;
they don't know anything about DuckDB or the warehouse tables.
"""

import fitdecode

# FIT stores latitude/longitude as signed 32-bit integers ("semicircles"):
# the full range of a 32-bit int, -2^31 to 2^31, maps to -180 to +180 degrees.
SEMICIRCLES_PER_180_DEG = 2**31


def get_messages(path, message_names):
    """Read one FIT file and collect the data messages with the given names.

    Parameters
    ----------
    path : str or Path
        Path to a .fit file.
    message_names : iterable of str
        Message types to keep, e.g. ["file_id", "session", "lap", "record"].

    Returns
    -------
    dict[str, list[fitdecode.FitDataMessage]]
        One key per requested name, each holding that message type's messages in
        file order. A name with no matching messages maps to an empty list.
    """
    found = {name: [] for name in message_names}
    with fitdecode.FitReader(path) as fit:
        for frame in fit:
            # Header, definition and CRC frames have no data and can share a
            # message's name (definitions do), so check the frame type first.
            if frame.frame_type == fitdecode.FIT_FRAME_DATA and frame.name in found:
                found[frame.name].append(frame)
    return found


def get_file_type(path):
    """Return file_id.type (e.g. 'activity', 'monitoring_b') without reading the whole file.

    file_id is the first data message in a FIT file, so this stops early. That
    matters when scanning the ~12,000 files in the export, most of which are not
    activities. Returns None if the file has no file_id message.
    """
    with fitdecode.FitReader(path) as fit:
        for frame in fit:
            if frame.frame_type == fitdecode.FIT_FRAME_DATA and frame.name == "file_id":
                return frame.get_value("type", fallback=None)
    return None


def semicircles_to_degrees(semicircles):
    """Convert a FIT semicircle value to decimal degrees.

    degrees = semicircles * 180 / 2^31

    Returns None when the input is None (no GPS fix, indoor activity, etc.),
    so missing coordinates stay missing instead of raising an error.
    """
    if semicircles is None:
        return None
    return semicircles * 180 / SEMICIRCLES_PER_180_DEG
