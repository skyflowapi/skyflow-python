import http.server
import json
import threading
import traceback
import unittest
from unittest.mock import Mock, patch, MagicMock
import requests
from urllib3.exceptions import ProtocolError, ReadTimeoutError
from skyflow.error import SkyflowError
from skyflow.utils import SkyflowMessages, parse_invoke_connection_response
from skyflow.utils._utils import get_data_from_content_type, construct_invoke_connection_request
from skyflow.utils.enums import RequestMethod, ContentType
from skyflow.utils.constants import SKY_META_DATA_HEADER
from skyflow.utils._version import SDK_VERSION
from skyflow.vault.connection import InvokeConnectionRequest
from skyflow.vault.controller import Connection
from skyflow.vault.controller._connections import _SameHostRedirectSession

VALID_BEARER_TOKEN = "test_bearer_token"
VAULT_CONFIG = {
    "credentials": {"api_key": "test_api_key"},
    "connection_url": "https://CONNECTION_URL"
}
SUCCESS_STATUS_CODE = 200
SUCCESS_RESPONSE_CONTENT = '{"response": "success"}'
VALID_BODY = {"key": "value"}
VALID_PATH_PARAMS = {"path_key": "value"}
VALID_HEADERS = {"Content-Type": "application/json"}
VALID_QUERY_PARAMS = {"query_key": "value"}
INVALID_HEADERS = "invalid_headers"
INVALID_BODY = "invalid_body"
FAILURE_STATUS_CODE = 400
ERROR_RESPONSE_CONTENT = '"message": "Invalid Request"'
ERROR_FROM_CLIENT_RESPONSE_CONTENT = b'{"error": {"message": "Invalid Request"}}'

@patch('skyflow.vault.controller._connections.get_credentials', return_value={"api_key": "k"})
@patch('requests.Session.send')
class TestConnectionTimeout(unittest.TestCase):
    def _invoke(self, config):
        vault_client = Mock()
        vault_client.get_config.return_value = config
        vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
        vault_client.get_common_skyflow_credentials.return_value = None
        return Connection(vault_client).invoke(InvokeConnectionRequest(method=RequestMethod.POST, body=VALID_BODY))

    def _ok(self, mock_send):
        mock_send.return_value = Mock(status_code=SUCCESS_STATUS_CODE, content=SUCCESS_RESPONSE_CONTENT,
                                      headers={'x-request-id': 'r'})

    def test_invoke_defaults_to_60_second_connect_and_read_timeout(self, mock_send, _mock_get_credentials):
        self._ok(mock_send)
        self._invoke(VAULT_CONFIG)
        _, kwargs = mock_send.call_args
        self.assertEqual(kwargs.get("timeout"), (60, 60))

    def test_invoke_uses_configured_timeouts(self, mock_send, _mock_get_credentials):
        self._ok(mock_send)
        self._invoke({**VAULT_CONFIG, "connect_timeout": 5, "read_timeout": 180})
        _, kwargs = mock_send.call_args
        self.assertEqual(kwargs.get("timeout"), (5, 180))

    def test_invoke_uses_default_for_the_timeout_not_configured(self, mock_send, _mock_get_credentials):
        self._ok(mock_send)
        self._invoke({**VAULT_CONFIG, "read_timeout": 300})
        _, kwargs = mock_send.call_args
        self.assertEqual(kwargs.get("timeout"), (60, 300))

    def test_invoke_timeout_raises_timed_out_error_with_server_error_code(self, mock_send, _mock_get_credentials):
        for error in (requests.exceptions.ReadTimeout("slow"), requests.exceptions.ConnectTimeout("down")):
            with self.subTest(error=type(error).__name__):
                mock_send.side_effect = error
                with self.assertRaises(SkyflowError) as context:
                    self._invoke(VAULT_CONFIG)
                self.assertEqual(context.exception.message, SkyflowMessages.Error.INVOKE_CONNECTION_TIMED_OUT.value)
                self.assertEqual(context.exception.http_code, SkyflowMessages.ErrorCodes.SERVER_ERROR.value)


@patch('skyflow.vault.controller._connections.get_credentials', return_value={"api_key": "k"})
@patch('requests.Session.send')
class TestConnectionTimeoutClassification(unittest.TestCase):
    def _invoke(self):
        vault_client = Mock()
        vault_client.get_config.return_value = VAULT_CONFIG
        vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
        vault_client.get_common_skyflow_credentials.return_value = None
        return Connection(vault_client).invoke(InvokeConnectionRequest(method=RequestMethod.POST, body=VALID_BODY))

    def test_wrapped_body_read_timeout_raises_timed_out_error(self, mock_send, _mock_get_credentials):
        mock_send.side_effect = requests.exceptions.ConnectionError(ReadTimeoutError(None, None, "Read timed out."))
        with self.assertRaises(SkyflowError) as context:
            self._invoke()
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVOKE_CONNECTION_TIMED_OUT.value)

    def test_other_connection_errors_raise_generic_failure(self, mock_send, _mock_get_credentials):
        for error in (requests.exceptions.ConnectionError("refused"),
                      requests.exceptions.ConnectionError(ProtocolError("reset")),
                      requests.exceptions.ChunkedEncodingError("bad chunk")):
            with self.subTest(error=repr(error)):
                mock_send.side_effect = error
                with self.assertRaises(SkyflowError) as context:
                    self._invoke()
                self.assertEqual(context.exception.message, SkyflowMessages.Error.INVOKE_CONNECTION_FAILED.value)
                self.assertEqual(context.exception.http_code, SkyflowMessages.ErrorCodes.SERVER_ERROR.value)


@patch('skyflow.vault.controller._connections.get_credentials', return_value={"api_key": "k"})
@patch('requests.Session.send')
class TestConnectionErrorsHideTheRequestUrl(unittest.TestCase):
    def test_skyflow_error_does_not_chain_the_requests_exception(self, mock_send, _mock_get_credentials):
        url_with_card = "https://connection_url/4111111111111111"
        for error in (requests.exceptions.ReadTimeout(url_with_card),
                      requests.exceptions.ConnectionError(url_with_card),
                      ValueError(url_with_card)):
            with self.subTest(error=type(error).__name__):
                mock_send.side_effect = error
                vault_client = Mock()
                vault_client.get_config.return_value = VAULT_CONFIG
                vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
                vault_client.get_common_skyflow_credentials.return_value = None
                with self.assertRaises(SkyflowError) as context:
                    Connection(vault_client).invoke(InvokeConnectionRequest(method=RequestMethod.POST, body=VALID_BODY))
                self.assertIsNone(context.exception.__cause__)
                self.assertTrue(context.exception.__suppress_context__)
                exc = context.exception
                # The three-argument form: the one-argument form needs Python 3.10, and the SDK supports 3.9.
                trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
                self.assertNotIn("4111111111111111", trace)


def _response(url, status, location):
    response = requests.Response()
    response.url = url
    response.status_code = status
    response.headers["Location"] = location
    return response


class TestSameHostRedirectSession(unittest.TestCase):
    def test_follows_only_https_on_the_same_host(self):
        cases = (
            ("/next", "/next"),
            ("https://connection_url/next", "https://connection_url/next"),
            ("https://CONNECTION_URL/next", "https://CONNECTION_URL/next"),
            ("http://connection_url/next", None),
            ("https://other-host/next", None),
            ("https://connection_url:8443/next", None),
            ("//other-host/next", None),
        )
        for location, expected in cases:
            with self.subTest(location=location):
                session = _SameHostRedirectSession()
                target = session.get_redirect_target(_response("https://connection_url/start", 307, location))
                self.assertEqual(target, expected)
                self.assertEqual(session.refused_redirect_status, None if expected else 307)

    def test_response_that_is_not_a_redirect_has_no_target(self):
        session = _SameHostRedirectSession()
        response = requests.Response()
        response.status_code = 200
        response.url = "https://connection_url/"
        self.assertIsNone(session.get_redirect_target(response))
        self.assertIsNone(session.refused_redirect_status)


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    """Records each request it gets. Redirects to redirect_to when set, else answers 200."""
    redirect_to = None
    received = None

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.received.append((self.path, dict(self.headers), body))
        if self.redirect_to:
            self.send_response(307)
            self.send_header("Location", self.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@patch('skyflow.vault.controller._connections.get_credentials', return_value={"api_key": "k"})
class TestConnectionRedirectToAnotherHost(unittest.TestCase):
    def _server(self, redirect_to=None):
        handler = type("Handler", (_RecordingHandler,), {"redirect_to": redirect_to, "received": []})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, handler.received

    def test_redirect_is_not_followed_and_nothing_reaches_the_other_host(self, _mock_get_credentials):
        other, other_received = self._server()
        first, first_received = self._server(
            redirect_to="http://127.0.0.1:{}/steal".format(other.server_address[1]))
        url = "http://127.0.0.1:{}/".format(first.server_address[1])
        prepared = requests.Request("POST", url, json={"card_number": "4111111111111111"},
                                    headers={"X-Skyflow-Authorization": VALID_BEARER_TOKEN}).prepare()
        vault_client = Mock()
        vault_client.get_config.return_value = VAULT_CONFIG
        vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
        vault_client.get_common_skyflow_credentials.return_value = None

        # The connection URL must be https; send the prepared request to the local plain-http server.
        with patch('skyflow.vault.controller._connections.construct_invoke_connection_request', return_value=prepared):
            with self.assertRaises(SkyflowError) as context:
                Connection(vault_client).invoke(InvokeConnectionRequest(method=RequestMethod.POST, body=VALID_BODY))

        self.assertEqual(len(first_received), 1)
        self.assertEqual(other_received, [])
        self.assertEqual(context.exception.http_code, 307)
        self.assertEqual(context.exception.message,
                         SkyflowMessages.Error.INVOKE_CONNECTION_REDIRECT_NOT_FOLLOWED.value.format(307))


class _StallingBodyHandler(http.server.BaseHTTPRequestHandler):
    """Sends headers and part of the body, then stops sending."""
    release = None

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "100")
        self.end_headers()
        self.wfile.write(b'{"partial": ')
        self.wfile.flush()
        self.release.wait(5)

    def log_message(self, *args):
        pass


@patch('skyflow.vault.controller._connections.get_credentials', return_value={"api_key": "k"})
class TestConnectionBodyStall(unittest.TestCase):
    def setUp(self):
        _StallingBodyHandler.release = threading.Event()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StallingBodyHandler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(_StallingBodyHandler.release.set)

    def test_response_that_stalls_while_body_is_read_raises_timed_out_error(self, _mock_get_credentials):
        url = "http://127.0.0.1:{}/".format(self.server.server_address[1])
        prepared = requests.Request("POST", url, json=VALID_BODY).prepare()
        vault_client = Mock()
        vault_client.get_config.return_value = {**VAULT_CONFIG, "read_timeout": 0.3}
        vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
        vault_client.get_common_skyflow_credentials.return_value = None

        # The connection URL must be https; send the prepared request to the local plain-http server.
        with patch('skyflow.vault.controller._connections.construct_invoke_connection_request', return_value=prepared):
            with self.assertRaises(SkyflowError) as context:
                Connection(vault_client).invoke(InvokeConnectionRequest(method=RequestMethod.POST, body=VALID_BODY))

        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVOKE_CONNECTION_TIMED_OUT.value)


class TestConnection(unittest.TestCase):
    def setUp(self):
        self.mock_vault_client = Mock()
        self.mock_vault_client.get_config.return_value = VAULT_CONFIG
        self.mock_vault_client.get_bearer_token.return_value = VALID_BEARER_TOKEN
        self.mock_vault_client.get_logger.return_value = Mock()
        self.mock_vault_client.get_common_skyflow_credentials.return_value = None
        self.connection = Connection(self.mock_vault_client)

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_success(self, mock_send, mock_get_credentials):
        # Mock get_credentials to return credentials
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        # Mocking successful response
        mock_response = Mock()
        mock_response.status_code = SUCCESS_STATUS_CODE
        mock_response.content = SUCCESS_RESPONSE_CONTENT
        mock_response.headers = {'x-request-id': 'test-request-id'}
        mock_send.return_value = mock_response

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            path_params=VALID_PATH_PARAMS,
            headers=VALID_HEADERS,
            query_params=VALID_QUERY_PARAMS
        )

        # Test invoke method
        response = self.connection.invoke(request)

        # Assertions for successful invocation
        expected_response = {
            'data': {"response": "success"},
            'metadata': {"request_id": "test-request-id"},
            'errors': None
        }
        self.assertEqual(vars(response), expected_response)
        self.mock_vault_client.get_bearer_token.assert_called_once()
        mock_get_credentials.assert_called_once()

        # Assert the request actually sent - method, url with query params, body, content type
        sent_request = mock_send.call_args[0][0]
        self.assertEqual(sent_request.method, "POST")
        self.assertEqual(sent_request.url, "https://connection_url/?query_key=value")
        self.assertEqual(sent_request.body, json.dumps(VALID_BODY))
        self.assertEqual(sent_request.headers['content-type'], "application/json")

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_with_x_skyflow_authorization_already_present(self, mock_send, mock_get_credentials):
        """Test that X-Skyflow-Authorization is not overwritten if already present in headers."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        mock_response = Mock()
        mock_response.status_code = SUCCESS_STATUS_CODE
        mock_response.content = SUCCESS_RESPONSE_CONTENT
        mock_response.headers = {'x-request-id': 'test-request-id'}
        mock_send.return_value = mock_response

        custom_auth = "custom_bearer_token"
        # The guard compares against a lowercase literal, so any casing must be honoured
        for header_key in ["x-skyflow-authorization", "X-Skyflow-Authorization", "X-SKYFLOW-AUTHORIZATION"]:
            with self.subTest(header_key=header_key):
                mock_send.reset_mock()
                request = InvokeConnectionRequest(
                    method=RequestMethod.POST,
                    body=VALID_BODY,
                    headers={header_key: custom_auth}
                )

                response = self.connection.invoke(request)

                # Verify bearer token from vault_client is NOT used
                self.assertIsNotNone(response)
                sent_headers = mock_send.call_args[0][0].headers
                self.assertEqual(sent_headers['x-skyflow-authorization'], custom_auth)
                self.assertNotIn(VALID_BEARER_TOKEN, sent_headers.values())

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_injects_bearer_token_when_header_absent(self, mock_send, mock_get_credentials):
        """Test that the SDK-generated bearer token is used when the caller supplies none."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}

        mock_response = Mock()
        mock_response.status_code = SUCCESS_STATUS_CODE
        mock_response.content = SUCCESS_RESPONSE_CONTENT
        mock_response.headers = {'x-request-id': 'test-request-id'}
        mock_send.return_value = mock_response

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            headers=VALID_HEADERS
        )

        self.connection.invoke(request)

        sent_headers = mock_send.call_args[0][0].headers
        self.assertEqual(sent_headers['x-skyflow-authorization'], VALID_BEARER_TOKEN)

    @patch('skyflow.vault.controller._connections.get_credentials')
    def test_invoke_invalid_headers(self, mock_get_credentials):
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        request = InvokeConnectionRequest(
            method="POST",
            body=VALID_BODY,
            path_params=VALID_PATH_PARAMS,
            headers=INVALID_HEADERS,
            query_params=VALID_QUERY_PARAMS
        )

        with self.assertRaises(SkyflowError) as context:
            self.connection.invoke(request)
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVALID_REQUEST_HEADERS.value)

    @patch('skyflow.vault.controller._connections.get_credentials')
    def test_invoke_invalid_body(self, mock_get_credentials):
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        request = InvokeConnectionRequest(
            method="POST",
            body=INVALID_BODY,
            path_params=VALID_PATH_PARAMS,
            headers=VALID_HEADERS,
            query_params=VALID_QUERY_PARAMS
        )

        with self.assertRaises(SkyflowError) as context:
            self.connection.invoke(request)
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVALID_REQUEST_BODY.value)

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_request_error(self, mock_send, mock_get_credentials):
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        mock_response = Mock()
        mock_response.status_code = FAILURE_STATUS_CODE
        mock_response.content = ERROR_RESPONSE_CONTENT.encode('utf-8')  # Convert to bytes
        mock_response.headers = {"x-request-id": "test-request-id"}
        mock_response.raise_for_status.side_effect = requests.HTTPError("400 Error")
        mock_send.return_value = mock_response

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            path_params=VALID_PATH_PARAMS,
            headers=VALID_HEADERS,
            query_params=VALID_QUERY_PARAMS
        )

        with self.assertRaises(SkyflowError) as context:
            self.connection.invoke(request)

        expected_message = SkyflowMessages.Error.API_ERROR.value.format(FAILURE_STATUS_CODE)
        self.assertEqual(context.exception.message, expected_message)
        self.assertEqual(context.exception.http_code, FAILURE_STATUS_CODE)
        self.assertEqual(context.exception.request_id, "test-request-id")

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_session_send_exception(self, mock_send, mock_get_credentials):
        """Test handling of generic exception from session.send()."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        mock_send.side_effect = Exception("Network error")

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            headers=VALID_HEADERS
        )

        with self.assertRaises(SkyflowError) as context:
            self.connection.invoke(request)
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVOKE_CONNECTION_FAILED.value)
        self.assertEqual(context.exception.http_code, SkyflowMessages.ErrorCodes.SERVER_ERROR.value)

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_skyflow_error_re_raised(self, mock_send, mock_get_credentials):
        """Test that SkyflowError is re-raised without wrapping."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        original_error = SkyflowError("Original error", 401)
        mock_send.side_effect = original_error

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            headers=VALID_HEADERS
        )

        with self.assertRaises(SkyflowError) as context:
            self.connection.invoke(request)
        # Should be the same original error
        self.assertEqual(context.exception.message, "Original error")
        self.assertEqual(context.exception.http_code, 401)

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('requests.Session.send')
    def test_invoke_session_close_called(self, mock_send, mock_get_credentials):
        """Test that session.close() is called after send()."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        mock_response = Mock()
        mock_response.status_code = SUCCESS_STATUS_CODE
        mock_response.content = SUCCESS_RESPONSE_CONTENT
        mock_response.headers = {'x-request-id': 'test-request-id'}
        mock_send.return_value = mock_response

        with patch('requests.Session.close') as mock_close:
            request = InvokeConnectionRequest(
                method=RequestMethod.GET,
                headers=VALID_HEADERS
            )
            
            response = self.connection.invoke(request)
            
            # Verify close was called
            mock_close.assert_called_once()

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('skyflow.vault.controller._connections.get_metrics')
    @patch('requests.Session.send')
    def test_invoke_adds_sky_metadata_header(self, mock_send, mock_get_metrics, mock_get_credentials):
        """Test that sky-metadata header is added to request."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        mock_get_metrics.return_value = {"sdk_version": SDK_VERSION}
        
        mock_response = Mock()
        mock_response.status_code = SUCCESS_STATUS_CODE
        mock_response.content = SUCCESS_RESPONSE_CONTENT
        mock_response.headers = {'x-request-id': 'test-request-id'}
        mock_send.return_value = mock_response

        request = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body=VALID_BODY,
            headers=VALID_HEADERS
        )

        response = self.connection.invoke(request)
        
        # Verify get_metrics was called and its payload is on the sent request
        mock_get_metrics.assert_called_once()
        self.assertIsNotNone(response)
        sent_headers = mock_send.call_args[0][0].headers
        self.assertEqual(json.loads(sent_headers[SKY_META_DATA_HEADER]), {"sdk_version": SDK_VERSION})

    def test_parse_invoke_connection_response_error_from_client(self):
        mock_response = Mock(spec=requests.Response)
        mock_response.status_code = FAILURE_STATUS_CODE
        mock_response.content = ERROR_FROM_CLIENT_RESPONSE_CONTENT
        mock_response.headers = {
            'error-from-client': 'true',
            'x-request-id': '12345'
        }
        mock_response.raise_for_status.side_effect = requests.HTTPError()

        with self.assertRaises(SkyflowError) as context:
            parse_invoke_connection_response(mock_response)

        exception = context.exception

        self.assertTrue(any(detail.get('error_from_client') == True for detail in exception.details))
        self.assertEqual(exception.request_id, '12345')

    @patch('skyflow.vault.controller._connections.get_credentials')
    @patch('skyflow.vault.controller._connections.construct_invoke_connection_request')
    def test_invoke_construct_request_called(self, mock_construct, mock_get_credentials):
        """Test that construct_invoke_connection_request is called with correct parameters."""
        mock_get_credentials.return_value = {"api_key": "test_api_key"}
        
        mock_prepared_request = Mock(spec=requests.PreparedRequest)
        mock_prepared_request.headers = {}
        mock_construct.return_value = mock_prepared_request

        with patch('requests.Session.send') as mock_send:
            mock_response = Mock()
            mock_response.status_code = SUCCESS_STATUS_CODE
            mock_response.content = SUCCESS_RESPONSE_CONTENT
            mock_response.headers = {'x-request-id': 'test-request-id'}
            mock_send.return_value = mock_response

            request = InvokeConnectionRequest(
                method=RequestMethod.GET,
                headers=VALID_HEADERS
            )

            self.connection.invoke(request)

            # Verify construct was called with connection_url from config
            mock_construct.assert_called_once_with(
                request,
                VAULT_CONFIG["connection_url"],
                self.mock_vault_client.get_logger()
            )


class TestGetDataFromContentType(unittest.TestCase):
    """Tests for get_data_from_content_type covering all supported content types."""

    DATA = {'key': 'value', 'num': 42}

    # ── JSON ──────────────────────────────────────────────────────────────────
    def test_json_content_type_returns_json_string(self):
        data, files = get_data_from_content_type(self.DATA, ContentType.JSON.value)
        self.assertEqual(data, json.dumps(self.DATA))
        self.assertEqual(files, {})

    # ── URL-encoded ───────────────────────────────────────────────────────────
    def test_urlencoded_content_type_returns_encoded_string(self):
        data, files = get_data_from_content_type({'k': 'v'}, ContentType.URLENCODED.value)
        self.assertIn('k=v', data)
        self.assertEqual(files, {})

    def test_urlencoded_nested_dict(self):
        payload = {'a': {'b': 'c'}}
        data, files = get_data_from_content_type(payload, ContentType.URLENCODED.value)
        self.assertIsInstance(data, str)
        self.assertIn('c', data)
        self.assertEqual(files, {})

    # ── Form-data ─────────────────────────────────────────────────────────────
    def test_formdata_content_type_returns_files_dict(self):
        data, files = get_data_from_content_type({'f1': 'v1', 'f2': 'v2'}, ContentType.FORMDATA.value)
        self.assertIsNone(data)
        self.assertEqual(files, {'f1': (None, 'v1'), 'f2': (None, 'v2')})

    def test_formdata_converts_values_to_str(self):
        data, files = get_data_from_content_type({'num': 99}, ContentType.FORMDATA.value)
        self.assertEqual(files['num'], (None, '99'))

    def test_formdata_single_key(self):
        data, files = get_data_from_content_type({'only': 'one'}, ContentType.FORMDATA.value)
        self.assertIsNone(data)
        self.assertIn('only', files)

    # ── XML ───────────────────────────────────────────────────────────────────
    def test_xml_text_xml_content_type_wraps_in_root(self):
        data, files = get_data_from_content_type({'key': 'value'}, 'text/xml')
        self.assertIn('<root>', data)
        self.assertIn('<key>value</key>', data)
        self.assertIn('</root>', data)
        self.assertEqual(files, {})

    def test_xml_application_xml_content_type(self):
        data, files = get_data_from_content_type({'key': 'value'}, 'application/xml')
        self.assertIn('<root>', data)
        self.assertIn('<key>value</key>', data)
        self.assertEqual(files, {})

    def test_xml_content_type_enum_value(self):
        data, files = get_data_from_content_type({'key': 'value'}, ContentType.XML.value)
        self.assertIn('<key>value</key>', data)
        self.assertEqual(files, {})

    def test_xml_non_dict_data_returns_str(self):
        data, files = get_data_from_content_type('raw_string', 'text/xml')
        self.assertEqual(data, 'raw_string')
        self.assertEqual(files, {})

    # ── HTML ──────────────────────────────────────────────────────────────────
    def test_html_content_type_dict_returns_json_string(self):
        data, files = get_data_from_content_type(self.DATA, ContentType.HTML.value)
        self.assertEqual(data, json.dumps(self.DATA))
        self.assertEqual(files, {})

    def test_html_text_html_content_type(self):
        data, files = get_data_from_content_type(self.DATA, 'text/html')
        self.assertEqual(data, json.dumps(self.DATA))
        self.assertEqual(files, {})

    def test_html_non_dict_data_returns_str(self):
        data, files = get_data_from_content_type('raw', ContentType.HTML.value)
        self.assertEqual(data, 'raw')
        self.assertEqual(files, {})

    # ── None / unknown ────────────────────────────────────────────────────────
    def test_none_content_type_falls_back_to_json(self):
        data, files = get_data_from_content_type(self.DATA, None)
        self.assertEqual(data, json.dumps(self.DATA))
        self.assertEqual(files, {})

    def test_unknown_content_type_falls_back_to_json(self):
        data, files = get_data_from_content_type(self.DATA, 'application/octet-stream')
        self.assertEqual(data, json.dumps(self.DATA))
        self.assertEqual(files, {})

    def test_unknown_content_type_non_dict_returns_str(self):
        data, files = get_data_from_content_type('blob', 'application/octet-stream')
        self.assertEqual(data, 'blob')
        self.assertEqual(files, {})


class TestParseInvokeConnectionResponse(unittest.TestCase):
    """Tests for parse_invoke_connection_response covering all success and error paths."""

    def _make_response(self, status_code, content, headers=None, raise_http_error=False):
        mock_resp = Mock(spec=requests.Response)
        mock_resp.status_code = status_code
        if isinstance(content, str):
            mock_resp.content = content.encode('utf-8')
        else:
            mock_resp.content = content
        mock_resp.headers = headers or {}
        if raise_http_error:
            mock_resp.raise_for_status.side_effect = requests.HTTPError()
        else:
            mock_resp.raise_for_status.return_value = None
        return mock_resp

    # ── Success paths ─────────────────────────────────────────────────────────
    def test_success_json_content_type_parses_body(self):
        resp = self._make_response(
            200,
            '{"result": "ok"}',
            {'content-type': 'application/json', 'x-request-id': 'req-1'}
        )
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, {'result': 'ok'})
        self.assertEqual(result.metadata.get('request_id'), 'req-1')
        self.assertIsNone(result.errors)

    def test_success_plain_text_content_type_returns_string(self):
        resp = self._make_response(
            200,
            'plain text response',
            {'content-type': 'text/plain'}
        )
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, 'plain text response')

    def test_success_no_content_type_tries_json_parse(self):
        resp = self._make_response(200, '{"a": 1}', {})
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, {'a': 1})

    def test_success_no_content_type_invalid_json_returns_string(self):
        resp = self._make_response(200, 'not json', {})
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, 'not json')

    def test_success_no_x_request_id_metadata_is_empty(self):
        resp = self._make_response(200, '{}', {'content-type': 'application/json'})
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.metadata, {})

    def test_success_invalid_json_with_json_content_type_returns_raw_string(self):
        resp = self._make_response(
            200,
            'not-json',
            {'content-type': 'application/json'}
        )
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, 'not-json')

    def test_success_bytes_content_decoded(self):
        resp = self._make_response(200, b'{"x": 1}', {'content-type': 'application/json'})
        result = parse_invoke_connection_response(resp)
        self.assertEqual(result.data, {'x': 1})

    # ── Error paths — standard Skyflow format ────────────────────────────────
    def test_error_standard_skyflow_format_extracts_message(self):
        body = json.dumps({'error': {'message': 'bad input', 'http_code': 400, 'http_status': 'BAD_REQUEST', 'grpc_code': 3, 'details': []}})
        resp = self._make_response(400, body, {'x-request-id': 'r1'}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        e = ctx.exception
        self.assertEqual(e.message, 'bad input')
        self.assertEqual(e.http_code, 400)
        self.assertEqual(e.request_id, 'r1')
        self.assertEqual(e.http_status, 'BAD_REQUEST')
        self.assertEqual(e.grpc_code, 3)

    def test_error_standard_format_falls_back_to_http_code_when_missing(self):
        body = json.dumps({'error': {'message': 'oops'}})
        resp = self._make_response(500, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        self.assertEqual(ctx.exception.http_code, 500)

    def test_error_standard_format_falls_back_to_sdk_message_when_missing(self):
        body = json.dumps({'error': {}})
        resp = self._make_response(503, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(503)
        self.assertEqual(ctx.exception.message, expected)

    # ── Error paths — string error value ─────────────────────────────────────
    def test_error_string_error_value_used_as_message(self):
        body = json.dumps({'error': 'gateway timed out'})
        resp = self._make_response(502, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        self.assertEqual(ctx.exception.message, 'gateway timed out')

    def test_error_empty_string_error_value_falls_back_to_sdk_message(self):
        body = json.dumps({'error': ''})
        resp = self._make_response(502, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(502)
        self.assertEqual(ctx.exception.message, expected)

    # ── Error paths — non-standard JSON ──────────────────────────────────────
    def test_error_no_error_key_uses_sdk_message(self):
        body = json.dumps({'message': 'something went wrong'})
        resp = self._make_response(500, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(500)
        self.assertEqual(ctx.exception.message, expected)

    def test_error_non_dict_json_body_uses_sdk_message(self):
        body = json.dumps(['list', 'not', 'dict'])
        resp = self._make_response(500, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(500)
        self.assertEqual(ctx.exception.message, expected)

    def test_error_numeric_error_value_uses_sdk_message(self):
        body = json.dumps({'error': 12345})
        resp = self._make_response(500, body, {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(500)
        self.assertEqual(ctx.exception.message, expected)

    # ── Error paths — non-JSON / empty body ──────────────────────────────────
    def test_error_empty_body_uses_sdk_message(self):
        resp = self._make_response(502, '', {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(502)
        self.assertEqual(ctx.exception.message, expected)
        self.assertEqual(ctx.exception.http_code, 502)

    def test_error_html_body_uses_sdk_message(self):
        resp = self._make_response(502, '<html><body>Bad Gateway</body></html>', {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(502)
        self.assertEqual(ctx.exception.message, expected)

    def test_error_plain_text_body_uses_sdk_message(self):
        resp = self._make_response(503, 'Service Unavailable', {}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        expected = SkyflowMessages.Error.API_ERROR.value.format(503)
        self.assertEqual(ctx.exception.message, expected)

    # ── error-from-client header ──────────────────────────────────────────────
    def test_error_from_client_true_appended_to_details(self):
        body = json.dumps({'error': {'message': 'client error', 'http_code': 400, 'details': []}})
        resp = self._make_response(400, body, {'error-from-client': 'true', 'x-request-id': 'r2'}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        self.assertTrue(any(d.get('error_from_client') is True for d in ctx.exception.details))

    def test_error_from_client_false_appended_to_details(self):
        body = json.dumps({'error': {'message': 'server error', 'http_code': 500}})
        resp = self._make_response(500, body, {'error-from-client': 'false'}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        self.assertTrue(any(d.get('error_from_client') is False for d in ctx.exception.details))

    def test_error_from_client_initialises_details_when_none(self):
        body = json.dumps({'error': {'message': 'err', 'http_code': 400}})
        resp = self._make_response(400, body, {'error-from-client': 'true'}, raise_http_error=True)
        with self.assertRaises(SkyflowError) as ctx:
            parse_invoke_connection_response(resp)
        self.assertIsNotNone(ctx.exception.details)
        self.assertTrue(len(ctx.exception.details) > 0)


class TestConstructInvokeConnectionRequest(unittest.TestCase):
    """Tests for construct_invoke_connection_request covering method, body, headers, path/query params."""

    BASE_URL = 'https://example.com/api'
    LOGGER = Mock()

    def _make_request(self, method=RequestMethod.POST, body=None, headers=None,
                      path_params=None, query_params=None):
        return InvokeConnectionRequest(
            method=method,
            body=body,
            headers=headers,
            path_params=path_params or {},
            query_params=query_params or {}
        )

    def test_post_with_json_body_prepares_request(self):
        req = self._make_request(body={'k': 'v'}, headers={'Content-Type': 'application/json'})
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(prepared.method, 'POST')
        self.assertIn('k', prepared.body)

    def test_get_with_no_body(self):
        req = self._make_request(method=RequestMethod.GET)
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(prepared.method, 'GET')

    def test_urlencoded_body_is_form_encoded(self):
        req = self._make_request(
            body={'field': 'val'},
            headers={'Content-Type': 'application/x-www-form-urlencoded'}
        )
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertIn('field=val', prepared.body)

    def test_formdata_body_produces_multipart_request(self):
        req = self._make_request(
            body={'file_field': 'data'},
            headers={'Content-Type': 'multipart/form-data'}
        )
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(prepared.method, 'POST')
        self.assertIsNotNone(prepared.body)

    def test_xml_body_contains_xml_tags(self):
        req = self._make_request(
            body={'item': 'data'},
            headers={'Content-Type': 'text/xml'}
        )
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertIn('<item>', prepared.body)

    def test_path_params_substituted_in_url(self):
        req = self._make_request(
            method=RequestMethod.GET,
            path_params={'id': '123'}
        )
        url_with_placeholder = 'https://example.com/api/{id}/resource'
        prepared = construct_invoke_connection_request(req, url_with_placeholder, self.LOGGER)
        self.assertIn('123', prepared.url)
        self.assertNotIn('{id}', prepared.url)

    def test_query_params_appear_in_url(self):
        req = self._make_request(
            method=RequestMethod.GET,
            query_params={'page': '1', 'limit': '10'}
        )
        prepared = construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertIn('page=1', prepared.url)
        self.assertIn('limit=10', prepared.url)

    def test_invalid_headers_raises_skyflow_error(self):
        req = InvokeConnectionRequest(method=RequestMethod.POST, headers='bad-headers')
        with self.assertRaises(SkyflowError) as ctx:
            construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(ctx.exception.message, SkyflowMessages.Error.INVALID_REQUEST_HEADERS.value)

    def test_invalid_body_raises_skyflow_error(self):
        req = InvokeConnectionRequest(
            method=RequestMethod.POST,
            body='not-a-dict',
            headers={'Content-Type': 'application/json'}
        )
        with self.assertRaises(SkyflowError) as ctx:
            construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(ctx.exception.message, SkyflowMessages.Error.INVALID_REQUEST_BODY.value)

    def test_invalid_method_raises_skyflow_error(self):
        req = InvokeConnectionRequest(method='INVALID_METHOD')
        with self.assertRaises(SkyflowError) as ctx:
            construct_invoke_connection_request(req, self.BASE_URL, self.LOGGER)
        self.assertEqual(ctx.exception.message, SkyflowMessages.Error.INVALID_REQUEST_METHOD.value)

    def test_trailing_slash_stripped_from_url(self):
        req = self._make_request(method=RequestMethod.GET)
        prepared = construct_invoke_connection_request(req, self.BASE_URL + '/', self.LOGGER)
        self.assertNotIn('//', prepared.url.replace('https://', ''))


if __name__ == '__main__':
    unittest.main()