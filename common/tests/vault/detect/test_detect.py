import base64
import os
import shutil
import tempfile
import unittest
import unittest.mock
from enum import Enum
from types import SimpleNamespace

from common.errors import SkyflowError
from common.utils import SkyflowMessages
from common.utils.enums.detect import (
    DeidentificationType,
    DeidentifyFileDataFormat,
    DetectRunStatus,
    EntityType,
    GuardrailsValidation,
    IncludePrefix,
    ReidentifyFileDataFormat,
)


class DeidentifySourceType(Enum):
    BASE64 = "BASE64"
    SKYFLOW_ID = "SKYFLOW_ID"
    PRESIGNED_URL = "PRESIGNED_URL"


class ReidentifySourceType(Enum):
    BASE64 = "BASE64"
    PRESIGNED_URL = "PRESIGNED_URL"
from common.utils.enums.redaction_type import RedactionType
from common.vault.detect import (
    CheckGuardrailsRequest,
    CustomType,
    DeidentifyFileRequest,
    DeidentifyStringRequest,
    DetectConfiguration,
    Detect,
    DetectController,
    Entity,
    GetRunRequest,
    PollOptions,
    RedactionRule,
    ReidentifyFileRequest,
    ReidentifyStringRequest,
)
from common.vault.detect import _file_output_writer as writer
from common.vault.detect import _mappers as mappers
from common.vault.detect import _polling as polling
from common.vault.detect import _validations as validations

VAULT_ID = "vault123"
TOKEN = "bearer-token"


class _EntityRedactionRule(RedactionRule):
    def __init__(self, entity_name=None, redaction_type=None):
        self.entity_name = entity_name
        self.redaction_type = redaction_type

    def _api_entity_name(self):
        return self.entity_name

    def _api_redaction_type(self):
        return self.redaction_type


class _Raw:
    def __init__(self, data):
        self._data = data
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return SimpleNamespace(data=self._data, headers={})

        return method


class _FilesRaw:
    def __init__(self, run_id, run_data=None, reidentify_data=None):
        self.run_id = run_id
        self.run_data = list(run_data or [])
        self.reidentify_data = reidentify_data
        self.calls = []

    def deidentify_file_v2(self, **kwargs):
        self.calls.append(("deidentify_file_v2", (), kwargs))
        return SimpleNamespace(data=SimpleNamespace(run_id=self.run_id), headers={})

    def get_run_v2(self, run_id, **kwargs):
        self.calls.append(("get_run_v2", (run_id,), kwargs))
        return SimpleNamespace(data=self.run_data.pop(0), headers={})

    def reidentify_file_v2(self, **kwargs):
        self.calls.append(("reidentify_file_v2", (), kwargs))
        return SimpleNamespace(data=self.reidentify_data, headers={})


def _api(raw):
    return SimpleNamespace(with_raw_response=raw)


def _vault_client(strings=None, files=None, guardrails=None):
    return SimpleNamespace(
        get_logger=lambda: None,
        get_vault_id=lambda: VAULT_ID,
        get_current_bearer_token=lambda: TOKEN,
        get_sdk_metrics=lambda: {},
        initialize_client_configuration=lambda: None,
        get_strings_v2_api=lambda: _api(strings),
        get_files_v2_api=lambda: _api(files),
        get_guardrails_v2_api=lambda: _api(guardrails),
        get_deidentify_source_type=lambda: DeidentifySourceType,
        get_reidentify_source_type=lambda: ReidentifySourceType,
    )


def _metrics():
    return SimpleNamespace(size=1.5, word_count=10, character_count=53, slides=None, pages=2, duration=None)


class TestDetectController(unittest.TestCase):
    def test_deidentify_string_maps_request_and_response(self):
        entity = SimpleNamespace(
            token="NAME_1", value="", entity_type="NAME",
            entity_scores={"NAME": 0.9152},
            location=SimpleNamespace(start_index=11, end_index=19, start_index_processed=11, end_index_processed=19),
        )
        data = SimpleNamespace(processed_text="My name is [NAME_1]", entities=[entity], metrics=_metrics())
        raw = _Raw(data)
        controller = DetectController(_vault_client(strings=raw))

        response = controller.deidentify_string(DeidentifyStringRequest(text="My name is John Doe", configuration_id="cfg"))

        name, _args, kwargs = raw.calls[0]
        self.assertEqual(name, "deidentify_string_v2")
        self.assertEqual(kwargs["text"], "My name is John Doe")
        self.assertEqual(kwargs["configuration_id"], "cfg")
        self.assertNotIn("configuration", kwargs)
        headers = kwargs["request_options"]["additional_headers"]
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertIn("sky-metadata", headers)
        self.assertEqual(response.processed_text, "My name is [NAME_1]")
        self.assertEqual(response.entities[0].token, "NAME_1")
        self.assertEqual(response.entities[0].entity_type, "NAME")
        self.assertEqual(response.entities[0].location.start_index, 11)
        self.assertEqual(response.metrics.character_count, 53)

    def test_deidentify_string_inline_config_injects_vault_id(self):
        raw = _Raw(SimpleNamespace(processed_text="x", entities=None, metrics=None))
        controller = DetectController(_vault_client(strings=raw))
        configuration = DetectConfiguration(detect=Detect(entities=[
            Entity(entity_type=EntityType.NAME, deidentification_type=DeidentificationType.VAULT_TOKEN, destination="persons.name"),
        ]))

        controller.deidentify_string(DeidentifyStringRequest(text="hi", configuration=configuration))

        _name, _args, kwargs = raw.calls[0]
        self.assertNotIn("configuration_id", kwargs)
        wire = kwargs["configuration"].dict(by_alias=True, exclude_none=True)
        self.assertEqual(wire["vaultId"], VAULT_ID)
        self.assertEqual(wire["detect"]["entities"][0]["entityType"], "NAME")
        self.assertEqual(wire["detect"]["entities"][0]["deidentificationType"], "VAULT_TOKEN")

    def test_deidentify_string_without_config_sends_vault_id_only(self):
        raw = _Raw(SimpleNamespace(processed_text="x", entities=None, metrics=None))
        controller = DetectController(_vault_client(strings=raw))

        controller.deidentify_string(DeidentifyStringRequest(text="hi"))

        _name, _args, kwargs = raw.calls[0]
        self.assertNotIn("configuration_id", kwargs)
        wire = kwargs["configuration"].dict(by_alias=True, exclude_none=True)
        self.assertEqual(wire, {"vaultId": VAULT_ID})

    def test_reidentify_string_sends_vault_id(self):
        raw = _Raw(SimpleNamespace(processed_text="My name is John Doe", metrics=None))
        controller = DetectController(_vault_client(strings=raw))

        controller.reidentify_string(ReidentifyStringRequest(
            text="My name is [NAME_1]",
            redaction_level=[_EntityRedactionRule(entity_name=EntityType.NAME, redaction_type=RedactionType.PLAIN_TEXT)],
        ))

        _name, _args, kwargs = raw.calls[0]
        self.assertEqual(kwargs["vault_id"], VAULT_ID)
        self.assertEqual(kwargs["text"], "My name is [NAME_1]")
        wire = [level.dict(by_alias=True, exclude_none=True) for level in kwargs["redaction_level"]]
        self.assertEqual(wire, [{"entityName": "NAME", "redactionType": "PLAIN_TEXT"}])

    def test_deidentify_file_submit_only_status_none(self):
        files = _FilesRaw(run_id="run-1")
        controller = DetectController(_vault_client(files=files))

        response = controller.deidentify_file(DeidentifyFileRequest(
            data_source=DeidentifySourceType.SKYFLOW_ID, value="sid", configuration_id="cfg",
        ))

        self.assertEqual(response.run_id, "run-1")
        self.assertIsNone(response.status)
        self.assertEqual(response.output, [])
        self.assertEqual([c[0] for c in files.calls], ["deidentify_file_v2"])
        _name, _args, kwargs = files.calls[0]
        self.assertEqual(kwargs["data_source"], "SKYFLOW_ID")
        self.assertEqual(kwargs["value"], "sid")

    def test_deidentify_file_polled_success_writes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        input_file = os.path.join(tmp, "notes.pdf")
        with open(input_file, "wb") as handle:
            handle.write(b"input-bytes")
        out_dir = os.path.join(tmp, "out")
        os.makedirs(out_dir)
        run_data = [SimpleNamespace(
            status="SUCCESS", output_type="BASE64",
            output=[SimpleNamespace(
                processed_file=base64.b64encode(b"redacted").decode(), processed_file_type="REDACTED_FILE",
                processed_file_extension="pdf",
            )],
            metrics=_metrics(), message=None,
        )]
        files = _FilesRaw(run_id="run-2", run_data=run_data)
        controller = DetectController(_vault_client(files=files))

        response = controller.deidentify_file(DeidentifyFileRequest(
            file_path=input_file, configuration_id="cfg",
            poll_options=PollOptions(), output_directory=out_dir,
        ))

        submit = files.calls[0]
        self.assertEqual(submit[0], "deidentify_file_v2")
        self.assertEqual(submit[2]["data_source"], "BASE64")
        self.assertEqual(submit[2]["value"], base64.b64encode(b"input-bytes").decode())
        self.assertEqual(submit[2]["data_format"], "pdf")
        self.assertEqual(response.status, DetectRunStatus.SUCCESS)
        self.assertEqual(response.run_id, "run-2")
        with open(os.path.join(out_dir, "processed-notes.pdf"), "rb") as handle:
            self.assertEqual(handle.read(), b"redacted")

    def test_get_run_trims_run_id_and_maps(self):
        data = SimpleNamespace(status="IN_PROGRESS", output_type=None, output=None, metrics=None, message=None)
        files = _FilesRaw(run_id="ignored", run_data=[data])
        controller = DetectController(_vault_client(files=files))

        response = controller.get_run(GetRunRequest(run_id="  run-9  "))

        self.assertEqual(files.calls[0][1][0], "run-9")
        self.assertEqual(response.run_id, "run-9")
        self.assertEqual(response.status, DetectRunStatus.IN_PROGRESS)
        self.assertEqual(response.output, [])

    def test_check_guardrails_maps(self):
        data = SimpleNamespace(text="prompt", validation="FAILED", toxic=True, denied_topic=False)
        raw = _Raw(data)
        controller = DetectController(_vault_client(guardrails=raw))

        response = controller.check_guardrails(CheckGuardrailsRequest(text="prompt", check_toxicity=True, deny_topics=["politics"]))

        _name, _args, kwargs = raw.calls[0]
        self.assertEqual(kwargs["vault_id"], VAULT_ID)
        self.assertIs(kwargs["check_toxicity"], True)
        self.assertEqual(kwargs["deny_topics"], ["politics"])
        self.assertEqual(response.validation, GuardrailsValidation.FAILED)
        self.assertIs(response.toxic, True)

    def test_reidentify_file_value_only(self):
        data = SimpleNamespace(status="SUCCESS", output_type="BASE64", output=[], metrics=None)
        files = _FilesRaw(run_id="n/a", reidentify_data=data)
        controller = DetectController(_vault_client(files=files))

        response = controller.reidentify_file(ReidentifyFileRequest(
            data_source=ReidentifySourceType.BASE64, value="b64", data_format=ReidentifyFileDataFormat.TXT,
        ))

        _name, _args, kwargs = files.calls[0]
        self.assertEqual(kwargs["data_source"], "BASE64")
        self.assertEqual(kwargs["value"], "b64")
        self.assertEqual(kwargs["vault_id"], VAULT_ID)
        self.assertEqual(kwargs["data_format"], "txt")
        self.assertEqual(response.status, DetectRunStatus.SUCCESS)

    def test_poll_run_backoff_and_budget(self):
        sleeps = []
        responses = [mappers.to_get_run_response("r", SimpleNamespace(
            status="QUEUED", output_type=None, output=None, metrics=None, message=None), DeidentifySourceType) for _ in range(20)]

        def fetcher(_run_id):
            return responses.pop(0)

        run = polling.poll_run("r", PollOptions(), fetcher, sleeper=sleeps.append)

        self.assertEqual(sleeps[:5], [1, 2, 4, 8, 16])
        self.assertEqual(sum(sleeps), 60)
        self.assertEqual(run.status, DetectRunStatus.QUEUED)

    def test_poll_run_stops_on_terminal(self):
        calls = {"n": 0}

        def fetcher(_run_id):
            calls["n"] += 1
            status = "SUCCESS" if calls["n"] == 2 else "IN_PROGRESS"
            return mappers.to_get_run_response("r", SimpleNamespace(
                status=status, output_type=None, output=None, metrics=None, message=None), DeidentifySourceType)

        sleeps = []
        run = polling.poll_run("r", PollOptions(), fetcher, sleeper=sleeps.append)

        self.assertEqual(calls["n"], 2)
        self.assertEqual(sleeps, [1])
        self.assertEqual(run.status, DetectRunStatus.SUCCESS)

    def test_poll_run_null_status_is_terminal_unknown(self):
        def fetcher(_run_id):
            return None

        sleeps = []
        run = polling.poll_run("r", PollOptions(), fetcher, sleeper=sleeps.append)

        self.assertEqual(sleeps, [])
        self.assertEqual(run.status, DetectRunStatus.UNKNOWN)

    def test_file_output_writer_names(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        outputs = [
            mappers.FileOutput(processed_file=base64.b64encode(b"a").decode(), processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF),
            mappers.FileOutput(processed_file=base64.b64encode(b"b").decode(), processed_file_type="ENTITIES", processed_file_extension=None),
        ]
        written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "invoice.pdf", tmp)
        names = sorted(os.path.basename(path) for path in written)
        self.assertEqual(names, ["processed-entities-invoice.json", "processed-invoice.pdf"])

    def test_file_output_writer_ignores_file_type_with_path_segments(self):
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        tmp = os.path.join(parent, "out")
        encoded = base64.b64encode(b"x").decode()
        outputs = [
            mappers.FileOutput(processed_file=encoded, processed_file_type="ENTITIES/../../escape", processed_file_extension=None),
            mappers.FileOutput(processed_file=encoded, processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF),
            mappers.FileOutput(processed_file=encoded, processed_file_type="../../escape", processed_file_extension=DeidentifyFileDataFormat.PDF),
        ]
        written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "invoice.pdf", tmp)
        for path in written:
            self.assertEqual(os.path.dirname(os.path.realpath(path)), os.path.realpath(tmp))
        self.assertEqual(sorted(os.listdir(parent)), ["out"])
        self.assertEqual(
            sorted(os.path.basename(path) for path in written),
            ["processed-invoice.2.pdf", "processed-invoice.bin", "processed-invoice.pdf"],
        )

    @unittest.skipUnless(hasattr(os, "symlink") and writer._DIR_FD_SUPPORTED, "needs symlinks and dir_fd")
    def test_file_output_writer_ignores_directory_swapped_after_open(self):
        parent = tempfile.mkdtemp()
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        out = os.path.join(parent, "out")
        os.mkdir(out)
        encoded = base64.b64encode(b"x").decode()
        outputs = [
            mappers.FileOutput(processed_file=encoded, processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF),
        ]
        real_is_inside = writer._is_inside
        moved = os.path.join(parent, "moved")

        def check_then_swap(root, target):
            result = real_is_inside(root, target)
            if not os.path.islink(out):
                # Right after the first check passes, replace the output directory with a symbolic
                # link to another directory.
                os.rename(out, moved)
                os.symlink(outside, out)
            return result

        with unittest.mock.patch.object(writer, "_is_inside", side_effect=check_then_swap):
            writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", out)

        # The write went to the directory that was checked, through its descriptor, not through the link.
        self.assertEqual(os.listdir(outside), [])
        self.assertEqual(os.listdir(moved), ["processed-a.pdf"])

    def _permission_directory(self, mode):
        if os.name != "posix" or os.geteuid() == 0:
            self.skipTest("needs POSIX permissions and a non-root user")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = os.path.join(tmp, "out")
        os.mkdir(out)
        os.chmod(out, mode)
        self.addCleanup(os.chmod, out, 0o700)
        return out

    def test_file_output_writer_writes_to_a_write_only_directory(self):
        out = self._permission_directory(0o300)
        encoded = base64.b64encode(b"x").decode()
        outputs = [mappers.FileOutput(processed_file=encoded, processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF)]
        # With O_PATH where the platform has it, and with the path-based fallback where it doesn't.
        for flags in (writer._DIR_FLAGS, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)):
            with self.subTest(flags=flags), unittest.mock.patch.object(writer, "_DIR_FLAGS", flags):
                written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", out)
                self.assertEqual(written, [os.path.join(out, "processed-a.pdf")])
                os.chmod(out, 0o700)
                with open(written[0], "rb") as handle:
                    self.assertEqual(handle.read(), b"x")
                os.remove(written[0])
                os.chmod(out, 0o300)

    def test_file_output_writer_with_nothing_to_write_does_not_open_the_directory(self):
        out = self._permission_directory(0o000)
        outputs = [mappers.FileOutput(processed_file=None, processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF)]
        with unittest.mock.patch.object(writer, "_open_directory") as mock_open_directory:
            self.assertEqual(writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", out), [])
        mock_open_directory.assert_not_called()

    def test_file_output_writer_other_directory_open_errors_still_fail(self):
        if not writer._DIR_FD_SUPPORTED:
            self.skipTest("needs dir_fd")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with unittest.mock.patch.object(writer.os, "open", side_effect=FileNotFoundError):
            with self.assertRaises(SkyflowError):
                writer._open_directory(tmp, tmp)

    def test_file_output_writer_rejects_name_with_separator(self):
        self.assertTrue(writer._has_separator("a" + os.sep + "b"))
        self.assertFalse(writer._has_separator("processed-a.pdf"))

    def test_file_output_writer_safe_type_ignores_missing_non_string_and_unsafe_types(self):
        for value in (None, 123, "", "  ", "ENTITIES/../x", "..", "a.b", "a b", "a\\b", "t\u00e9st", "a\x00"):
            with self.subTest(value=value):
                self.assertEqual(writer._safe_type(value), "")

    def test_file_output_writer_safe_type_keeps_letters_digits_underscore_and_dash(self):
        for value, expected in ((" entities ", "entities"), ("NEW_TYPE-2", "NEW_TYPE-2"), ("x", "x")):
            with self.subTest(value=value):
                self.assertEqual(writer._safe_type(value), expected)

    def test_file_output_writer_names_new_types_from_the_api(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        encoded = base64.b64encode(b"x").decode()
        outputs = [
            mappers.FileOutput(processed_file=encoded, processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF),
            # A type the SDK doesn't know yet still names a second output with the same extension.
            mappers.FileOutput(processed_file=encoded, processed_file_type="REDACTED_PREVIEW", processed_file_extension=DeidentifyFileDataFormat.PDF),
            # A new entity type is written as an entities file.
            mappers.FileOutput(processed_file=encoded, processed_file_type="AUDIO_ENTITIES", processed_file_extension=None),
        ]
        written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", tmp)
        self.assertEqual(
            [os.path.basename(path) for path in written],
            ["processed-a.pdf", "processed-a.redacted_preview.pdf", "processed-audio-entities-a.json"],
        )

    def test_file_output_writer_keeps_known_types_case_insensitive(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        encoded = base64.b64encode(b"x").decode()
        outputs = [
            mappers.FileOutput(processed_file=encoded, processed_file_type="object_entities", processed_file_extension=None),
        ]
        written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", tmp)
        self.assertEqual([os.path.basename(path) for path in written], ["processed-object-entities-a.json"])

    @unittest.skipUnless(hasattr(os, "symlink") and hasattr(os, "O_NOFOLLOW"), "needs symlinks")
    def test_file_output_writer_does_not_follow_symlink_at_output_name(self):
        tmp = tempfile.mkdtemp()
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        victim = os.path.join(outside, "victim.pdf")
        with open(victim, "wb") as handle:
            handle.write(b"original")
        os.symlink(victim, os.path.join(tmp, "processed-a.pdf"))
        outputs = [mappers.FileOutput(processed_file=base64.b64encode(b"x").decode(), processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF)]

        logger = unittest.mock.Mock()
        with self.assertRaises(SkyflowError) as context:
            writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", tmp, logger=logger)
        self.assertEqual(
            context.exception.message,
            SkyflowMessages.Error.OUTPUT_PATH_OUTSIDE_DIRECTORY.value.format(os.path.join(tmp, "processed-a.pdf")),
        )
        logger.error.assert_called_once_with(SkyflowMessages.ErrorLogs.OUTPUT_PATH_OUTSIDE_DIRECTORY.value)
        with open(victim, "rb") as handle:
            self.assertEqual(handle.read(), b"original")

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_file_output_writer_writes_through_resolved_directory(self):
        real = tempfile.mkdtemp()
        links = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, real, ignore_errors=True)
        self.addCleanup(shutil.rmtree, links, ignore_errors=True)
        linked_dir = os.path.join(links, "out")
        os.symlink(real, linked_dir)
        outputs = [mappers.FileOutput(processed_file=base64.b64encode(b"x").decode(), processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF)]

        real_open = os.open
        opened = []

        def recording_open(path, *args, **kwargs):
            opened.append((path, "dir_fd" in kwargs))
            return real_open(path, *args, **kwargs)

        with unittest.mock.patch.object(writer.os, "open", side_effect=recording_open):
            written = writer.write_outputs(outputs, DeidentifySourceType.BASE64, "a.pdf", linked_dir)

        resolved = os.path.realpath(real)
        if writer._DIR_FD_SUPPORTED:
            # The resolved directory is opened once, and the file is created relative to it.
            self.assertEqual(opened, [(resolved, False), ("processed-a.pdf", True)])
        else:
            self.assertEqual(opened, [(os.path.join(resolved, "processed-a.pdf"), False)])
        self.assertEqual(written, [os.path.join(linked_dir, "processed-a.pdf")])
        with open(os.path.join(real, "processed-a.pdf"), "rb") as handle:
            self.assertEqual(handle.read(), b"x")

    def test_file_output_writer_skips_presigned(self):
        outputs = [mappers.FileOutput(processed_file="http://x", processed_file_type="REDACTED_FILE", processed_file_extension=DeidentifyFileDataFormat.PDF)]
        self.assertEqual(writer.write_outputs(outputs, DeidentifySourceType.PRESIGNED_URL, "a.pdf", None), [])

    def test_validations(self):
        with self.assertRaises(SkyflowError):
            validations.validate_deidentify_string_request(DeidentifyStringRequest(text="  "))
        with self.assertRaises(SkyflowError):
            validations.validate_deidentify_file_request(DeidentifyFileRequest(data_source=DeidentifySourceType.BASE64, value="x", file_path="y"))
        with self.assertRaises(SkyflowError):
            validations.validate_deidentify_file_request(DeidentifyFileRequest(value="x", data_source=DeidentifySourceType.BASE64, poll_options=None, output_directory="d"))
        with self.assertRaises(SkyflowError):
            validations.validate_deidentify_file_request(DeidentifyFileRequest(value="x", data_source=DeidentifySourceType.BASE64, poll_options=PollOptions(wait_time=301)))
        with self.assertRaises(SkyflowError):
            validations.validate_reidentify_file_request(ReidentifyFileRequest(value="x"))
        with self.assertRaises(SkyflowError):
            validations.validate_get_run_request(GetRunRequest(run_id=" "))
        validations.validate_deidentify_file_request(DeidentifyFileRequest(data_source=DeidentifySourceType.BASE64, value="x"))

    def test_deidentify_file_source_rules(self):
        with self.assertRaises(SkyflowError) as missing:
            validations.validate_deidentify_file_request(DeidentifyFileRequest())
        self.assertEqual(missing.exception.message, SkyflowMessages.Error.MISSING_FILE_SOURCE_IN_DEIDENTIFY_FILE.value)

        with self.assertRaises(SkyflowError) as multiple:
            validations.validate_deidentify_file_request(DeidentifyFileRequest(file=SimpleNamespace(read=lambda: b""), file_path="y"))
        self.assertEqual(multiple.exception.message, SkyflowMessages.Error.MULTIPLE_FILE_SOURCES_IN_DEIDENTIFY_FILE.value)

        with self.assertRaises(SkyflowError) as no_data_source:
            validations.validate_deidentify_file_request(DeidentifyFileRequest(value="x"))
        self.assertEqual(no_data_source.exception.message, SkyflowMessages.Error.INVALID_DATA_SOURCE_IN_DEIDENTIFY_FILE.value)

    def test_file_data_format_is_case_insensitive(self):
        self.assertEqual(mappers._deidentify_file_data_format("PDF"), DeidentifyFileDataFormat.PDF)
        self.assertEqual(mappers._deidentify_file_data_format("pdf"), DeidentifyFileDataFormat.PDF)
        self.assertIsNone(mappers._deidentify_file_data_format("bogus"))
        self.assertIsNone(mappers._deidentify_file_data_format(None))

    def test_reidentify_file_data_format_narrower_set(self):
        self.assertEqual(mappers._reidentify_file_data_format("TXT"), ReidentifyFileDataFormat.TXT)
        self.assertEqual(mappers._reidentify_file_data_format("txt"), ReidentifyFileDataFormat.TXT)
        self.assertIsNone(mappers._reidentify_file_data_format("pdf"))
        self.assertIsNone(mappers._reidentify_file_data_format(None))

    def test_entity_prefix_fields_serialize(self):
        wire = mappers.to_entity(Entity(
            entity_type=EntityType.NAME,
            deidentification_type=DeidentificationType.VAULT_TOKEN,
            destination="persons.name",
            include_prefix=IncludePrefix.NO,
            prefix_override="NAAM",
        )).dict(by_alias=True, exclude_none=True)
        self.assertEqual(wire["includePrefix"], "NO")
        self.assertEqual(wire["prefixOverride"], "NAAM")

    def test_custom_type_fields_serialize(self):
        wire = mappers.to_custom_type(CustomType(
            label="EMPLOYEE_ID",
            match=["EMP-[0-9]{6}"],
            deidentification_type=DeidentificationType.VAULT_TOKEN,
            destination="persons.product",
            include_prefix=IncludePrefix.YES,
            prefix_override="EMP",
        )).dict(by_alias=True, exclude_none=True)
        self.assertEqual(wire["deidentificationType"], "VAULT_TOKEN")
        self.assertEqual(wire["destination"], "persons.product")
        self.assertEqual(wire["includePrefix"], "YES")
        self.assertEqual(wire["prefixOverride"], "EMP")

    def test_entity_prefix_fields_omitted_when_unset(self):
        wire = mappers.to_entity(Entity(entity_type=EntityType.NAME)).dict(by_alias=True, exclude_none=True)
        self.assertNotIn("includePrefix", wire)
        self.assertNotIn("prefixOverride", wire)


if __name__ == "__main__":
    unittest.main()
