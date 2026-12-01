"""v14 新建项目：一句话猜名字和类型；建在 工作文件夹/项目 下，重名加序号；能从 Git 仓库克隆。"""
import subprocess

from server import project, settings


def test_guess_name_and_kind():
    g = project.guess("给 iML 编辑器做一个 Windows 版的安装包，先查清楚现在 macOS 打包脚本怎么写的")
    assert g["kind"] == "code" and g["name"] == "iML 编辑器 Windows", "去掉「给」「做一个」，不切断英文单词"
    assert project.guess("帮我剪一条 3 分钟的口播视频")["kind"] == "media"
    assert project.guess("https://github.com/imoling/yip.git")["name"] == "yip"
    assert project.guess("")["name"] == "新项目"


def test_create_dedupes_and_configures(fresh_db):
    import uuid
    nm = f"公众号稿{uuid.uuid4().hex[:6]}"
    a = project.create_project("写一篇公众号文章讲 Yip", name=nm)
    b = project.create_project("写一篇公众号文章讲 Yip", name=nm)
    pa, pb = a["project"]["path"], b["project"]["path"]
    assert pa.startswith(str(settings.workspace() / "项目")) and pa.endswith(nm) and pb.endswith(f"{nm} 2")
    assert a["project"]["configured"] and a["project"]["kind"] == "writing"


def test_create_from_git(fresh_db, tmp_path):
    src = tmp_path / "repo"
    src.mkdir()
    (src / "main.go").write_text("package main\n")
    for c in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "i"]):
        subprocess.run(["git", *c], cwd=src, check=True, capture_output=True)
    r = project.create_project("", name="calc", git=str(src), parent=str(tmp_path / "out"))
    assert (tmp_path / "out" / "calc" / "main.go").exists()
    assert r["project"]["kind"] == "code" and r["project"]["configured"]


def test_new_code_project_is_git_repo(fresh_db):
    import uuid
    r = project.create_project("写一个命令行小工具", name=f"小工具{uuid.uuid4().hex[:6]}", kind="code")
    from pathlib import Path
    assert (Path(r["project"]["path"]) / ".git").is_dir()


def test_goal_folders_not_in_recent_projects(fresh_db):
    """Yip 为目标新建的文件夹不进项目列表，只从「目标」进。"""
    import uuid
    own = settings.workspace() / "目标" / f"减重{uuid.uuid4().hex[:6]}"
    own.mkdir(parents=True)
    info = project.open_project(str(own))["project"]
    assert info["goal_owned"]
    mine = project.create_project("写周报", name=f"周报{uuid.uuid4().hex[:6]}")["project"]
    paths = [p["path"] for p in project.list_projects(20)]
    assert mine["path"] in paths and str(own.resolve()) not in paths
