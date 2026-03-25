"""
US Social Science Paper Crawling + Korean Translation

[사용법]
  python us_paper_crawl.py

[기능]
  - 다중 DB 검색: OpenAlex, Semantic Scholar, ERIC, PubMed Central
  - Unpaywall DOI → OA PDF URL 탐색
  - Full Text PDF 다운로드 + pdfplumber 텍스트 추출
  - PMC XML 본문 직접 추출
  - 초록/본문 line-by-line 한국어 번역 (googletrans)
  - 결과: metadata.csv + 번역 TXT + 번역 PDF 파일

[출력 구조]
  results/{keyword}/
  ├── metadata.csv
  ├── abstracts_translated.csv
  ├── PDF/
  └── translated/
      ├── 001_title.txt          (텍스트 버전)
      ├── 001_title_translated.pdf  (영한 병렬 PDF)
      └── ...
"""
import os, sys, re, time, json, csv

# ── Windows 콘솔 인코딩 안전 출력 ──
_builtin_print = print

def safe_print(*args, **kwargs):
    """Windows cp949 콘솔에서도 안전하게 출력 (flush=True 강제)"""
    kwargs['flush'] = True
    try:
        _builtin_print(*args, **kwargs)
    except UnicodeEncodeError:
        text = " ".join(str(a) for a in args)
        kwargs.pop('end', None)
        kwargs.pop('sep', None)
        _builtin_print(text.encode('ascii', 'replace').decode('ascii'), **kwargs)

print = safe_print

import requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

import pandas as pd
import pdfplumber
from bs4 import BeautifulSoup
from fpdf import FPDF

# googletrans 임포트 (번역 실패해도 나머지 기능 동작)
try:
    from googletrans import Translator
    translator = Translator()
    HAS_TRANSLATOR = True
except ImportError:
    HAS_TRANSLATOR = False
    print("[경고] googletrans 미설치 - 번역 기능 비활성화")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  설정
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
BASE_DIR = r"H:\1_1_1_byungsun\0_0_개인\크롤링"
MAX_RESULTS_PER_DB = 10       # DB당 최대 검색 수
YEAR_FROM = 2000              # 검색 시작 연도
YEAR_TO   = 2025              # 검색 종료 연도
TRANSLATE_DELAY = 0.5         # 번역 API 딜레이 (초)
UNPAYWALL_EMAIL = "research@example.com"  # Unpaywall API용 이메일
KOREAN_FONT = r"C:\Windows\Fonts\malgun.ttf"  # 맑은 고딕 (한국어 PDF용)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  유틸리티 함수
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def sanitize(name):
    """파일명에 사용할 수 없는 문자를 제거"""
    name = re.sub(r'[\\/:*?"<>|\n\r\t]', '', name).strip()
    return name[:120] if len(name) > 120 else name


def setup_dirs(keyword):
    """결과 저장 디렉토리 생성"""
    safe_kw = sanitize(keyword)
    result_dir = os.path.join(BASE_DIR, "results", safe_kw)
    pdf_dir = os.path.join(result_dir, "PDF")
    trans_dir = os.path.join(result_dir, "translated")
    for d in [result_dir, pdf_dir, trans_dir]:
        os.makedirs(d, exist_ok=True)
    return result_dir, pdf_dir, trans_dir


def make_session():
    """requests 세션 생성 (공통 헤더)"""
    s = requests.Session()
    s.headers.update({
        "User-Agent": "USPaperCrawler/1.0 (research; mailto:research@example.com)"
    })
    s.verify = True
    return s


http = make_session()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  DB별 검색 함수
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def search_openalex(keyword, max_results=10):
    """OpenAlex API 검색 - 무료, 메타데이터 + OA full text 링크"""
    print(f"  [OpenAlex] 검색 중: {keyword}")
    results = []
    try:
        url = "https://api.openalex.org/works"
        params = {
            "search": keyword,
            "filter": f"publication_year:{YEAR_FROM}-{YEAR_TO},type:article",
            "sort": "relevance_score:desc",
            "per_page": min(max_results, 50),
            "mailto": UNPAYWALL_EMAIL,
        }
        resp = http.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        for work in data.get("results", [])[:max_results]:
            doi = work.get("doi", "") or ""
            if doi.startswith("https://doi.org/"):
                doi = doi.replace("https://doi.org/", "")

            # OA PDF URL 탐색
            pdf_url = ""
            oa = work.get("open_access", {})
            if oa.get("oa_url"):
                pdf_url = oa["oa_url"]
            # best_oa_location에서 PDF URL
            best_loc = work.get("best_oa_location") or {}
            if best_loc.get("pdf_url"):
                pdf_url = best_loc["pdf_url"]

            # 저자 추출
            authors = []
            for auth in work.get("authorships", [])[:5]:
                name = auth.get("author", {}).get("display_name", "")
                if name:
                    authors.append(name)

            # 초록 (inverted index → 텍스트 복원)
            abstract = ""
            abs_inv = work.get("abstract_inverted_index")
            if abs_inv:
                abstract = _restore_abstract_from_inverted_index(abs_inv)

            results.append({
                "title": work.get("title", ""),
                "authors": "; ".join(authors),
                "year": str(work.get("publication_year", "")),
                "doi": doi,
                "abstract": abstract,
                "source_db": "OpenAlex",
                "pdf_url": pdf_url,
                "journal": work.get("primary_location", {}).get("source", {}).get("display_name", "") if work.get("primary_location") else "",
            })

        print(f"  [OpenAlex] {len(results)}건 검색 완료")
    except Exception as e:
        print(f"  [OpenAlex] 검색 실패: {e}")
    return results


def _restore_abstract_from_inverted_index(inv_index):
    """OpenAlex inverted index 형태의 초록을 텍스트로 복원"""
    if not inv_index:
        return ""
    word_positions = []
    for word, positions in inv_index.items():
        for pos in positions:
            word_positions.append((pos, word))
    word_positions.sort(key=lambda x: x[0])
    return " ".join(w for _, w in word_positions)


def search_semantic_scholar(keyword, max_results=10):
    """Semantic Scholar API 검색 - 무료, 초록 + PDF 링크"""
    print(f"  [Semantic Scholar] 검색 중: {keyword}")
    results = []
    try:
        url = "https://api.semanticscholar.org/graph/v1/paper/search"
        params = {
            "query": keyword,
            "limit": min(max_results, 100),
            "fields": "title,authors,year,abstract,externalIds,openAccessPdf,journal",
            "year": f"{YEAR_FROM}-{YEAR_TO}",
        }
        resp = http.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        for paper in data.get("data", [])[:max_results]:
            doi = ""
            ext_ids = paper.get("externalIds") or {}
            if ext_ids.get("DOI"):
                doi = ext_ids["DOI"]

            pdf_url = ""
            oa_pdf = paper.get("openAccessPdf") or {}
            if oa_pdf.get("url"):
                pdf_url = oa_pdf["url"]

            authors = []
            for auth in (paper.get("authors") or [])[:5]:
                name = auth.get("name", "")
                if name:
                    authors.append(name)

            journal_name = ""
            journal_info = paper.get("journal") or {}
            if journal_info.get("name"):
                journal_name = journal_info["name"]

            results.append({
                "title": paper.get("title", ""),
                "authors": "; ".join(authors),
                "year": str(paper.get("year", "")),
                "doi": doi,
                "abstract": paper.get("abstract", "") or "",
                "source_db": "SemanticScholar",
                "pdf_url": pdf_url,
                "journal": journal_name,
            })

        print(f"  [Semantic Scholar] {len(results)}건 검색 완료")
    except Exception as e:
        print(f"  [Semantic Scholar] 검색 실패: {e}")
    return results


def search_eric(keyword, max_results=10):
    """ERIC API 검색 - 교육학 전문, 무료"""
    print(f"  [ERIC] 검색 중: {keyword}")
    results = []
    try:
        url = "https://api.ies.ed.gov/eric/"
        params = {
            "search": keyword,
            "format": "json",
            "rows": min(max_results, 200),
            "start": 0,
        }
        resp = http.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        docs = data.get("response", {}).get("docs", [])
        for doc in docs[:max_results]:
            # ERIC ID로 full text URL 생성
            eric_id = doc.get("id", "")
            pdf_url = ""
            if doc.get("pdfurl"):
                pdf_url = doc["pdfurl"]
            elif eric_id.startswith("ED"):
                pdf_url = f"https://files.eric.ed.gov/fulltext/{eric_id}.pdf"

            year = doc.get("publicationdateyear", "")

            results.append({
                "title": doc.get("title", ""),
                "authors": "; ".join(doc.get("author", [])),
                "year": str(year),
                "doi": doc.get("doi", "") or "",
                "abstract": doc.get("description", "") or "",
                "source_db": "ERIC",
                "pdf_url": pdf_url,
                "journal": doc.get("source", "") or "",
            })

        print(f"  [ERIC] {len(results)}건 검색 완료")
    except Exception as e:
        print(f"  [ERIC] 검색 실패: {e}")
    return results


def search_pmc(keyword, max_results=10):
    """PubMed Central (PMC) E-utilities 검색 - OA full text"""
    print(f"  [PMC] 검색 중: {keyword}")
    results = []
    try:
        # Step 1: ESearch - PMC ID 검색
        esearch_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
        params = {
            "db": "pmc",
            "term": f"{keyword} AND open access[filter]",
            "retmax": min(max_results, 100),
            "retmode": "json",
            "mindate": str(YEAR_FROM),
            "maxdate": str(YEAR_TO),
            "datetype": "pdat",
        }
        resp = http.get(esearch_url, params=params, timeout=30)
        resp.raise_for_status()
        id_list = resp.json().get("esearchresult", {}).get("idlist", [])

        if not id_list:
            print(f"  [PMC] 검색 결과 없음")
            return results

        # Step 2: ESummary - 메타데이터 가져오기
        esummary_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
        params = {
            "db": "pmc",
            "id": ",".join(id_list[:max_results]),
            "retmode": "json",
        }
        resp = http.get(esummary_url, params=params, timeout=30)
        resp.raise_for_status()
        summary_data = resp.json().get("result", {})

        for pmcid in id_list[:max_results]:
            doc = summary_data.get(pmcid, {})
            if not doc or isinstance(doc, str):
                continue

            doi = ""
            article_ids = doc.get("articleids", [])
            for aid in article_ids:
                if aid.get("idtype") == "doi":
                    doi = aid.get("value", "")
                    break

            authors = []
            for auth in doc.get("authors", [])[:5]:
                name = auth.get("name", "")
                if name:
                    authors.append(name)

            # PMC full text XML URL
            pmc_full_id = f"PMC{pmcid}"
            pdf_url = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmc_full_id}/pdf/"

            results.append({
                "title": doc.get("title", ""),
                "authors": "; ".join(authors),
                "year": str(doc.get("pubdate", ""))[:4],
                "doi": doi,
                "abstract": "",  # ESummary에 초록 없음, 나중에 full text에서 추출
                "source_db": "PMC",
                "pdf_url": pdf_url,
                "journal": doc.get("fulljournalname", "") or doc.get("source", ""),
                "pmcid": pmc_full_id,
            })

        print(f"  [PMC] {len(results)}건 검색 완료")
    except Exception as e:
        print(f"  [PMC] 검색 실패: {e}")
    return results


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  Unpaywall - DOI로 OA PDF URL 탐색
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def find_oa_pdf_via_unpaywall(doi):
    """Unpaywall API: DOI → OA PDF URL"""
    if not doi:
        return ""
    try:
        url = f"https://api.unpaywall.org/v2/{doi}"
        params = {"email": UNPAYWALL_EMAIL}
        resp = http.get(url, params=params, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            best = data.get("best_oa_location") or {}
            if best.get("url_for_pdf"):
                return best["url_for_pdf"]
            if best.get("url"):
                return best["url"]
    except:
        pass
    return ""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  중복 제거
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def deduplicate(papers):
    """DOI 기반 중복 제거 (DOI 없으면 제목 기준)"""
    seen_doi = set()
    seen_title = set()
    unique = []
    for p in papers:
        doi = p.get("doi", "").strip().lower()
        title = p.get("title", "").strip().lower()

        if doi:
            if doi in seen_doi:
                continue
            seen_doi.add(doi)
        else:
            if title in seen_title:
                continue
            seen_title.add(title)

        unique.append(p)
    return unique


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  PDF 다운로드
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def download_pdf(url, filepath):
    """PDF 다운로드 (requests 기반)"""
    if not url:
        return False
    try:
        resp = http.get(url, timeout=60, stream=True, allow_redirects=True)
        content_type = resp.headers.get("content-type", "").lower()

        # PDF 응답 확인
        if resp.status_code == 200 and len(resp.content) > 1000:
            # PDF 시그니처 확인
            if resp.content[:5] == b'%PDF-' or 'pdf' in content_type:
                with open(filepath, 'wb') as f:
                    f.write(resp.content)
                return True
            # HTML 응답인 경우 (리디렉트된 랜딩 페이지)
            if 'html' in content_type:
                return False
            # 기타 바이너리 (PDF일 수도 있음)
            if len(resp.content) > 10000:
                with open(filepath, 'wb') as f:
                    f.write(resp.content)
                return True
    except Exception as e:
        print(f"       다운로드 실패: {e}")
    return False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  PMC XML에서 Full Text 추출
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def fetch_pmc_fulltext(pmcid):
    """PMC OA XML에서 본문 텍스트 추출"""
    if not pmcid:
        return "", ""
    try:
        url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
        params = {"db": "pmc", "id": pmcid.replace("PMC", ""), "rettype": "xml"}
        resp = http.get(url, params=params, timeout=30)
        if resp.status_code != 200:
            return "", ""

        soup = BeautifulSoup(resp.content, "lxml-xml")

        # 초록 추출
        abstract = ""
        abs_el = soup.find("abstract")
        if abs_el:
            abstract = abs_el.get_text(separator=" ", strip=True)

        # 본문 추출
        body = ""
        body_el = soup.find("body")
        if body_el:
            paragraphs = body_el.find_all("p")
            body = "\n\n".join(p.get_text(separator=" ", strip=True) for p in paragraphs)

        return abstract, body
    except Exception as e:
        print(f"       PMC XML 추출 실패: {e}")
    return "", ""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  PDF 텍스트 추출
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def extract_text_from_pdf(filepath):
    """pdfplumber로 PDF에서 텍스트 추출"""
    if not os.path.exists(filepath):
        return ""
    try:
        text_parts = []
        with pdfplumber.open(filepath) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(page_text)
        return "\n\n".join(text_parts)
    except Exception as e:
        print(f"       PDF 텍스트 추출 실패: {e}")
    return ""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  한국어 번역
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def split_into_sentences(text):
    """텍스트를 문장 단위로 분리"""
    # 마침표, 물음표, 느낌표 뒤에 공백이 오면 분리
    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    return [s.strip() for s in sentences if s.strip()]


def translate_text(text, src='en', dest='ko', max_retries=3):
    """텍스트 번역 (재시도 포함)"""
    if not HAS_TRANSLATOR or not text or not text.strip():
        return ""
    # googletrans 최대 길이 제한
    if len(text) > 4500:
        text = text[:4500]
    for attempt in range(max_retries):
        try:
            result = translator.translate(text, src=src, dest=dest)
            return result.text
        except Exception as e:
            if attempt < max_retries - 1:
                wait = (attempt + 1) * 2
                time.sleep(wait)
            else:
                return f"[번역 실패: {e}]"
    return ""


def translate_line_by_line(text, src='en', dest='ko'):
    """
    line by line 번역: 원문 + 번역을 병렬 배치
    반환: [(원문, 번역), ...]
    """
    if not text or not text.strip():
        return []

    # 단락 분리
    paragraphs = re.split(r'\n\s*\n', text.strip())
    translated_pairs = []

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        sentences = split_into_sentences(para)
        for sent in sentences:
            if not sent:
                continue
            kr = translate_text(sent, src=src, dest=dest)
            translated_pairs.append((sent, kr))
            time.sleep(TRANSLATE_DELAY)

    return translated_pairs


def save_translated_text(pairs, filepath, title="", metadata=None):
    """번역 결과를 TXT 파일로 저장 (영문 원문 + 한국어 번역 병렬)"""
    with open(filepath, 'w', encoding='utf-8') as f:
        if title:
            f.write(f"{'='*70}\n")
            f.write(f"  {title}\n")
            f.write(f"{'='*70}\n\n")

        if metadata:
            f.write(f"Authors: {metadata.get('authors', '')}\n")
            f.write(f"Year: {metadata.get('year', '')}\n")
            f.write(f"Journal: {metadata.get('journal', '')}\n")
            f.write(f"DOI: {metadata.get('doi', '')}\n")
            f.write(f"Source: {metadata.get('source_db', '')}\n")
            f.write(f"\n{'─'*70}\n\n")

        for i, (en, ko) in enumerate(pairs, 1):
            f.write(f"[{i:03d}] {en}\n")
            f.write(f"  → {ko}\n\n")


def save_translated_pdf(pairs, filepath, title="", metadata=None):
    """
    번역 결과를 PDF로 저장 (영문 원문 + 한국어 번역 line-by-line 병렬)
    - 영문: 검정색, 한국어: 파란색
    - 맑은 고딕 폰트 사용 (한국어 지원)
    """
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_left_margin(15)
    pdf.set_right_margin(15)
    W = 180  # 텍스트 영역 너비 (210 - 15*2)

    # 맑은 고딕 폰트 등록 (한국어 + 영어 모두 지원)
    if os.path.exists(KOREAN_FONT):
        pdf.add_font("MalgunGothic", "", KOREAN_FONT)
        pdf.add_font("MalgunGothic", "B", r"C:\Windows\Fonts\malgunbd.ttf")
        font_name = "MalgunGothic"
    else:
        font_name = "Helvetica"

    pdf.add_page()

    # ── 제목 ──
    if title:
        pdf.set_font(font_name, "B", 14)
        pdf.set_text_color(0, 0, 0)
        pdf.set_x(15)
        pdf.multi_cell(W, 7, title)
        pdf.ln(3)

    # ── 메타데이터 ──
    if metadata:
        pdf.set_font(font_name, "", 9)
        pdf.set_text_color(100, 100, 100)
        meta_lines = [
            f"Authors: {metadata.get('authors', '')}",
            f"Year: {metadata.get('year', '')}  |  Journal: {metadata.get('journal', '')}",
            f"DOI: {metadata.get('doi', '')}  |  Source: {metadata.get('source_db', '')}",
        ]
        for line in meta_lines:
            pdf.set_x(15)
            pdf.multi_cell(W, 5, line)
        pdf.ln(2)
        # 구분선
        pdf.set_draw_color(180, 180, 180)
        pdf.line(15, pdf.get_y(), 195, pdf.get_y())
        pdf.ln(5)

    # ── 영한 병렬 텍스트 ──
    idx = 0
    for en, ko in pairs:
        # 섹션 헤더 (=== 로 시작하는 경우)
        if en.startswith("==="):
            pdf.ln(5)
            pdf.set_font(font_name, "B", 11)
            pdf.set_text_color(0, 80, 0)
            pdf.set_x(15)
            pdf.multi_cell(W, 6, en.strip("= "))
            pdf.ln(3)
            continue

        # 빈 줄 (단락 구분)
        if not en and not ko:
            pdf.ln(3)
            continue

        idx += 1

        # 영문 원문 (검정)
        pdf.set_font(font_name, "", 10)
        pdf.set_text_color(0, 0, 0)
        pdf.set_x(15)
        pdf.multi_cell(W, 5, f"[{idx:03d}] {en}")

        # 한국어 번역 (파란색, 약간 들여쓰기)
        if ko:
            pdf.set_font(font_name, "", 10)
            pdf.set_text_color(0, 50, 180)
            pdf.set_x(20)
            pdf.multi_cell(W - 5, 5, f">> {ko}")

        pdf.ln(2)

    try:
        pdf.output(filepath)
        return True
    except Exception as e:
        print(f"       PDF 저장 실패: {e}")
        return False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  메인 실행
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def main():
    print("=" * 60)
    print("  US Social Science Paper Crawl + Korean Translation")
    print("=" * 60)
    print()

    # ── 사용자 입력 ──
    keyword = input("  검색 키워드 (영어): ").strip()
    if not keyword:
        print("  키워드가 비어있습니다. 종료.")
        return

    max_input = input(f"  DB당 최대 논문 수 [{MAX_RESULTS_PER_DB}]: ").strip()
    max_results = int(max_input) if max_input.isdigit() else MAX_RESULTS_PER_DB

    print()
    print(f"  키워드: {keyword}")
    print(f"  DB당 최대: {max_results}건")
    print(f"  연도 범위: {YEAR_FROM}-{YEAR_TO}")
    print()

    # ── 디렉토리 생성 ──
    result_dir, pdf_dir, trans_dir = setup_dirs(keyword)
    print(f"  저장 위치: {result_dir}")
    print()

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  1단계: 멀티 DB 검색
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print("=" * 60)
    print("  [1단계] 멀티 DB 검색")
    print("=" * 60)

    all_papers = []

    # OpenAlex
    papers = search_openalex(keyword, max_results)
    all_papers.extend(papers)

    # Semantic Scholar
    time.sleep(1)
    papers = search_semantic_scholar(keyword, max_results)
    all_papers.extend(papers)

    # ERIC
    time.sleep(1)
    papers = search_eric(keyword, max_results)
    all_papers.extend(papers)

    # PMC
    time.sleep(1)
    papers = search_pmc(keyword, max_results)
    all_papers.extend(papers)

    print()
    print(f"  총 검색 결과: {len(all_papers)}건")

    # ── 중복 제거 ──
    all_papers = deduplicate(all_papers)
    print(f"  중복 제거 후: {len(all_papers)}건")

    if not all_papers:
        print("  검색 결과가 없습니다. 종료.")
        return

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  2단계: Unpaywall로 OA PDF URL 보충
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print()
    print("=" * 60)
    print("  [2단계] Unpaywall OA PDF URL 탐색")
    print("=" * 60)

    unpaywall_found = 0
    for i, paper in enumerate(all_papers):
        if not paper.get("pdf_url") and paper.get("doi"):
            pdf_url = find_oa_pdf_via_unpaywall(paper["doi"])
            if pdf_url:
                paper["pdf_url"] = pdf_url
                unpaywall_found += 1
                print(f"  [Unpaywall] DOI {paper['doi'][:40]} -> OA URL 발견")
            time.sleep(0.3)

    print(f"  Unpaywall 추가 발견: {unpaywall_found}건")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  3단계: 메타데이터 CSV 저장
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print()
    print("=" * 60)
    print("  [3단계] 메타데이터 저장")
    print("=" * 60)

    # 순번 부여
    for i, paper in enumerate(all_papers, 1):
        paper["no"] = i

    csv_path = os.path.join(result_dir, "metadata.csv")
    df = pd.DataFrame(all_papers)
    cols = ["no", "title", "authors", "year", "doi", "journal", "source_db", "pdf_url", "abstract"]
    for c in cols:
        if c not in df.columns:
            df[c] = ""
    df[cols].to_csv(csv_path, index=False, encoding="utf-8-sig")
    print(f"  metadata.csv 저장: {len(all_papers)}건")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  4단계: Full Text 다운로드 + 텍스트 추출
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print()
    print("=" * 60)
    print("  [4단계] PDF 다운로드 + 텍스트 추출")
    print("=" * 60)

    dl_count = 0
    dl_fail = 0
    text_count = 0

    for paper in all_papers:
        no = paper["no"]
        title = paper.get("title", "Unknown")
        pdf_url = paper.get("pdf_url", "")
        doi = paper.get("doi", "")
        pmcid = paper.get("pmcid", "")
        source_db = paper.get("source_db", "")

        print(f"\n  [{no:03d}] ({paper.get('year','')}) {title[:55]}")

        fulltext = ""
        abstract = paper.get("abstract", "")

        # PMC: XML에서 직접 full text 추출
        if source_db == "PMC" and pmcid:
            print(f"       PMC XML 추출 시도: {pmcid}")
            pmc_abstract, pmc_body = fetch_pmc_fulltext(pmcid)
            if pmc_abstract and not abstract:
                abstract = pmc_abstract
                paper["abstract"] = abstract
            if pmc_body:
                fulltext = pmc_body
                text_count += 1
                print(f"       PMC XML 본문: {len(pmc_body):,} chars")

        # PDF 다운로드 시도
        pdf_path = os.path.join(pdf_dir, f"{no:03d}_{sanitize(title)[:80]}.pdf")
        downloaded = False

        if pdf_url:
            print(f"       PDF URL: {pdf_url[:70]}")
            downloaded = download_pdf(pdf_url, pdf_path)
            if downloaded:
                dl_count += 1
                fsize = os.path.getsize(pdf_path)
                print(f"       -> 다운로드 성공 ({fsize:,} bytes)")
            else:
                dl_fail += 1
                print(f"       -> 다운로드 실패")

        # Unpaywall fallback (아직 PDF 없는 경우)
        if not downloaded and doi and not pdf_url:
            oa_url = find_oa_pdf_via_unpaywall(doi)
            if oa_url:
                downloaded = download_pdf(oa_url, pdf_path)
                if downloaded:
                    dl_count += 1
                    print(f"       -> Unpaywall 다운로드 성공")

        # PDF 텍스트 추출 (fulltext 아직 없는 경우)
        if downloaded and not fulltext:
            fulltext = extract_text_from_pdf(pdf_path)
            if fulltext:
                text_count += 1
                print(f"       텍스트 추출: {len(fulltext):,} chars")

        paper["_fulltext"] = fulltext
        paper["_pdf_downloaded"] = downloaded
        paper["_pdf_path"] = pdf_path if downloaded else ""

    print()
    print(f"  PDF 다운로드: {dl_count}건 성공 / {dl_fail}건 실패")
    print(f"  텍스트 추출: {text_count}건")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  5단계: 초록 + 본문 한국어 번역
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print()
    print("=" * 60)
    print("  [5단계] 한국어 번역")
    print("=" * 60)

    if not HAS_TRANSLATOR:
        print("  googletrans 미설치로 번역 건너뜀.")
    else:
        abstract_rows = []
        trans_count = 0

        for paper in all_papers:
            no = paper["no"]
            title = paper.get("title", "")
            abstract = paper.get("abstract", "")
            fulltext = paper.get("_fulltext", "")

            if not abstract and not fulltext:
                continue

            print(f"\n  [{no:03d}] 번역 중: {title[:50]}")

            all_pairs = []

            # 초록 번역
            if abstract:
                print(f"       초록 번역 ({len(abstract)} chars)...")
                abs_pairs = translate_line_by_line(abstract)
                if abs_pairs:
                    all_pairs.append(("=== ABSTRACT / 초록 ===", ""))
                    all_pairs.extend(abs_pairs)

                    # 초록 번역 CSV용
                    abs_ko = " ".join(ko for _, ko in abs_pairs if ko)
                    abstract_rows.append({
                        "no": no,
                        "title": title,
                        "abstract_en": abstract,
                        "abstract_ko": abs_ko,
                    })

            # 본문 번역 (처음 5000자만 - 전체 번역은 시간이 너무 오래 걸림)
            if fulltext:
                body_preview = fulltext[:5000]
                print(f"       본문 번역 ({len(body_preview)} chars / 전체 {len(fulltext)})...")
                body_pairs = translate_line_by_line(body_preview)
                if body_pairs:
                    all_pairs.append(("", ""))
                    all_pairs.append(("=== BODY TEXT / 본문 (처음 5000자) ===", ""))
                    all_pairs.extend(body_pairs)

            # TXT + PDF 파일 저장
            if all_pairs:
                trans_count += 1
                safe_title = sanitize(title)[:60]

                # TXT 저장
                txt_path = os.path.join(trans_dir, f"{no:03d}_{safe_title}.txt")
                save_translated_text(all_pairs, txt_path, title=title, metadata=paper)
                print(f"       -> {os.path.basename(txt_path)}")

                # 번역 PDF 저장 (영한 병렬)
                pdf_path = os.path.join(trans_dir, f"{no:03d}_{safe_title}_translated.pdf")
                if save_translated_pdf(all_pairs, pdf_path, title=title, metadata=paper):
                    print(f"       -> {os.path.basename(pdf_path)}")

        # 초록 번역 CSV 저장
        if abstract_rows:
            abs_csv = os.path.join(result_dir, "abstracts_translated.csv")
            pd.DataFrame(abstract_rows).to_csv(abs_csv, index=False, encoding="utf-8-sig")
            print(f"\n  abstracts_translated.csv 저장: {len(abstract_rows)}건")

        print(f"\n  번역 완료: {trans_count}건")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  6단계: 최종 요약
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print()
    print("=" * 60)
    print("  완료!")
    print("=" * 60)
    print(f"  검색 결과: {len(all_papers)}건")
    print(f"  PDF 다운로드: {dl_count}건")
    print(f"  텍스트 추출: {text_count}건")
    print(f"  저장 위치: {result_dir}")
    print()

    # DB별 통계
    from collections import Counter
    db_counts = Counter(p.get("source_db", "") for p in all_papers)
    print("  [DB별 검색 결과]")
    for db, cnt in db_counts.most_common():
        print(f"    {db}: {cnt}건")
    print()

    # PDF 있는 논문 수
    pdf_available = sum(1 for p in all_papers if p.get("pdf_url"))
    print(f"  PDF URL 보유: {pdf_available}건 / {len(all_papers)}건")
    print("=" * 60)


if __name__ == "__main__":
    main()
