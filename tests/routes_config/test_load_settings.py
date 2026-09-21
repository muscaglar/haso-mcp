"""`load_settings`: the file, the environment over it, and a `ConfigError` that names the source."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import ConfigSource
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.config.loader import ConfigError, load_settings, report_config_error

MARKER = "zx-marker-pasted-by-mistake"

ELM: dict[str, object] = {
    "mode": "standalone",
    "ha_url": "ws://homeassistant.local:8123/api/websocket",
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
    settings = load_settings(None, {**ELM_ENVIRONMENT, "HASO_MCP_LOG_CONTENT": "true"})

    assert settings.ha_url == ELM["ha_url"]
    assert settings.data_dir == Path("/var/lib/haso-mcp")
    assert settings.log_content is True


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


def test_an_unknown_mode_in_the_file_is_blamed_on_the_file(tmp_path: Path) -> None:
    path = _settings_file(tmp_path, mode="cluster")

    error = _refused(path, {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == "ValidationError"
    assert str(error) == (
        f"settings file {path}: mode: Input should be 'standalone' or 'supervisor'"
    )


def test_an_unknown_mode_in_the_environment_is_blamed_on_the_environment(tmp_path: Path) -> None:
    error = _refused(_settings_file(tmp_path), {"HASO_MCP_MODE": "cluster"})

    assert error.source is ConfigSource.ENVIRONMENT
    assert str(error) == "environment HASO_MCP_MODE: Input should be 'standalone' or 'supervisor'"


@pytest.mark.parametrize("missing", ["ha_url", "ha_token_file"])
def test_standalone_without_its_url_or_credential_file_names_the_file(
    tmp_path: Path, missing: str
) -> None:
    path = tmp_path / "settings.yaml"
    document = {key: value for key, value in ELM.items() if key != missing}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    error = _refused(path, {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert str(error) == f"settings file {path}: standalone mode needs {missing}"


def test_standalone_without_its_url_names_the_environment_when_there_is_no_file() -> None:
    environ = {key: value for key, value in ELM_ENVIRONMENT.items() if key != "HASO_MCP_HA_URL"}

    error = _refused(None, environ)

    assert error.source is ConfigSource.ENVIRONMENT
    assert str(error) == "environment HASO_MCP_MODE: standalone mode needs ha_url"


def test_what_a_mode_lacks_is_blamed_on_the_source_that_chose_the_mode(tmp_path: Path) -> None:
    # The file is a complete supervisor file. The variable is what made it incomplete.
    path = tmp_path / "settings.yaml"
    supervisor = {k: v for k, v in ELM.items() if k not in {"ha_url", "ha_token_file"}}
    path.write_text(yaml.safe_dump({**supervisor, "mode": "supervisor"}), encoding="utf-8")

    error = _refused(path, {"HASO_MCP_MODE": "standalone"})

    assert error.source is ConfigSource.ENVIRONMENT
    assert str(error) == (
        "environment HASO_MCP_MODE: standalone mode needs ha_token_file and ha_url"
    )


def test_a_file_that_chose_standalone_is_at_fault_even_when_a_variable_fills_one_gap(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.yaml"
    document = {k: v for k, v in ELM.items() if k not in {"ha_url", "ha_token_file"}}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    error = _refused(path, {"HASO_MCP_HA_TOKEN_FILE": str(ELM["ha_token_file"])})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert str(error) == f"settings file {path}: standalone mode needs ha_url"


def test_a_missing_key_with_no_file_names_the_variable_that_would_supply_it() -> None:
    environ = {key: value for key, value in ELM_ENVIRONMENT.items() if key != "HASO_MCP_DATA_DIR"}

    error = _refused(None, environ)

    assert error.source is ConfigSource.ENVIRONMENT
    assert str(error) == "environment HASO_MCP_DATA_DIR: Field required"


def test_a_bind_that_is_not_loopback_is_refused_whichever_source_asks(tmp_path: Path) -> None:
    from_file = _refused(_settings_file(tmp_path, bind_host="203.0.113.5"), {})
    from_environment = _refused(_settings_file(tmp_path), {"HASO_MCP_BIND_HOST": "203.0.113.5"})

    assert from_file.source is ConfigSource.SETTINGS_FILE
    assert "bind_host: v0.1 binds to a literal loopback address only" in str(from_file)
    assert from_environment.source is ConfigSource.ENVIRONMENT
    assert str(from_environment).startswith("environment HASO_MCP_BIND_HOST: v0.1 binds to")


def test_a_reload_interval_that_never_comes_round_is_refused_from_either_source(
    tmp_path: Path,
) -> None:
    from_file = _refused(_settings_file(tmp_path, clients_reload_s=float("inf")), {})
    from_environment = _refused(_settings_file(tmp_path), {"HASO_MCP_CLIENTS_RELOAD_S": "inf"})

    assert from_file.source is ConfigSource.SETTINGS_FILE
    assert " clients_reload_s: " in str(from_file)
    assert from_environment.source is ConfigSource.ENVIRONMENT
    assert str(from_environment).startswith("environment HASO_MCP_CLIENTS_RELOAD_S: ")


def test_a_workers_key_is_refused(tmp_path: Path) -> None:
    error = _refused(_settings_file(tmp_path, workers=4), {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert "workers: Extra inputs are not permitted" in str(error)


def test_every_problem_is_listed_and_the_first_one_names_the_source(tmp_path: Path) -> None:
    path = _settings_file(tmp_path, mode="cluster")

    error = _refused(path, {"HASO_MCP_BIND_PORT": "eighty"})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert f"settings file {path}: mode:" in str(error)
    assert "; environment HASO_MCP_BIND_PORT: Input should be a valid integer" in str(error)


def test_a_file_that_is_not_there_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "missing.yaml"

    error = _refused(path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == "FileNotFoundError"
    assert str(error) == f"settings file {path}: cannot be read (FileNotFoundError)"
    assert isinstance(error.__cause__, FileNotFoundError)


def test_a_folder_is_not_a_settings_file(tmp_path: Path) -> None:
    error = _refused(tmp_path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == "IsADirectoryError"


def test_broken_yaml_names_the_line_and_quotes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(f"mode: standalone\nha_token: [{MARKER}\n", encoding="utf-8")

    error = _refused(path, {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type.endswith("Error")
    assert "is not valid YAML at line" in str(error)
    assert MARKER not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize(
    ("content", "error_type"),
    [
        (f"mode: standalone\notlp_endpoint: 2026-13-45  # {MARKER}\n", "ValueError"),
        (f"mode: standalone\nbind_port: {'9' * 5000}  # {MARKER}\n", "ValueError"),
        (f"{'[' * 5000}{MARKER}", "RecursionError"),
    ],
    ids=["looks-like-a-date", "five-thousand-digits", "nested-too-deep"],
)
def test_yaml_that_parses_but_cannot_be_built_is_a_config_error_too(
    tmp_path: Path, content: str, error_type: str
) -> None:
    # PyYAML raises these from its constructors, and none of them is a `yaml.YAMLError`.
    path = tmp_path / "settings.yaml"
    path.write_text(content, encoding="utf-8")

    error = _refused(path, ELM_ENVIRONMENT)

    assert error.source is ConfigSource.SETTINGS_FILE
    assert error.error_type == error_type
    assert str(error) == f"settings file {path}: is not valid YAML ({error_type})"
    assert error.__cause__ is None
    assert error.__context__ is None


def test_a_file_that_is_not_text_is_not_valid_yaml(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_bytes(b"mode: \xff\xfe\x00standalone")

    error = _refused(path, {})

    assert error.source is ConfigSource.SETTINGS_FILE
    assert "is not valid YAML" in str(error)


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


def test_a_config_error_defaults_to_its_own_name_as_error_type() -> None:
    error = ConfigError(ConfigSource.POLICY_FILE, "policy file: no such routine")

    assert error.source is ConfigSource.POLICY_FILE
    assert error.error_type == "ConfigError"
    assert str(error) == "policy file: no such routine"
