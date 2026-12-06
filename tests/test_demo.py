import struct

from app import demo
from app.seal import decode_seal

from helpers import API


def test_pages_send_security_headers(client):
    for path in ["/", "/portal", "/verifier", "/docs", "/stats", f"{API}/config"]:
        r = client.get(path)
        assert r.status_code == 200
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert "'unsafe-inline'" not in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"


def test_pages_have_no_inline_script(client):
    for path in ["/", "/portal", "/verifier", "/docs", "/stats"]:
        html = client.get(path).text
        assert "<script>" not in html and "onclick" not in html and "style=" not in html


def test_pages_have_link_previews(client):
    for path in ["/", "/portal", "/verifier", "/stats"]:
        html = client.get(path).text
        assert f'<meta property="og:url" content="http://testserver{path}">' in html
        assert ('<meta property="og:image" '
                'content="http://testserver/static/social-preview.png">') in html
        assert '<meta property="og:title"' in html and '<meta property="og:description"' in html
        assert '<meta name="twitter:card" content="summary_large_image">' in html
        assert "{{" not in html
    image = client.get("/static/social-preview.png")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert struct.unpack(">II", image.content[16:24]) == (1280, 640)


def test_docs_load_nothing_from_elsewhere(client):
    html = client.get("/docs").text
    assert "/static/swagger/swagger-ui-bundle.js" in html
    assert "http" not in html
    assert client.get("/static/swagger/swagger-ui-bundle.js").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/redoc").status_code == 404


def test_no_cors_by_default(client):
    r = client.post(f"{API}/verify", json={"token": "x"},
                    headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_no_limits_outside_demo(flow):
    for _ in range(12):
        assert flow.c.post(f"{API}/humans").status_code == 201


def test_rate_limit_in_demo(flow, demo_mode):
    codes = [flow.c.post(f"{API}/humans").status_code for _ in range(7)]
    # The daily cap per address (5) kicks in before the rate limit (10 per 10 min).
    assert codes == [201] * 5 + [429] * 2


def test_verify_rate_limit(flow, demo_mode):
    codes = {flow.c.post(f"{API}/verify", json={"token": "x"}).status_code for _ in range(61)}
    assert codes == {200, 429}


def test_demo_limits_validity(flow, demo_mode):
    assert flow.issue(flow.human(), days=30).status_code == 422


def test_demo_config_and_banner(client, demo_mode):
    c = client.get(f"{API}/config").json()
    assert c["demo"] is True
    assert c["banner"].startswith("public demo")
    assert c["issuer"] == "http://testserver" and c["repo_url"].startswith("https://")


def test_reset_seeds_example(flow, demo_mode):
    flow.seal(flow.human())
    demo.reset()
    token = flow.c.get(f"{API}/demo/example-seal").json()["token"]
    d = flow.verify(token)
    assert d["valid"] is True and d["agent"] == "Example-Agent"
    assert flow.c.get("/health").json()["humans"] == 1
    log = flow.c.get(f"{API}/audit").json()
    assert [e["event"] for e in log["entries"]] == ["demo_seeded", "demo_reset"]
    assert log["chain"] == {"valid": True, "entries": 2, "head": log["entries"][0]["hash"]}


def test_example_seal_hidden_outside_demo(client):
    assert client.get(f"{API}/demo/example-seal").status_code == 404


def test_status_index_survives_a_reset(flow, demo_mode):
    old = flow.seal(flow.human())
    demo.reset()
    new = flow.seal(flow.human())
    # The sequence keeps counting, so the old seal's entry is never handed out again.
    assert decode_seal(new)["status"]["idx"] > decode_seal(old)["status"]["idx"]
    assert flow.verify(old)["state"] == "unknown"
    assert flow.verify(new)["valid"] is True
