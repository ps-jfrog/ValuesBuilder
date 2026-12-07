from click.testing import CliRunner

from jfvb import cli, helm_client
from jfvb.helm_client import HelmError

ANSWERS = "chart_version: '11.8.7'\nnamespace: ns\n"


def _fail(*_a, **_k):
    raise HelmError("'helm repo update x' failed (exit 1): 401 Unauthorized")


def _write_answers(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text(ANSWERS)
    return f


def test_build_fails_by_default_when_chart_cannot_be_fetched(tmp_path, monkeypatch):
    monkeypatch.setattr(helm_client, "pull_chart", _fail)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        cli.main, ["build", "--answers", str(_write_answers(tmp_path)), "-o", str(out)]
    )
    assert result.exit_code == 1
    assert "--allow-degraded" in result.output
    assert "401" in result.output
    assert not (out / "customvalues.yaml").exists()


def test_build_continues_with_allow_degraded(tmp_path, monkeypatch):
    monkeypatch.setattr(helm_client, "pull_chart", _fail)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        cli.main,
        ["build", "--answers", str(_write_answers(tmp_path)), "-o", str(out),
         "--allow-degraded", "--no-validate"],
    )
    assert result.exit_code == 0, result.output
    assert (out / "customvalues.yaml").exists()
    assert "reference-architecture-only" in result.output


def test_offline_still_skips_helm_without_error(tmp_path, monkeypatch):
    monkeypatch.setattr(helm_client, "pull_chart", _fail)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        cli.main,
        ["build", "--answers", str(_write_answers(tmp_path)), "-o", str(out), "--offline"],
    )
    assert result.exit_code == 0, result.output
    assert (out / "customvalues.yaml").exists()
