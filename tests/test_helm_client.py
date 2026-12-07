import subprocess
import textwrap
from pathlib import Path

import pytest

from jfvb import helm_client
from jfvb.helm_client import HelmError, _explain_failure, _run


def _write_fake_helm(tmp_path: Path, script: str) -> Path:
    """Write an executable shell script standing in for the `helm` binary
    and return the directory it lives in, for prepending to PATH.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    helm_path = bin_dir / "helm"
    helm_path.write_text(textwrap.dedent(script))
    helm_path.chmod(0o755)
    return bin_dir


def _prepend_path(monkeypatch: pytest.MonkeyPatch, bin_dir: Path) -> None:
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")


def test_require_helm_missing(monkeypatch):
    monkeypatch.setattr(helm_client.shutil, "which", lambda _name: None)
    with pytest.raises(HelmError, match="not found on PATH"):
        helm_client._require_helm()


def test_run_reports_elapsed_progress_then_times_out(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        sleep 10
        """,
    )
    _prepend_path(monkeypatch, bin_dir)

    messages = []
    with pytest.raises(HelmError, match="timed out after 2s"):
        _run(["repo", "update", "jfrog"], timeout=2, on_progress=messages.append)

    assert any("elapsed" in m for m in messages), messages


def test_run_surfaces_nonzero_exit_with_stderr(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        echo "dial tcp: lookup charts.jfrog.io: no such host" 1>&2
        exit 1
        """,
    )
    _prepend_path(monkeypatch, bin_dir)

    with pytest.raises(HelmError, match="network"):
        _run(["repo", "update", "jfrog"], timeout=5)


def test_run_launch_failure_wrapped_as_helm_error(monkeypatch):
    # If the OS refuses to even launch the helm process (e.g. permission
    # denied, corrupt binary), that should surface as a clean HelmError,
    # not a raw OSError bubbling up to the caller.
    monkeypatch.setattr(helm_client, "_require_helm", lambda: "/usr/bin/helm")

    def _boom(*_args, **_kwargs):
        raise OSError("Permission denied")

    monkeypatch.setattr(subprocess, "Popen", _boom)

    with pytest.raises(HelmError, match="Failed to launch"):
        _run(["version"], timeout=5)


def test_list_versions_raises_on_malformed_json(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        if [ "$1 $2" = "repo list" ]; then echo '[{"name":"authenticated-charts-releases","url":"u"}]'; exit 0; fi
        if [ "$1" = "repo" ]; then exit 0; fi
        echo "not json"
        """,
    )
    _prepend_path(monkeypatch, bin_dir)

    with pytest.raises(HelmError, match="Couldn't parse"):
        helm_client.list_versions()


def test_list_versions_raises_when_empty(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        if [ "$1 $2" = "repo list" ]; then echo '[{"name":"authenticated-charts-releases","url":"u"}]'; exit 0; fi
        if [ "$1" = "repo" ]; then exit 0; fi
        echo "[]"
        """,
    )
    _prepend_path(monkeypatch, bin_dir)

    with pytest.raises(HelmError, match="no versions"):
        helm_client.list_versions()


def test_explain_failure_flags_network_errors():
    message = _explain_failure(
        "helm repo update jfrog", 1, "Error: no such host charts.jfrog.io"
    )
    assert "network" in message.lower()


def test_explain_failure_flags_missing_version():
    message = _explain_failure(
        "helm pull jfrog/jfrog-platform", 1, "Error: chart version 99.99.99 not found"
    )
    assert "helm search repo" in message


def test_ensure_repo_errors_when_repo_not_configured(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        if [ "$1 $2" = "repo list" ]; then echo '[]'; exit 0; fi
        exit 0
        """,
    )
    _prepend_path(monkeypatch, bin_dir)
    with pytest.raises(HelmError, match="helm repo add authenticated-charts-releases"):
        helm_client.ensure_repo()


@pytest.fixture(autouse=True)
def _reset_resolved_repo(monkeypatch):
    monkeypatch.setattr(helm_client, "_resolved_repo_name", None)
    monkeypatch.setattr(helm_client, "_resolved_repo_url", None)
    monkeypatch.setattr(helm_client, "_resolved_repo_anonymous", False)


def _fake_helm_with_repos(tmp_path, repos_json, log_name="calls.log"):
    log = tmp_path / log_name
    return _write_fake_helm(
        tmp_path,
        f"""\
        #!/usr/bin/env bash
        echo "$@" >> {log}
        if [ "$1 $2" = "repo list" ]; then echo '{repos_json}'; exit 0; fi
        exit 0
        """,
    ), log


def test_ensure_repo_matches_registered_repo_by_url_under_any_name(tmp_path, monkeypatch):
    url = helm_client.JFROG_REPO_URL.upper() + "/"  # case/trailing-slash tolerant
    bin_dir, log = _fake_helm_with_repos(
        tmp_path, f'[{{"name":"jfrog","url":"{url}"}},{{"name":"other","url":"x"}}]'
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "jfrog"
    assert "repo update jfrog" in log.read_text()


def test_ensure_repo_falls_back_to_default_name_when_url_differs(tmp_path, monkeypatch):
    bin_dir, _ = _fake_helm_with_repos(
        tmp_path, '[{"name":"authenticated-charts-releases","url":"https://mirror.corp/helm"}]'
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "authenticated-charts-releases"


def test_ensure_repo_ignores_unrelated_repos(tmp_path, monkeypatch):
    bin_dir, _ = _fake_helm_with_repos(
        tmp_path, '[{"name":"bitnami","url":"https://charts.bitnami.com/bitnami"}]'
    )
    _prepend_path(monkeypatch, bin_dir)
    with pytest.raises(HelmError, match="helm repo add"):
        helm_client.ensure_repo()


def _fake_helm_with_config(tmp_path, repos_json, config_yaml):
    cfg = tmp_path / "repositories.yaml"
    cfg.write_text(config_yaml)
    log = tmp_path / "calls.log"
    return _write_fake_helm(
        tmp_path,
        f"""\
        #!/usr/bin/env bash
        echo "$@" >> {log}
        if [ "$1 $2" = "repo list" ]; then echo '{repos_json}'; exit 0; fi
        if [ "$1 $2" = "env HELM_REPOSITORY_CONFIG" ]; then echo {cfg}; exit 0; fi
        exit 0
        """,
    ), log


def test_charts_jfrog_io_is_accepted_as_a_source(tmp_path, monkeypatch):
    bin_dir, log = _fake_helm_with_config(
        tmp_path,
        '[{"name":"jfrog","url":"https://charts.jfrog.io"}]',
        "repositories:\n- name: jfrog\n  url: https://charts.jfrog.io\n  username: me\n  password: p\n",
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "jfrog"
    assert helm_client.anonymous_repo_warning() is None  # has credentials


def test_anonymous_charts_jfrog_io_warns_that_newer_charts_are_hidden(tmp_path, monkeypatch):
    bin_dir, _ = _fake_helm_with_config(
        tmp_path,
        '[{"name":"jfrog","url":"https://charts.jfrog.io"}]',
        "repositories:\n- name: jfrog\n  url: https://charts.jfrog.io\n  username: ''\n  password: ''\n",
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    warning = helm_client.anonymous_repo_warning()
    assert warning and "11.6.5" in warning and "--force-update" in warning


def test_credentialed_repo_preferred_over_anonymous_public_one(tmp_path, monkeypatch):
    bin_dir, _ = _fake_helm_with_config(
        tmp_path,
        '[{"name":"jfrog","url":"https://charts.jfrog.io"},{"name":"auth","url":"https://charts.jfrog.io"}]',
        "repositories:\n- name: jfrog\n  url: https://charts.jfrog.io\n  username: ''\n"
        "- name: auth\n  url: https://charts.jfrog.io\n  username: me\n",
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "auth"


def test_releases_url_preferred_over_charts_jfrog_io_when_both_have_credentials(tmp_path, monkeypatch):
    bin_dir, _ = _fake_helm_with_config(
        tmp_path,
        f'[{{"name":"pub","url":"https://charts.jfrog.io"}},{{"name":"rel","url":"{helm_client.JFROG_REPO_URL}"}}]',
        "repositories:\n- name: pub\n  username: me\n- name: rel\n  username: me\n",
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "rel"


def test_explicit_env_override_wins_over_url_match(tmp_path, monkeypatch):
    monkeypatch.setenv("JFVB_HELM_REPO", "mine")
    monkeypatch.setattr(helm_client, "JFROG_REPO_NAME", "mine")
    bin_dir, log = _fake_helm_with_repos(
        tmp_path,
        f'[{{"name":"jfrog","url":"{helm_client.JFROG_REPO_URL}"}},{{"name":"mine","url":"u"}}]',
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    assert helm_client.repo_name() == "mine"


def test_resolved_name_is_used_for_pull_and_template(tmp_path, monkeypatch):
    bin_dir, log = _fake_helm_with_repos(
        tmp_path, f'[{{"name":"jfrog","url":"{helm_client.JFROG_REPO_URL}"}}]'
    )
    _prepend_path(monkeypatch, bin_dir)
    helm_client.ensure_repo()
    (tmp_path / "dest" / "jfrog-platform").mkdir(parents=True)
    helm_client.pull_chart("1.2.3", dest_dir=tmp_path / "dest", update_repo=False)
    helm_client.template("1.2.3", update_repo=False)
    calls = log.read_text()
    assert "pull jfrog/jfrog-platform" in calls
    assert "template jfrog-platform jfrog/jfrog-platform" in calls


@pytest.mark.parametrize("stderr", ["Error: 401 Unauthorized", "Error: 403 Forbidden", "unauthorized: bad credentials", "Error: failed to update the following repositories: "])
def test_explain_failure_flags_auth_errors(stderr):
    message = _explain_failure("helm pull x/jfrog-platform", 1, stderr)
    assert "authentication failed" in message
    assert "helm repo add" in message


def test_helm_error_from_auth_failure_surfaces_through_run(tmp_path, monkeypatch):
    bin_dir = _write_fake_helm(
        tmp_path,
        """\
        #!/usr/bin/env bash
        echo "Error: failed to fetch ...: 401 Unauthorized" >&2
        exit 1
        """,
    )
    _prepend_path(monkeypatch, bin_dir)
    with pytest.raises(HelmError, match="authentication failed"):
        _run(["pull", "x"], timeout=5)
