import os
import tempfile

from core.tools.bash_tool import run_bash


class TestRunBash:
    def test_echo(self):
        result = run_bash(command="echo hello world")
        assert "hello world" in result
        assert "[exit code: 0]" in result

    def test_exit_code(self):
        result = run_bash(command="exit 42")
        assert "[exit code: 42]" in result

    def test_stderr(self):
        result = run_bash(command="echo error >&2")
        assert "[stderr]" in result
        assert "error" in result

    def test_timeout(self):
        result = run_bash(command="sleep 60", timeout=1)
        assert "timed out" in result.lower()

    def test_blocked_command(self):
        result = run_bash(command="rm -rf /")
        assert "error" in result.lower()

    def test_rm_relative_directory_allowed(self):
        result = run_bash(command="mkdir doomed && rm -r doomed && test ! -e doomed")
        assert "[exit code: 0]" in result

    def test_rm_current_directory_blocked(self):
        result = run_bash(command="rm -rf .")
        assert "refusing to delete unsafe target" in result.lower()

    def test_rm_wildcard_blocked(self):
        result = run_bash(command="rm -rf *")
        assert "wildcard deletion targets" in result.lower()

    def test_blocked_sudo(self):
        result = run_bash(command="sudo reboot")
        assert "blocked" in result.lower()

    def test_works_in_tempdir(self):
        result = run_bash(command="pwd")
        cwd = result.splitlines()[0]
        assert os.path.basename(cwd).startswith("agentic_learn_bash_")
        assert os.path.realpath(cwd).startswith(os.path.realpath(tempfile.gettempdir()))

    def test_command_not_found(self):
        result = run_bash(command="nonexistent_command_xyz_123")
        assert "not found" in result.lower() or "error" in result.lower()

    def test_empty_command(self):
        result = run_bash(command="")
        assert "empty" in result.lower()

    def test_whitespace_command(self):
        result = run_bash(command="   ")
        assert "empty" in result.lower()

    def test_multi_word_output(self):
        result = run_bash(command="echo foo bar baz")
        assert "foo bar baz" in result

    def test_output_truncation(self):
        long_cmd = "python3 -c \"print('x' * 20000)\""
        result = run_bash(command=long_cmd)
        assert "[truncated" in result
