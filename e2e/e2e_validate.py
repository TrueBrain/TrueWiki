import json
import os
import subprocess

PAGES = {
    "Good": b"nothing wrong",
    "Escape": b"[[en/Foo\x1bcBar]]",
    "C1": "[[en/Foo\x9b31mBar]]".encode(),
    "Bidi": "[[en/Foo\u202eBar]]".encode(),
    "Newline": b"[[en/Nope|a\nen/Fake:\n - forged]]",
    "LineSeparator": "[[en/Nope|a\u2028b]]".encode(),
    "Unicode": "[[en/Caf\u00e9 \u65e5\u672c]]".encode(),
    "Name\x1bc": b"[[en/Nope]]",
    "Exception\x1bc": b"\xff",
}


def _validate(folder, *args):
    os.makedirs(folder / "data/Page/en")
    for name, content in PAGES.items():
        (folder / f"data/Page/en/{name}.mediawiki").write_bytes(content)

    command = ["coverage", "run", "-m", "truewiki", "--storage", "local", "--user", "developer"]
    command += ["--frontend-url", "http://localhost:8080", "--validate-all", *args]
    # What is logged goes to stderr; the result goes to stdout.
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    process = subprocess.run(command, cwd=folder, env=env, stdout=subprocess.PIPE, timeout=60, check=True)
    return process.stdout.decode()


def test_validate_escapes_output(tmp_path):
    """Check that text of users can't control the terminal, or look like other output."""
    output = _validate(tmp_path)

    for letter in ("\x1b", "\x9b", "\u202e", "\u2028"):
        assert letter not in output

    # Every page with a problem has a line with its name, and one with the error.
    lines = output.removesuffix("\n").split("\n")
    assert lines[0::2] == [
        "en/Bidi:",
        "en/C1:",
        "en/Escape:",
        "en/Exception\\x1bc:",
        "en/LineSeparator:",
        "en/Name\\x1bc:",
        "en/Newline:",
        "en/Unicode:",
    ]
    errors = dict(zip(lines[0::2], lines[1::2]))
    assert all(error.startswith(" - ") for error in errors.values())

    assert "[[en/Foo\\u202eBar]]" in errors["en/Bidi:"]
    assert "[[en/Foo\\x9b31mBar]]" in errors["en/C1:"]
    assert "[[en/Foo\\x1bcBar]]" in errors["en/Escape:"]
    assert errors["en/Exception\\x1bc:"].startswith(" - EXCEPTION: ")
    assert "[[en/Nope|a\\u2028b]]" in errors["en/LineSeparator:"]
    assert "[[en/Nope|a\\nen/Fake:\\n - forged]]" in errors["en/Newline:"]
    # Normal text is shown as-is.
    assert "[[en/Caf\u00e9 \u65e5\u672c]]" in errors["en/Unicode:"]


def test_validate_json_keeps_errors(tmp_path):
    """Check that the JSON output contains the errors exactly as they are."""
    output = _validate(tmp_path, "--validate-output-json")
    assert "\x1b" not in output

    errors = json.loads(output)
    assert len(errors) == len(PAGES) - 1
    assert "[[en/Foo\x1bcBar]]" in errors["en/Escape"]["errors"][0]
    assert "exception" in errors["en/Exception\x1bc"]
