"""Image pull credentials for non-air-gapped installs.

Recent chart releases pull their images from `releases-docker.jfrog.io`, and
those images are no longer anonymously pullable (verified: an anonymous
manifest request for a current `jfrog/artifactory-pro` tag returns 404, the
same request with credentials returns 200; tags from older chart releases
such as 11.6.x are still anonymous). A default install therefore needs an
`imagePullSecret` created from the same credentials used for the Helm repo.

The chart expects `global.imagePullSecrets` as a list of secret *names*
(strings). A list of `{name: ...}` objects renders as `name: map[name:...]`
in most subchart pod specs.

The air-gapped path is handled by `jfvb.rules.airgap`; this module covers
everything else, including a custom/mirrored registry without an air-gap.
"""

from __future__ import annotations

from jfvb.answers import Answers
from jfvb.rules.base import RuleResult, SetupStep

name = "registry"

SOURCE_REGISTRY = "releases-docker.jfrog.io"
DEFAULT_PULL_SECRET = "jfrog-registry-creds"


def applies(answers: Answers) -> bool:
    return not answers.airgapped


def apply(answers: Answers) -> RuleResult:
    custom = answers.custom_image_registry
    registry = custom or SOURCE_REGISTRY
    # Source registry always needs credentials; a custom registry only when
    # the user said it does (by naming a pull secret).
    secret = answers.image_pull_secret_name or (None if custom else DEFAULT_PULL_SECRET)

    values: dict = {"global": {}}
    notes: list[str] = []
    steps: list[SetupStep] = []

    if custom:
        values["global"]["imageRegistry"] = custom
        notes.append(
            f"global.imageRegistry set to '{custom}' so every subchart pulls "
            "from your mirrored registry. Make sure the images are mirrored "
            "there first (`jfvb images --target-registry ...`)."
        )

    if secret:
        values["global"]["imagePullSecrets"] = [secret]
        if not custom:
            notes.append(
                f"{SOURCE_REGISTRY} requires authentication for current chart "
                f"releases. global.imagePullSecrets references '{secret}', "
                "which the runbook creates from your JFrog credentials -- "
                "without it pods fail with ImagePullBackOff."
            )
        steps.append(
            SetupStep(
                phase="registry",
                title=f"Create the image pull secret for {registry}",
                commands=[
                    f"kubectl create namespace {answers.namespace} --dry-run=client -o yaml | kubectl apply -f -",
                    f"kubectl -n {answers.namespace} create secret docker-registry {secret} \\",
                    f"  --docker-server={registry} \\",
                    "  --docker-username=<USERNAME> \\",
                    "  --docker-password=<IDENTITY_TOKEN>",
                ],
                explanation=(
                    f"Lets the cluster pull images from {registry}. Use the "
                    "same JFrog username and identity token you registered "
                    "the Helm repo with."
                    if not custom
                    else f"Credentials the cluster uses to pull from {registry}."
                ),
            )
        )

    return RuleResult(values=values, notes=notes, steps=steps)
