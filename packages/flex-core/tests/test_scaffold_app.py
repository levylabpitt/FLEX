"""`flex new driver` and `flex new app` write code that is clean and works as generated."""

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from flex.cli import app
from flex.cli.scaffold import app_names, create_app

ROOT = Path(__file__).resolve().parents[3]  # the repository: its pyproject holds the lint rules
runner = CliRunner()


def _ruff(path: Path) -> None:
    result = subprocess.run([sys.executable, "-m", "ruff", "check", "--config", str(ROOT / "pyproject.toml"),
                             str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def _pytest(path: Path, extra_path: Path | None = None) -> None:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    if extra_path is not None:
        env["PYTHONPATH"] = os.pathsep.join([str(extra_path), env.get("PYTHONPATH", "")])
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
                             str(path)], capture_output=True, text=True, cwd=path, env=env, timeout=300)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]


@pytest.mark.parametrize("given", ["pulse-shaper", "flex-pulse-shaper", "Pulse Shaper", "  pulse_shaper "])
def test_every_spelling_of_a_name_gives_the_same_app(given):
    assert app_names(given) == {"slug": "pulse-shaper", "package": "flex-pulse-shaper",
                                "module": "flex_pulse_shaper", "short": "pulse_shaper",
                                "cls": "PulseShaper", "title": "Pulse shaper"}


@pytest.mark.parametrize("bad", ["", "flex", "---", "3d-printer"])
def test_unusable_names_are_refused(bad):
    with pytest.raises(ValueError):
        app_names(bad)


@pytest.mark.parametrize("protocol", ["visa", "tcp", "serial", "zmq"])
def test_a_new_driver_is_clean_and_passes_its_own_tests(tmp_path, protocol):
    result = runner.invoke(app, ["new", "driver", "Acme4000", "--protocol", protocol, "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert {p.name for p in tmp_path.iterdir()} == {"acme4000.py", "test_acme4000.py"}
    _ruff(tmp_path)
    _pytest(tmp_path)


def test_a_driver_without_tests(tmp_path):
    result = runner.invoke(app, ["new", "driver", "Acme4000", "--no-tests", "--out", str(tmp_path)])
    assert result.exit_code == 0
    assert [p.name for p in tmp_path.iterdir()] == ["acme4000.py"]


def test_a_new_app_is_complete_clean_and_passes_its_own_tests(tmp_path):
    result = runner.invoke(app, ["new", "app", "Demo Lamp", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    root = tmp_path / "flex-demo-lamp"
    files = sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file())
    assert files == ["README.md", "pyproject.toml",
                     "src/flex_demo_lamp/__init__.py", "src/flex_demo_lamp/__main__.py",
                     "src/flex_demo_lamp/gui.py", "src/flex_demo_lamp/guide.md",
                     "src/flex_demo_lamp/instrument.py", "src/flex_demo_lamp/sim.py",
                     "tests/test_demo_lamp.py"]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'demo_lamp = "flex_demo_lamp.instrument:DemoLamp"' in pyproject
    assert 'demo-lamp = "flex_demo_lamp:APP"' in pyproject
    assert 'flex-demo-lamp = "flex_demo_lamp.gui:main"' in pyproject
    _ruff(root)
    _pytest(root, extra_path=root / "src")  # the instrument, a station, the window in both modes


def test_the_generated_instrument_keeps_the_contract_when_imported(tmp_path, monkeypatch):
    from flex.testing import check_instrument

    root = create_app("bench-light", tmp_path)
    monkeypatch.syspath_prepend(str(root / "src"))
    module = importlib.import_module("flex_bench_light")
    assert module.APP == {"title": "Bench light", "description": "Bench light control",
                          "module": "flex_bench_light", "guide": "guide.md"}
    instrument_cls = importlib.import_module("flex_bench_light.instrument").BenchLight
    sim = instrument_cls.simulated()
    try:
        check_instrument(sim)
        assert "attach" not in sim.methods()  # local: never offered through a station
    finally:
        sim.close()


def test_an_existing_folder_is_never_overwritten(tmp_path):
    (tmp_path / "flex-demo-lamp").mkdir()
    result = runner.invoke(app, ["new", "app", "demo-lamp", "--out", str(tmp_path)])
    assert result.exit_code != 0 and "already exists" in result.output
    assert list((tmp_path / "flex-demo-lamp").iterdir()) == []
