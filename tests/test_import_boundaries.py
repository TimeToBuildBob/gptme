"""Guard heavy imports from leaking into modules loaded on every startup."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

# repo root — ensures the subprocess imports the local checkout, not a stale
# installed copy, regardless of how pytest was invoked.
_REPO_ROOT = str(Path(__file__).parent.parent)


@pytest.mark.parametrize(
    ("module", "heavy"),
    [
        ("gptme.message", "prompt_toolkit"),
        ("gptme.commands", "requests"),
        ("gptme.chat", "prompt_toolkit"),
        # Library callers of get_config()/get_env() must not pay for CLI setup.
        ("gptme.config", "gptme.config.cli_setup"),
        ("gptme.config", "gptme.tools"),
        ("gptme.config", "gptme.message"),
        ("gptme.config", "rich"),
        ("gptme.config", "pygments"),
        ("gptme.config", "gptme.plugins"),
    ],
)
def test_module_does_not_import(module: str, heavy: str):
    code = f"import sys, {module}; assert {heavy!r} not in sys.modules"
    env = {**os.environ, "PYTHONPATH": _REPO_ROOT}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.slow
def test_noninteractive_cli_does_not_import_prompt_toolkit(tmp_path: Path):
    code = """
import sys
from click.testing import CliRunner
from gptme.cli.main import main

result = CliRunner().invoke(
    main, ["--non-interactive", "--model", "openai/gpt-4o", "/exit"]
)
assert result.exit_code == 0, (result.output, result.exception)
assert "prompt_toolkit" not in sys.modules
"""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": _REPO_ROOT,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "GPTME_LOGS_HOME": str(tmp_path / "logs"),
        "OPENAI_API_KEY": "test-unused",
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env=env,
    )
    assert result.returncode == 0, result.stderr


def _run_in_checkout(
    code: str, *, no_site: bool = False
) -> subprocess.CompletedProcess[str]:
    env = (
        {k: v for k, v in os.environ.items() if k != "PYTHONSTARTUP"}
        if no_site
        else {**os.environ}
    )
    env["PYTHONPATH"] = _REPO_ROOT
    argv = (
        [sys.executable, "-S", "-c", code] if no_site else [sys.executable, "-c", code]
    )
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_setup_config_from_cli_still_importable_from_package():
    result = _run_in_checkout(
        "import sys, gptme.config as c;"
        "from gptme.config import setup_config_from_cli as f;"
        "from gptme.config.cli_setup import setup_config_from_cli as g;"
        "print(f is g, c.setup_config_from_cli is g, 'gptme.tools' in sys.modules)"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["True", "True", "True"]


def test_config_cli_setup_submodule_still_reachable_as_attribute():
    """Eager ``from .cli_setup import …`` bound ``gptme.config.cli_setup``.

    The lazy export must keep that package attribute, not only the
    ``from gptme.config import cli_setup`` fromlist fallback.
    """
    result = _run_in_checkout(
        "import sys, gptme.config as c;"
        "m = c.cli_setup;"
        "from gptme.config.cli_setup import setup_config_from_cli as g;"
        "print(m.setup_config_from_cli is g, c.cli_setup is m, 'gptme.tools' in sys.modules)"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["True", "True", "True"]


def test_unknown_config_attribute_still_raises():
    import gptme.config

    with pytest.raises(AttributeError, match="no_such_thing"):
        gptme.config.no_such_thing  # noqa: B018


@pytest.mark.parametrize(
    "heavy",
    [
        "gptme.lessons.selector",
        "subprocess",
        "json",
        "logging",
        "tempfile",
        "hashlib",
        "selectors",
    ],
)
def test_bare_package_import_stays_light(heavy: str):
    """`import gptme` must not load the selector transport or its stdlib stack."""
    result = _run_in_checkout(
        f"import sys, gptme; assert {heavy!r} not in sys.modules",
        no_site=True,
    )
    assert result.returncode == 0, result.stderr


def test_selector_snapshot_is_taken_on_bare_import():
    """The pre-.env selector snapshot must exist after `import gptme` alone."""
    result = _run_in_checkout(
        "import os; os.environ['GPTME_LESSONS_SELECTOR_COMMAND']='trusted';"
        "import gptme; os.environ['GPTME_LESSONS_SELECTOR_COMMAND']='from-dotenv';"
        "from gptme.lessons import selector;"
        "assert selector._selector_env('GPTME_LESSONS_SELECTOR_COMMAND')=='trusted'"
    )
    assert result.returncode == 0, result.stderr
