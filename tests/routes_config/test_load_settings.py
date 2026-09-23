"""`load_settings`: the file, the environment over it, and a `ConfigError` that names the source."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from haso_house.ports import ConfigSource, LogEvent, LogLevel
from haso_house.testing import RecordingTelemetry
from haso_mcp.config import ConfigError, load_settings, report_config_error

MARKER = "zx-marker-pasted-by-mistake"

ELM: dict[str, object] = {
    "mode": "standalone",
    "ha_url": "wss://homeassistant.local/api/websocket",
    "ha_token_file": "/run/credentials/haso-mcp.service/ha_token",
    "policy_file": "/etc/haso-mcp/policy.yaml",
    "clients_file": "/etc/haso-mcp/clients.yaml",
    "data_dir": "/var/lib/haso-mcp",
}
ELM_ENVIRONMENT = {f"HASO_MCP_{key.upper()}": str(value) for key, value in ELM.items()}


def _settings_file(folder: Path, **changes: object) -> Path:
    path = folder / "settings.yaml"
    path.write_text(yaml.safe_dump({**ELM, **changes}), encoding="utf-8")
    return path


def _refused(path: Path | None, environ: dict[str, str]) -> ConfigError:
    with pytest.raises(ConfigError) as refused:
        load_settings(path, environ)
    return refused.value


def test_the_settings_file_alone_configures_the_server(tmp_path: Path) -> None:
    settings = load_settings(_settings_file(tmp_path, bind_port=8800, log_level="debug"), {})

    assert settings.mode == "standalone"
    assert settings.bind_port == 8800
    assert settings.log_level is LogLevel.DEBUG
    assert settings.policy_file == Path("/etc/haso-mcp/policy.yaml")


def test_the_environment_alone_configures_the_server() -> None:
    settings = load_settings(None, {**ELM_ENVIRONMENT, "HASO_MCP_LOG_LEVEL": "debug"})

    assert settings.ha_url == ELM["ha_url"]
    assert settings.data_dir == Path("/var/lib/haso-mcp")
    assert settings.log_level is LogLevel.DEBUG


def test_the_environment_overrides_the_file(tmp_path: Path) -> None:
    path = _settings_file(tmp_path, bind_port=8800, audit_keep_files=2)
    environ = {
        "HASO_MCP_BIND_PORT": "8900",
        "HASO_MCP_ALLOWED_HOSTS": "127.0.0.1:*,elm-cottage.example:*",
    }

    settings = load_settings(path, environ)

    assert settings.bind_port == 8900
    assert settings.allowed_hosts == ("127.0.0.1:*", "elm-cottage.example:*")
    assert settings.audit_keep_files == 2


def test_an_empty_variable_counts_as_unset(tmp_path: Path) -> None:
    path = _settings_file(tmp_path, bind_port=8800)

    settings = load_settings(path, {"HASO_MCP_BIND_PORT": "", "HASO_MCP_OTLP_ENDPOINT": "  "})

    assert settings.bind_port == 8800
    assert settings.otlp_endpoint is None


def test_only_the_environment_it_is_handed_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HASO_MCP_BIND_PORT", "9999")

    assert load_settings(_settings_file(tmp_path), {}).bind_port == 8765


def test_variables_without_the_prefix_and_unknown_ones_configure_nothing(tmp_path: Path) -> None:
    environ = {"BIND_PORT": "9999", "HASO_MCP_WORKERS": "4", "haso_mcp_bind_port": "9999"}

    settings = load_settings(_settings_file(tmp_path), environ)

    assert settings.bind_port == 8765
    assert not hasattr(settings, "workers")


def test_an_empty_file_leaves_everything_to_the_environment(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("# nothing here yet\n", encoding="utf-8")

    assert load_settings(path, ELM_ENVIRONMENT).mode == "standalone"


def _elm_without(*keys: str, **changes: object) -> dict[str, object]:
    return {key: value for key, value in (ELM | changes).items() if key not in keys}


def _environment_without(variable: str) -> dict[str, str]:
    return {name: value for name, value in ELM_ENVIRONMENT.items() if name != variable}


FILE, ENVIRONMENT = ConfigSource.SETTINGS_FILE, ConfigSource.ENVIRONMENT
NOT_A_MODE = "Input should be 'standalone' or 'supervisor'"


@pytest.mark.parametrize(
    ("document", "environ", "source", "told"),
    [
        (ELM | {"mode": "cluster"}, {}, FILE, f"settings file PATH: mode: {NOT_A_MODE}"),
        (
            ELM,
            {"HASO_MCP_MODE": "cluster"},
            ENVIRONMENT,
            f"environment HASO_MCP_MODE: {NOT_A_MODE}",
        ),
        (_elm_without("ha_url"), {}, FILE, "settings file PATH: standalone mode needs ha_url"),
        (
            _elm_without("ha_token_file"),
            {},
            FILE,
            "settings file PATH: standalone mode needs ha_token_file",
        ),
        (
            None,
            _environment_without("HASO_MCP_HA_URL"),
            ENVIRONMENT,
            "environment HASO_MCP_MODE: standalone mode needs ha_url",
        ),
        (
            # A complete supervisor file. The variable is what made it incomplete.
            _elm_without("ha_url", "ha_token_file", mode="supervisor"),
            {"HASO_MCP_MODE": "standalone"},
            ENVIRONMENT,
            "environment HASO_MCP_MODE: standalone mode needs ha_token_file and ha_url",
        ),
        (
            # The FILE chose standalone, so it is at fault even when a variable fills one gap.
            _elm_without("ha_url", "ha_token_file"),
            {"HASO_MCP_HA_TOKEN_FILE": str(ELM["ha_token_file"])},
            FILE,
            "settings file PATH: standalone mode needs ha_url",
        ),
        (
            None,
            _environment_without("HASO_MCP_DATA_DIR"),
            ENVIRONMENT,
            "environment HASO_MCP_DATA_DIR: Field required",
        ),
    ],
    ids=[
        "unknown-mode-in-the-file",
        "unknown-mode-in-a-variable",
        "file-lacks-the-url",
        "file-lacks-the-credential-file",
        "no-file-and-no-url",
        "a-variable-chose-the-mode",
        "the-file-chose-the-mode",
        "no-file-and-a-key-missing",
    ],
)
def test_a_refusal_names_the_source_that_supplied_the_key_or_chose_the_mode(
    tmp_path: Path,
    document: dict[str, object] | None,
    environ: dict[str, str],
    source: ConfigSource,
    told: str,
) -> None:
    path = None
    if document is not None:
        path = tmp_path / "settings.yaml"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")

    error = _refused(path, environ)

    assert error.source is source
    assert error.error_type == "ValidationError"
    assert str(error) == told.replace("PATH", str(path))


@pytest.mark.parametrize("key", ["Bind_Port", "_env_file"])
def test_a_key_in_another_case_or_behind_an_underscore_is_an_unknown_key(
    tmp_path: Path, key: str
) -> None:
    # Only the documented spelling names a setting. A looser reading took `Bind_Port` for
    # `bind_port`, and opened the file that `_env_file` named.
    error = _refused(_settings_file(tmp_path, **{key: MARKER}), {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert f"{key}: Extra inputs are not permitted" in str(error)
    assert MARKER not in str(error)


def test_a_bind_that_is_not_loopback_is_refused_whichever_source_asks(tmp_path: Path) -> None:
    from_file = _refused(_settings_file(tmp_path, bind_host="203.0.113.5"), {})
    from_environment = _refused(_settings_file(tmp_path), {"HASO_MCP_BIND_HOST": "203.0.113.5"})

    assert from_file.source is ConfigSource.SETTINGS_FILE
    assert "bind_host: by design, only a literal loopback address" in str(from_file)
    assert from_environment.source is ConfigSource.ENVIRONMENT
    assert str(from_environment).startswith("environment HASO_MCP_BIND_HOST: by design, only")


def test_every_problem_is_listed_and_the_first_one_names_the_source(tmp_path: Path) -> None:
    path = _settings_file(tmp_path, mode="cluster")

    error = _refused(path, {"HASO_MCP_BIND_PORT": "eighty"})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert f"settings file {path}: mode:" in str(error)
    assert "; environment HASO_MCP_BIND_PORT: Input should be a valid integer" in str(error)


@pytest.mark.parametrize(
    ("name", "error_type"),
    [("missing.yaml", "FileNotFoundError"), (".", "IsADirectoryError")],
    ids=["not-there", "a-folder"],
)
def test_a_settings_path_that_cannot_be_opened_is_a_config_error_naming_the_path(
    tmp_path: Path, name: str, error_type: str
) -> None:
    path = tmp_path / name

    error = _refused(path, ELM_ENVIRONMENT)  # a complete environment does not make up for it

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == error_type
    assert str(error) == f"settings file {path}: cannot be read ({error_type})"


def test_broken_yaml_names_the_line_and_quotes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(f"mode: standalone\nha_token: [{MARKER}\n", encoding="utf-8")

    error = _refused(path, {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type.endswith("Error")
    assert "is not valid YAML, or a key is written twice at line" in str(error)
    assert MARKER not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize(
    ("content", "error_type"),
    [
        (f"mode: standalone\notlp_endpoint: 2026-13-45  # {MARKER}\n".encode(), "ValueError"),
        (f"mode: standalone\nbind_port: {'9' * 5000}  # {MARKER}\n".encode(), "ValueError"),
        (f"{'[' * sys.getrecursionlimit()}{MARKER}".encode(), "RecursionError"),
        (b"mode: \xff\xfe\x00standalone  # " + MARKER.encode(), "ReaderError"),
    ],
    ids=["looks-like-a-date", "five-thousand-digits", "nested-too-deep", "not-text"],
)
def test_a_file_pyyaml_gives_up_on_without_a_line_number_is_a_config_error_too(
    tmp_path: Path, content: bytes, error_type: str
) -> None:
    # The first three PyYAML raises from its constructors, and none is a `yaml.YAMLError`. It
    # takes two frames a level, so as many levels as the interpreter has frames are too deep.
    path = tmp_path / "settings.yaml"
    path.write_bytes(content)

    error = _refused(path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == error_type
    told = f"settings file {path}: is not valid YAML, or a key is written twice ({error_type})"
    assert str(error) == told
    assert error.__cause__ is None
    assert error.__context__ is None


def test_a_setting_written_twice_is_refused_instead_of_the_last_one_winning(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("mode: standalone\nbind_port: 8765\nbind_port: 9999\n", encoding="utf-8")

    error = _refused(path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert "a key is written twice at line 1" in str(error)


@pytest.mark.parametrize("content", ["- standalone\n- supervisor\n", "standalone\n", "1: 2\n"])
def test_a_file_that_is_not_a_mapping_of_names_is_refused(tmp_path: Path, content: str) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(content, encoding="utf-8")

    error = _refused(path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert str(error) == f"settings file {path}: must hold a mapping of setting names"


def test_no_message_repeats_a_configured_value(tmp_path: Path) -> None:
    path = _settings_file(
        tmp_path,
        mode=MARKER,
        ha_url=f"http://{MARKER}",
        ha_token=MARKER,
        bind_host=MARKER,
        bind_port=MARKER,
        log_level=MARKER,
        policy_file=[MARKER],
    )
    environ = {"HASO_MCP_AUDIT_MAX_MB": MARKER, "HASO_MCP_LOG_FORMAT": MARKER}

    error = _refused(path, environ)

    for named in ("mode", "ha_url", "ha_token", "bind_host", "bind_port", "log_level"):
        assert f" {named}: " in str(error)
    assert "HASO_MCP_AUDIT_MAX_MB: " in str(error)
    assert "HASO_MCP_LOG_FORMAT: " in str(error)
    assert MARKER not in str(error)
    assert MARKER not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


def test_a_config_error_is_reported_as_config_invalid(tmp_path: Path) -> None:
    telemetry = RecordingTelemetry()
    error = _refused(_settings_file(tmp_path), {"HASO_MCP_BIND_HOST": "203.0.113.5"})

    report_config_error(error, telemetry)

    (line,) = telemetry.events_named(LogEvent.CONFIG_INVALID)
    assert line.level is LogLevel.ERROR
    assert line.fields == {"source": ConfigSource.ENVIRONMENT, "error_type": "ValidationError"}
