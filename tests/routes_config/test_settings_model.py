"""`Settings`: the documented keys and defaults, and the rules both deployment modes must meet."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from haso_house.ports import LogLevel
from haso_mcp.config import Settings
from haso_mcp.config.models import (
    ENV_PREFIX,
    MAX_AUDIT_KEEP_FILES,
    MAX_AUDIT_MB,
    MAX_BODY_BYTES_LIMIT,
    MAX_CLIENTS_RELOAD_S,
)

CONTRACTS = Path(__file__).resolve().parents[2] / "docs" / "CONTRACTS.md"
MARKER = "zx-marker-pasted-by-mistake"

SUPERVISOR: dict[str, Any] = {
    "mode": "supervisor",
    "policy_file": "/etc/haso-mcp/policy.yaml",
    "clients_file": "/etc/haso-mcp/clients.yaml",
    "data_dir": "/var/lib/haso-mcp",
}
STANDALONE: dict[str, Any] = {
    **SUPERVISOR,
    "mode": "standalone",
    "ha_url": "wss://homeassistant.local/api/websocket",
    "ha_token_file": "/run/credentials/haso-mcp.service/ha_token",
}


def _documented_keys() -> set[str]:
    section = CONTRACTS.read_text(encoding="utf-8").split("## 10. Server settings")[1]
    table = section.split("\n## ")[0]
    rows = [line for line in table.splitlines() if line.startswith("| `")]
    return {key for row in rows for key in re.findall(r"`([a-z_]+)`", row.split("|")[1])}


def _supervisor(**changes: Any) -> Settings:
    return Settings.model_validate({**SUPERVISOR, **changes})


def _standalone(**changes: Any) -> Settings:
    return Settings.model_validate({**STANDALONE, **changes})


def _refusal(**changes: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _standalone(**changes)
    findings = refused.value.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(
        f"{'.'.join(str(part) for part in finding['loc'])}: {finding['msg']}"
        for finding in findings
    )


def test_the_settings_are_exactly_the_keys_the_contract_documents() -> None:
    assert set(Settings.model_fields) == _documented_keys()
    assert {"audit_max_mb", "audit_keep_files", "clients_reload_s"} <= set(Settings.model_fields)
    assert ENV_PREFIX == "HASO_MCP_"


def test_the_defaults_are_the_documented_ones() -> None:
    settings = _supervisor()

    assert (settings.bind_host, settings.bind_port) == ("127.0.0.1", 8765)
    assert settings.allowed_hosts == ("127.0.0.1:*", "localhost:*")
    assert settings.max_body_bytes == 65536
    assert (settings.audit_max_mb, settings.audit_keep_files) == (50, 5)
    assert settings.clients_reload_s == 5
    assert (settings.persona_file, settings.quirks_file) == (None, None)
    assert (settings.log_format, settings.log_level) == ("json", LogLevel.INFO)
    assert settings.otlp_endpoint is None


def test_there_is_no_workers_setting_and_asking_for_one_is_refused() -> None:
    assert "workers" not in Settings.model_fields
    assert "workers: Extra inputs are not permitted" in _refusal(workers=4)


def test_settings_cannot_be_changed_after_validation() -> None:
    settings = _supervisor()

    with pytest.raises(ValidationError):
        settings.bind_host = "::1"  # pyright: ignore[reportAttributeAccessIssue]  # frozen on purpose


def test_direct_construction_never_reads_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HASO_MCP_BIND_PORT", "9999")
    monkeypatch.setenv("HASO_MCP_MODE", "standalone")

    settings = Settings(
        mode="supervisor",
        policy_file=Path("/etc/haso-mcp/policy.yaml"),
        clients_file=Path("/etc/haso-mcp/clients.yaml"),
        data_dir=Path("/var/lib/haso-mcp"),
    )

    assert settings.bind_port == 8765
    assert settings.mode == "supervisor"


@pytest.mark.parametrize("mode", ["cluster", "Standalone", "", None])
def test_an_unknown_mode_is_refused(mode: object) -> None:
    assert "mode: Input should be 'standalone' or 'supervisor'" in _refusal(mode=mode)


def test_a_mode_is_required() -> None:
    with pytest.raises(ValidationError, match="mode"):
        Settings.model_validate({k: value for k, value in SUPERVISOR.items() if k != "mode"})


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.53"])
def test_a_literal_loopback_address_may_be_bound(host: str) -> None:
    assert _supervisor(bind_host=host).bind_host == host


EVERY_INTERFACE = "0.0.0.0"  # noqa: S104  # a bind the settings must REFUSE


@pytest.mark.parametrize(
    "host",
    [EVERY_INTERFACE, "::", "203.0.113.5", "2001:db8::1", "localhost", "elm-cottage.example", ""],
)
def test_any_bind_that_is_not_a_literal_loopback_address_is_refused(host: str) -> None:
    assert "bind_host: Value error, by design, only a literal loopback address" in _refusal(
        bind_host=host
    )


@pytest.mark.parametrize(
    ("missing", "named"),
    [
        (("ha_url",), "needs ha_url"),
        (("ha_token_file",), "needs ha_token_file"),
        (("ha_url", "ha_token_file"), "needs ha_token_file and ha_url"),
    ],
)
def test_standalone_needs_its_url_and_its_credential_file(
    missing: tuple[str, ...], named: str
) -> None:
    given = {key: value for key, value in STANDALONE.items() if key not in missing}

    with pytest.raises(ValidationError, match=f"standalone mode {named}"):
        Settings.model_validate(given)


def test_standalone_keeps_the_url_and_the_path_of_the_credential_file() -> None:
    settings = _standalone()

    assert settings.ha_url == "wss://homeassistant.local/api/websocket"
    assert settings.ha_token_file == Path("/run/credentials/haso-mcp.service/ha_token")


def test_supervisor_ignores_the_url_and_the_credential_file_even_unusable_ones() -> None:
    settings = _standalone(mode="supervisor", ha_url="not a url at all")

    assert settings.ha_url is None
    assert settings.ha_token_file is None


@pytest.mark.parametrize(
    "url",
    [
        "http://homeassistant.local:8123/api/websocket",
        "homeassistant.local:8123",
        "ws:///api/websocket",
        f"wss://elm:{MARKER}@homeassistant.local/api/websocket",
        f"ws://{MARKER}@homeassistant.local/api/websocket",
        "ws://[half-an-address/api/websocket",
        f"ws://homeassistant.local:8123/api/websocket?access_token={MARKER}",
        f"ws://homeassistant.local:8123/api/websocket#{MARKER}",
        f"ws://homeassistant.local:{MARKER}/api/websocket",
        "ws://homeassistant.local:99999/api/websocket",
        "ws://homeassistant.local:0/api/websocket",
    ],
    ids=[
        "http",
        "no-scheme",
        "no-host",
        "password",
        "user",
        "malformed",
        "query",
        "fragment",
        "port-not-a-number",
        "port-out-of-range",
        "port-zero",
    ],
)
def test_the_url_must_be_a_websocket_address_and_nothing_a_secret_could_hide_in(url: str) -> None:
    message = _refusal(ha_url=url)

    assert "ha_url: Value error, must be a ws:// or wss:// URL" in message
    assert MARKER not in message


@pytest.mark.parametrize(
    "endpoint",
    [
        f"https://elm:{MARKER}@collector.example/v1/traces",
        f"https://collector.example/v1/traces?api_key={MARKER}",
        f"https://collector.example/v1/traces#{MARKER}",
        "grpc://collector.example:4317",
        "ws://collector.example:4318",
        "collector.example:4318",
        "https:///v1/traces",
        "http://collector.example:notaport",
        "",
    ],
    ids=["password", "query", "fragment", "grpc", "ws", "no-scheme", "no-host", "port", "empty"],
)
def test_the_trace_endpoint_is_held_to_the_same_rule_as_the_home_assistant_url(
    endpoint: str,
) -> None:
    message = _refusal(otlp_endpoint=endpoint)

    assert "otlp_endpoint: Value error, must be an http:// or https:// URL" in message
    assert MARKER not in message


@pytest.mark.parametrize(
    "endpoint", ["http://127.0.0.1:4318", "https://collector.example/v1/traces"]
)
def test_a_plain_http_trace_endpoint_is_accepted(endpoint: str) -> None:
    assert _supervisor(otlp_endpoint=endpoint).otlp_endpoint == endpoint


def test_a_secure_websocket_url_is_accepted() -> None:
    url = "wss://homeassistant.local/api/websocket"

    assert _standalone(ha_url=url).ha_url == url


@pytest.mark.parametrize(
    ("url", "in_clear"),
    [
        ("ws://homeassistant.local:8123/api/websocket", True),
        ("ws://192.0.2.20:8123/api/websocket", True),
        ("ws://localhost:8123/api/websocket", True),
        ("ws://127.0.0.1:8123/api/websocket", False),
        ("ws://[::1]:8123/api/websocket", False),
        ("wss://homeassistant.local/api/websocket", False),
    ],
    ids=["name", "lan-address", "localhost-is-a-name", "loopback", "loopback-v6", "tls"],
)
def test_the_token_travels_in_clear_over_ws_to_anything_but_this_machine(
    url: str, in_clear: bool
) -> None:
    allowed = _standalone(ha_url=url, ha_allow_cleartext=True)

    assert allowed.ha_token_travels_in_clear is in_clear


@pytest.mark.parametrize(
    "url", ["ws://homeassistant.local:8123/api/websocket", "ws://192.0.2.10:8123/api/websocket"]
)
def test_a_token_is_not_sent_unencrypted_to_another_machine_unless_the_owner_says_so(
    url: str,
) -> None:
    assert "ha_allow_cleartext: Value error, ha_url would send the token unencrypted" in _refusal(
        ha_url=url
    )
    assert _standalone(ha_url=url, ha_allow_cleartext=True).ha_allow_cleartext is True


@pytest.mark.parametrize(
    "url", ["ws://127.0.0.1:8123/api/websocket", "wss://homeassistant.local/api/websocket"]
)
def test_a_link_that_is_not_in_clear_needs_no_permission(url: str) -> None:
    assert _standalone(ha_url=url).ha_allow_cleartext is False


def test_the_supervisors_own_link_is_never_called_cleartext() -> None:
    assert _standalone(mode="supervisor").ha_token_travels_in_clear is False


def test_allowed_hosts_may_be_a_comma_separated_string() -> None:
    settings = _supervisor(allowed_hosts="127.0.0.1:*, elm-cottage.example:* ,")

    assert settings.allowed_hosts == ("127.0.0.1:*", "elm-cottage.example:*")


@pytest.mark.parametrize("hosts", [[], "", " , ", ["127.0.0.1:*", " "]])
def test_allowed_hosts_needs_at_least_one_real_value(hosts: object) -> None:
    assert "allowed_hosts: Value error, name at least one Host value" in _refusal(
        allowed_hosts=hosts
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("bind_port", 0),
        ("bind_port", 65536),
        ("max_body_bytes", 0),
        ("max_body_bytes", MAX_BODY_BYTES_LIMIT + 1),
        ("audit_max_mb", 0),
        ("audit_max_mb", MAX_AUDIT_MB + 1),
        ("audit_max_mb", 999_999_999_999),
        ("audit_keep_files", -1),
        ("audit_keep_files", MAX_AUDIT_KEEP_FILES + 1),
        ("clients_reload_s", 0),
        ("clients_reload_s", -5),
        ("clients_reload_s", MAX_CLIENTS_RELOAD_S + 1),
        ("clients_reload_s", 1e12),
        ("clients_reload_s", float("inf")),
        ("clients_reload_s", "inf"),
        ("clients_reload_s", float("nan")),
        ("log_format", "xml"),
        ("log_level", "loud"),
    ],
)
def test_a_number_or_a_choice_out_of_range_is_refused(key: str, value: object) -> None:
    assert f"{key}: " in _refusal(**{key: value})


@pytest.mark.parametrize("never", [float("inf"), "inf", "Infinity", float("nan"), "nan"])
def test_a_reload_interval_that_is_no_number_of_seconds_is_called_that(never: object) -> None:
    assert "clients_reload_s: Input should be a finite number" in _refusal(clients_reload_s=never)


def test_the_largest_values_that_still_bound_revocation_and_the_disk_are_accepted() -> None:
    settings = _supervisor(
        clients_reload_s=MAX_CLIENTS_RELOAD_S,
        audit_max_mb=MAX_AUDIT_MB,
        audit_keep_files=MAX_AUDIT_KEEP_FILES,
    )

    # Revocation "within seconds" and a log that cannot fill its disk are promises of
    # docs/CONTRACTS.md sections 7 and 9; these ceilings are what keeps a typo from breaking them.
    assert settings.clients_reload_s == 300
    assert (settings.audit_max_mb, settings.audit_keep_files) == (1024, 100)


def test_the_token_is_not_a_setting_so_no_repr_or_dump_can_hold_it() -> None:
    settings = _standalone()

    assert [name for name in Settings.model_fields if "token" in name] == ["ha_token_file"]
    assert "ha_token=" not in repr(settings)
    assert set(settings.model_dump()) == set(Settings.model_fields)


def test_settings_are_built_from_a_mapping_and_nothing_else() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate("mode: supervisor")
