import os
import re
import threading

import dotenv
import dotenv.main

from common.errors import SkyflowError
from . import SkyflowMessages
from .constants import PROTOCOL, ApiKey
from .enums import Env, EnvUrls, LogLevel
from .logger import log_error_log, log_warn
from .logger import _log_helpers

invalid_input_error_code = SkyflowMessages.ErrorCodes.INVALID_INPUT.value
SKYFLOW_CREDENTIALS_ENV = "SKYFLOW_CREDENTIALS"

# The first SKYFLOW_CREDENTIALS read from a .env file, kept for the rest of the process. Earlier
# releases loaded the file into os.environ without overriding, so the first value found stuck even
# if the file later changed or was deleted. Keeping it here preserves that without writing to
# os.environ, where child processes would inherit it. A lookup that finds no value isn't cached.
_dotenv_credentials = None
_dotenv_credentials_lock = threading.Lock()
# Whether the .env file has been checked for keys that earlier releases loaded into os.environ. The
# check runs once per process, and only for this release, to warn apps that relied on it. It runs
# only for a logger that shows warnings, so a client at the default ERROR level doesn't use it up
# (or parse the file) before a client set to WARN can show it.
_dotenv_keys_checked = False
# Values of PYTHON_DOTENV_DISABLED that turn .env reading off, as python-dotenv's load_dotenv() reads it.
_DOTENV_DISABLED_ENV = "PYTHON_DOTENV_DISABLED"
_DOTENV_DISABLED_VALUES = frozenset({"1", "true", "t", "yes", "y"})
# load_dotenv() always read the file as UTF-8, whatever the platform's default encoding.
_DOTENV_ENCODING = "utf-8"


def _env_skyflow_credentials(logger=None):
    """
    Returns SKYFLOW_CREDENTIALS from the process environment, else from the nearest .env file.
    The .env file is only read: none of its keys are written to os.environ, so it cannot change
    settings such as proxies or TLS verification for the rest of the host process.
    """
    global _dotenv_credentials
    _warn_once_about_unloaded_dotenv_keys(logger)
    env_value = os.getenv(SKYFLOW_CREDENTIALS_ENV)
    if env_value is not None:
        # Set in the environment, even to an empty string: it stays authoritative, as it did when
        # the .env file was loaded without overriding existing variables.
        return env_value
    with _dotenv_credentials_lock:
        if _dotenv_credentials is None:
            _dotenv_credentials = _read_dotenv_credentials()
        return _dotenv_credentials


def _dotenv_disabled():
    return os.environ.get(_DOTENV_DISABLED_ENV, "").casefold() in _DOTENV_DISABLED_VALUES


def _read_dotenv_credentials():
    if _dotenv_disabled():
        return None
    dotenv_path = dotenv.find_dotenv(usecwd=True)
    if not dotenv_path:
        return None
    # override=False resolves ${VAR} references against the real environment before the file's own
    # values, as load_dotenv() did. dotenv_values() would let the file's values win.
    return _read_dotenv_values(dotenv_path).get(SKYFLOW_CREDENTIALS_ENV)


def _read_dotenv_values(dotenv_path):
    return dotenv.main.DotEnv(dotenv_path, override=False, encoding=_DOTENV_ENCODING).dict()


def _shows_warnings(logger):
    """True if log_warn(message, logger) would print: the logger's level, else the client-wide one."""
    level = getattr(logger, "current_level", None) if logger else None
    if level is None:
        level = _log_helpers._active_log_level
    return level.value <= LogLevel.WARN.value


def _warn_once_about_unloaded_dotenv_keys(logger=None):
    """
    Logs, once per process, the .env keys that earlier releases would have loaded into os.environ
    and this one doesn't: every key but SKYFLOW_CREDENTIALS that has a value and isn't already set.
    Only key names are logged, never values.
    """
    global _dotenv_keys_checked
    if not _shows_warnings(logger) or _dotenv_disabled():
        return
    with _dotenv_credentials_lock:
        if _dotenv_keys_checked:
            return
        _dotenv_keys_checked = True
    try:
        dotenv_path = dotenv.find_dotenv(usecwd=True)
        if not dotenv_path:
            return
        keys = sorted(
            key for key, value in _read_dotenv_values(dotenv_path).items()
            if value is not None and key != SKYFLOW_CREDENTIALS_ENV and key not in os.environ
        )
    except (OSError, UnicodeDecodeError):
        # The warning is advisory: an unreadable file must not change how credentials resolve.
        return
    if keys:
        log_warn(
            SkyflowMessages.Warning.DOTENV_KEYS_NOT_LOADED.value.format(dotenv_path, ", ".join(keys)),
            logger=logger,
        )


def get_credentials(config_level_creds=None, common_skyflow_creds=None, logger=None):
    if config_level_creds is not None:
        return config_level_creds
    if common_skyflow_creds is not None:
        return common_skyflow_creds
    env_skyflow_credentials = _env_skyflow_credentials(logger)
    if env_skyflow_credentials:
        env_creds = env_skyflow_credentials.strip().replace('\n', '\\n')
        return {'credentials_string': env_creds}
    raise SkyflowError(SkyflowMessages.Error.INVALID_CREDENTIALS.value, invalid_input_error_code)


def validate_api_key(api_key: str, logger=None) -> bool:
    if len(api_key) != ApiKey.LENGTH:
        log_error_log(SkyflowMessages.ErrorLogs.INVALID_API_KEY.value, logger=logger)
        return False
    api_key_pattern = re.compile(r'^sky-[a-zA-Z0-9]{5}-[a-fA-F0-9]{32}$')

    return bool(api_key_pattern.match(api_key))


def get_vault_url(cluster_id, env, vault_id, logger=None):
    if not cluster_id or not isinstance(cluster_id, str) or not cluster_id.strip():
        raise SkyflowError(SkyflowMessages.Error.INVALID_CLUSTER_ID.value.format(vault_id), invalid_input_error_code)

    if not isinstance(env, Env):
        raise SkyflowError(SkyflowMessages.Error.INVALID_ENV.value.format(vault_id), invalid_input_error_code)

    base_url = EnvUrls[env.name].value
    protocol = PROTOCOL

    return f"{protocol}://{cluster_id}.{base_url}"
