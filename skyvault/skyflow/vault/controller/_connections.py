import json
from urllib.parse import urljoin, urlsplit

import requests
from urllib3.exceptions import ReadTimeoutError
from skyflow.error import SkyflowError
from skyflow.utils import construct_invoke_connection_request, SkyflowMessages, get_metrics, \
    parse_invoke_connection_response
from skyflow.utils.logger import log_info, log_error_log
from skyflow.vault.connection import InvokeConnectionRequest
from skyflow.utils.constants import SKY_META_DATA_HEADER, SKYFLOW, HttpHeader, OptionField, ConfigField
from skyflow.utils import get_credentials

# Default connect and read timeouts of a connection call, in seconds, used when the connection
# config sets no 'connect_timeout' / 'read_timeout'. The read timeout bounds each wait for data,
# not the whole call, so a response that keeps arriving can take longer. Matches the Java and Go
# SDKs' 60 second connection-call limit.
DEFAULT_CONNECT_TIMEOUT_SECONDS = 60
DEFAULT_READ_TIMEOUT_SECONDS = 60
HTTPS_SCHEME = "https"


def _connection_timeout(config):
    """(connect, read) timeout for requests, from the connection config or the defaults."""
    return (
        config.get(OptionField.CONNECT_TIMEOUT, DEFAULT_CONNECT_TIMEOUT_SECONDS),
        config.get(OptionField.READ_TIMEOUT, DEFAULT_READ_TIMEOUT_SECONDS),
    )


def _is_timeout(error):
    """
    True if error is a timeout. Requests raises Timeout while connecting or waiting for headers, but
    a read that times out while the response body is downloaded reaches the caller as a
    ConnectionError whose first argument is urllib3's ReadTimeoutError. Other connection errors are
    not timeouts.
    """
    if isinstance(error, requests.exceptions.Timeout):
        return True
    return (
        isinstance(error, requests.exceptions.ConnectionError)
        and bool(error.args)
        and isinstance(error.args[0], ReadTimeoutError)
    )


class _SameHostRedirectSession(requests.Session):
    """
    Follows a redirect only to an https URL on the host the request was sent to, as the Go SDK does.
    Requests drops the Authorization header on a host change, but not X-Skyflow-Authorization or the
    body, so following any other redirect could send the bearer token and the card data to another
    host or over plain http. A redirect that isn't followed is returned as the response, and its
    status code is kept in refused_redirect_status.
    """

    def __init__(self):
        super().__init__()
        self.refused_redirect_status = None

    def get_redirect_target(self, resp):
        location = super().get_redirect_target(resp)
        if location is None:
            return None
        current = urlsplit(resp.url)
        target = urlsplit(urljoin(resp.url, location))
        if target.scheme.lower() != HTTPS_SCHEME or target.netloc.lower() != current.netloc.lower():
            self.refused_redirect_status = resp.status_code
            return None
        return location


class Connection:
    def __init__(self, vault_client):
        self.__vault_client = vault_client

    def invoke(self, request: InvokeConnectionRequest):
        log_info(SkyflowMessages.Info.VALIDATING_INVOKE_CONNECTION_REQUEST.value, self.__vault_client.get_logger())
        config = self.__vault_client.get_config()
        connection_url = config.get(OptionField.CONNECTION_URL)
        invoke_connection_request = construct_invoke_connection_request(request, connection_url, self.__vault_client.get_logger())
        log_info(SkyflowMessages.Info.INVOKE_CONNECTION_REQUEST_RESOLVED.value, self.__vault_client.get_logger())
                
        credentials = get_credentials(config.get(ConfigField.CREDENTIALS), self.__vault_client.get_common_skyflow_credentials(), self.__vault_client.get_logger())

        bearer_token = self.__vault_client.get_bearer_token(credentials)

        session = _SameHostRedirectSession()

        if not HttpHeader.X_SKYFLOW_AUTHORIZATION_HEADER.lower() in invoke_connection_request.headers:
            invoke_connection_request.headers[SKYFLOW.X_SKYFLOW_AUTHORIZATION] = bearer_token

        invoke_connection_request.headers[SKY_META_DATA_HEADER] = json.dumps(get_metrics())

        log_info(SkyflowMessages.Info.INVOKE_CONNECTION_TRIGGERED.value, self.__vault_client.get_logger())

        try:
            response = session.send(invoke_connection_request, timeout=_connection_timeout(config))
            if session.refused_redirect_status is not None:
                status = session.refused_redirect_status
                raise SkyflowError(
                    SkyflowMessages.Error.INVOKE_CONNECTION_REDIRECT_NOT_FOLLOWED.value.format(status), status)
            invoke_connection_response = parse_invoke_connection_response(response)
            return invoke_connection_response

        # Every SkyflowError below is raised "from None": the requests exception it replaces names the
        # full URL, which can carry card data in its path or query, and would otherwise be printed in
        # the traceback as the error's context.
        except requests.exceptions.RequestException as e:
            if not _is_timeout(e):
                log_error_log(SkyflowMessages.ErrorLogs.INVOKE_CONNECTION_REQUEST_REJECTED.value, self.__vault_client.get_logger())
                raise SkyflowError(SkyflowMessages.Error.INVOKE_CONNECTION_FAILED.value,
                                   SkyflowMessages.ErrorCodes.SERVER_ERROR.value) from None
            log_error_log(SkyflowMessages.ErrorLogs.INVOKE_CONNECTION_TIMED_OUT.value, self.__vault_client.get_logger())
            # Same error code as any other failed connection call, so existing error handling still matches.
            raise SkyflowError(SkyflowMessages.Error.INVOKE_CONNECTION_TIMED_OUT.value,
                               SkyflowMessages.ErrorCodes.SERVER_ERROR.value) from None
        except Exception as e:
            log_error_log(SkyflowMessages.ErrorLogs.INVOKE_CONNECTION_REQUEST_REJECTED.value, self.__vault_client.get_logger())
            if isinstance(e, SkyflowError): raise e
            raise SkyflowError(SkyflowMessages.Error.INVOKE_CONNECTION_FAILED.value,
                               SkyflowMessages.ErrorCodes.SERVER_ERROR.value) from None
        finally:
            session.close()