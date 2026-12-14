"""Extract a local PDF baseline with page/line provenance; no API calls.

This is not a production layout/formula parser. It preserves raw text and geometry
so font encoding errors and reading-order failures can be inspected explicitly.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pdfplumber
from pypdf import PdfReader


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args()
    source = args.input.resolve(strict=True)
    output = args.output.resolve()
    if output == source or output.is_file():
        parser.error("Output must be a directory distinct from the source PDF.")
    output.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(source))
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are not supported by this baseline.")

    pages, text_parts = [], []
    with pdfplumber.open(str(source)) as document:
        for page_index, page in enumerate(document.pages):
            page_number = page_index + 1
            raw_text = page.extract_text() or ""
            lines = []
            for index, line in enumerate(page.extract_text_lines(return_chars=False)):
                lines.append({
                    "block_id": f"p{page_number:03d}-l{index + 1:04d}",
                    "type": "raw_line",
                    "page_index": page_index,
                    "order": index,
                    "text": line["text"],
                    "bbox": [line["x0"], line["top"], line["x1"], line["bottom"]],
                    "coordinate_system": "PDF points; origin at page top-left",
                })
            pages.append({
                "page_index": page_index,
                "file_page_number": page_number,
                "width_pt": page.width,
                "height_pt": page.height,
                "text_character_count": len(raw_text),
                "has_extractable_text": bool(raw_text.strip()),
                "raster_image_object_count": len(page.images),
                "vector_curve_count": len(page.curves),
                "vector_line_count": len(page.lines),
                "raw_text": raw_text,
                "lines": lines,
            })
            text_parts.append(f"## PDF 文件第 {page_number} 页\n\n{raw_text}\n")

    structured = {
        "schema_version": "baseline-raw-lines-1",
        "source": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "page_count": len(pages),
        "encrypted": False,
        "metadata": {str(k): str(v) for k, v in (reader.metadata or {}).items()},
        "parser": "pdfplumber raw lines plus pypdf metadata",
        "limitations": [
            "Line blocks are not semantic paragraphs or production RAG chunks.",
            "Legacy PDF font encodings may corrupt mathematical symbols.",
            "Image object counts do not measure figure count; plots may be vector graphics.",
            "No OCR, LaTeX reconstruction, translation, embeddings, or model evaluation was performed.",
        ],
        "pages": pages,
    }
    (output / "document.raw.json").write_text(json.dumps(structured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "source-text.md").write_text("# 论文原始文字提取\n\n仅用于本地解析核对，数学符号可能失真。\n\n" + "\n".join(text_parts), encoding="utf-8")

    render_result = {"requested": args.render, "success": False}
    if args.render:
        executable = shutil.which("pdftoppm")
        if not executable:
            render_result["error"] = "pdftoppm not found on PATH"
        else:
            preview = output / "page-previews"
            preview.mkdir(exist_ok=True)
            proc = subprocess.run([executable, "-r", "120", "-png", str(source), str(preview / "page")], capture_output=True, timeout=120)
            render_result.update({"success": proc.returncode == 0, "exit_code": proc.returncode, "image_count": len(list(preview.glob("page-*.png")))})
            if proc.returncode:
                render_result["error"] = proc.stderr.decode("utf-8", errors="replace")[:1000]

    summary = {
        "source_sha256": structured["source_sha256"],
        "page_count": len(pages),
        "text_pages": sum(page["has_extractable_text"] for page in pages),
        "raw_line_count": sum(len(page["lines"]) for page in pages),
        "pages": [{key: page[key] for key in ("file_page_number", "text_character_count", "raster_image_object_count", "vector_curve_count")} for page in pages],
        "render": render_result,
        "paid_model_calls": 0,
    }
    (output / "inspection-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if args.render and not render_result["success"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
