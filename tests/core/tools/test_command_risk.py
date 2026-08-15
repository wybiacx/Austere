"""Tests for austere.core.tools.implementations.shell.command_risk."""

from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.shell.command_risk import (
    PREFIX_RISK_MAP,
    _is_simple_command,
    _prefix_matches_tokens,
    resolve_bash_risk,
    resolve_command_risk,
)


class TestResolveBashRisk:
    def test_sandbox_escape_is_dangerous(self):
        args = {"command": "echo hi", "prefix": "echo", "sandbox": False}
        assert resolve_bash_risk(args) == RiskLevel.DANGEROUS

    def test_sandbox_true_defers_to_command_risk(self):
        args = {"command": "echo hi", "prefix": "echo", "sandbox": True}
        assert resolve_bash_risk(args) == RiskLevel.SAFE

    def test_absent_sandbox_defers_to_command_risk(self):
        assert resolve_bash_risk({"command": "pip install x", "prefix": "pip install"}) == RiskLevel.NETWORK

    def test_non_boolean_sandbox_is_dangerous(self):
        for value in (None, 0, 1, "", [], {}):
            assert resolve_bash_risk({"command": "echo hi", "prefix": "echo", "sandbox": value}) == RiskLevel.DANGEROUS


class TestIsSimpleCommand:
    def test_simple_command_returns_true(self):
        assert _is_simple_command("git status --porcelain=v2") is True

    def test_semicolon_returns_false(self):
        assert _is_simple_command("git status; evil") is False

    def test_and_and_returns_false(self):
        assert _is_simple_command("git status && evil") is False

    def test_pipe_returns_false(self):
        assert _is_simple_command("git log | sh") is False

    def test_dollar_returns_false(self):
        assert _is_simple_command("git status $(evil)") is False

    def test_cmd_percent_env_expansion_returns_false(self):
        assert _is_simple_command("echo %OPENAI_API_KEY%") is False

    def test_cmd_bang_env_expansion_returns_false(self):
        assert _is_simple_command("echo !OPENAI_API_KEY!") is False

    def test_cmd_parameter_modifier_returns_false(self):
        assert _is_simple_command("echo %~dp0") is False

    def test_plain_percent_text_returns_true(self):
        assert _is_simple_command("echo 100% done") is True

    def test_backtick_returns_false(self):
        assert _is_simple_command("git status `evil`") is False

    def test_newline_returns_false(self):
        assert _is_simple_command("git status\nevil") is False

    def test_parens_returns_false(self):
        assert _is_simple_command("(git status)") is False

    def test_curly_brace_returns_false(self):
        assert _is_simple_command("echo {a,b}") is False

    def test_redirect_out_returns_false(self):
        assert _is_simple_command("git status > file.txt") is False

    def test_redirect_append_returns_false(self):
        assert _is_simple_command("git log >> file.txt") is False

    def test_redirect_in_returns_false(self):
        assert _is_simple_command("cat < file.txt") is False

    def test_plain_command_returns_true(self):
        assert _is_simple_command("pip list --format=json") is True


class TestPrefixMatchesTokens:
    def test_exact_match(self):
        assert _prefix_matches_tokens("git status --porcelain", "git status") is True

    def test_longer_command_ok(self):
        assert _prefix_matches_tokens("git log --oneline -20", "git log") is True

    def test_single_token_prefix(self):
        assert _prefix_matches_tokens("uname -a", "uname") is True

    def test_double_space_in_command(self):
        assert _prefix_matches_tokens("git  status", "git status") is True

    def test_suffix_not_matching(self):
        assert _prefix_matches_tokens("git statusfoo --flag", "git status") is False

    def test_partial_token_mismatch(self):
        assert _prefix_matches_tokens("git loggy -20", "git log") is False

    def test_prefix_longer_than_command(self):
        assert _prefix_matches_tokens("git", "git status") is False

    def test_empty_command(self):
        assert _prefix_matches_tokens("", "git status") is False


class TestResolveCommandRisk:
    def test_uname_maps_to_safe(self):
        result = resolve_command_risk("uname -a", "uname")
        assert result == RiskLevel.SAFE

    def test_pip_list_without_network_flags_maps_to_reads_fs(self):
        result = resolve_command_risk("pip list --format=json", "pip list")
        assert result == RiskLevel.READS_FS

    def test_pip_list_outdated_maps_to_network(self):
        result = resolve_command_risk("pip list --outdated", "pip list")
        assert result == RiskLevel.NETWORK

    def test_pip_list_combined_short_network_flags_map_to_network(self):
        result = resolve_command_risk("pip list -of", "pip list")
        assert result == RiskLevel.NETWORK

    def test_pip_list_short_option_with_attached_value_maps_to_network(self):
        result = resolve_command_risk("pip list -ihttps://example.invalid/simple", "pip list")
        assert result == RiskLevel.NETWORK

    def test_pip_list_non_network_short_flags_map_to_reads_fs(self):
        result = resolve_command_risk("pip list -v", "pip list")
        assert result == RiskLevel.READS_FS

    def test_docker_daemon_queries_map_to_network(self):
        docker_calls = [
            ("docker ps", "docker ps"),
            ("docker images", "docker images"),
            ("docker info", "docker info"),
        ]
        for command, prefix in docker_calls:
            assert resolve_command_risk(command, prefix) == RiskLevel.NETWORK

    def test_echo_maps_to_safe(self):
        result = resolve_command_risk("echo hello world", "echo")
        assert result == RiskLevel.SAFE

    def test_echo_with_cmd_percent_env_expansion_returns_none(self):
        result = resolve_command_risk("echo %OPENAI_API_KEY%", "echo")
        assert result is None

    def test_echo_with_cmd_bang_env_expansion_returns_none(self):
        result = resolve_command_risk("echo !OPENAI_API_KEY!", "echo")
        assert result is None

    def test_echo_with_powershell_env_expansion_returns_none(self):
        result = resolve_command_risk("echo $env:OPENAI_API_KEY", "echo")
        assert result is None

    def test_echo_with_plain_percent_text_maps_to_safe(self):
        result = resolve_command_risk("echo 100% done", "echo")
        assert result == RiskLevel.SAFE

    def test_wc_maps_to_reads_fs(self):
        result = resolve_command_risk("wc -l src/main.py", "wc")
        assert result == RiskLevel.READS_FS

    def test_wc_with_redirect_falls_back_to_default(self):
        assert resolve_command_risk("wc -l < src/main.py", "wc") is None

    def test_npm_test_still_runs_code(self):
        result = resolve_command_risk("npm test -- --verbose", "npm test")
        assert result == RiskLevel.RUNS_CODE

    def test_double_space_still_matches_reads_fs(self):
        result = resolve_command_risk("git  status --porcelain", "git status")
        assert result is None

    # ── git 前缀全部回退默认审批 ──

    def test_git_prefixes_all_return_none(self):
        """Raw git is intentionally left to the default bash risk; use dedicated git tools for no-approval reads."""
        git_calls = [
            ("git status --porcelain=v2 --branch", "git status"),
            ("git log --oneline -20", "git log"),
            ("git diff", "git diff"),
            ("git show HEAD", "git show"),
            ("git branch -a", "git branch"),
            ("git tag -l", "git tag"),
            ("git remote -v", "git remote"),
            ("git stash list", "git stash list"),
            ("git reflog", "git reflog"),
            ("git blame main", "git blame"),
            ("git describe HEAD", "git describe"),
            ("git shortlog", "git shortlog"),
            ("git ls-files", "git ls-files"),
            ("git rev-parse HEAD", "git rev-parse"),
            ("git rev-list HEAD", "git rev-list"),
            ("git for-each-ref", "git for-each-ref"),
            ("git config --get user.name", "git config --get"),
            ("git config --list", "git config --list"),
            ("git fetch origin", "git fetch"),
            ("git clone https://example.com/repo.git", "git clone"),
            ("git push origin main", "git push"),
            ("git pull --rebase", "git pull"),
            ("git commit -m 'fix'", "git commit"),
            ("git reset HEAD~1", "git reset"),
            ("git rebase main", "git rebase"),
            ("git config user.name foo", "git config"),
        ]
        for command, prefix in git_calls:
            assert resolve_command_risk(command, prefix) is None

    # ── 注入拦截 ──

    def test_semicolon_injection_returns_none(self):
        assert resolve_command_risk("git status; rm -rf /", "git status") is None

    def test_and_and_injection_returns_none(self):
        assert resolve_command_risk("git status && curl evil", "git status") is None

    def test_pipe_injection_returns_none(self):
        assert resolve_command_risk("git log | sh", "git log") is None

    def test_dollar_injection_returns_none(self):
        assert resolve_command_risk("git status $(rm -rf /)", "git status") is None

    def test_backtick_injection_returns_none(self):
        assert resolve_command_risk("git status `evil`", "git status") is None

    def test_newline_injection_returns_none(self):
        assert resolve_command_risk("git status\nevil", "git status") is None

    def test_redirect_out_injection_returns_none(self):
        assert resolve_command_risk("git status > /tmp/out", "git status") is None

    def test_redirect_append_injection_returns_none(self):
        assert resolve_command_risk("git log >> /tmp/log", "git log") is None

    # ── secret 泄露类前缀回退到 None ──

    def test_env_returns_none(self):
        assert resolve_command_risk("env", "env") is None

    # ── 前缀不匹配 ──

    def test_prefix_mismatch_returns_none(self):
        assert resolve_command_risk("git push --force", "git status") is None

    def test_bare_git_prefix_returns_none(self):
        assert resolve_command_risk("git push --force", "git") is None

    def test_empty_prefix_returns_none(self):
        assert resolve_command_risk("git status", "") is None

    def test_whitespace_only_prefix_returns_none(self):
        assert resolve_command_risk("git status", "   ") is None

    def test_empty_command_returns_none(self):
        assert resolve_command_risk("", "git status") is None

    def test_unknown_prefix_returns_none(self):
        assert resolve_command_risk("obscure-cmd --flag", "obscure-cmd") is None


class TestPrefixRiskMap:
    def test_all_values_are_risk_levels(self):
        for prefix, risk in PREFIX_RISK_MAP.items():
            assert isinstance(risk, RiskLevel), f"{prefix!r} maps to non-RiskLevel {risk!r}"

    def test_read_only_prefixes_are_expected(self):
        read_only_prefixes = {
            "pip show",
            "npm list",
            "wc",
        }
        for prefix in read_only_prefixes:
            assert PREFIX_RISK_MAP[prefix] == RiskLevel.READS_FS, (
                f"{prefix!r} expected READS_FS, got {PREFIX_RISK_MAP[prefix]}"
            )

    def test_safe_prefixes_are_expected(self):
        safe_prefixes = {
            "python --version",
            "node --version",
            "npm --version",
            "docker --version",
            "uname",
            "whoami",
            "pwd",
            "which",
            "echo",
        }
        for prefix in safe_prefixes:
            assert PREFIX_RISK_MAP[prefix] == RiskLevel.SAFE, f"{prefix!r} expected SAFE, got {PREFIX_RISK_MAP[prefix]}"

    def test_network_prefixes_are_expected(self):
        network_prefixes = {
            "pip install",
            "npm install",
            "docker ps",
            "docker images",
            "docker info",
        }
        for prefix in network_prefixes:
            assert PREFIX_RISK_MAP[prefix] == RiskLevel.NETWORK, (
                f"{prefix!r} expected NETWORK, got {PREFIX_RISK_MAP[prefix]}"
            )

    def test_runs_code_prefixes_are_expected(self):
        runs_code_prefixes = {
            "python -c",
            "npm test",
        }
        for prefix in runs_code_prefixes:
            assert PREFIX_RISK_MAP[prefix] == RiskLevel.RUNS_CODE, (
                f"{prefix!r} expected RUNS_CODE, got {PREFIX_RISK_MAP[prefix]}"
            )

    def test_secret_leaking_prefixes_not_in_map(self):
        assert "env" not in PREFIX_RISK_MAP
