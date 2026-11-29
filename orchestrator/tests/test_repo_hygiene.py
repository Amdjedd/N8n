"""Hygiène du dépôt : aucun secret versionné, configurations valides."""
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SECRET_PATTERNS = [
    re.compile(r"sk-ant-(api|admin)\d{2}-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_\-]{33,}"),             # jeton bot Telegram
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}"),  # JWT
]


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
        return [ROOT / f for f in out.splitlines() if f]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]


def test_no_secrets_in_repository():
    hits = []
    for f in tracked_files():
        if not f.is_file() or f.suffix in {".png", ".jpg", ".gz"}:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                hits.append(f"{f.relative_to(ROOT)} :: {pat.pattern[:30]}")
    assert not hits, hits


def test_env_files():
    names = {f.name for f in tracked_files()}
    assert ".env" not in names
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for line in example.splitlines():
        if re.match(r"^[A-Z0-9_]*(PASSWORD|SECRET|TOKEN|KEY)[A-Z0-9_]*=", line):
            value = line.split("=", 1)[1].strip()
            assert value in ("", "CHANGE_ME"), line


def test_gitignore_covers_sensitive_paths():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for needle in (".env", "data/", "backups/", "config/local/", "*.pem", "*.key"):
        assert needle in gi, needle


@pytest.mark.parametrize("wf", sorted((ROOT / "workflows").rglob("*.json")), ids=lambda p: p.name)
def test_n8n_workflows_are_consistent(wf):
    data = json.loads(wf.read_text(encoding="utf-8"))
    names = {n["name"] for n in data["nodes"]}
    assert len(names) == len(data["nodes"]), "noms de nœuds dupliqués"
    for n in data["nodes"]:
        assert n["type"].startswith("n8n-nodes-base.") and isinstance(n["typeVersion"], (int, float))
        blob = json.dumps(n["parameters"])
        assert "Bearer ey" not in blob and "sk-ant-" not in blob
    for src, outs in data["connections"].items():
        assert src in names
        for branch in outs["main"]:
            for link in branch:
                assert link["node"] in names
    assert data.get("active") is False  # activation volontaire après revue


def test_agent_yaml_files_valid():
    from aiorg.models import AgentSpec

    for f in (ROOT / "agents").rglob("*.yaml"):
        if f.name == "catalog.yaml" or "templates" in f.parts:
            continue
        AgentSpec(**yaml.safe_load(f.read_text(encoding="utf-8")))


def test_powershell_scripts_crlf_attribute():
    attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.ps1  text eol=crlf" in attrs


def test_powershell_scripts_have_utf8_bom():
    for f in list((ROOT / "scripts").rglob("*.ps1")) + list((ROOT / "scripts").rglob("*.psm1")):
        assert f.read_bytes().startswith(b"\xef\xbb\xbf"), f"{f.name} : BOM UTF-8 requis (PowerShell 5.1)"
