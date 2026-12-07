"""Thin wrapper around a locally installed `helm` binary.

jfvb never vendors chart data -- everything is fetched live from
the authenticated JFrog Helm repo (`https://releases.jfrog.io`) for the chart version the user asks about, per
the "always live" design choice. This keeps sizing baselines, the image
list, and the airgap-key validation step honest against the actual chart
release being installed, at the cost of requiring `helm` + network access
to be usable.

Every helm invocation goes through `_run`, which polls the subprocess
rather than blocking on a single `communicate(timeout=...)` call. That
lets us (a) report elapsed time back to the caller every second via
`on_progress` -- so a slow network call never *looks* stuck, it just
counts up -- and (b) enforce a real timeout with a clear, actionable
error instead of hanging indefinitely.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import mkdtemp
from typing import Callable

import yaml

# The chart is pulled from the *authenticated* releases.jfrog.io Helm repo.
# jfvb never handles credentials: the user registers the repo once on the
# client machine, e.g.
#   helm repo add authenticated-charts-releases \
#     https://releases.jfrog.io/artifactory/api/helm/authenticated-charts-releases \
#     --username <USERNAME> --password <PASSWORD>
# and helm re-uses the stored credentials. Override the local repo name with
# the JFVB_HELM_REPO environment variable if you registered it differently.
JFROG_REPO_NAME = os.environ.get("JFVB_HELM_REPO", "authenticated-charts-releases")
JFROG_REPO_URL = (
    "https://releases.jfrog.io/artifactory/api/helm/authenticated-charts-releases"
)
# charts.jfrog.io is an equally valid source: it serves charts up to 11.6.5
# anonymously and newer ones only with credentials.
PUBLIC_REPO_URL = "https://charts.jfrog.io"
ACCEPTED_REPO_URLS = (JFROG_REPO_URL, PUBLIC_REPO_URL)
JFROG_REPO_ADD_CMD = (
    f"helm repo add {JFROG_REPO_NAME} {JFROG_REPO_URL} "
    "--username <USERNAME> --password <PASSWORD>"
)
CHART_NAME = "jfrog-platform"

# Local repo name actually used for helm calls. Resolved by `ensure_repo` by
# matching the registered repo's URL, so it works whatever the user called the
# repo locally; an explicit JFVB_HELM_REPO always wins. Until resolved, the
# default name is used.
_resolved_repo_name: str | None = None
_resolved_repo_url: str | None = None
_resolved_repo_anonymous = False


def repo_name() -> str:
    return _resolved_repo_name or JFROG_REPO_NAME


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


def _repo_has_credentials() -> dict[str, bool]:
    """Map local repo name -> whether it was registered with a username.

    `helm repo list -o json` doesn't expose credentials, so read the repo
    config file. Best effort: returns {} if it can't be read.
    """

    try:
        path = _run(["env", "HELM_REPOSITORY_CONFIG"]).stdout.strip()
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return {
            r["name"]: bool(r.get("username"))
            for r in data.get("repositories") or []
            if isinstance(r, dict) and "name" in r
        }
    except (HelmError, OSError, yaml.YAMLError, ValueError, TypeError):
        return {}


def _find_configured_repo(repos: list[dict]) -> str | None:
    """Pick the local repo name to use from `helm repo list` entries.

    Either accepted URL works (see `ACCEPTED_REPO_URLS`). When several match,
    prefer one registered with credentials (an anonymous `charts.jfrog.io`
    only exposes charts up to 11.6.5), then the releases.jfrog.io one.
    """

    names = [r.get("name") for r in repos]
    if "JFVB_HELM_REPO" in os.environ:
        return JFROG_REPO_NAME if JFROG_REPO_NAME in names else None
    accepted = [_normalize_url(u) for u in ACCEPTED_REPO_URLS]
    matches = [
        r for r in repos if _normalize_url(str(r.get("url", ""))) in accepted
    ]
    if matches:
        creds = _repo_has_credentials()
        matches.sort(
            key=lambda r: (
                creds.get(r.get("name"), True) is False,  # anonymous last
                accepted.index(_normalize_url(str(r.get("url", "")))),
            )
        )
        chosen = matches[0]
        global _resolved_repo_url, _resolved_repo_anonymous
        _resolved_repo_url = _normalize_url(str(chosen.get("url", "")))
        _resolved_repo_anonymous = creds.get(chosen.get("name")) is False
        return chosen.get("name")
    return JFROG_REPO_NAME if JFROG_REPO_NAME in names else None


def anonymous_repo_warning() -> str | None:
    """Warning text if the resolved repo is the public charts.jfrog.io
    registered without credentials, else None."""

    if _resolved_repo_anonymous and _resolved_repo_url == _normalize_url(PUBLIC_REPO_URL):
        return (
            f"Helm repo '{repo_name()}' ({PUBLIC_REPO_URL}) is registered without "
            "credentials, so only chart versions up to 11.6.5 are visible -- "
            "'latest' will NOT be the newest chart. Re-register it with your "
            f"JFrog credentials: helm repo add {repo_name()} {PUBLIC_REPO_URL} "
            "--username <USERNAME> --password <IDENTITY_TOKEN> --force-update"
        )
    return None


# Called with a human-readable string describing what's currently running
# (and how long it's been running), so a caller (typically the CLI's
# spinner) can show live progress instead of a static "please wait".
ProgressCallback = Callable[[str], None]

# Helm operations that hit the network get a shorter leash than `pull`
# (which downloads real chart bytes and can legitimately take longer on
# a slow connection).
_DEFAULT_TIMEOUT = 30
_PULL_TIMEOUT = 180
_TEMPLATE_TIMEOUT = 120
_POLL_INTERVAL = 1.0


class HelmError(RuntimeError):
    """Raised when the local helm binary is missing or a helm command fails."""


@dataclass
class HelmResult:
    stdout: str
    stderr: str


def _new_process_group_kwargs() -> dict:
    """Launch helm in its own process group so a timeout/interrupt can kill
    it *and* any subprocess it might spawn, not just the immediate PID --
    a plain `proc.kill()` only signals the direct child.
    """

    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # Windows


def _kill_process_group(proc: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    proc.kill()


def _require_helm() -> str:
    helm_path = shutil.which("helm")
    if not helm_path:
        raise HelmError(
            "The 'helm' CLI was not found on PATH. jfvb shells out to helm "
            "to fetch chart data, render templates, and list versions -- "
            "install Helm 3.17+ (4.x also works) and make sure it's on PATH, then retry "
            "(or pass --offline to skip live chart calls entirely)."
        )
    return helm_path


def _run(
    args: list[str],
    timeout: int = _DEFAULT_TIMEOUT,
    on_progress: ProgressCallback | None = None,
) -> HelmResult:
    """Run `helm <args>`, polling every `_POLL_INTERVAL`s so `on_progress`
    gets a chance to report elapsed time instead of the caller seeing
    nothing at all until the whole thing finishes (or times out).
    """

    helm_path = _require_helm()
    display = "helm " + " ".join(args)

    try:
        proc = subprocess.Popen(
            [helm_path, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **_new_process_group_kwargs(),
        )
    except OSError as exc:
        raise HelmError(f"Failed to launch '{display}': {exc}") from exc

    start = time.monotonic()
    stdout = stderr = ""
    if on_progress:
        on_progress(display)
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=_POLL_INTERVAL)
                break
            except subprocess.TimeoutExpired:
                elapsed = time.monotonic() - start
                if elapsed >= timeout:
                    _kill_process_group(proc)
                    proc.communicate()
                    raise HelmError(
                        f"'{display}' timed out after {timeout}s with no "
                        "response. This usually means releases.jfrog.io isn't "
                        "reachable (check your network/VPN/proxy). You can "
                        "re-run with --offline to skip live helm calls, or "
                        "--no-validate to skip the final dry-run."
                    ) from None
                if on_progress:
                    on_progress(f"{display}  ({int(elapsed)}s elapsed)")
    except KeyboardInterrupt:
        _kill_process_group(proc)
        proc.communicate()
        raise

    if proc.returncode != 0:
        raise HelmError(_explain_failure(display, proc.returncode, stderr))
    return HelmResult(stdout=stdout, stderr=stderr)


def _explain_failure(display: str, returncode: int, stderr: str) -> str:
    stderr = stderr.strip()
    lowered = stderr.lower()
    hint = ""
    if "no cached repo" in lowered or "no repositories" in lowered:
        hint = f" (hint: the JFrog chart repo may not be configured -- run: {JFROG_REPO_ADD_CMD})"
    elif any(
        t in lowered
        for t in (
            "401",
            "403",
            "unauthorized",
            "forbidden",
            # `helm repo update` hides the HTTP status behind this generic
            # message when stored credentials are expired/revoked.
            "failed to update the following repositories",
        )
    ):
        hint = (
            " (hint: authentication failed -- re-run `helm repo add` with valid "
            f"credentials: {JFROG_REPO_ADD_CMD} --force-update)"
        )
    elif "not found" in lowered and "version" in lowered:
        hint = (
            " (hint: that chart version may not exist -- run `helm search "
            f"repo {repo_name()}/{CHART_NAME} --versions` to see what's available; "
            "a charts.jfrog.io repo registered without credentials only shows "
            "versions up to 11.6.5)"
        )
    elif any(
        term in lowered
        for term in (
            "dial tcp",
            "no such host",
            "connection refused",
            "i/o timeout",
            "tls handshake",
            "x509",
            "certificate signed by unknown authority",
        )
    ):
        hint = " (hint: looks network-related -- check connectivity/VPN/proxy to releases.jfrog.io)"
    elif "execution error at" in lowered or "template:" in lowered:
        # A chart-side `fail`/template error -- the chart itself is telling
        # you what's wrong (e.g. jfrog-platform 11.6.0 requires nginx TLS to
        # be configured). Don't mislabel that as a connectivity problem.
        hint = (
            " (hint: the chart rejected these values -- read the chart's own "
            "message above; this is a values problem, not a network one)"
        )
    return f"'{display}' failed (exit {returncode}):\n{stderr}{hint}"


def ensure_repo(on_progress: ProgressCallback | None = None) -> None:
    """Verify the authenticated JFrog chart repo is configured, then update it.

    The repo (with credentials) must already be registered on the client via
    `helm repo add`; jfvb deliberately does not add it, so no credentials are
    ever passed through or stored by this tool.
    """

    repos: list[dict] = []
    try:
        result = _run(["repo", "list", "-o", "json"], on_progress=on_progress)
        repos = [r for r in json.loads(result.stdout) if isinstance(r, dict)]
    except (HelmError, json.JSONDecodeError, TypeError):
        pass  # `helm repo list` exits non-zero when no repos exist at all
    found = _find_configured_repo(repos)
    if found is None:
        raise HelmError(
            f"No Helm repo for {JFROG_REPO_URL} is configured on this machine "
            f"(looked for that URL, then for a repo named '{repo_name()}'). "
            f"Add it with credentials first:\n  {JFROG_REPO_ADD_CMD}\n"
            "(set JFVB_HELM_REPO to use a repo registered under another name)."
        )
    global _resolved_repo_name
    _resolved_repo_name = found
    _run(["repo", "update", found], on_progress=on_progress)


def list_versions(
    update_repo: bool = True, on_progress: ProgressCallback | None = None
) -> list[str]:
    if update_repo:
        ensure_repo(on_progress=on_progress)
    result = _run(
        [
            "search",
            "repo",
            f"{repo_name()}/{CHART_NAME}",
            "--versions",
            "-o",
            "json",
        ],
        on_progress=on_progress,
    )
    try:
        entries = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise HelmError(
            "Couldn't parse `helm search repo` output as JSON -- got:\n"
            f"{result.stdout[:500]!r}"
        ) from exc
    if not entries:
        raise HelmError(
            f"`helm search repo {repo_name()}/{CHART_NAME}` returned no "
            "versions. The repo may not have synced correctly -- try "
            f"`helm repo update {repo_name()}` manually to check."
        )
    return [entry["version"] for entry in entries]


def latest_version(on_progress: ProgressCallback | None = None) -> str:
    versions = list_versions(on_progress=on_progress)
    return versions[0]


def pull_chart(
    version: str,
    dest_dir: Path | None = None,
    update_repo: bool = True,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """Download and untar the chart for `version`, returning the chart dir."""

    if update_repo:
        ensure_repo(on_progress=on_progress)
    dest_dir = dest_dir or Path(mkdtemp(prefix="jfvb-chart-"))
    dest_dir.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "pull",
            f"{repo_name()}/{CHART_NAME}",
            "--version",
            version,
            "--untar",
            "--untardir",
            str(dest_dir),
        ],
        timeout=_PULL_TIMEOUT,
        on_progress=on_progress,
    )
    chart_dir = dest_dir / CHART_NAME
    if not chart_dir.is_dir():
        raise HelmError(
            f"helm pull reported success but {chart_dir} doesn't exist -- "
            "the chart layout may have changed; please report this."
        )
    return chart_dir


def template(
    version: str,
    release_name: str = "jfrog-platform",
    namespace: str = "jfrog-platform",
    values_files: list[Path] | None = None,
    show_only: list[str] | None = None,
    update_repo: bool = True,
    on_progress: ProgressCallback | None = None,
) -> str:
    """Render the chart and return the full rendered manifest text."""

    if update_repo:
        ensure_repo(on_progress=on_progress)
    args = [
        "template",
        release_name,
        f"{repo_name()}/{CHART_NAME}",
        "--version",
        version,
        "--namespace",
        namespace,
    ]
    for values_file in values_files or []:
        args += ["-f", str(values_file)]
    for target in show_only or []:
        args += ["--show-only", target]
    result = _run(args, timeout=_TEMPLATE_TIMEOUT, on_progress=on_progress)
    return result.stdout
