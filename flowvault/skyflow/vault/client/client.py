import threading

import httpx

from common.vault.base_vault_client import BaseVaultClient
from common.generated.rest.client import SkyflowAuth as DetectSkyflowAuth
from skyflow.generated.rest.client import SkyflowAuth
from skyflow.utils import get_vault_url, get_metrics
from skyflow.utils._http_config import (
    TIMEOUT_KEY,
    CONNECT_TIMEOUT_KEY,
    READ_TIMEOUT_KEY,
    WRITE_TIMEOUT_KEY,
    MAX_RETRIES_KEY,
    INITIAL_RETRY_DELAY_MILLIS_KEY,
    MAX_RETRY_DELAY_MILLIS_KEY,
    VAULT_URL_KEY,
    DEFAULT_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    DEFAULT_WRITE_TIMEOUT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_INITIAL_RETRY_DELAY_MILLIS,
    DEFAULT_MAX_RETRY_DELAY_MILLIS,
    DEFAULT_MAX_CONNECTIONS,
    DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
    DEFAULT_KEEPALIVE_EXPIRY,
    resolve_setting,
)
from skyflow.utils._retry import RetryTransport

CONTENT_TYPE_HEADER = "content-type"
GENERATED_CLIENT_MAX_RETRIES = 0


class VaultClient(BaseVaultClient):
    def __init__(self, config):
        super().__init__(config)
        self._common_http_config = {}
        self._sync_httpx_client = None
        self._sync_upload_client = None
        self._detect_api_client = None
        self._client_lock = threading.Lock()

    def set_common_http_config(self, common_http_config):
        self._common_http_config = common_http_config or {}

    def _resolve(self, key, default):
        return resolve_setting(self._config, self._common_http_config, key, default)

    def resolve_vault_url(self, cluster_id, env, vault_id, logger=None):
        override = self._config.get(VAULT_URL_KEY)
        if override:
            return override
        return get_vault_url(cluster_id, env, vault_id, logger=logger)

    def _build_timeout(self):
        read = self._resolve(READ_TIMEOUT_KEY, DEFAULT_READ_TIMEOUT)
        return httpx.Timeout(
            connect=self._resolve(CONNECT_TIMEOUT_KEY, DEFAULT_CONNECT_TIMEOUT),
            read=read,
            write=self._resolve(WRITE_TIMEOUT_KEY, DEFAULT_WRITE_TIMEOUT),
            pool=read,
        )

    def _retry_params(self):
        return (
            self._resolve(MAX_RETRIES_KEY, DEFAULT_MAX_RETRIES),
            self._resolve(INITIAL_RETRY_DELAY_MILLIS_KEY, DEFAULT_INITIAL_RETRY_DELAY_MILLIS),
            self._resolve(MAX_RETRY_DELAY_MILLIS_KEY, DEFAULT_MAX_RETRY_DELAY_MILLIS),
            self._resolve(TIMEOUT_KEY, DEFAULT_TIMEOUT),
        )

    def _build_limits(self):
        return httpx.Limits(
            max_connections=DEFAULT_MAX_CONNECTIONS,
            max_keepalive_connections=DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
            keepalive_expiry=DEFAULT_KEEPALIVE_EXPIRY,
        )

    def initialize_api_client(self, vault_url, bearer_token):
        with self._client_lock:
            self.__close_httpx_clients()
            timeout = self._build_timeout()
            limits = self._build_limits()
            max_retries, initial_millis, max_millis, call_timeout = self._retry_params()
            sync_client = httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                transport=RetryTransport(httpx.HTTPTransport(limits=limits), max_retries, initial_millis, max_millis, call_timeout),
            )
            self._sync_httpx_client = sync_client
            # Redirects are not followed: a 307 or 308 would re-send the file to whatever location
            # the response names, including a plain http one, so a redirect is a failed upload.
            self._sync_upload_client = httpx.Client(
                timeout=timeout,
                follow_redirects=False,
                transport=httpx.HTTPTransport(limits=limits),
            )
            self._api_client = SkyflowAuth(
                base_url=vault_url,
                token=bearer_token or None,
                httpx_client=sync_client,
                max_retries=GENERATED_CLIENT_MAX_RETRIES,
            )
            self._detect_api_client = DetectSkyflowAuth(
                base_url=vault_url,
                token=bearer_token or None,
                httpx_client=sync_client,
                max_retries=GENERATED_CLIENT_MAX_RETRIES,
            )

    def close(self):
        with self._client_lock:
            self.__close_httpx_clients()
            self._api_client = None

    def __close_httpx_clients(self):
        for attribute in ("_sync_httpx_client", "_sync_upload_client"):
            client = getattr(self, attribute)
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            setattr(self, attribute, None)
        self._detect_api_client = None

    def get_records_api(self):
        return self._api_client.records

    def get_tokens_api(self):
        return self._api_client.tokens

    def get_query_api(self):
        return self._api_client.query

    def get_files_api(self):
        return self._api_client.files

    def get_strings_v2_api(self):
        return self._detect_api_client.strings_v2

    def get_files_v2_api(self):
        return self._detect_api_client.files_v2

    def get_guardrails_v2_api(self):
        return self._detect_api_client.guardrails_v2

    def get_deidentify_source_type(self):
        from skyflow.utils.enums import DeidentifySourceType
        return DeidentifySourceType

    def get_reidentify_source_type(self):
        from skyflow.utils.enums import ReidentifySourceType
        return ReidentifySourceType

    def get_sdk_metrics(self):
        return get_metrics()

    def put_signed_url(self, signed_url, content, content_type=None):
        headers = {}
        if content_type:
            headers[CONTENT_TYPE_HEADER] = content_type
        return self._sync_upload_client.put(signed_url, content=content, headers=headers)
