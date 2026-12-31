# Authentication credentials options

> **Note:** Only one type of credential can be used at a time. If multiple credentials are provided, the last one added takes precedence.

1. **API keys**

   A unique identifier used to authenticate and authorize requests to an API.

   ```python
   credentials = {
    "api_key": "<YOUR_API_KEY>"
    }
   ```

2. **Bearer tokens**

   A temporary access token used to authenticate API requests, typically included in the
   Authorization header.

   ```python
   credentials = {
    "token": "<YOUR_BEARER_TOKEN>"
    }
   ```

3. **Service account credentials file path**

   The file path pointing to a JSON file containing credentials for a service account, used
   for secure API access.

   ```python
   credentials = {
    "path": "<YOUR_CREDENTIALS_FILE_PATH>"
    }
   ```

4. **Service account credentials string**

   JSON-formatted string containing service account credentials, often used as an alternative to a file for programmatic authentication.

   ```python
   credentials = {
    "credentials_string": os.getenv("SKYFLOW_CREDENTIALS_JSON_STRING") 
    }
   ```

5. **Environment variables**

   If no credentials are explicitly provided, the SDK automatically looks for the `SKYFLOW_CREDENTIALS` environment variable. This variable must contain a JSON string like one of the examples above.

   If the variable isn't set, the SDK reads `SKYFLOW_CREDENTIALS` from the nearest `.env` file, looking in the current working directory and then its parent directories. The first value found is used for the rest of the process. A `SKYFLOW_CREDENTIALS` environment variable, even an empty one, always takes precedence.

   The SDK reads only that key and doesn't load the `.env` file into the environment. If your app needs other values from `.env`, call `load_dotenv()` from `python-dotenv` yourself. To see which keys the SDK skipped, set the log level to `LogLevel.WARN` or lower. The SDK then logs the names of those keys once, without their values.
