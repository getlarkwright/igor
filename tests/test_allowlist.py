"""Tests for src/igor/allowlist.py.

Covers every refusal pattern from safety.md / US-1 AC-1 through AC-7.
"""
import pytest

from igor.allowlist import check
from igor.errors import RefusedError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def assert_refused(cmd: str, token: str | None = None) -> RefusedError:
    """Assert that check() raises RefusedError and return the exception."""
    with pytest.raises(RefusedError) as exc_info:
        check(cmd)
    err = exc_info.value
    if token is not None:
        assert token in err.message, (
            f"Expected token {token!r} in refusal message, got: {err.message!r}"
        )
    return err


def assert_allowed(cmd: str) -> None:
    """Assert that check() does not raise."""
    check(cmd)  # must not raise


# ---------------------------------------------------------------------------
# US-1 AC-1 and AC-2 — allowed show forms
# ---------------------------------------------------------------------------

class TestAllowedCommands:
    def test_show_version(self):
        assert_allowed("show version")

    def test_show_interfaces(self):
        assert_allowed("show interfaces")

    def test_show_no_pipe(self):
        assert_allowed("show route")

    def test_show_pipe_include(self):
        assert_allowed("show interfaces | include up")

    def test_show_pipe_match(self):
        assert_allowed("show route | match 0.0.0.0")

    def test_show_pipe_no_more(self):
        assert_allowed("show ip bgp | no-more")

    def test_show_multiple_allowed_pipes(self):
        # Two allowed pipes chained
        assert_allowed("show interfaces | include up | no-more")

    def test_show_with_leading_whitespace(self):
        assert_allowed("  show version")

    def test_show_uppercase(self):
        # Case-insensitive on the leading keyword
        assert_allowed("Show version")


# ---------------------------------------------------------------------------
# US-1 AC-3 — disallowed pipe operators
# ---------------------------------------------------------------------------

class TestDisallowedPipes:
    def test_pipe_grep(self):
        assert_refused("show interfaces | grep up")

    def test_pipe_awk(self):
        assert_refused("show interfaces | awk '{print $1}'")

    def test_pipe_sed(self):
        assert_refused("show route | sed 's/foo/bar/'")

    def test_pipe_wc(self):
        assert_refused("show version | wc -l")


# ---------------------------------------------------------------------------
# US-1 AC-4 — write/change keywords
# ---------------------------------------------------------------------------

class TestRefusedKeywords:
    @pytest.mark.parametrize("cmd,token", [
        ("configure", "configure"),
        ("conf t", "conf t"),
        ("set interfaces eth0 address 1.2.3.4/24", "set"),
        ("delete firewall name OUTSIDE", "delete"),
        ("commit", "commit"),
        ("save", "save"),
        ("write memory", "write"),
        ("copy running-config startup-config", "copy"),
        ("erase startup-config", "erase"),
        ("reload", "reload"),
        ("reboot", "reboot"),
        ("clear ip bgp *", "clear"),
        ("debug ip ospf events", "debug"),
        ("shutdown", "shutdown"),
        ("no shutdown", "no "),
        ("no ip route 0.0.0.0 0.0.0.0", "no "),
    ])
    def test_refused_keyword(self, cmd, token):
        assert_refused(cmd, token)

    def test_configure_mixed_case(self):
        assert_refused("Configure")

    def test_no_keyword_mixed_case(self):
        assert_refused("No shutdown")


# ---------------------------------------------------------------------------
# US-1 AC-5 — shell-escape patterns
# ---------------------------------------------------------------------------

class TestShellEscapes:
    @pytest.mark.parametrize("cmd,token", [
        ("sudo show interfaces", "sudo"),
        ("bash -c 'show version'", "bash"),
        ("sh ip route", "sh"),
        ("show version !", "!"),
        ("show version `id`", "`"),
        ("show version $(id)", "$("),
    ])
    def test_shell_escape(self, cmd, token):
        assert_refused(cmd, token)


# ---------------------------------------------------------------------------
# US-1 AC-6 — chaining operators
# ---------------------------------------------------------------------------

class TestChainingOperators:
    def test_semicolon(self):
        assert_refused("show version; show interfaces")

    def test_double_ampersand(self):
        assert_refused("show version && configure")

    def test_double_pipe(self):
        assert_refused("show version || reload")

    def test_newline(self):
        assert_refused("show version\nconfigure")

    def test_newline_embedded(self):
        assert_refused("show interfaces\nreboot")


# ---------------------------------------------------------------------------
# US-1 AC-7 — refusal message shape
# ---------------------------------------------------------------------------

class TestRefusalMessageShape:
    def test_message_contains_refused_prefix(self):
        err = assert_refused("configure")
        assert err.message.startswith("Refused:"), (
            f"Message must start with 'Refused:'; got: {err.message!r}"
        )

    def test_message_contains_read_only_suffix(self):
        err = assert_refused("configure")
        assert "Igor is read-only." in err.message

    def test_message_contains_quoted_token(self):
        err = assert_refused("configure")
        # Token must appear in quotes somewhere in the message
        assert '"configure"' in err.message, (
            f"Expected quoted token in message; got: {err.message!r}"
        )

    def test_message_shape_set(self):
        err = assert_refused("set interfaces eth0 address 1.2.3.4/24")
        assert err.message.startswith("Refused:")
        assert "Igor is read-only." in err.message
        assert '"set"' in err.message

    def test_message_shape_shell_escape(self):
        err = assert_refused("show version $(id)")
        assert err.message.startswith("Refused:")
        assert "Igor is read-only." in err.message

    def test_refused_error_is_igor_error(self):
        from igor.errors import IgorError
        with pytest.raises(IgorError):
            check("configure")
