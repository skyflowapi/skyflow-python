import os
import re

import dotenv

from common.errors import SkyflowError
from . import SkyflowMessages
from .constants import PROTOCOL, ApiKey
from .enums import Env, EnvUrls
from .logger import log_error_log

invalid_input_error_code = SkyflowMessages.ErrorCodes.INVALID_INPUT.value
SKYFLOW_CREDENTIALS_ENV = "SKYFLOW_CREDENTIALS"


def _env_skyflow_credentials():
    """
    Returns SKYFLOW_CREDENTIALS from the process environment, else from the nearest .env file.
    The .env file is only read: none of its keys are written to os.environ, so it cannot change
    settings such as proxies or TLS verification for the rest of the host process.
    """
    env_value = os.getenv(SKYFLOW_CREDENTIALS_ENV)
    if env_value is not None:
        # Set in the environment, even to an empty string: it stays authoritative, as it did when
        # the .env file was loaded without overriding existing variables.
        return env_value
    dotenv_path = dotenv.find_dotenv(usecwd=True)
    if not dotenv_path:
        return None
    return dotenv.dotenv_values(dotenv_path).get(SKYFLOW_CREDENTIALS_ENV)


def get_credentials(config_level_creds=None, common_skyflow_creds=None, logger=None):
    if config_level_creds is not None:
        return config_level_creds
    if common_skyflow_creds is not None:
        return common_skyflow_creds
    env_skyflow_credentials = _env_skyflow_credentials()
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
