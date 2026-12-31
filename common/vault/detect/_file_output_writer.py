import base64
import os
import re

from common.errors import SkyflowError
from common.utils import SkyflowMessages
from common.utils.logger import log_error_log

from ._constants import (
    DATA_SOURCE_BASE64,
    PROCESSED_FILE_PREFIX,
    ENTITIES_TYPE_TOKEN,
    ENTITIES_EXTENSION,
    BINARY_EXTENSION,
    DEFAULT_OUTPUT_BASE_NAME,
    EXTENSION_SEPARATOR,
    UNDERSCORE,
    DASH,
)

# Never follow a symbolic link that already sits at an output name. O_NOFOLLOW is absent on Windows.
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0) | _NOFOLLOW
_FILE_MODE = 0o666
# Where supported (POSIX), the output directory is opened once and every file is created relative to
# that descriptor, so replacing the directory or one of its parents with a symbolic link after the
# check cannot redirect a write. Elsewhere (Windows) files are opened through the resolved path.
_DIR_FD_SUPPORTED = os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")
# O_PATH (Linux) opens the directory without needing permission to list it, so a write-only output
# directory still gets a descriptor. Elsewhere such a directory falls back to path-based writes.
_DIR_FLAGS = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
# A processed file type may appear in an output name only if it is made of these characters, the same
# rule as the Java SDK. Types the API adds later still name their files; '.', separators and '..' never
# reach a name.
_SAFE_TYPE = re.compile(r"[A-Za-z0-9_-]+")


def write_outputs(outputs, output_type, input_file_name, output_directory, logger=None):
    if not outputs:
        return []
    if output_type is None or output_type.value != DATA_SOURCE_BASE64:
        return []

    directory = None
    if output_directory and output_directory.strip():
        directory = output_directory
        if not os.path.isdir(directory):
            try:
                os.makedirs(directory, exist_ok=True)
            except OSError:
                raise SkyflowError(
                    SkyflowMessages.Error.FAILED_TO_WRITE_OUTPUT_FILE.value.format(directory),
                    None,
                )

    if not any(output.processed_file is not None for output in outputs):
        # Nothing to write: don't open the directory, which may not be readable.
        return []

    root = os.path.realpath(directory if directory is not None else os.curdir)
    dir_fd = _open_directory(root, directory or root)
    try:
        return _write_all(outputs, input_file_name, directory, root, dir_fd, logger)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _open_directory(root, display_path):
    if not _DIR_FD_SUPPORTED:
        return None
    try:
        return os.open(root, _DIR_FLAGS)
    except PermissionError:
        # The directory can be written but not opened: write through the resolved path instead,
        # still checked to stay inside it and without following a link at the file name.
        return None
    except OSError:
        raise SkyflowError(
            SkyflowMessages.Error.FAILED_TO_WRITE_OUTPUT_FILE.value.format(display_path),
            None,
        )


def _write_all(outputs, input_file_name, directory, root, dir_fd, logger):
    base = _strip_extension(input_file_name)
    used = set()
    written = []
    for output in outputs:
        if output.processed_file is None:
            continue
        name = _file_name(base, output, used)
        used.add(name)
        target = name if directory is None else os.path.join(directory, name)
        # Checked against, and written through, the resolved directory (its descriptor where
        # supported), never the caller's path, which may contain symbolic links.
        resolved_target = os.path.join(root, name)
        if _has_separator(name) or not _is_inside(root, resolved_target):
            log_error_log(SkyflowMessages.ErrorLogs.OUTPUT_PATH_OUTSIDE_DIRECTORY.value, logger)
            raise SkyflowError(
                SkyflowMessages.Error.OUTPUT_PATH_OUTSIDE_DIRECTORY.value.format(target),
                None,
            )
        try:
            data = base64.b64decode(output.processed_file)
            if dir_fd is not None:
                fd = os.open(name, _WRITE_FLAGS, _FILE_MODE, dir_fd=dir_fd)
            else:
                fd = os.open(resolved_target, _WRITE_FLAGS, _FILE_MODE)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except (ValueError, OSError):
            raise SkyflowError(
                SkyflowMessages.Error.FAILED_TO_WRITE_OUTPUT_FILE.value.format(target),
                None,
            )
        written.append(target)
    return written


def _strip_extension(file_name):
    if not file_name:
        return DEFAULT_OUTPUT_BASE_NAME
    base = os.path.basename(file_name)
    dot = base.rfind(EXTENSION_SEPARATOR)
    if dot > 0:
        base = base[:dot]
    return base or DEFAULT_OUTPUT_BASE_NAME


def _safe_type(processed_file_type):
    """Returns the trimmed type if it is safe to use in a file name, otherwise an empty string."""
    if not isinstance(processed_file_type, str):
        return ""
    file_type = processed_file_type.strip()
    return file_type if _SAFE_TYPE.fullmatch(file_type) else ""


def _has_separator(name):
    """True if name is not a single path component."""
    return os.sep in name or (os.altsep is not None and os.altsep in name)


def _is_inside(root, target):
    """True if target resolves to a path strictly inside root."""
    resolved = os.path.realpath(target)
    return resolved != root and os.path.dirname(resolved) == root


def _file_name(base, output, used):
    file_type = _safe_type(output.processed_file_type)
    is_entities = ENTITIES_TYPE_TOKEN in file_type.upper()
    if output.processed_file_extension is not None:
        extension = output.processed_file_extension.value
    elif is_entities:
        extension = ENTITIES_EXTENSION
    else:
        extension = BINARY_EXTENSION

    if is_entities:
        stem = PROCESSED_FILE_PREFIX + file_type.lower().replace(UNDERSCORE, DASH) + DASH + base
    else:
        stem = PROCESSED_FILE_PREFIX + base

    name = stem + EXTENSION_SEPARATOR + extension
    if name in used:
        disambiguator = str(len(used)) if file_type == "" else file_type.lower()
        name = stem + EXTENSION_SEPARATOR + disambiguator + EXTENSION_SEPARATOR + extension
    return name
