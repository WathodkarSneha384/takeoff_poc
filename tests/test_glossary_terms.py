from fastapi.testclient import TestClient

from app.main import app


def test_living_glossary_seed_edit_history_conflict():
    with TestClient(app) as c:
        d = c.get("/api/glossary/terms").json()
        terms = {t["term"]: t for t in d["terms"]}
        assert "UNO" in terms and "TWalls" in terms and d["ces_rules"]["rules"]
        t = terms["FP"]
        r = c.patch(f"/api/glossary/terms/{t['id']}", json={"reviewer": "Akash", "meaning": "Flat plate (edited)", "version": t["version"]})
        assert r.status_code == 200 and r.json()["version"] == t["version"] + 1
        h = r.json()["history"][-1]
        assert h["by"] == "Akash" and h["fields"]["meaning"]["to"] == "Flat plate (edited)"
        # stale version is refused
        assert c.patch(f"/api/glossary/terms/{t['id']}", json={"reviewer": "B", "meaning": "x", "version": t["version"]}).status_code == 409
        # reseeding never overwrites an edit
        again = {x["term"]: x for x in c.get("/api/glossary/terms").json()["terms"]}
        assert again["FP"]["meaning"] == "Flat plate (edited)"
        n = c.post("/api/glossary/terms", json={"reviewer": "Akash", "term": "Hob", "meaning": "Raised concrete upstand"})
        assert n.status_code == 200 and n.json()["history"][0]["change"] == "added"
        assert c.post("/api/glossary/terms", json={"reviewer": "", "term": "x"}).status_code == 400
