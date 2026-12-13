"""Check common imports through the same API and bytes used by the desktop."""

from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from workspace_test import backend, call


def create_pdf(path: Path, *, encrypted: bool = False) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): font,
    })})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 50 Td (PDF searchable sample) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("synthetic-password")
    writer.write(path)


def verify(command: list[str], root: Path) -> None:
    folder = root / "导入目录"
    nested = folder / "子文件夹"
    nested.mkdir(parents=True)
    word = folder / "项目简报.docx"
    xlsx = nested / "表格.xlsx"
    pdf = folder / "文本层.pdf"
    media = folder / "合成视频.mp4"
    damaged = folder / "损坏.xlsx"
    locked = root / "密码文档.pdf"
    workbook = Workbook()
    workbook.active.title = "年度预算"
    workbook.active.append(["验收费用", 42])
    workbook.save(xlsx)
    workbook.close()
    doc = Document()
    doc.add_paragraph("中文文档正文")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "文档表格数据"
    doc.save(word)
    create_pdf(pdf)
    create_pdf(locked, encrypted=True)
    media.write_bytes(b"synthetic media\x00" * 900_000)
    damaged.write_bytes(b"not a workbook")
    (folder / "跳过.bin").write_bytes(b"unrecognized")

    data = root / "资料库"
    with backend(command, data) as port:
        plan = call(port, "POST", "/imports/folder", {"path": str(folder)})
        assert {Path(item) for item in plan} == {word, xlsx, pdf, media, damaged}
        assert call(port, "POST", "/imports/folder", {"path": str(data)}, expect=400)["detail"] == "IMPORT_FOLDER_INVALID"
        results = call(port, "POST", "/imports", {"paths": [str(p) for p in [word, xlsx, pdf, media, damaged, locked]]})
        assert [item["status"] for item in results] == ["imported"] * 4 + ["failed"] * 2, results
        assert [item["detail"] for item in results[4:]] == ["invalid_document", "password_required"]
        for original, imported in zip([word, xlsx, pdf, media], results[:4]):
            digest = sha256(original.read_bytes()).hexdigest()
            assert (data / "originals" / digest[:2] / digest).read_bytes() == original.read_bytes()
            path = f"/entries/{imported['id']}/attachments"
            info, = call(port, "GET", path)
            assert info["original"] and info["sha256"] == digest
        for keyword, index in (("文档表格", 0), ("验收费用", 1), ("PDF searchable", 2), ("合成视频", 3)):
            match, = call(port, "POST", "/search", {"q": keyword})["results"]
            assert match["id"] == results[index]["id"]
        assert all(item["status"] == "duplicate" for item in call(port, "POST", "/imports", {
            "paths": [str(path) for path in [word, xlsx, pdf, media]],
        }))
        workbook = Workbook()
        workbook.active.append(["修正后可重试"])
        workbook.save(damaged)
        workbook.close()
        assert call(port, "POST", "/imports", {"paths": [str(damaged)]})[0]["status"] == "imported"
    print("PASS PDF, DOCX, XLSX, media, recursive selection, hashes, deduplication and failed-file retry")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-document-import-test-") as directory:
        verify(command, Path(directory))
