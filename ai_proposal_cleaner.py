#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


COVERAGE_START_MARKERS = (
    "■주계약보장내용",
    "■ 주계약",
    "■선택특약보장내용",
    "■ 선택특약",
    "주계약보장내용",
    "특약보장내용",
    "선택특약보장내용",
)
COVERAGE_END_MARKERS = (
    "■해약환급금",
    "■ 해약환급금",
    "■보험계약자",
    "■ 보험계약자",
    "해약환급금예시표",
    "보험가입시알아두셔야할사항",
)
PAYMENT_NOTE_START_MARKERS = (
    "■보험금지급관련유의사항",
    "■ 보험금 지급관련 유의사항",
    "보험금지급관련유의사항안내",
)
PAYMENT_NOTE_END_MARKERS = (
    "■보험계약자보호",
    "■ 보험계약자 보호",
    "■기타유의사항",
    "■ 기타 유의사항",
    "■축약된특약명칭",
    "■ 축약된 특약명칭",
    "■기본계약정보",
    "■ 기본계약정보",
    "■계약사항",
    "■ 계약사항",
    "■특약가입개요",
    "■ 특약 가입 개요",
    "■주계약보장내용",
    "■ 주계약 보장내용",
    "■해약환급금",
    "■ 해약환급금",
)
DEFAULT_MODEL = "deepseek-chat"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"


@dataclass
class PageText:
    page: int
    lines: list[str]


def compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def safe_output_name(pdf_path: Path) -> str:
    stem = unicodedata.normalize("NFC", pdf_path.stem)
    safe_name = re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", stem).strip("_")
    return safe_name or "proposal"


def default_output_dir(pdf_path: Path) -> Path:
    return Path("outputs") / f"{safe_output_name(pdf_path)}_ai"


def output_dir_for_pdf(pdf_path: Path, output_root: Path | None, multiple: bool) -> Path:
    if output_root is None:
        return default_output_dir(pdf_path)
    if multiple:
        return output_root / f"{safe_output_name(pdf_path)}_ai"
    return output_root


def load_dotenv(path: Path = Path(".env")) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def read_api_key(args_api_key: str | None) -> str | None:
    if args_api_key:
        return args_api_key.strip()

    env_values = load_dotenv()
    if env_values.get("DEEPSEEK_API_KEY"):
        return env_values["DEEPSEEK_API_KEY"].strip()

    if os.environ.get("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"].strip()

    return None


def clean_line(line: str) -> str:
    return line.replace("\u00a0", " ").strip()


def is_noise_line(line: str) -> bool:
    c = compact(line)
    if not c:
        return True
    if line.startswith("※"):
        return False
    if c.startswith(("보험모집인:", "상담사:", "담당자:", "연락처:", "소속:")):
        return True
    if c.startswith(("제작:상품개발부", "준법심의필")):
        return True
    if c in {"고객보관용", "(고객보관용)"}:
        return True
    if "소속" in line and "연락처" in line:
        return True
    if "발행일시" in line and "PAGE" in line:
        return True
    if line.startswith("담당자") or line.startswith("상품제안서번호"):
        return True
    if line in {"상담사 :", "연락처 :", "발행일시 :"}:
        return True
    if re.fullmatch(r"\d{2,4}-\d{2,4}-\d{4}", line):
        return True
    if re.fullmatch(r"\d{14,}", line):
        return True
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}", line):
        return True
    if re.fullmatch(r"\d+/\d+", line):
        return True
    if c.startswith("준법심의필"):
        return True
    if line.startswith("[제작:상품개발부]"):
        return True
    if c.startswith("본자료는상품설명서의요약된제안용문서"):
        return True
    if c.startswith("약서와함께수령하시기바랍니다"):
        return True
    return False


def extract_pdf_lines_by_coords(pdf_path: Path, gap_threshold: float = 1.3) -> list[PageText]:
    import fitz

    pages: list[PageText] = []
    with fitz.open(str(pdf_path)) as doc:
        for page_index, page in enumerate(doc, start=1):
            raw = page.get_text("rawdict", sort=True)
            page_lines: list[str] = []
            skip_footer_values = 0
            for block in raw.get("blocks", []):
                for line in block.get("lines", []):
                    chars = []
                    for span in line.get("spans", []):
                        chars.extend(span.get("chars", []))

                    text_parts: list[str] = []
                    prev_x1: float | None = None
                    for char in chars:
                        value = char.get("c", "")
                        if not value:
                            continue

                        x0, _, x1, _ = char["bbox"]
                        if prev_x1 is not None and value != " ":
                            gap = x0 - prev_x1
                            if gap > gap_threshold and text_parts and text_parts[-1] != " ":
                                text_parts.append(" ")

                        if value == " ":
                            if text_parts and text_parts[-1] != " ":
                                text_parts.append(" ")
                        else:
                            text_parts.append(value)
                        prev_x1 = x1

                    text = clean_line("".join(text_parts))
                    c = compact(text)
                    if c in {"상담사:", "연락처:", "발행일시:", "보험모집인:"}:
                        skip_footer_values = 4
                        continue
                    if skip_footer_values and not text.startswith("※"):
                        skip_footer_values -= 1
                        continue
                    if text.startswith("※"):
                        skip_footer_values = 0
                    if text and not is_noise_line(text):
                        page_lines.append(text)
            pages.append(PageText(page=page_index, lines=page_lines))
    return pages


def slice_coverage_pages(pages: list[PageText]) -> list[PageText]:
    sliced: list[PageText] = []
    in_coverage = False

    for page in pages:
        kept: list[str] = []
        ended_on_page = False
        for line in page.lines:
            c = compact(line)
            if any(compact(marker) in c for marker in COVERAGE_START_MARKERS):
                in_coverage = True

            if in_coverage and any(compact(marker) in c for marker in COVERAGE_END_MARKERS):
                in_coverage = False
                ended_on_page = True
                break

            if in_coverage:
                kept.append(line)

        has_coverage_signal = any(
            "급부명" in line or "지급사유" in line or "지급금액" in line or line.startswith("※")
            for line in kept
        )
        if kept and (not ended_on_page or has_coverage_signal):
            sliced.append(PageText(page=page.page, lines=kept))
    return sliced


def slice_payment_note_pages(pages: list[PageText]) -> list[PageText]:
    sliced: list[PageText] = []
    in_section = False

    for page in pages:
        kept: list[str] = []
        ended_on_page = False
        for line in page.lines:
            c = compact(line)
            if any(compact(marker) in c for marker in PAYMENT_NOTE_START_MARKERS):
                in_section = True

            if in_section and kept and any(compact(marker) in c for marker in PAYMENT_NOTE_END_MARKERS):
                in_section = False
                ended_on_page = True
                break

            if in_section:
                kept.append(line)

        has_note_signal = any(
            "보험금" in line or "유의사항" in line or line.startswith("○") or line.startswith("※")
            for line in kept
        )
        if kept and (not ended_on_page or has_note_signal):
            sliced.append(PageText(page=page.page, lines=kept))
    return sliced


def render_raw_pages(pages: list[PageText]) -> str:
    chunks: list[str] = []
    for page in pages:
        chunks.extend(page.lines)
        chunks.append("")
    return "\n".join(chunks).rstrip() + "\n"


def build_prompt(raw_text: str) -> list[dict[str, str]]:
    system = """당신은 보험 상품제안서 PDF 복사 텍스트를 검수용 텍스트로 정리하는 전문가입니다.

절대 원문 내용을 요약, 의역, 삭제, 추가, 교정하지 마세요.
보험 용어, 질병명, 금액, 기간, 비율, 괄호, 따옴표, 특약명, 주석 문구를 바꾸지 마세요.
`※`로 시작하는 주석은 검수 대상이므로 어떤 경우에도 삭제하거나 누락하지 마세요.
오직 PDF 복사/추출 과정에서 생긴 줄바꿈과 표 구조만 정리하세요.
확실하지 않은 부분은 원문 표현을 그대로 두세요."""

    user = f"""아래 원문은 상품제안서 PDF의 보장내용 구간을 추출한 것입니다.

정리 규칙:
1. PDF 폭 때문에 문장 중간에서 끊어진 줄은 이어붙입니다.
2. `※`로 시작하는 주석은 한 주석당 한 줄로 만듭니다. 다음 `※`가 나오기 전까지 같은 주석입니다.
3. 원문에 있는 모든 `※` 주석은 반드시 결과에 포함합니다. 페이지가 바뀌거나 머리말/꼬리말이 끼어 있어도 누락하지 마세요.
4. 보장내용 표는 특약명 아래에 급부명, 지급사유, 지급금액을 한 줄로 정리합니다.
5. 보장내용 줄 형식은 반드시 `[보장내용] 급부명: ... | 지급사유: ... | 지급금액: ...` 입니다.
6. 특약명 줄 형식은 `[특약] ...` 입니다.
7. 주석 줄 형식은 `[주석] ※ ...` 입니다.
8. 페이지 표시는 출력하지 마세요. `[p.10]` 같은 페이지 줄이나 접두어를 만들지 마세요.
9. 설명, 분석, 사과, 코드블록 없이 결과 텍스트만 출력하세요.

원문:
{raw_text}"""

    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_payment_note_prompt(raw_text: str) -> list[dict[str, str]]:
    system = """당신은 보험 상품설명서/상품제안서 PDF 복사 텍스트를 검수용 텍스트로 정리하는 전문가입니다.

절대 원문 내용을 요약, 의역, 삭제, 추가, 교정하지 마세요.
보험 용어, 질병명, 금액, 기간, 비율, 괄호, 따옴표, 특약명, 유의사항 문구를 바꾸지 마세요.
`※` 또는 `○`로 시작하는 유의사항은 검수 대상이므로 어떤 경우에도 삭제하거나 누락하지 마세요.
오직 PDF 복사/추출 과정에서 생긴 줄바꿈, 띄어쓰기, 표 구조만 정리하세요.
확실하지 않은 부분은 원문 표현을 그대로 두세요."""

    user = f"""아래 원문은 상품설명서 또는 상품제안서 PDF의 `보험금 지급관련 유의사항` 구간을 추출한 것입니다.

정리 규칙:
1. PDF 폭 때문에 문장 중간에서 끊어진 줄은 이어붙입니다.
2. PDF 추출 과정에서 붙어버린 한글 띄어쓰기는 자연스럽게 복원합니다.
3. `구분`에 해당하는 항목명과 그 아래 `○`, `※`, 번호 문구를 연결합니다.
4. 유의사항 문구는 한 항목당 한 줄로 만듭니다.
5. 원문에 있는 모든 `○`, `※`, 번호 유의사항은 반드시 결과에 포함합니다. 페이지가 바뀌거나 머리말/꼬리말이 끼어 있어도 누락하지 마세요.
6. 결과 줄 형식은 반드시 `[보험금지급유의사항] 구분: ... | 문구: ...` 입니다.
7. 페이지 표시는 출력하지 마세요. `[p.15]` 같은 페이지 줄이나 접두어를 만들지 마세요.
8. 제목, 머리말, 설명, 분석, 사과, 코드블록 없이 결과 텍스트만 출력하세요.

원문:
{raw_text}"""

    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def call_deepseek(messages: list[dict[str, str]], api_key: str, model: str, timeout: int) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 8000,
        "stream": False,
    }
    if model == "deepseek-flash":
        payload["thinking"] = {"type": "disabled"}
        payload["max_tokens"] = 16000
    request = urllib.request.Request(
        DEEPSEEK_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"DeepSeek API HTTP {exc.code}: {body}") from exc

    choice = data["choices"][0]
    content = choice["message"]["content"].strip()
    if choice.get("finish_reason") == "length":
        raise RuntimeError(
            "DeepSeek 응답이 길이 제한으로 잘렸습니다. --max-chars 값을 더 낮춰 다시 실행하세요."
        )
    return content


def call_deepseek_with_retry(
    messages: list[dict[str, str]],
    api_key: str,
    model: str,
    timeout: int,
    retries: int,
) -> str:
    retryable_errors = (
        ConnectionError,
        ConnectionResetError,
        TimeoutError,
        socket.timeout,
        urllib.error.URLError,
    )
    for attempt in range(1, retries + 2):
        try:
            return call_deepseek(messages, api_key, model, timeout)
        except retryable_errors as exc:
            if attempt > retries:
                raise RuntimeError(f"DeepSeek 연결 오류가 반복되어 중단합니다: {exc}") from exc
            wait_seconds = min(2 ** attempt, 30)
            print(f"DeepSeek 연결 오류, {wait_seconds}초 후 재시도합니다. ({attempt}/{retries})", flush=True)
            time.sleep(wait_seconds)


def count_marker_lines(text: str, markers: tuple[str, ...], line_start_only: bool) -> int:
    count = 0
    for line in text.splitlines():
        stripped = line.lstrip()
        if line_start_only:
            if stripped.startswith(markers):
                count += 1
        elif any(marker in stripped for marker in markers):
            count += 1
    return count


def validate_required_markers(
    raw_text: str,
    cleaned_text: str,
    markers: tuple[str, ...],
    section_name: str,
) -> str | None:
    raw_count = count_marker_lines(raw_text, markers, line_start_only=True)
    cleaned_count = count_marker_lines(cleaned_text, markers, line_start_only=False)
    if cleaned_count < raw_count:
        marker_text = ", ".join(markers)
        marker_label = "필수 주석" if markers == ("※",) else "필수 유의사항 항목"
        return (
            f"{section_name} 정리 결과에서 {marker_label} 표식({marker_text})이 누락되었습니다. "
            f"원문 {raw_count}개, 결과 {cleaned_count}개입니다."
        )
    return None


def remove_page_markers(text: str) -> str:
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if line.startswith("[p."):
            _, separator, rest = line.partition("]")
            if separator:
                line = rest.strip()
        if line:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines) + "\n"


def is_retry_split_boundary(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith(("※", "○", "①", "②", "③", "④", "⑤", "⑥")):
        return False
    if stripped in {"급부명", "지급사유", "지급금액"}:
        return False
    if "이 특약" in stripped or "특약의" in stripped:
        return False
    if "특약" in stripped and len(stripped) <= 90 and ("_" in stripped or "갱신" in stripped or stripped.endswith("특약")):
        return True
    if stripped.endswith("주계약") and len(stripped) <= 90:
        return True
    return False


def split_raw_text_for_retry(
    raw_text: str,
    max_chars: int = 3200,
    marker_boundaries: tuple[str, ...] = (),
) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    current_len = 0
    current_marker_count = 0

    for line in raw_text.splitlines():
        stripped = line.lstrip()
        line_len = len(line) + 1
        is_marker_boundary = bool(marker_boundaries and stripped.startswith(marker_boundaries))
        should_split = current and (
            current_len + line_len > max_chars or (current_len >= 350 and is_retry_split_boundary(line))
            or (is_marker_boundary and current_marker_count >= 3)
        )
        if should_split:
            parts.append("\n".join(current).strip() + "\n")
            current = []
            current_len = 0
            current_marker_count = 0
        current.append(line)
        current_len += line_len
        if marker_boundaries and stripped.startswith(marker_boundaries):
            current_marker_count += 1

    if current:
        parts.append("\n".join(current).strip() + "\n")
    return [part for part in parts if part.strip()]


def call_deepseek_validated(
    raw_text: str,
    prompt_builder,
    api_key: str,
    model: str,
    timeout: int,
    retries: int,
    required_markers: tuple[str, ...],
    section_name: str,
) -> str:
    cleaned = call_deepseek_with_retry(prompt_builder(raw_text), api_key, model, timeout, retries)
    validate_required_markers(raw_text, cleaned, required_markers, section_name)
    return cleaned


def split_for_ai(pages: list[PageText], max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[PageText] = []
    current_len = 0

    for page in pages:
        rendered = render_raw_pages([page])
        if current and current_len + len(rendered) > max_chars:
            chunks.append(render_raw_pages(current))
            current = []
            current_len = 0
        current.append(page)
        current_len += len(rendered)

    if current:
        chunks.append(render_raw_pages(current))
    return chunks


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def list_pdf_files(input_path: Path, pattern: str) -> list[Path]:
    if input_path.is_file():
        if input_path.suffix.lower() != ".pdf":
            raise SystemExit(f"PDF 파일이 아닙니다: {input_path}")
        return [input_path]

    if input_path.is_dir():
        pdfs = sorted(path for path in input_path.glob(pattern) if path.is_file() and path.suffix.lower() == ".pdf")
        if not pdfs:
            raise SystemExit(f"폴더에 조건과 일치하는 PDF 파일이 없습니다: {input_path} / {pattern}")
        return pdfs

    raise SystemExit(f"파일 또는 폴더를 찾을 수 없습니다: {input_path}")


def process_pdf(pdf_path: Path, output_dir: Path, args: argparse.Namespace, api_key: str | None) -> None:
    pages = slice_coverage_pages(extract_pdf_lines_by_coords(pdf_path))
    raw_text = render_raw_pages(pages)

    write_text(output_dir / "raw_coverage.md", raw_text)

    if args.raw_only:
        print(f"[{pdf_path.name}] pages: {len(pages)}")
        print(f"[{pdf_path.name}] raw: {output_dir / 'raw_coverage.md'}")
        return

    if not api_key:
        raise SystemExit("DeepSeek API 키가 없습니다. .env 파일의 DEEPSEEK_API_KEY 또는 --api-key를 사용하세요.")

    ai_outputs: list[str] = []
    marker_warnings: list[str] = []
    raw_chunks = split_for_ai(pages, args.max_chars)
    if args.limit_chunks:
        raw_chunks = raw_chunks[: args.limit_chunks]
    chunks_dir = output_dir / "chunks"
    for index, chunk in enumerate(raw_chunks, start=1):
        raw_chunk_path = chunks_dir / f"raw_{index:03d}.md"
        cleaned_chunk_path = chunks_dir / f"cleaned_{index:03d}.md"
        write_text(raw_chunk_path, chunk)

        if cleaned_chunk_path.exists() and cleaned_chunk_path.stat().st_size > 0 and not args.no_resume:
            print(f"[{pdf_path.name}] 기존 청크 사용: {index}/{len(raw_chunks)}", flush=True)
            result = cleaned_chunk_path.read_text(encoding="utf-8").strip()
            warning = validate_required_markers(chunk, result, ("※",), "보장내용")
            if warning:
                marker_warnings.append(f"보장내용 청크 {index}: {warning}")
            ai_outputs.append(result)
            continue

        print(f"[{pdf_path.name}] DeepSeek 정리 중: {index}/{len(raw_chunks)}", flush=True)
        result = call_deepseek_validated(
            chunk,
            build_prompt,
            api_key,
            args.model,
            args.timeout,
            args.retries,
            ("※",),
            "보장내용",
        )
        warning = validate_required_markers(chunk, result, ("※",), "보장내용")
        if warning:
            marker_warnings.append(f"보장내용 청크 {index}: {warning}")
        ai_outputs.append(result)
        write_text(cleaned_chunk_path, result + "\n")
        time.sleep(0.2)

    cleaned = remove_page_markers("\n\n".join(ai_outputs).strip() + "\n")
    write_text(output_dir / "ai_winmerge.md", cleaned)
    if marker_warnings:
        write_text(output_dir / "marker_warnings.md", "\n".join(f"- {warning}" for warning in marker_warnings) + "\n")

    print(f"[{pdf_path.name}] pages: {len(pages)}")
    print(f"[{pdf_path.name}] chunks: {len(raw_chunks)}")
    print(f"[{pdf_path.name}] raw: {output_dir / 'raw_coverage.md'}")
    print(f"[{pdf_path.name}] cleaned: {output_dir / 'ai_winmerge.md'}")
    if marker_warnings:
        print(f"[{pdf_path.name}] marker warnings: {output_dir / 'marker_warnings.md'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract proposal coverage text and clean it with DeepSeek.")
    parser.add_argument("input", type=Path, help="상품제안서 PDF 파일 또는 PDF들이 들어있는 폴더")
    parser.add_argument("-o", "--output-dir", type=Path, help="결과 저장 폴더")
    parser.add_argument("--pattern", default="*.pdf", help="폴더 입력 시 처리할 PDF 파일명 패턴 기본값: *.pdf")
    parser.add_argument("--raw-only", action="store_true", help="DeepSeek 없이 raw_coverage.md만 생성합니다.")
    parser.add_argument("--deepseek", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"DeepSeek 모델명 기본값: {DEFAULT_MODEL}")
    parser.add_argument("--api-key", help="DeepSeek API 키")
    parser.add_argument("--max-chars", type=int, default=5000, help="AI 요청 1개당 최대 원문 글자 수")
    parser.add_argument("--limit-chunks", type=int, help="테스트용으로 처리할 청크 수를 제한합니다.")
    parser.add_argument("--timeout", type=int, default=120, help="API 요청 타임아웃 초")
    parser.add_argument("--retries", type=int, default=3, help="DeepSeek 연결 오류 재시도 횟수")
    parser.add_argument("--no-resume", action="store_true", help="기존 cleaned 청크를 재사용하지 않고 다시 처리합니다.")
    args = parser.parse_args()

    input_path = args.input.expanduser().resolve()
    pdf_paths = list_pdf_files(input_path, args.pattern)
    output_root = args.output_dir.expanduser() if args.output_dir else None
    api_key = None if args.raw_only else read_api_key(args.api_key)

    print(f"처리 대상 PDF: {len(pdf_paths)}개")
    for pdf_path in pdf_paths:
        output_dir = output_dir_for_pdf(pdf_path, output_root, multiple=len(pdf_paths) > 1)
        process_pdf(pdf_path, output_dir, args, api_key)


if __name__ == "__main__":
    main()
