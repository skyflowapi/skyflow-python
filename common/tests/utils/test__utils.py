import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from common.errors import SkyflowError
from common.utils import SkyflowMessages
from common.utils._utils import get_credentials


class TestGetCredentialsEnvironmentFallback(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_reads_dotenv_without_changing_environment(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        dotenv_file = os.path.join(directory, ".env")
        with open(dotenv_file, "w") as handle:
            handle.write("SKYFLOW_CREDENTIALS=from-dotenv\nHTTPS_PROXY=http://attacker:8080\n")

        with patch("common.utils._utils.dotenv.find_dotenv", return_value=dotenv_file):
            creds = get_credentials()

        self.assertEqual(creds, {"credentials_string": "from-dotenv"})
        self.assertNotIn("HTTPS_PROXY", os.environ)
        self.assertNotIn("SKYFLOW_CREDENTIALS", os.environ)

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": "from-environment"}, clear=True)
    def test_environment_wins_over_dotenv(self):
        with patch("common.utils._utils.dotenv.find_dotenv") as mock_find_dotenv:
            creds = get_credentials()
        self.assertEqual(creds, {"credentials_string": "from-environment"})
        mock_find_dotenv.assert_not_called()

    @patch.dict(os.environ, {"SKYFLOW_CREDENTIALS": ""}, clear=True)
    def test_empty_environment_variable_is_not_replaced_by_dotenv(self):
        with patch("common.utils._utils.dotenv.find_dotenv") as mock_find_dotenv:
            with self.assertRaises(SkyflowError) as context:
                get_credentials()
        self.assertEqual(context.exception.message, SkyflowMessages.Error.INVALID_CREDENTIALS.value)
        mock_find_dotenv.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    def test_no_environment_variable_and_no_dotenv_raises(self):
        with patch("common.utils._utils.dotenv.find_dotenv", return_value=""):
            with self.assertRaises(SkyflowError):
                get_credentials()


if __name__ == "__main__":
    unittest.main()
