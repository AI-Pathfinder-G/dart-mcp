import os
import io
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import date
import httpx
from fastmcp import FastMCP
from dotenv import load_dotenv

load_dotenv()

DART_API_KEY = os.environ["DART_API_KEY"]
BASE_URL = "https://opendart.fss.or.kr/api"
CORP_CODE_CACHE = Path(__file__).parent / "corp_codes.xml"

mcp = FastMCP(
    name="dart",
    instructions=(
        "금융감독원 DART 전자공시 시스템 MCP 서버입니다. "
        "기업 공시, 재무제표, 기업 정보를 조회할 때 이 툴을 사용하세요."
    ),
)


def _load_corp_codes() -> dict[str, str]:
    """회사명 → corp_code 매핑 딕셔너리. 캐시 없으면 다운로드."""
    if not CORP_CODE_CACHE.exists():
        _download_corp_codes()
    tree = ET.parse(CORP_CODE_CACHE)
    return {
        item.findtext("corp_name", ""): item.findtext("corp_code", "")
        for item in tree.getroot().findall("list")
    }


def _download_corp_codes():
    """DART에서 전체 기업코드 zip 다운로드 후 XML 저장."""
    with httpx.Client(timeout=30) as client:
        resp = client.get(f"{BASE_URL}/corpCode.xml", params={"crtfc_key": DART_API_KEY})
        resp.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_name = next(n for n in zf.namelist() if n.lower().endswith(".xml"))
        CORP_CODE_CACHE.write_bytes(zf.read(xml_name))


def get_corp_code(company_name: str) -> str | None:
    corp_codes = _load_corp_codes()
    # 정확히 일치
    if company_name in corp_codes:
        return corp_codes[company_name]
    # 부분 일치
    matches = {k: v for k, v in corp_codes.items() if company_name in k}
    if matches:
        return next(iter(matches.values()))
    return None


def dart_get(endpoint: str, params: dict) -> dict:
    params["crtfc_key"] = DART_API_KEY
    with httpx.Client(timeout=15) as client:
        resp = client.get(f"{BASE_URL}/{endpoint}", params=params)
        resp.raise_for_status()
    return resp.json()


@mcp.tool()
def search_company(company_name: str) -> str:
    """
    회사명으로 DART 등록 기업을 검색합니다.

    Args:
        company_name: 검색할 회사명 (예: "삼성전자", "카카오")

    Returns:
        매칭된 기업 목록 (고유번호, 회사명)
    """
    corp_codes = _load_corp_codes()
    matches = {k: v for k, v in corp_codes.items() if company_name in k}
    if not matches:
        return f"'{company_name}'에 해당하는 기업을 찾을 수 없습니다."
    lines = [f"검색 결과: {len(matches)}건\n"]
    for name, code in list(matches.items())[:15]:
        lines.append(f"- {name} (고유번호: {code})")
    if len(matches) > 15:
        lines.append(f"... 외 {len(matches) - 15}건")
    return "\n".join(lines)


@mcp.tool()
def get_disclosures(
    company_name: str,
    bgn_de: str = "",
    end_de: str = "",
    pblntf_ty: str = "",
) -> str:
    """
    기업의 공시 목록을 조회합니다.

    Args:
        company_name: 회사명 (예: "삼성전자")
        bgn_de: 시작일 YYYYMMDD (비우면 최근 3개월)
        end_de: 종료일 YYYYMMDD (비우면 오늘)
        pblntf_ty: 공시유형 (A:정기공시 B:주요사항 C:발행공시 D:지분공시, 비우면 전체)

    Returns:
        공시 목록 (날짜, 제목, 제출인)
    """
    corp_code = get_corp_code(company_name)
    if not corp_code:
        return f"'{company_name}' 기업을 찾을 수 없습니다."

    if not bgn_de:
        from datetime import timedelta
        bgn_de = (date.today() - timedelta(days=90)).strftime("%Y%m%d")
    if not end_de:
        end_de = date.today().strftime("%Y%m%d")

    params = {
        "corp_code": corp_code,
        "bgn_de": bgn_de,
        "end_de": end_de,
        "page_count": 20,
    }
    if pblntf_ty:
        params["pblntf_ty"] = pblntf_ty

    data = dart_get("list.json", params)
    items = data.get("list", [])
    if not items:
        return f"'{company_name}' 조회 기간 내 공시 내역이 없습니다."

    lines = [f"{company_name} 공시 목록 ({data.get('total_count', len(items))}건 중 최근 {len(items)}건)\n"]
    for item in items:
        lines.append(
            f"[{item.get('rcept_dt', '')}] {item.get('report_nm', '')} "
            f"(제출: {item.get('flr_nm', '')})"
        )
    return "\n".join(lines)


@mcp.tool()
def get_financial_statements(
    company_name: str, year: str, report_code: str = "11011"
) -> str:
    """
    기업의 재무제표를 조회합니다.

    Args:
        company_name: 회사명 (예: "삼성전자")
        year: 사업연도 (예: "2023")
        report_code: 11011:사업보고서 11012:반기 11013:1분기 11014:3분기

    Returns:
        주요 재무 항목 (자산, 부채, 자본, 매출, 영업이익, 당기순이익)
    """
    corp_code = get_corp_code(company_name)
    if not corp_code:
        return f"'{company_name}' 기업을 찾을 수 없습니다."

    for fs_div in ("CFS", "OFS"):
        data = dart_get("fnlttSinglAcntAll.json", {
            "corp_code": corp_code,
            "bsns_year": year,
            "reprt_code": report_code,
            "fs_div": fs_div,
        })
        if data.get("status") == "000":
            break
    else:
        return f"재무제표를 가져올 수 없습니다. ({data.get('message', '')})"

    key_accounts = {"자산총계", "부채총계", "자본총계", "매출액", "영업이익", "당기순이익"}
    result = {}
    for item in data.get("list", []):
        name = item.get("account_nm", "")
        if name in key_accounts and name not in result:
            amt = item.get("thstrm_amount", "").replace(",", "")
            result[name] = int(amt) if amt.lstrip("-").isdigit() else amt

    report_map = {
        "11011": "사업보고서", "11012": "반기보고서",
        "11013": "1분기보고서", "11014": "3분기보고서",
    }
    lines = [f"{company_name} {year}년 {report_map.get(report_code, '')} 주요 재무지표\n"]
    for account in ["자산총계", "부채총계", "자본총계", "매출액", "영업이익", "당기순이익"]:
        val = result.get(account)
        if val is not None:
            lines.append(f"  {account:10s}: {val:>25,} 원")
    return "\n".join(lines)


@mcp.tool()
def get_company_info(company_name: str) -> str:
    """
    기업의 기본 정보를 조회합니다 (대표자, 업종, 설립일, 주소 등).

    Args:
        company_name: 회사명 (예: "삼성전자")
    """
    corp_code = get_corp_code(company_name)
    if not corp_code:
        return f"'{company_name}' 기업을 찾을 수 없습니다."

    data = dart_get("company.json", {"corp_code": corp_code})
    if data.get("status") != "000":
        return f"기업 정보를 가져올 수 없습니다. ({data.get('message', '')})"

    fields = {
        "corp_name": "회사명", "stock_code": "종목코드", "ceo_nm": "대표자",
        "corp_cls": "법인구분", "adres": "주소", "hm_url": "홈페이지",
        "est_dt": "설립일", "acc_mt": "결산월",
    }
    lines = []
    for key, label in fields.items():
        val = data.get(key, "")
        if val:
            lines.append(f"  {label:8s}: {val}")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
