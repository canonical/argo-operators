# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Upgrade argo-controller from the previous stable track to the locally built charm."""

import logging
import subprocess
import time
from pathlib import Path

import jubilant
import lightkube
import pytest
import yaml
from charms_dependencies import ARGO_CONTROLLER_PREVIOUS, MINIO
from helpers import grant_executor_rbac
from lightkube import codecs
from lightkube.generic_resource import create_namespaced_resource
from lightkube.models.core_v1 import Container, PodSpec
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.resources.apiextensions_v1 import CustomResourceDefinition
from lightkube.resources.core_v1 import ConfigMap, Pod

log = logging.getLogger(__name__)

CHARM_ROOT = Path(".")
METADATA = yaml.safe_load(Path("./metadata.yaml").read_text())
CONFIG = yaml.safe_load(Path("./config.yaml").read_text())
APP = METADATA["name"]
IMAGE = METADATA["resources"]["oci-image"]["upstream-source"]
EXECUTOR_IMAGE = CONFIG["options"]["executor-image"]["default"]
CONFIGMAP_NAME = "argo-workflow-controller-configmap"
MINIO_CLIENT_IMAGE = "cgr.dev/chainguard/minio-client:latest-dev"
WORKFLOW_TIMEOUT = 300

Workflow = create_namespaced_resource("argoproj.io", "v1alpha1", "Workflow", "workflows")


@pytest.fixture(scope="module")
def juju(request: pytest.FixtureRequest):
    """Use the model given by --model (created if missing, never destroyed) or a temporary one."""
    model = request.config.getoption("--model")
    keep = bool(request.config.getoption("--keep-models"))
    if model:
        juju = jubilant.Juju()
        try:
            juju.add_model(model)
        except jubilant.CLIError:
            juju = jubilant.Juju(model=model)
        yield juju
        _dump_debug_log(request, juju)
    else:
        with jubilant.temp_model(keep=keep) as juju:
            yield juju
            _dump_debug_log(request, juju)


def _dump_debug_log(request: pytest.FixtureRequest, juju: jubilant.Juju):
    if request.session.testsfailed:
        print(juju.debug_log(limit=1000), end="")


@pytest.fixture(scope="module")
def charm_path(request: pytest.FixtureRequest) -> Path:
    if path := request.config.getoption("--charm-path"):
        return Path(path).resolve()
    subprocess.run(["charmcraft", "pack"], cwd=CHARM_ROOT, check=True)
    return next(CHARM_ROOT.glob(f"{APP}_*.charm")).resolve()


@pytest.fixture(scope="module")
def client() -> lightkube.Client:
    return lightkube.Client(field_manager=APP)


def create_artifact_bucket(client: lightkube.Client, namespace: str):
    """Create the `mlpipeline` bucket in minio, Argo fails if it does not exist."""
    url = f"http://minio.{namespace}.svc.cluster.local:9000"
    command = (
        f"mc alias set storage {url} {MINIO.config['access-key']} {MINIO.config['secret-key']}"
        " && mc mb storage/mlpipeline -p"
    )
    pod = Pod(
        metadata=ObjectMeta(name="create-artifact-bucket", namespace=namespace),
        spec=PodSpec(
            restartPolicy="Never",
            containers=[
                Container(
                    name="mc", image=MINIO_CLIENT_IMAGE, command=["sh", "-c"], args=[command]
                )
            ],
        ),
    )
    client.create(pod)
    try:
        phase = wait_for(
            lambda: client.get(Pod, pod.metadata.name, namespace=namespace).status.phase,
            until=lambda phase: phase in ("Succeeded", "Failed"),
            timeout=WORKFLOW_TIMEOUT,
        )
        assert phase == "Succeeded", f"Bucket creation pod ended in phase {phase}"
    finally:
        client.delete(Pod, pod.metadata.name, namespace=namespace)


def wait_for(get, until, timeout: int):
    """Poll `get()` every 5s until `until(result)` is true or timeout, return the last result."""
    deadline = time.monotonic() + timeout
    while not until(result := get()) and time.monotonic() < deadline:
        time.sleep(5)
    return result


def workflow_phase(client: lightkube.Client, name: str, namespace: str) -> str:
    status = client.get(Workflow, name, namespace=namespace).status or {}
    return status.get("phase", "")


def submit_workflow(client: lightkube.Client, path: str, namespace: str) -> str:
    workflow = codecs.load_all_yaml(Path(path).read_text())[0]
    created = client.create(workflow, namespace=namespace)
    log.info(f"Submitted workflow {created.metadata.name}")
    return created.metadata.name


def wait_for_workflow(client: lightkube.Client, name: str, namespace: str, phases: tuple) -> str:
    return wait_for(
        lambda: workflow_phase(client, name, namespace),
        until=lambda phase: phase in phases,
        timeout=WORKFLOW_TIMEOUT,
    )


def assert_workflow_succeeds(client: lightkube.Client, name: str, namespace: str):
    phase = wait_for_workflow(client, name, namespace, ("Succeeded", "Failed", "Error"))
    assert phase == "Succeeded", f"Workflow {name} ended in phase {phase!r}"


def test_deploy_previous(juju: jubilant.Juju):
    juju.deploy(
        ARGO_CONTROLLER_PREVIOUS.charm,
        channel=ARGO_CONTROLLER_PREVIOUS.channel,
        trust=ARGO_CONTROLLER_PREVIOUS.trust,
    )
    juju.deploy(MINIO.charm, channel=MINIO.channel, config=MINIO.config, trust=MINIO.trust)
    juju.integrate(f"{APP}:object-storage", f"{MINIO.charm}:object-storage")
    juju.wait(
        lambda status: jubilant.all_active(status, APP, MINIO.charm),
        error=jubilant.any_error,
        timeout=60 * 10,
    )


def test_workflow_before_upgrade(juju: jubilant.Juju, client: lightkube.Client):
    create_artifact_bucket(client, juju.model)
    grant_executor_rbac(client, juju.model)

    name = submit_workflow(client, "tests/data/simple_artifact.yaml", juju.model)
    assert_workflow_succeeds(client, name, juju.model)


def test_upgrade_keeps_inflight_workflow(
    juju: jubilant.Juju, client: lightkube.Client, charm_path: Path
):
    name = submit_workflow(client, "tests/data/long_running.yaml", juju.model)
    phase = wait_for_workflow(client, name, juju.model, ("Running", "Failed", "Error"))
    assert phase == "Running", f"Workflow {name} ended in phase {phase!r} before the refresh"

    log.info(f"Refreshing {APP} to {charm_path} with {IMAGE}")
    juju.refresh(APP, path=charm_path, resources={"oci-image": IMAGE})
    juju.wait(
        lambda status: status.apps[APP].charm_origin == "local"
        and jubilant.all_active(status, APP, MINIO.charm)
        and jubilant.all_agents_idle(status, APP),
        error=jubilant.any_error,
        timeout=60 * 10,
    )

    assert_workflow_succeeds(client, name, juju.model)


def test_upgraded_resources(juju: jubilant.Juju, client: lightkube.Client):
    """Check that the refreshed charm reconciled the 4.x resources.

    - the `workflowtasksets` CRD has the full v4 schema (`properties` in its `spec`)
    - the controller configmap has `workflowDefaults`
    - the Pebble service sets `TRANSIENT_ERROR_PATTERN` and runs with the new `executor-image`
    """
    crd = client.get(CustomResourceDefinition, "workflowtasksets.argoproj.io")
    schema = crd.spec.versions[0].schema.openAPIV3Schema
    # Nested schema properties are plain dicts in lightkube models
    assert schema.properties["spec"].get(
        "properties"
    ), "workflowtasksets CRD is not the full v4 schema"

    configmap = client.get(ConfigMap, CONFIGMAP_NAME, namespace=juju.model)
    assert "workflowDefaults" in configmap.data, configmap.data

    plan = juju.exec(
        f"PEBBLE_SOCKET=/charm/containers/{APP}/pebble.socket /charm/bin/pebble plan",
        unit=f"{APP}/0",
    ).stdout
    assert "TRANSIENT_ERROR_PATTERN" in plan, plan
    assert f"--executor-image {EXECUTOR_IMAGE}" in plan, plan
