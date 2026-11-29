import sys
from unittest.mock import Mock

import pytest

from rescue import __main__ as cli


@pytest.mark.parametrize(("flags", "mode", "owned"), [
    ([], "rules", False),
    (["--model", "local"], "local", False),
    (["--model-dir", "cache"], "local", True),
    (["--model", "local", "--model-dir", "cache"], "local", True),
])
def test_local_launcher_selects_model(tmp_path, monkeypatch, flags, mode, owned):
    monkeypatch.setattr(sys, "argv", ["rescue", "--db", str(tmp_path / "bookings.sqlite"), *flags])
    serve = Mock()
    monkeypatch.setattr(cli.web, "run_app", serve)
    cli.main()
    control = serve.call_args.args[0][cli.CONTROL]
    assert control.model == mode
    assert (control.runtime is not None) == owned


def test_explicit_rules_rejects_model_cache(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["rescue", "--model", "rules", "--model-dir", "cache"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
