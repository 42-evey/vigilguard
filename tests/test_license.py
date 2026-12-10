"""Tests for the license module when no Ed25519 library can be imported."""

import contextlib
import sys

from vigilguard import license as lic

_LIBS = ("cryptography", "nacl")


@contextlib.contextmanager
def _no_ed25519_libs():
    """Make both libraries that _verify_ed25519 tries unimportable."""
    saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] in _LIBS}
    for k in saved:
        del sys.modules[k]
    for name in _LIBS:
        sys.modules[name] = None  # "import name" now raises ImportError
    try:
        yield
    finally:
        for name in _LIBS:
            del sys.modules[name]
        sys.modules.update(saved)


def test_ed25519_unavailable_is_detected():
    with _no_ed25519_libs():
        assert lic._ed25519_available() is False


def test_prompt_activation_names_the_missing_library():
    """The user must end on 'library missing', never on 'Invalid token'."""
    with _no_ed25519_libs():
        try:
            lic.prompt_activation("vigilguard")
        except SystemExit as exc:
            message = str(exc.code)
        else:
            raise AssertionError("prompt_activation must stop when no Ed25519 library is importable")
    assert "cryptography" in message
    assert "PyNaCl" in message
    assert "Invalid token" not in message


def test_verify_token_returns_none_without_library():
    with _no_ed25519_libs():
        assert lic.verify_token("cGF5bG9hZA.c2ln") is None
