import csv
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError

import streamlit as st

from ai_proposal_cleaner import call_deepseek
from app import APP_TITLE, build_args, clean_pdf_with_progress, result_file_stem

MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash").strip()


def error_message(exc):
    # Only show known failure categories, never API response bodies or paths.
    cause = exc.__cause__ or exc
    if isinstance(cause, HTTPError):
        hint = {
            400: "요청 형식과 DEEPSEEK_MODEL 설정을 확인하세요.",
            401: "인증 실패. Streamlit Secrets의 DEEPSEEK_API_KEY를 확인하세요.",
            402: "DeepSeek 계정의 API 잔액이 부족합니다.",
            403: "접근이 거부됐습니다. API 사용 권한을 확인하세요.",
            404: "API 주소와 DEEPSEEK_MODEL 설정을 확인하세요.",
            422: "요청 매개변수와 모델 설정을 확인하세요.",
            429: "요청 한도에 도달했습니다. 잠시 후 다시 시도하세요.",
            500: "서버 오류입니다. 잠시 후 다시 시도하세요.",
            503: "서버가 혼잡합니다. 잠시 후 다시 시도하세요.",
        }.get(cause.code, "API 요청이 실패했습니다.")
        return f"DeepSeek HTTP {cause.code} · {hint}"
    if isinstance(cause, (URLError, ConnectionError, TimeoutError)):
        return "DeepSeek 연결에 실패했습니다. 잠시 후 다시 시도하세요."
    if isinstance(exc, RuntimeError) and str(exc).startswith("DeepSeek 응답이 길이 제한"):
        return "DeepSeek 응답이 길이 제한으로 잘렸습니다. 원문만 추출해 해당 구간을 확인하세요."
    if isinstance(exc, ValueError) and str(exc) == "검수 구간 없음":
        return "보장내용이나 보험금 지급관련 유의사항을 찾지 못했습니다."
    frame = exc.__traceback__
    while frame and frame.tb_next:
        frame = frame.tb_next
    location = f"{Path(frame.tb_frame.f_code.co_filename).stem}-{frame.tb_lineno}" if frame else "unknown"
    return f"처리 실패 · 진단 코드 {type(exc).__name__}/{location}"


def raw_csv(result):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["line_type", "text"])
    for key, label in [("raw", "보장내용"), ("payment_note_raw", "보험금지급유의사항")]:
        if result.get(key):
            for line in result[key].read_text(encoding="utf-8").splitlines():
                writer.writerow([label, line] if line else ["", ""])
    return output.getvalue().encode("utf-8-sig")


def process_upload(upload, api_key, raw_only):
    args = build_args(raw_only, 5000, 240, 5, True, MODEL)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        pdf = root / "source.pdf"
        pdf.write_bytes(upload.getbuffer())
        result = clean_pdf_with_progress(pdf, root / "result", args, api_key)
        if not result["pages"] and not result["payment_note_pages"]:
            raise ValueError("검수 구간 없음")
        stem = result_file_stem(Path(upload.name.replace("\\", "/")).name)[:70]
        data = raw_csv(result) if raw_only else result["csv"].read_bytes()
        filename = stem + ("_raw.csv" if raw_only else ".csv")
        return upload.name, result["warnings"], {filename: data}


def main():
    st.set_page_config(page_title=APP_TITLE, layout="centered")
    st.title("보험 제안서·설명서 검수")
    st.caption("웹앱 v1.4")
    st.caption("비식별 테스트용 · PDF는 서버에 업로드되며 AI 정리 시 추출 문구가 DeepSeek로 전송됩니다.")
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        st.warning("DeepSeek 키가 설정되지 않아 원문 추출만 가능합니다.")
    elif st.button("DeepSeek 연결 확인", help="PDF 없이 짧은 테스트 요청을 1회 전송합니다. API 비용이 발생할 수 있습니다."):
        try:
            reply = call_deepseek([{"role": "user", "content": "Reply only with OK."}], api_key, MODEL, 30)
        except Exception as exc:
            st.error(error_message(exc))
        else:
            if reply:
                st.success("DeepSeek 테스트 응답을 받았습니다.")
            else:
                st.warning("DeepSeek 응답이 비어 있습니다.")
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
                message = error_message(exc)
                results.append((upload.name, [message], {}))
                st.error(message)

    results = st.session_state.get("results", [])
    if results:
        st.subheader("최근 실행 결과")
        if st.button("결과 지우기"):
            del st.session_state.results
            st.rerun()
    for index, (name, warnings, files) in enumerate(results):
        st.text(name)
        if not files:
            st.error(warnings[0] if warnings else "생성된 파일이 없습니다.")
            continue
        for warning in warnings:
            st.warning(warning)
        for filename, data in files.items():
            if filename.endswith(".csv"):
                st.download_button("CSV 다운로드", data, filename, "text/csv", key=f"download_{index}")


if __name__ == "__main__":
    main()
