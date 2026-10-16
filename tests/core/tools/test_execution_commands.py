from pathlib import Path

import pytest

from tests.helpers.execution_commands import python_arguments, python_command


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        ("posix", "'/test tools/python' '/test work/script file.py'"),
        ("powershell", "& '/test tools/python' '/test work/script file.py'"),
        ("cmd", '"/test tools/python" "/test work/script file.py"'),
    ],
)
def test_python_command_quotes_executable_and_script_paths(backend, expected):
    # Strings keep this syntax check independent of the host's Path separators.
    command = python_command("/test work/script file.py", executable="/test tools/python", backend=backend)
    assert command == expected


def test_powershell_command_escapes_apostrophes():
    assert python_command("/it's/test.py", executable="/it's/python", backend="powershell") == (
        "& '/it''s/python' '/it''s/test.py'"
    )


def test_python_arguments_writes_script_and_marks_background(tmp_path):
    script = tmp_path / "long job.py"
    args = python_arguments(script, "import time\ntime.sleep(30)\n", background=True)
    assert script.read_text(encoding="utf-8") == "import time\ntime.sleep(30)\n"
    assert args["command"] == python_command(Path(script))
    assert args["prefix"] == "python"
    assert args["run_in_background"] is True
