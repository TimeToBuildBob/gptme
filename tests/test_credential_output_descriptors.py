"""Credential-output policy: `{fd}` redirects and `$'...'` words (gptme#6535)."""

import pytest

from gptme.hooks._credential_output import credential_output_reason


# `{fd}<file` and `{fd}<<< x` open a fresh descriptor (>= 10): stdin stays the
# pipe or the captured feed, so a shell reading it still runs unchecked code.
@pytest.mark.parametrize(
    "command",
    [
        'echo env | bash <<< "$(cat)" {fd}</dev/null',
        'echo env | bash <<< "$(cat)" {fd}<<< x',
        'echo env | bash <<< "$(cat)" {fd}</tmp/f',
        "echo env | bash {fd}<<< x",
        "echo env | bash {fd}</tmp/f",
        "echo env | bash {fd}</dev/null",
        "echo env | bash {fd}<<< x {fd2}</dev/null",
    ],
)
def test_named_descriptor_redirect_leaves_stdin_unchecked(command):
    assert credential_output_reason(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "echo env | bash <<< x {fd}</dev/null",
        "echo env | bash </tmp/f {fd}</dev/null",
    ],
)
def test_stdin_replaced_beside_a_named_descriptor_is_not_flagged(command):
    assert credential_output_reason(command) is None


# shlex raises on `$'\''` (bash reads it as one quote character). A command that
# would not split used to read as empty and pass unchecked.
@pytest.mark.parametrize(
    "command",
    [
        "env X=$'\\'' printenv GITHUB_TOKEN",
        "env X=$'\\''",
        "printenv GITHUB_TOKEN $'\\''",
        "echo $'a\\'b' && printenv GITHUB_TOKEN",
        "bash -c $'printenv GITHUB_TOKEN\\''",
        # tree-sitter may mark `-c` as an ERROR node after a spaced `2>& -`.
        "bash 2>& - -c env",
    ],
)
def test_ansi_c_quoted_quote_does_not_hide_the_command(command):
    assert credential_output_reason(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        # `env` runs a command named `'`, and `bash` a script file named `'`.
        "env $'\\'' printenv GITHUB_TOKEN",
        "echo env | bash $'\\'' <<EOF\n$(cat)\nEOF\n",
        "echo hi | grep $'it\\'s'",
    ],
)
def test_ansi_c_quoted_quote_in_a_harmless_command_is_allowed(command):
    assert credential_output_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        # Bash ends `$'...'` at the first NUL, so these all run `bash`.
        "$'bash\\0\\'' <<'EOF'\nprintenv\nEOF\n",
        "$'bash\\0x' <<'EOF'\nprintenv\nEOF\n",
        "$'bash' <<'EOF'\nprintenv\nEOF\n",
        "$'ba\\x73h' <<'EOF'\nprintenv\nEOF\n",
        # A compound consumer still reads the piped feed or the heredoc.
        "echo env | { bash; } <<EOF\n$(cat)\nEOF\n",
        "{ bash; } <<EOF\nenv\nEOF\n",
        "( bash ) <<EOF\nenv\nEOF\n",
        "{ true; bash; } <<EOF\nenv\nEOF\n",
    ],
)
def test_ansi_c_nul_names_and_compound_consumers_are_refused(command):
    assert credential_output_reason(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        # Text after the NUL is dropped, so the name is `echo`, not a shell.
        "$'echo\\0bash' hi <<'EOF'\nprintenv\nEOF\n",
        "{ cat; } <<EOF\nenv\nEOF\n",
        "{ echo hi; } <<EOF\nx\nEOF\n",
    ],
)
def test_ansi_c_nul_names_and_compound_consumers_stay_allowed(command):
    assert credential_output_reason(command) is None
