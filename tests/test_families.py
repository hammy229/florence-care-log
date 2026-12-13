"""Demo families: two browsers never see each other's thread."""
from fastapi.testclient import TestClient

from florence import server


def test_two_visitors_get_separate_families(fresh, monkeypatch, tmp_path):
    monkeypatch.setenv("FLORENCE_MULTI", "1")
    monkeypatch.setenv("FLORENCE_FAMILIES_DIR", str(tmp_path))
    a, b = TestClient(server.app), TestClient(server.app)
    a.get("/"), b.get("/")
    fa, fb = a.cookies.get(server.COOKIE), b.cookies.get(server.COOKIE)
    assert fa and fb and fa != fb
    assert any("hi dana" in m["body"] for m in a.get("/api/thread").json()["messages"])  # each starts seeded

    a.post("/api/messages", json={"body": "only in family a"})
    b.post("/api/admin/reset", headers={"X-Florence-Demo": "1"})
    bodies_a = [m["body"] for m in a.get("/api/thread").json()["messages"]]
    bodies_b = [m["body"] for m in b.get("/api/thread").json()["messages"]]
    assert "only in family a" in bodies_a and len(bodies_a) >= 2  # b's reset didn't touch a
    assert "only in family a" not in bodies_b


def test_each_family_has_its_own_clock(fresh, monkeypatch, tmp_path):
    monkeypatch.setenv("FLORENCE_MULTI", "1")
    monkeypatch.setenv("FLORENCE_FAMILIES_DIR", str(tmp_path))
    a, b = TestClient(server.app), TestClient(server.app)
    a.get("/"), b.get("/")
    a.post("/api/admin/clock", json={"now": "2027-03-14T01:00:00-06:00"}, headers={"X-Florence-Demo": "1"})
    assert a.get("/api/health").json()["now"].startswith("2027-03-14")
    assert not b.get("/api/health").json()["now"].startswith("2027-03-14")


def test_bad_cookie_is_ignored(fresh, monkeypatch, tmp_path):
    monkeypatch.setenv("FLORENCE_MULTI", "1")
    monkeypatch.setenv("FLORENCE_FAMILIES_DIR", str(tmp_path))
    c = TestClient(server.app, cookies={server.COOKIE: "../../etc/passwd"})
    assert c.get("/api/thread").status_code == 200
    assert not list(tmp_path.iterdir())
