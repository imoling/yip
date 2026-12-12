# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""项目里的网页在右栏原样跑：/site/ 路径下相对引用的脚本能加载；没登记的文件夹、越界路径、签名不对都不给。"""
import base64

from fastapi.testclient import TestClient

from server import main, project


def test_site_serves_relative_assets_only_inside_registered_project(fresh_db, tmp_path, monkeypatch):
    proj = tmp_path / "game"
    (proj / "vendor").mkdir(parents=True)
    (proj / "index.html").write_text('<script src="vendor/lib.js"></script>', "utf-8")
    (proj / "vendor" / "lib.js").write_text("window.ok = 1", "utf-8")
    (tmp_path / "secret.txt").write_text("no", "utf-8")
    with TestClient(main.app) as c:
        info = c.post("/api/projects/open", json={"path": str(proj)}).json()["project"]
        base = info["site"]
        assert c.get(f"{base}/index.html").status_code == 200
        r = c.get(f"{base}/vendor/lib.js")
        assert r.status_code == 200 and "javascript" in r.headers["content-type"], "相对引用的脚本找得到"
        assert c.get(f"{base}/..%2Fsecret.txt").status_code == 404, "不出项目文件夹"

        other = base64.urlsafe_b64encode(str(tmp_path).encode()).decode().rstrip("=")
        assert c.get(f"/site/-/{other}/secret.txt").status_code == 404, "没登记过的文件夹不认"

        monkeypatch.setenv("SA_API_TOKEN", "t0ken")
        assert c.get(f"{base}/index.html").status_code == 401, "签名对不上就不给"
        good = project.site_base(info["path"])
        assert c.get(f"{good}/index.html").status_code == 200
