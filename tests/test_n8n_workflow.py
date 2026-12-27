"""Stage 4 validation tests for local npm n8n workflow and configuration (no Docker)."""

from __future__ import annotations

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_n8n_workflow_structure_and_security() -> None:
    workflow_path = REPO_ROOT / "n8n" / "joiner-workflow.json"
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))

    nodes = workflow["nodes"]
    node_types = {node["type"] for node in nodes}
    node_names = {node["name"] for node in nodes}

    # Required flow elements: Form -> Approval Link -> Manager Approval -> HTTP Request -> Failure Alert
    assert "n8n-nodes-base.formTrigger" in node_types
    assert "n8n-nodes-base.set" in node_types
    assert "n8n-nodes-base.wait" in node_types
    assert "n8n-nodes-base.if" in node_types
    assert "n8n-nodes-base.httpRequest" in node_types
    assert "n8n-nodes-base.emailSend" in node_types
    assert "Generate Approval Link" in node_names

    # Security requirement: never use Execute Command node
    assert "n8n-nodes-base.executeCommand" not in node_types

    # Single-setting API URL via $env.N8N_API_BASE_URL (no hardcoded Docker host)
    http_node = next(n for n in nodes if n["type"] == "n8n-nodes-base.httpRequest")
    assert http_node["parameters"]["method"] == "POST"
    assert "$env.N8N_API_BASE_URL" in http_node["parameters"]["url"]
    assert "host.docker.internal" not in http_node["parameters"]["url"]
    assert http_node["onError"] == "continueErrorOutput"
    assert http_node["parameters"]["genericAuthType"] == "httpHeaderAuth"

    # Verify every connection points to an existing node
    connections = workflow["connections"]
    for src_node, outputs in connections.items():
        assert src_node in node_names
        for branch_list in outputs["main"]:
            for edge in branch_list:
                assert edge["node"] in node_names

    http_main = connections[http_node["name"]]["main"]
    assert len(http_main) == 2
    assert http_main[1][0]["node"] == "Send Failure Alert"

    # Ensure no hardcoded secret values appear in workflow JSON
    raw_text = workflow_path.read_text(encoding="utf-8")
    assert "replace-with-local-dev-api-key" not in raw_text


def test_local_npm_n8n_setup_without_docker() -> None:
    assert not (REPO_ROOT / "docker-compose.yml").exists()

    nvmrc = (REPO_ROOT / ".nvmrc").read_text(encoding="utf-8").strip()
    assert nvmrc == "24"

    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    assert "n8n" in pkg["dependencies"]
    assert ">=24.0.0" in pkg["engines"]["node"]

    start_script = (REPO_ROOT / "scripts" / "start-n8n.sh").read_text(encoding="utf-8")
    assert "n8n-nodes-base.executeCommand" in start_script
    assert 'N8N_BLOCK_ENV_ACCESS_IN_NODE="false"' in start_script
    assert "N8N_API_BASE_URL" in start_script
    assert "http://localhost:8000" in start_script

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "N8N_API_BASE_URL=http://localhost:8000" in env_example
