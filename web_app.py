import os
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from app import APP_TITLE, build_args, clean_pdf_with_progress, result_file_stem


def process_upload(upload, api_key, raw_only):
    args = build_args(raw_only, 5000, 120, 5, True, os.getenv("DEEPSEEK_MODEL", "deepseek-flash"))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        pdf = root / "source.pdf"
        pdf.write_bytes(upload.getbuffer())
        result = clean_pdf_with_progress(pdf, root / "result", args, api_key)
        if not result["pages"] and not result["payment_note_pages"]:
            raise ValueError("검수 구간 없음")
        stem = result_file_stem(Path(upload.name.replace("\\", "/")).name)[:70]
        files = {}
        for key, suffix in [
            ("cleaned", ".md"), ("csv", ".csv"), ("warnings_path", "_warnings.md"),
            ("raw", "_raw_coverage.md"), ("payment_note_raw", "_raw_payment_notes.md"),
        ]:
            if result.get(key):
                files[stem + suffix] = result[key].read_bytes()
        return upload.name, result["warnings"], files


def main():
    st.set_page_config(page_title=APP_TITLE, layout="centered")
    st.title("보험 제안서·설명서 검수")
    st.caption("비식별 테스트용 · PDF는 서버에 업로드되며 AI 정리 시 추출 문구가 DeepSeek로 전송됩니다.")
    api_key = os.getenv("DEEPSEEK_API_KEY")
    raw_only = st.toggle("원문만 추출", value=not api_key, disabled=not api_key)
    uploads = st.file_uploader("제안서·설명서 PDF", type="pdf", accept_multiple_files=True)
    if st.button("검수 파일 만들기", type="primary", disabled=not uploads):
        results = []
        st.session_state.results = results
        for index, upload in enumerate(uploads, 1):
            st.text(f"{index}/{len(uploads)}  {upload.name}")
            try:
                results.append(process_upload(upload, api_key, raw_only))
            except Exception as exc:
                # Server paths and API error bodies must stay out of the browser.
                results.append((upload.name, [], {}))
                st.error(f"처리 실패 ({type(exc).__name__}). PDF와 서버 설정을 확인하세요.")

    results = st.session_state.get("results", [])
    if results:
        st.subheader("최근 실행 결과")
        if st.button("결과 지우기"):
            del st.session_state.results
            st.rerun()
    for index, (name, warnings, files) in enumerate(results):
        st.text(name)
        if not files:
            st.error("생성된 파일이 없습니다.")
        for warning in warnings:
            st.warning(warning)
        for number, (filename, data) in enumerate(files.items()):
            mime = "text/csv" if filename.endswith(".csv") else "text/markdown"
            st.download_button(filename, data, filename, mime, key=f"download_{index}_{number}")


if __name__ == "__main__":
    main()
