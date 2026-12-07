from jfvb.answers import Answers
from jfvb.rules import registry


def test_not_applied_when_airgapped():
    assert registry.applies(Answers(airgapped=True)) is False


def test_default_install_needs_pull_secret_for_releases_docker():
    result = registry.apply(Answers())
    assert result.values["global"]["imagePullSecrets"] == ["jfrog-registry-creds"]
    assert "imageRegistry" not in result.values["global"]
    cmds = " ".join(c for s in result.steps for c in s.commands)
    assert "--docker-server=releases-docker.jfrog.io" in cmds
    assert "create secret docker-registry jfrog-registry-creds" in cmds
    assert any("ImagePullBackOff" in n for n in result.notes)


def test_custom_secret_name_is_used():
    result = registry.apply(Answers(image_pull_secret_name="my-creds"))
    assert result.values["global"]["imagePullSecrets"] == ["my-creds"]


def test_custom_registry_without_secret_sets_registry_only():
    result = registry.apply(Answers(custom_image_registry="reg.corp"))
    assert result.values["global"] == {"imageRegistry": "reg.corp"}
    assert result.steps == []


def test_custom_registry_with_secret():
    result = registry.apply(
        Answers(custom_image_registry="reg.corp", image_pull_secret_name="c")
    )
    assert result.values["global"] == {"imageRegistry": "reg.corp", "imagePullSecrets": ["c"]}
    assert "--docker-server=reg.corp" in " ".join(result.steps[0].commands)
