# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Helpers shared by the integration tests."""

import lightkube
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.models.rbac_v1 import PolicyRule, RoleRef, Subject
from lightkube.resources.rbac_authorization_v1 import Role, RoleBinding


def grant_executor_rbac(client: lightkube.Client, namespace: str):
    """Allow the workflow's service account to report step outputs.

    See https://argo-workflows.readthedocs.io/en/release-4.1/workflow-rbac/
    """
    metadata = ObjectMeta(name="argo-executor", namespace=namespace)
    client.apply(
        Role(
            metadata=metadata,
            rules=[
                PolicyRule(
                    apiGroups=["argoproj.io"],
                    resources=["workflowtaskresults"],
                    verbs=["create", "patch"],
                )
            ],
        )
    )
    client.apply(
        RoleBinding(
            metadata=metadata,
            roleRef=RoleRef(
                apiGroup="rbac.authorization.k8s.io", kind="Role", name="argo-executor"
            ),
            subjects=[Subject(kind="ServiceAccount", name="default", namespace=namespace)],
        )
    )
