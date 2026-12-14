# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Component that validates the charm's workflow configuration options."""

from charmed_kubeflow_chisme.components.component import Component
from ops import ActiveStatus, BlockedStatus, StatusBase

TTL_CONFIG_NAME = "workflow-ttl-seconds"
RETRY_LIMIT_CONFIG_NAME = "workflow-retry-limit"


class WorkflowConfigValidationComponent(Component):
    """Blocks the charm when the workflow TTL or retry limit options are invalid."""

    def get_status(self) -> StatusBase:
        """Return BlockedStatus if a workflow config option is out of range."""
        config = self._charm.model.config
        if config[TTL_CONFIG_NAME] <= 0:
            return BlockedStatus(f"Invalid config: {TTL_CONFIG_NAME} must be greater than 0")
        if config[RETRY_LIMIT_CONFIG_NAME] < 0:
            return BlockedStatus(f"Invalid config: {RETRY_LIMIT_CONFIG_NAME} must be 0 or greater")
        return ActiveStatus()
