"""`read_ha_token`: a credential FILE in standalone mode, the Supervisor's variable otherwise.

The token is returned to the caller and kept nowhere: not on `Settings`, not in a message.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from haso_house.ports import ConfigSource
from haso_mcp.config import ConfigError, Settings, load_settings, read_ha_token
from haso_mcp.config.loader import MAX_CREDENTIAL_BYTES, SUPERVISOR_CREDENTIAL_VARIABLE

TOKEN = "zx-marker-elm-long-lived-test-token"
SUPERVISOR_TOKEN = "zx-marker-elm-supervisor-test-token"

NOT_ONE_TOKEN = {
    "two-lines": f"{TOKEN}\n{TOKEN}\n",
    "two-words": f"token {TOKEN}",
    "a-header-smuggled-in": f"{TOKEN}\r\nX-Injected: 1",
    "a-tab-inside": f"{TOKEN}\t{TOKEN}",
    "a-control-character": f"{TOKEN}\x00",
    "an-escape-sequence": f"{TOKEN}\x1b[2J",
    "a-no-break-space-inside": f"{TOKEN}\N{NO-BREAK SPACE}{TOKEN}",
    "undecodable": f"{TOKEN}\N{REPLACEMENT CHARACTER}",
}
"""Content that is something other than one credential, whichever source it comes from."""


def _standalone(token_file: Path) -> Settings:
    return Settings(
        mode="standalone",
        ha_url="ws://homeassistant.local:8123/api/websocket",
        ha_token_file=token_file,
        policy_file=Path("/etc/haso-mcp/policy.yaml"),
        clients_file=Path("/etc/haso-mcp/clients.yaml"),
        data_dir=Path("/var/lib/haso-mcp"),
    )


def _supervisor(**extra: object) -> Settings:
    return Settings.model_validate(
        {
            "mode": "supervisor",
            "policy_file": "/config/haso-mcp/policy.yaml",
            "clients_file": "/config/haso-mcp/clients.yaml",
            "data_dir": "/data",
            **extra,
        }
    )


def _credential(folder: Path, content: bytes, mode: int = 0o600) -> Path:
    path = folder / "ha_token"
    path.write_bytes(content)
    path.chmod(mode)
    return path


def _refused(settings: Settings, environ: dict[str, str]) -> ConfigError:
    with pytest.raises(ConfigError) as refused:
        read_ha_token(settings, environ)
    return refused.value


def test_standalone_reads_the_token_from_the_file_and_trims_the_newline(tmp_path: Path) -> None:
    settings = _standalone(_credential(tmp_path, f"{TOKEN}\n".encode()))

    assert read_ha_token(settings, {}) == TOKEN


def test_standalone_never_takes_the_token_from_the_environment(tmp_path: Path) -> None:
    settings = _standalone(_credential(tmp_path, TOKEN.encode()))
    environ = {SUPERVISOR_CREDENTIAL_VARIABLE: SUPERVISOR_TOKEN, "HASO_MCP_HA_TOKEN": "nor-this"}

    assert read_ha_token(settings, environ) == TOKEN


def test_the_token_is_kept_out_of_the_settings_however_they_are_shown(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    token_file = _credential(tmp_path, TOKEN.encode())
    path.write_text(
        "mode: standalone\nha_url: ws://homeassistant.local:8123/api/websocket\n"
        f"ha_token_file: {token_file}\npolicy_file: /etc/haso-mcp/policy.yaml\n"
        "clients_file: /etc/haso-mcp/clients.yaml\ndata_dir: /var/lib/haso-mcp\n",
        encoding="utf-8",
    )
    settings = load_settings(path, {})

    assert read_ha_token(settings, {}) == TOKEN
    shown = (repr(settings), str(settings), settings.model_dump_json(), repr(settings.model_dump()))
    assert all(TOKEN not in text for text in shown)


def test_a_credential_file_that_is_not_there_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "ha_token"

    error = _refused(_standalone(path), {})

    assert error.source is ConfigSource.CREDENTIAL_FILE
    assert error.error_type == "FileNotFoundError"
    assert str(error) == f"credential file {path}: cannot be read (FileNotFoundError)"


@pytest.mark.parametrize(
    "content",
    [b"", b"  \n\n", TOKEN.encode() + b"\xff\xfe", *(c.encode() for c in NOT_ONE_TOKEN.values())],
    ids=["empty", "blank", "not-utf8", *NOT_ONE_TOKEN],
)
def test_a_file_that_does_not_hold_exactly_one_token_is_refused_without_quoting_it(
    tmp_path: Path, content: bytes
) -> None:
    path = _credential(tmp_path, content)

    error = _refused(_standalone(path), {})

    assert error.source is ConfigSource.CREDENTIAL_FILE
    assert str(error) == f"credential file {path}: must hold exactly one token, and nothing else"
    assert TOKEN not in str(error)
    assert error.__cause__ is None


def test_a_token_file_every_user_of_the_machine_can_open_is_refused(tmp_path: Path) -> None:
    error = _refused(_standalone(_credential(tmp_path, TOKEN.encode(), 0o644)), {})

    assert error.source is ConfigSource.CREDENTIAL_FILE
    assert "chmod 600" in str(error) and TOKEN not in str(error)
    # Group access stays: systemd grants a credential through an ACL, which reads as 0440.
    assert read_ha_token(_standalone(_credential(tmp_path, TOKEN.encode(), 0o440)), {}) == TOKEN


def test_a_file_too_large_to_be_a_token_is_refused_unread(tmp_path: Path) -> None:
    path = _credential(tmp_path, TOKEN.encode() * 200)

    error = _refused(_standalone(path), {})

    assert error.source is ConfigSource.CREDENTIAL_FILE
    assert f"larger than {MAX_CREDENTIAL_BYTES} bytes" in str(error)
    assert TOKEN not in str(error)


def test_the_largest_credential_that_fits_is_accepted(tmp_path: Path) -> None:
    token = "t" * MAX_CREDENTIAL_BYTES

    assert read_ha_token(_standalone(_credential(tmp_path, token.encode())), {}) == token


def test_settings_that_skipped_validation_still_yield_no_token() -> None:
    unvalidated = Settings.model_construct(mode="standalone", ha_token_file=None)

    error = _refused(unvalidated, {SUPERVISOR_CREDENTIAL_VARIABLE: SUPERVISOR_TOKEN})

    assert error.source is ConfigSource.CREDENTIAL_FILE
    assert str(error) == "credential file: ha_token_file is not set"


def test_supervisor_takes_the_token_from_the_environment() -> None:
    environ = {SUPERVISOR_CREDENTIAL_VARIABLE: f" {SUPERVISOR_TOKEN}\n"}

    assert SUPERVISOR_CREDENTIAL_VARIABLE == "SUPERVISOR_TOKEN"
    assert read_ha_token(_supervisor(), environ) == SUPERVISOR_TOKEN


def test_supervisor_ignores_a_configured_url_and_never_opens_a_credential_file(
    tmp_path: Path,
) -> None:
    settings = _supervisor(
        ha_url="ws://homeassistant.local:8123/api/websocket",
        ha_token_file=str(_credential(tmp_path, TOKEN.encode())),
    )

    assert settings.ha_url is None
    assert settings.ha_token_file is None
    assert read_ha_token(settings, {SUPERVISOR_CREDENTIAL_VARIABLE: SUPERVISOR_TOKEN}) == (
        SUPERVISOR_TOKEN
    )


RAW_BYTE_IN_THE_ENVIRONMENT = f"{TOKEN}\udcff"
"""How `os.environ` hands over a byte that is not UTF-8: as a lone surrogate."""


@pytest.mark.parametrize(
    "value",
    [*NOT_ONE_TOKEN.values(), RAW_BYTE_IN_THE_ENVIRONMENT],
    ids=[*NOT_ONE_TOKEN, "a-raw-byte"],
)
def test_the_supervisors_variable_is_held_to_the_same_one_token_rule_as_the_file(
    value: str,
) -> None:
    error = _refused(_supervisor(), {SUPERVISOR_CREDENTIAL_VARIABLE: value})

    assert error.source is ConfigSource.ENVIRONMENT
    assert (
        str(error) == "environment SUPERVISOR_TOKEN: must hold exactly one token, and nothing else"
    )
    assert TOKEN not in repr(error)
    assert error.__cause__ is None


def test_a_supervisor_variable_too_large_to_be_a_token_is_refused() -> None:
    largest = "t" * MAX_CREDENTIAL_BYTES

    assert read_ha_token(_supervisor(), {SUPERVISOR_CREDENTIAL_VARIABLE: largest}) == largest
    error = _refused(_supervisor(), {SUPERVISOR_CREDENTIAL_VARIABLE: largest + "t"})
    assert error.source is ConfigSource.ENVIRONMENT
    assert "must hold exactly one token" in str(error)


@pytest.mark.parametrize("environ", [{}, {"SUPERVISOR_TOKEN": ""}, {"SUPERVISOR_TOKEN": "  "}])
def test_supervisor_without_its_variable_names_the_environment(environ: dict[str, str]) -> None:
    error = _refused(_supervisor(), environ)

    assert error.source is ConfigSource.ENVIRONMENT
    assert error.error_type == "ConfigError"
    assert str(error).startswith("environment SUPERVISOR_TOKEN: not set")
