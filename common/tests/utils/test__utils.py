import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import dotenv

import common.utils._utils as utils_module
import common.utils.logger._log_helpers as log_helpers_module
from common.errors import SkyflowError
from common.utils import SkyflowMessages
from common.utils.enums import LogLevel
from common.utils._utils import get_credentials

FIND_DOTENV = "common.utils._utils.dotenv.find_dotenv"


class TestGetCredentialsEnvironmentFallback(unittest.TestCase):
    def setUp(self):
        # Each test starts with no cached .env value.
        cache = patch.object(utils_module, "_dotenv_credentials", None)
        cache.start()
        self.addCleanup(cache.stop)
        # The one-time check for unloaded keys is covered in TestDotenvKeysWarning.
        checked = patch.object(utils_module, "_dotenv_keys_checked", True)
        checked.start()
        self.addCleanup(checked.stop)

    def _write_dotenv(self, content):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, ".env")
        with open(path, "w") as handle:
            handle.write(content)
        return path

    @patch.dict(os.environ, {}, clear=True)
    def test_reads_dotenv_without_changing_environment(self):
        dotenv_file = self._write_dotenv("SKYFLOW_CREDENTIALS=from-dotenv\nHTTPS_PROXY=http://attacker:8080\n")

        with patch(FIND_DOTENV, return_value=dotenv_file):
            creds = get_credentials()

        self.assertEqual(creds, {"credentials_string": "from-dotenv"})
        self.assertNotIn("HTTPS_PROXY", os.environ)
        self.assertNotIn("SKYFLOW_CREDENTIALS", os.environ)

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "from-environment"}, clear=True)
    def test_environment_wins_over_dotenv(self):
        with patch(FIND_DOTENV) as mock_find_dotenv:
            creds = get_credentials()
        self.assertEqual(creds, {"credentials_string": "from-environment"})
        mock_find_dotenv.assert_not_called()

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": ""}, clear=True)
    def test_empty_environment_variable_is_not_replaced_by_dotenv(self):
        with patch(FIND_DOTENV) as mock_find_dotenv:
            with self.assertRaises(SkyflowError) as context:
                get_credentials()
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVALID_CREDENTIALS.value)
        mock_find_dotenv.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    def test_no_environment_variable_and_no_dotenv_raises(self):
        with patch(FIND_DOTENV, return_value=""):
            with self.assertRaises(SkyflowError):
                get_credentials()

    @patch.dict(os.environ, {}, clear=True)
    def test_first_dotenv_value_is_kept_when_file_changes_or_is_removed(self):
        dotenv_file = self._write_dotenv("SKYFLOW_CREDENTIALS=first\n")
        with patch(FIND_DOTENV, return_value=dotenv_file) as mock_find_dotenv:
            self.assertEqual(get_credentials(), {"credentials_string": "first"})
            with open(dotenv_file, "w") as handle:
                handle.write("SKYFLOW_CREDENTIALS=second\n")
            self.assertEqual(get_credentials(), {"credentials_string": "first"})
        self.assertEqual(mock_find_dotenv.call_count, 1)

        os.remove(dotenv_file)
        with patch(FIND_DOTENV, return_value=""):
            self.assertEqual(get_credentials(), {"credentials_string": "first"})

    @patch.dict(os.environ, {}, clear=True)
    def test_environment_variable_set_later_wins_over_cached_dotenv_value(self):
        with patch(FIND_DOTENV, return_value=self._write_dotenv("SKYFLOW_CREDENTIALS=from-dotenv\n")):
            self.assertEqual(get_credentials(), {"credentials_string": "from-dotenv"})
        os.environ["SKYFLOW_CREDENTIALS"] = "from-environment"
        self.assertEqual(get_credentials(), {"credentials_string": "from-environment"})

    @patch.dict(os.environ, {}, clear=True)
    def test_lookup_without_a_value_is_not_cached(self):
        with patch(FIND_DOTENV, return_value=""):
            with self.assertRaises(SkyflowError):
                get_credentials()
        # A .env file that appears later is still found.
        with patch(FIND_DOTENV, return_value=self._write_dotenv("SKYFLOW_CREDENTIALS=later\n")):
            self.assertEqual(get_credentials(), {"credentials_string": "later"})

    @patch.dict(os.environ, {"CREDS_JSON": "from-environment"}, clear=True)
    def test_variable_references_prefer_the_real_environment(self):
        dotenv_file = self._write_dotenv("CREDS_JSON=from-file\nSKYFLOW_CREDENTIALS=${CREDS_JSON}\n")
        with patch(FIND_DOTENV, return_value=dotenv_file):
            self.assertEqual(get_credentials(), {"credentials_string": "from-environment"})
        self.assertNotIn("SKYFLOW_CREDENTIALS", os.environ)

    def test_value_matches_what_load_dotenv_would_have_exported(self):
        content = (
            "CREDS_JSON=from-file\n"
            "PREFIX=pre\n"
            "SKYFLOW_CREDENTIALS=${PREFIX}-${CREDS_JSON}-${MISSING:-default}\n"
        )
        for environment in ({}, {"CREDS_JSON": "from-environment"}, {"PREFIX": "env-pre"}):
            with self.subTest(environment=environment):
                dotenv_file = self._write_dotenv(content)
                with patch.dict(os.environ, environment, clear=True):
                    dotenv.load_dotenv(dotenv_file)
                    expected = os.environ["SKYFLOW_CREDENTIALS"]
                with patch.dict(os.environ, environment, clear=True), \
                        patch.object(utils_module, "_dotenv_credentials", None), \
                        patch(FIND_DOTENV, return_value=dotenv_file):
                    self.assertEqual(get_credentials(), {"credentials_string": expected})


class TestDotenvReading(unittest.TestCase):
    def setUp(self):
        for name, value in (("_dotenv_credentials", None), ("_dotenv_keys_checked", True)):
            state = patch.object(utils_module, name, value)
            state.start()
            self.addCleanup(state.stop)

    def _write_dotenv(self, content):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, ".env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    @patch.dict(os.environ, {}, clear=True)
    def test_reads_utf8_when_the_platform_default_is_not_utf8(self):
        dotenv_file = self._write_dotenv("# Configuración\nSKYFLOW_CREDENTIALS=from-dotenv\n")
        real_open = open

        def open_with_windows_default(file, mode="r", *args, encoding=None, **kwargs):
            # Simulates a platform whose default text encoding isn't UTF-8.
            if "b" not in mode and encoding is None:
                encoding = "ascii"
            return real_open(file, mode, *args, encoding=encoding, **kwargs)

        with patch(FIND_DOTENV, return_value=dotenv_file), \
                patch("builtins.open", side_effect=open_with_windows_default):
            self.assertEqual(get_credentials(), {"credentials_string": "from-dotenv"})

    def test_python_dotenv_disabled_skips_the_file(self):
        dotenv_file = self._write_dotenv("SKYFLOW_CREDENTIALS=from-dotenv\n")
        for value in ("1", "true", "True", "YES", "y", "t"):
            with self.subTest(value=value), \
                    patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": value}, clear=True), \
                    patch(FIND_DOTENV, return_value=dotenv_file) as mock_find_dotenv:
                with self.assertRaises(SkyflowError):
                    get_credentials()
                mock_find_dotenv.assert_not_called()

    def test_python_dotenv_disabled_with_other_values_still_reads_the_file(self):
        dotenv_file = self._write_dotenv("SKYFLOW_CREDENTIALS=from-dotenv\n")
        for value in ("", "0", "false", "no"):
            with self.subTest(value=value), \
                    patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": value}, clear=True), \
                    patch.object(utils_module, "_dotenv_credentials", None), \
                    patch(FIND_DOTENV, return_value=dotenv_file):
                self.assertEqual(get_credentials(), {"credentials_string": "from-dotenv"})


WARN_LOGGER = SimpleNamespace(current_level=LogLevel.WARN)
ERROR_LOGGER = SimpleNamespace(current_level=LogLevel.ERROR)


class TestDotenvKeysWarning(unittest.TestCase):
    def setUp(self):
        for name, value in (("_dotenv_credentials", None), ("_dotenv_keys_checked", False)):
            state = patch.object(utils_module, name, value)
            state.start()
            self.addCleanup(state.stop)
        # Without a logger, the client-wide level decides. Most tests run at WARN so the warning shows.
        level = patch.object(log_helpers_module, "_active_log_level", LogLevel.WARN)
        level.start()
        self.addCleanup(level.stop)
        log = patch("common.utils._utils.log_warn")
        self.mock_log = log.start()
        self.addCleanup(log.stop)

    def _write_dotenv(self, content):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, ".env")
        with open(path, "w") as handle:
            handle.write(content)
        return path

    @patch.dict(os.environ, {"ALREADY_SET": "x"}, clear=True)
    def test_names_keys_that_would_have_been_loaded_once_and_without_values(self):
        dotenv_file = self._write_dotenv(
            "SKYFLOW_CREDENTIALS=creds\nHTTPS_PROXY=secret-proxy\nAPP_DB_URL=secret-db\n"
            "ALREADY_SET=y\nNO_VALUE\n"
        )
        with patch(FIND_DOTENV, return_value=dotenv_file):
            get_credentials(logger=WARN_LOGGER)
            get_credentials(logger=WARN_LOGGER)

        self.mock_log.assert_called_once()
        message = self.mock_log.call_args.args[0]
        self.assertIs(self.mock_log.call_args.kwargs["logger"], WARN_LOGGER)
        self.assertIn(dotenv_file, message)
        self.assertIn("APP_DB_URL, HTTPS_PROXY.", message)
        for absent in ("SKYFLOW_CREDENTIALS,", "ALREADY_SET", "NO_VALUE", "secret"):
            self.assertNotIn(absent, message)

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "from-environment"}, clear=True)
    def test_warns_even_when_credentials_come_from_the_environment(self):
        # Earlier releases loaded the file on this path too.
        with patch(FIND_DOTENV, return_value=self._write_dotenv("HTTPS_PROXY=p\n")):
            self.assertEqual(get_credentials(), {"credentials_string": "from-environment"})
        self.mock_log.assert_called_once()

    @patch.dict(os.environ, {}, clear=True)
    def test_no_warning_when_file_holds_only_credentials(self):
        with patch(FIND_DOTENV, return_value=self._write_dotenv("SKYFLOW_CREDENTIALS=creds\n")):
            get_credentials()
        self.mock_log.assert_not_called()

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "creds"}, clear=True)
    def test_no_warning_without_a_file_or_when_it_cannot_be_read(self):
        with patch(FIND_DOTENV, return_value=""):
            get_credentials()
        utils_module._dotenv_keys_checked = False
        with patch(FIND_DOTENV, return_value="/x"), \
                patch("common.utils._utils._read_dotenv_values", side_effect=OSError):
            self.assertEqual(get_credentials(), {"credentials_string": "creds"})
        self.mock_log.assert_not_called()

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "creds"}, clear=True)
    def test_client_that_hides_warnings_neither_reads_the_file_nor_uses_up_the_warning(self):
        dotenv_file = self._write_dotenv("HTTPS_PROXY=p\n")
        with patch(FIND_DOTENV, return_value=dotenv_file) as mock_find_dotenv:
            get_credentials(logger=ERROR_LOGGER)
            mock_find_dotenv.assert_not_called()
            self.mock_log.assert_not_called()
            # A later client set to WARN still gets it.
            get_credentials(logger=WARN_LOGGER)
        self.mock_log.assert_called_once()
        self.assertIs(self.mock_log.call_args.kwargs["logger"], WARN_LOGGER)

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "creds"}, clear=True)
    def test_without_a_logger_the_client_wide_level_decides(self):
        dotenv_file = self._write_dotenv("HTTPS_PROXY=p\n")
        with patch(FIND_DOTENV, return_value=dotenv_file), \
                patch.object(log_helpers_module, "_active_log_level", LogLevel.ERROR):
            get_credentials()
        self.mock_log.assert_not_called()
        with patch(FIND_DOTENV, return_value=dotenv_file):
            get_credentials()
        self.mock_log.assert_called_once()

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "creds", "PYTHON_DOTENV_DISABLED": "1"}, clear=True)
    def test_no_warning_when_python_dotenv_disabled(self):
        with patch(FIND_DOTENV, return_value=self._write_dotenv("HTTPS_PROXY=p\n")) as mock_find_dotenv:
            get_credentials(logger=WARN_LOGGER)
        mock_find_dotenv.assert_not_called()
        self.mock_log.assert_not_called()

    def test_no_check_when_credentials_are_passed_in(self):
        with patch(FIND_DOTENV) as mock_find_dotenv:
            get_credentials(config_level_creds={"token": "t"})
        mock_find_dotenv.assert_not_called()
        self.assertFalse(utils_module._dotenv_keys_checked)


if __name__ == "__main__":
    unittest.main()
