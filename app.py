from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

import ai_proposal_cleaner as cleaner


APP_TITLE = "상품제안서 AI 정리"
DEFAULT_OUTPUT_ROOT = "outputs/ui_runs"


def make_run_dir(base_dir: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path(base_dir).expanduser() / timestamp


def save_uploaded_files(uploaded_files: list) -> list[Path]:
    upload_dir = make_run_dir("outputs/ui_uploads")
    upload_dir.mkdir(parents=True, exist_ok=True)

    pdf_paths: list[Path] = []
    for uploaded_file in uploaded_files:
        target = upload_dir / uploaded_file.name
        target.write_bytes(uploaded_file.getbuffer())
        pdf_paths.append(target)
    return pdf_paths


def build_args(
    raw_only: bool,
    max_chars: int,
    timeout: int,
    retries: int,
    no_resume: bool,
    model: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        raw_only=raw_only,
        max_chars=max_chars,
        timeout=timeout,
        retries=retries,
        no_resume=no_resume,
        model=model,
        limit_chunks=None,
    )


def strip_page_prefix(line: str) -> str:
    if not line.startswith("[p."):
        return line

    _, separator, rest = line.partition("]")
    if not separator:
        return line
    return rest.strip() or line


def remove_page_marker(line: str) -> str:
    if not line.startswith("[p."):
        return line

    _, separator, rest = line.partition("]")
    if not separator:
        return line
    return rest.strip()


def line_type_for_csv(line: str) -> str:
    content = strip_page_prefix(line)
    if content.startswith("[특약]"):
        return "특약"
    if content.startswith("[보장내용]"):
        return "보장내용"
    if content.startswith("[보험금지급유의사항]"):
        return "보험금지급유의사항"
    if content.startswith("[주석]"):
        return "주석"
    if line.startswith("[p."):
        return "페이지"
    return "기타"


def section_key_for_spacing(line: str) -> str | None:
    content = strip_page_prefix(line)
    if content.startswith("[특약]"):
        return content

    if content.startswith("[보험금지급유의사항]"):
        match = re.search(r"구분:\s*(.*?)\s*\|\s*문구:", content)
        if match:
            return f"보험금지급유의사항:{match.group(1)}"
        match = re.search(r"구분:\s*(.*)$", content)
        if match:
            return f"보험금지급유의사항:{match.group(1)}"
        return "보험금지급유의사항"

    return None


def group_payment_notes(markdown_text: str) -> str:
    grouped_lines: list[str] = []
    current_note_group: str | None = None
    note_pattern = re.compile(r"^\[보험금지급유의사항\]\s*구분:\s*(.*?)\s*\|\s*문구:\s*(.*)$")

    for raw_line in markdown_text.splitlines():
        line = raw_line.rstrip()
        match = note_pattern.match(line)
        if match:
            group_name = match.group(1).strip()
            note_text = match.group(2).strip()
            if group_name != current_note_group:
                if grouped_lines and grouped_lines[-1] != "":
                    grouped_lines.append("")
                grouped_lines.append(f"[보험금지급유의사항] 구분: {group_name}")
                current_note_group = group_name
            if note_text:
                grouped_lines.append(note_text)
            continue

        if line.strip() and not line.startswith(("○", "※")):
            current_note_group = None
        grouped_lines.append(line)

    return "\n".join(grouped_lines).rstrip() + "\n"


def add_section_spacing(markdown_text: str) -> str:
    spaced_lines: list[str] = []
    previous_section_key: str | None = None

    for raw_line in markdown_text.splitlines():
        line = remove_page_marker(raw_line.rstrip())
        if not line.strip():
            if spaced_lines and spaced_lines[-1] != "":
                spaced_lines.append("")
            continue

        section_key = section_key_for_spacing(line)
        if section_key and spaced_lines and spaced_lines[-1] != "" and section_key != previous_section_key:
            spaced_lines.append("")

        spaced_lines.append(line)
        if section_key:
            previous_section_key = section_key

    while spaced_lines and spaced_lines[-1] == "":
        spaced_lines.pop()

    return "\n".join(spaced_lines) + "\n"


def markdown_to_csv_text(markdown_text: str) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["line_type", "text"])
    in_payment_note_block = False
    for line in markdown_text.splitlines():
        text = line.strip()
        if not text:
            writer.writerow(["", ""])
            in_payment_note_block = False
            continue
        line_type = line_type_for_csv(text)
        if text.startswith("[보험금지급유의사항]"):
            in_payment_note_block = True
        elif text.startswith(("[특약]", "[보장내용]", "[주석]")):
            in_payment_note_block = False
        elif in_payment_note_block:
            line_type = "보험금지급유의사항"
        writer.writerow([line_type, text])
    return "\ufeff" + output.getvalue()


def result_file_stem(pdf_path: Path | str) -> str:
    return cleaner.safe_output_name(Path(str(pdf_path)))


def clean_pdf_with_progress(
    pdf_path: Path,
    output_dir: Path,
    args: SimpleNamespace,
    api_key: str | None,
) -> dict[str, object]:
    extracted_pages = cleaner.extract_pdf_lines_by_coords(pdf_path)
    pages = cleaner.slice_coverage_pages(extracted_pages)
    payment_note_pages = cleaner.slice_payment_note_pages(extracted_pages)

    raw_text = cleaner.render_raw_pages(pages)
    raw_path = output_dir / "raw_coverage.md"
    cleaner.write_text(raw_path, raw_text)

    payment_note_raw_path = None
    if payment_note_pages:
        payment_note_raw_path = output_dir / "raw_payment_notes.md"
        cleaner.write_text(payment_note_raw_path, cleaner.render_raw_pages(payment_note_pages))

    result: dict[str, object] = {
        "pdf": pdf_path.name,
        "pages": len(pages),
        "payment_note_pages": len(payment_note_pages),
        "output_dir": output_dir,
        "raw": raw_path,
        "payment_note_raw": payment_note_raw_path,
        "cleaned": None,
        "warnings": [],
        "chunks": 0,
    }

    if args.raw_only:
        return result

    if not api_key:
        raise RuntimeError(".env 파일의 DEEPSEEK_API_KEY 또는 화면의 API 키 입력이 필요합니다.")

    chunks_dir = output_dir / "chunks"
    ai_outputs: list[str] = []
    total_chunks = 0

    def process_chunks(
        section_name: str,
        section_pages: list,
        prompt_builder,
        prefix: str,
        required_markers: tuple[str, ...],
    ) -> None:
        nonlocal total_chunks
        raw_chunks = cleaner.split_for_ai(section_pages, args.max_chars)
        if not raw_chunks:
            return

        chunk_progress = st.progress(0, text=f"{pdf_path.name} {section_name} 준비 중")
        for index, chunk in enumerate(raw_chunks, start=1):
            raw_chunk_path = chunks_dir / f"{prefix}_raw_{index:03d}.md"
            cleaned_chunk_path = chunks_dir / f"{prefix}_cleaned_{index:03d}.md"
            cleaner.write_text(raw_chunk_path, chunk)

            if cleaned_chunk_path.exists() and cleaned_chunk_path.stat().st_size > 0 and not args.no_resume:
                chunk_progress.progress(
                    index / len(raw_chunks),
                    text=f"{pdf_path.name} {section_name} 기존 청크 사용 {index}/{len(raw_chunks)}",
                )
                cached_cleaned = cleaned_chunk_path.read_text(encoding="utf-8").strip()
                warning = cleaner.validate_required_markers(chunk, cached_cleaned, required_markers, section_name)
                if warning:
                    result["warnings"].append(f"{section_name} 청크 {index}: {warning}")
                ai_outputs.append(cached_cleaned)
                continue

            chunk_progress.progress(
                (index - 1) / len(raw_chunks),
                text=f"{pdf_path.name} {section_name} DeepSeek 정리 중 {index}/{len(raw_chunks)}",
            )
            cleaned = cleaner.call_deepseek_validated(
                chunk,
                prompt_builder,
                api_key,
                args.model,
                args.timeout,
                args.retries,
                required_markers,
                section_name,
            )
            warning = cleaner.validate_required_markers(chunk, cleaned, required_markers, section_name)
            if warning:
                result["warnings"].append(f"{section_name} 청크 {index}: {warning}")
            ai_outputs.append(cleaned)
            cleaner.write_text(cleaned_chunk_path, cleaned + "\n")
            chunk_progress.progress(
                index / len(raw_chunks),
                text=f"{pdf_path.name} {section_name} 청크 완료 {index}/{len(raw_chunks)}",
            )
        total_chunks += len(raw_chunks)

    process_chunks("보장내용", pages, cleaner.build_prompt, "coverage", ("※",))
    process_chunks(
        "보험금 지급관련 유의사항",
        payment_note_pages,
        cleaner.build_payment_note_prompt,
        "payment_note",
        ("※",),
    )

    final_text = add_section_spacing(group_payment_notes(cleaner.remove_page_markers("\n\n".join(ai_outputs).strip() + "\n")))
    result_stem = result_file_stem(pdf_path)
    cleaned_path = output_dir / f"{result_stem}.md"
    cleaner.write_text(cleaned_path, final_text)
    csv_path = output_dir / f"{result_stem}.csv"
    cleaner.write_text(csv_path, markdown_to_csv_text(final_text))
    result["cleaned"] = cleaned_path
    result["csv"] = csv_path
    if result["warnings"]:
        warnings_path = output_dir / "marker_warnings.md"
        cleaner.write_text(warnings_path, "\n".join(f"- {warning}" for warning in result["warnings"]) + "\n")
        result["warnings_path"] = warnings_path
    result["chunks"] = total_chunks
    return result


def render_result(result: dict[str, object]) -> None:
    pdf_name = result["pdf"]
    output_dir = Path(result["output_dir"])
    raw_path = Path(result["raw"])
    payment_note_raw_path = result.get("payment_note_raw")
    cleaned_path = result["cleaned"]
    csv_path = result.get("csv")
    warnings = result.get("warnings") or []
    warnings_path = result.get("warnings_path")

    with st.expander(f"{pdf_name} 결과", expanded=True):
        st.write(f"출력 폴더: `{output_dir}`")
        st.write(f"보장내용 페이지: `{result['pages']}`")
        st.write(f"보험금 지급관련 유의사항 페이지: `{result['payment_note_pages']}`")
        st.write(f"청크: `{result['chunks']}`")
        if warnings:
            st.warning("일부 `※` 표식 개수가 원문과 다를 수 있습니다. 결과는 생성했으니 해당 구간만 눈으로 확인하세요.")
            for warning in warnings:
                st.write(f"- {warning}")

        raw_text = raw_path.read_text(encoding="utf-8")
        st.download_button(
            "raw_coverage.md 다운로드",
            raw_text,
            file_name=f"{cleaner.safe_output_name(Path(str(pdf_name)))}_raw_coverage.md",
            mime="text/markdown",
        )

        if payment_note_raw_path:
            payment_note_raw_text = Path(payment_note_raw_path).read_text(encoding="utf-8")
            st.download_button(
                "raw_payment_notes.md 다운로드",
                payment_note_raw_text,
                file_name=f"{cleaner.safe_output_name(Path(str(pdf_name)))}_raw_payment_notes.md",
                mime="text/markdown",
            )

        if cleaned_path:
            cleaned_text = Path(cleaned_path).read_text(encoding="utf-8")
            st.download_button(
                "Markdown 다운로드",
                cleaned_text,
                file_name=f"{result_file_stem(str(pdf_name))}.md",
                mime="text/markdown",
            )
            if csv_path:
                csv_text = Path(csv_path).read_text(encoding="utf-8")
            else:
                csv_text = markdown_to_csv_text(cleaned_text)
            st.download_button(
                "CSV 다운로드",
                csv_text,
                file_name=f"{result_file_stem(str(pdf_name))}.csv",
                mime="text/csv",
            )
            if warnings_path:
                warnings_text = Path(warnings_path).read_text(encoding="utf-8")
                st.download_button(
                    "검토 표시 다운로드",
                    warnings_text,
                    file_name=f"{result_file_stem(str(pdf_name))}_marker_warnings.md",
                    mime="text/markdown",
                )


def main() -> None:
    st.set_page_config(page_title=APP_TITLE, layout="wide")
    st.title(APP_TITLE)

    api_key_from_env = cleaner.read_api_key(None)
    with st.sidebar:
        st.header("설정")
        mode = st.radio("입력 방식", ["PDF 업로드", "폴더 경로"], horizontal=True)
        output_base = st.text_input("출력 기본 폴더", value=DEFAULT_OUTPUT_ROOT)
        raw_only = st.checkbox("raw만 추출", value=False)
        no_resume = st.checkbox("기존 청크 무시하고 다시 처리", value=False)
        max_chars = st.slider("청크 크기", min_value=2500, max_value=9000, value=5000, step=500)
        retries = st.number_input("재시도 횟수", min_value=0, max_value=10, value=5, step=1)
        timeout = st.number_input("타임아웃 초", min_value=30, max_value=300, value=120, step=30)
        model = st.text_input("모델", value=cleaner.DEFAULT_MODEL)
        api_key_input = st.text_input("DeepSeek API 키", value="", type="password")
        if api_key_from_env:
            st.caption(".env API 키 감지됨")
        else:
            st.caption(".env API 키 없음")

    st.subheader("입력")
    pdf_paths: list[Path] = []
    pattern = "*.pdf"

    if mode == "PDF 업로드":
        uploaded_files = st.file_uploader("상품제안서 PDF", type=["pdf"], accept_multiple_files=True)
        if uploaded_files:
            st.write(f"선택된 PDF: `{len(uploaded_files)}`개")
    else:
        input_dir = st.text_input("PDF 폴더 경로", value="input")
        pattern = st.text_input("파일명 패턴", value="*.pdf")
        if input_dir:
            folder = Path(input_dir).expanduser()
            if folder.exists():
                try:
                    pdf_paths = cleaner.list_pdf_files(folder, pattern)
                except SystemExit as exc:
                    st.warning(str(exc))
                else:
                    st.write(f"대상 PDF: `{len(pdf_paths)}`개")
                    for pdf_path in pdf_paths:
                        st.write(f"- `{pdf_path.name}`")
            else:
                st.warning("폴더가 아직 존재하지 않습니다.")

    run = st.button("실행", type="primary", use_container_width=True)

    if not run:
        return

    if mode == "PDF 업로드":
        if not uploaded_files:
            st.error("PDF 파일을 선택하세요.")
            return
        pdf_paths = save_uploaded_files(uploaded_files)

    output_root = make_run_dir(output_base)
    api_key = api_key_input.strip() or api_key_from_env
    if not raw_only and not api_key:
        st.error(".env 파일에 DEEPSEEK_API_KEY를 넣거나 화면에서 API 키를 입력하세요.")
        return
    args = build_args(raw_only, max_chars, timeout, retries, no_resume, model)

    st.subheader("진행상황")
    overall_progress = st.progress(0, text="시작")
    results: list[dict[str, object]] = []

    for index, pdf_path in enumerate(pdf_paths, start=1):
        output_dir = cleaner.output_dir_for_pdf(pdf_path, output_root, multiple=len(pdf_paths) > 1)
        overall_progress.progress((index - 1) / len(pdf_paths), text=f"{pdf_path.name} 처리 중")
        try:
            result = clean_pdf_with_progress(pdf_path, output_dir, args, api_key)
        except Exception as exc:
            st.error(f"{pdf_path.name} 실패: {exc}")
            continue
        results.append(result)
        overall_progress.progress(index / len(pdf_paths), text=f"{pdf_path.name} 완료")

    st.subheader("결과")
    st.write(f"실행 폴더: `{output_root}`")
    if not results:
        st.warning("완료된 PDF가 없습니다.")
        return

    for result in results:
        render_result(result)


if __name__ == "__main__":
    main()
