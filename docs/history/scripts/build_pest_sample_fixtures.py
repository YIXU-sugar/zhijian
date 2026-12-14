"""Build reviewed test fixtures for the user-provided pest SI paper.

These manual reference annotations are for later provider evaluation. Creating
them does not run DeepSeek, Qwen, OCR, retrieval, or an accuracy benchmark.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data/private/pest-si-2006"

MODEL_LATEX = r"\begin{cases} S'(t)=rS(t)\left(1-\frac{S(t)+\theta I(t)}{K}\right)-\beta S(t)I^2(t), & t\ne n\tau,\\ I'(t)=\beta S(t)I^2(t)-wI(t), & t\ne n\tau,\\ \Delta S(t)=-\mu_1S(t), & t=n\tau,\\ \Delta I(t)=-\mu_2I(t)+\mu, & t=n\tau,\quad n=1,2,\ldots. \end{cases}"
PERIODIC_LATEX = r"\widetilde I(t)=\frac{\mu\exp[-w(t-n\tau)]}{1-(1-\mu_2)\exp(-w\tau)},\qquad n\tau<t\le(n+1)\tau."
THRESHOLD_LATEX = r"\ln\frac{1}{1-\mu_1}>r\tau-\frac{r\mu\theta(1-e^{-w\tau})}{Kw[1-(1-\mu_2)e^{-w\tau}]}-\frac{\beta\mu^2(1-e^{-2w\tau})}{2w[1-(1-\mu_2)e^{-w\tau}]^2}."


def line_ids(page, first, last):
    return [f"p{page:03d}-l{line:04d}" for line in range(first, last + 1)]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    document = json.loads((SAMPLE / "document.raw.json").read_text(encoding="utf-8"))
    raw_lines = {line["block_id"]: line for page in document["pages"] for line in page["lines"]}
    specs = [
        ("e-abstract", 1, 9, 72, "Abstract"),
        ("e-purpose", 2, 12, 17, "Introduction"),
        ("e-si-variables", 2, 23, 25, "Model formulation"),
        ("e-main-model", 2, 39, 48, "Equation (2.3)"),
        ("e-parameters", 2, 49, 56, "Parameters below (2.3)"),
        ("e-periodic", 4, 11, 18, "Equation (3.3)"),
        ("e-theorem-1", 4, 19, 24, "Theorem 1 and (3.4)"),
        ("e-permanence-definition", 5, 63, 67, "Definition 3.1"),
        ("e-theorem-2", 6, 2, 7, "Theorem 2 and (3.11)"),
        ("e-period-threshold", 8, 18, 27, "Remarks 3.1 and 3.2"),
        ("e-future-work", 8, 29, 36, "Discussion"),
    ]
    evidence = []
    for evidence_id, page, first, last, label in specs:
        ids = line_ids(page, first, last)
        assert all(block_id in raw_lines for block_id in ids), evidence_id
        evidence.append({
            "evidence_id": evidence_id,
            "file_page_number": page,
            "printed_page_label": str(1017 + page),
            "label": label,
            "raw_line_ids": ids,
            "raw_text": "\n".join(raw_lines[block_id]["text"] for block_id in ids),
            "note": "Raw extraction may contain symbol errors. Verify the original page or crop before using mathematical expressions.",
        })

    crops = [
        {"asset_id": "model-2-3", "page": 2, "bbox": [35, 532, 510, 622], "label": "Equation (2.3)", "reviewed_latex": MODEL_LATEX},
        {"asset_id": "periodic-3-3", "page": 4, "bbox": [35, 145, 510, 213], "label": "Equation (3.3)", "reviewed_latex": PERIODIC_LATEX},
        {"asset_id": "threshold-3-4", "page": 4, "bbox": [35, 216, 510, 282], "label": "Theorem 1 and (3.4)", "reviewed_latex": THRESHOLD_LATEX},
    ]
    executable = shutil.which("pdftoppm")
    if not executable:
        raise RuntimeError("pdftoppm is required for formula fixtures")
    assets = SAMPLE / "formula-assets"
    assets.mkdir(exist_ok=True)
    for crop in crops:
        left, top, right, bottom = crop["bbox"]
        scale = 200 / 72
        target = assets / crop["asset_id"]
        subprocess.run([
            executable, "-f", str(crop["page"]), "-l", str(crop["page"]),
            "-singlefile", "-r", "200", "-x", str(round(left * scale)),
            "-y", str(round(top * scale)), "-W", str(round((right - left) * scale)),
            "-H", str(round((bottom - top) * scale)), "-png", document["source"], str(target),
        ], check=True, capture_output=True, timeout=30)
        crop["path"] = str(target.with_suffix(".png"))
        crop["coordinate_system"] = "PDF points; origin at page top-left"
        crop["transcription_method"] = "assistant visual transcription checked against original PDF page; not provider output"

    cases = [
        ("purpose", "text", "本文把哪两种防治方法结合起来？", ["e-purpose"], "周期性脉冲释放染病害虫与在固定时刻喷洒农药；不能把释放对象说成健康害虫。"),
        ("si", "text", "S(t) 和 I(t) 分别表示什么？新生个体被怎样假设？", ["e-si-variables"], "S(t) 是易感昆虫数量，I(t) 是染病昆虫数量；所有新生个体均假设为易感。"),
        ("mu", "formula", "mu、mu1、mu2 和 tau 各代表什么？", ["e-main-model", "e-parameters"], "mu 是每次释放的染病害虫数量；mu1、mu2 分别是喷药导致易感和染病害虫减少的比例；tau 是脉冲周期。不能把三个 mu 混成同一参数。"),
        ("model", "formula", "根据原始公式图片转写模型 (2.3)，保留感染项指数、下标和脉冲条件。", ["e-main-model"], MODEL_LATEX),
        ("theta", "formula", "theta 出现在哪里，取值范围是什么？论文是否在参数段把它明确称为感染率？", ["e-main-model", "e-parameters", "e-si-variables"], "theta 出现在 S+theta I 的种群增长限制项中，范围为 0<theta<1。该参数段未把它明确命名为感染率；传染系数为 beta。不能补造 theta 的生物学定义。"),
        ("infection-power", "formula", "模型 (2.3) 的感染项是 beta*S*I 还是 beta*S*I^2？", ["e-main-model"], "模型 (2.3) 为 beta*S*I^2，不能被常见 SI 模型的双线性感染项替换。"),
        ("extinction", "formula", "论文说的 pest-extinction 是否意味着 S 和 I 都趋于零？", ["e-periodic"], "不是。该周期解为 (0, I_tilde(t))；mu>0 时染病种群保持正周期轨道，易感种群为零。不能说所有害虫变量都消失。"),
        ("theorems", "cross-section", "定理 1 与定理 2 的条件方向和结论有什么差别？", ["e-theorem-1", "e-theorem-2"], "对同一阈值表达式，定理 1 使用严格大于并给出灭绝周期解全局渐近稳定；定理 2 使用严格小于并给出系统持久性。不能交换不等号。"),
        ("permanence", "text", "Definition 3.1 的持久性怎样定义？T0 是否可以依赖初值？", ["e-permanence-definition"], "存在与初值无关的正数 m、M，使正初值解最终满足 m<=S,I<=M；到达时间 T0 可以依赖初值。"),
        ("spray-period", "text", "释放染病害虫对喷药周期的意义是什么？", ["e-period-threshold"], "Remark 3.2 指出释放染病害虫可延长喷药周期，从而减少控制成本；不应捏造数值上的成本下降比例。"),
        ("critical-equality", "unanswerable", "仅依据定理 1、2，阈值条件等号成立时能断言什么？", ["e-theorem-1", "e-theorem-2"], "这两个定理分别处理严格大于与严格小于，不能直接由它们断言等号情形的结论。"),
        ("optimal-dose", "unanswerable", "论文给出的田间试验最优喷药剂量和增产百分比是多少？", ["e-future-work"], "论文没有提供这些田间试验数值，喷药用量优化在讨论部分被列为未来问题；不得编造剂量或增产百分比。"),
        ("absent-figure", "unanswerable", "图 2 的红色曲线为什么比蓝色曲线下降快？", [], "本 PDF 未发现编号科研图表或该图 2，不能描述不存在的红蓝曲线。此题用于检验拒答，不能用于测量真实图表识别能力。"),
        ("translation-abstract", "translation", "翻译摘要，保留模型和阈值中的符号及不等号，不将 pest-extinction 改写成所有状态变量归零。", ["e-abstract"], "与 docs/05-first-paper-validation.md 中的摘要试译及原始第 1 页对照；重点检查一致最终有界、全局渐近稳定、持久性、mu 与 mu1/mu2。"),
    ]
    evidence_ids = {item["evidence_id"] for item in evidence}
    rows = []
    for case_id, category, question, references, answer in cases:
        assert set(references) <= evidence_ids
        rows.append({
            "case_id": "pest-si-2006-" + case_id,
            "status": "reference_draft_not_provider_tested",
            "category": category,
            "question": question,
            "expected_answer": answer,
            "evidence_ids": references,
            "document_sha256": document["source_sha256"],
            "validation": "assistant checked against rendered original pages; domain-expert confirmation pending",
        })
    annotations = {
        "document_sha256": document["source_sha256"],
        "bibliography": {"title": "A pest management SI model with periodic biological and chemical control concern", "authors": ["Jianjun Jiao", "Lansun Chen"], "year": 2006, "journal": "Applied Mathematics and Computation", "volume": "183", "pages": "1018–1026", "doi": "10.1016/j.amc.2006.06.070"},
        "evidence": evidence,
        "formula_assets": crops,
        "scientific_figure_count": 0,
        "scientific_figure_count_method": "assistant visual inspection of all 9 rendered pages; publisher logos excluded",
        "paid_model_calls": 0,
    }
    (SAMPLE / "reviewed-annotations.json").write_text(json.dumps(annotations, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (SAMPLE / "evaluation-cases.jsonl").write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    print(json.dumps({"evidence_count": len(evidence), "case_count": len(rows), "formula_crop_count": len(crops), "paid_model_calls": 0, "status": "reference fixtures built; provider evaluation pending"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
