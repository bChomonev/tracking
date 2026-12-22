"""The page chat's searches (web/ask.js, D-092) are JavaScript: run their own tests with Node."""

import shutil
import subprocess

import pytest

from corridor.scripts.build_site import ASK, TEMPLATE


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_ask_searches():
    res = subprocess.run(
        ["node", "--test", str(ASK.with_name("ask.test.js"))], capture_output=True, text=True
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_the_page_has_one_place_for_the_searches():
    assert TEMPLATE.read_text().count("/*__ASK__*/") == 1
    assert "</script" not in ASK.read_text()
