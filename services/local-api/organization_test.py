"""Check collection membership, bulk organization and filtered retrieval."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from workspace_test import backend, call


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    output = root / "开放资料.zip"
    with backend(command, data) as port:
        def change(action, ids=None, name=None, **options):
            return call(port, "POST", "/organization", {
                "action": action, "ids": ids or [], "category": name,
            }, **options)

        def query(**options):
            return {entry["id"] for entry in call(port, "POST", "/search", options)["results"]}

        categories = call(port, "GET", "/organization")["categories"]
        assert categories == ["收集箱", "日记", "生活与经历", "人物与关系", "阅读与兴趣", "学习与技术", "项目与创作", "实用资料", "归档"]
        first = call(port, "POST", "/entries", {
            "title": "分类资料一", "kind": "note", "category": "旧库主分类", "tags": ["中文"],
        }, expect=201)
        second = call(port, "POST", "/entries", {
            "title": "分类资料二", "kind": "journal", "event_date": "2026-12-10",
        }, expect=201)
        identifiers = [first["id"], second["id"]]
        assert query(category="旧库主分类") == {first["id"]}
        assert "自定义" in change("create_category", name=" 自定义 ")["categories"]
        change("add_category", identifiers + [first["id"]], "自定义")
        organization = change("add_category", identifiers, "生活与经历")
        assert organization["entries"][first["id"]]["categories"] == ["旧库主分类", "生活与经历", "自定义"]
        assert query(q="分类资料", category="自定义") == set(identifiers)
        assert query(q="类", tag="中文", category="自定义") == {first["id"]}
        assert query(category="生活与经历", date_from="2026-12-10") == {second["id"]}

        change("favorite", identifiers)
        change("archive", [second["id"]])
        assert query(organization="favorite", category="自定义") == {first["id"]}
        assert query(organization="archived", category="自定义") == {second["id"]}
        assert query(organization="active", category="自定义") == {first["id"]}
        assert query(q="分类资料") == set(identifiers)
        change("remove_category", [first["id"]], "旧库主分类")
        updated = call(port, "GET", f"/entries/{first['id']}")
        assert updated["category"] is None and updated["version"] == first["version"] + 1
        assert query(category="旧库主分类") == set()

        trashed = call(port, "POST", f"/entries/{first['id']}/trash", {"expected_version": updated["version"]})
        change("unarchive", identifiers, expect=409)
        assert query(organization="archived") == {second["id"]}
        call(port, "POST", f"/entries/{first['id']}/restore", {"expected_version": trashed["version"]})
        assert query(organization="favorite") == {first["id"]}
        call(port, "POST", "/exports", {"path": str(output)})
        with ZipFile(output) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        archived = next(item for item in manifest["entries"] if item["id"] == second["id"])
        assert archived["archived"] and archived["favorite"] and "自定义" in archived["categories"]

    with backend(command, data) as port:
        state = call(port, "GET", "/organization")
        assert state["entries"][second["id"]]["archived"]
        assert state["entries"][first["id"]]["favorite"]
    print("PASS default and custom categories, atomic bulk changes, archive/favorite search and persistent export")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-organization-test-") as directory:
        verify(command, Path(directory))
