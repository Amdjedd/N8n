"""Tests d'intégration sur PostgreSQL + pgvector réels.

Exécution : AIORG_TEST_DATABASE_URL=postgresql+psycopg://user:pw@host:port/db pytest -m postgres
Ignorés automatiquement si la variable n'est pas définie.
"""
import uuid

import pytest
from sqlalchemy import text

from tests.conftest import make_container, pg_url

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(not pg_url(), reason="AIORG_TEST_DATABASE_URL absent")]


@pytest.fixture
def pg_container():
    c = make_container(database_url=pg_url())
    with c.db.begin() as conn:
        for t in ("messages", "approvals", "memories", "usage", "missions", "audit_log", "system_state"):
            conn.execute(text(f"DELETE FROM {t}"))
    return c


def test_pgvector_search(pg_container):
    m = pg_container.memory
    tag = uuid.uuid4().hex[:6]
    m.add("collective", "procedure", f"Durcissement SSH {tag} : clés ed25519, pas de mot de passe", title="ssh")
    m.add("collective", "procedure", "Rotation des journaux Wazuh", title="wazuh")
    hits = m.search(f"durcir SSH {tag}", scope="collective", k=2)
    assert hits[0]["title"] == "ssh" and hits[0]["score"] > hits[1]["score"]
    with pg_container.db.connect() as conn:
        idx = conn.execute(text("SELECT indexname FROM pg_indexes WHERE tablename='memories'")).scalars().all()
    assert "ix_memories_embedding_hnsw" in idx


def test_full_mission_on_postgres(pg_container, owner):
    c = pg_container
    r = c.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du lab", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["status"] in ("completed", "awaiting_approval")
    assert len(c.bus.history(r.mission_id)) >= 15
    assert c.audit.verify() == (True, None)
