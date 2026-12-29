"""Yandex Market Partner API client with cursor paging and report polling."""

from __future__ import annotations

import csv
import io
import json
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import suppress
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import structlog

from collectors.common.http_client import JsonHttpClient
from collectors.common.retry import parse_retry_after_seconds, sleep_seconds
from collectors.ym import endpoints
from collectors.ym.errors import YmApiError, YmAuthError, YmRateLimitError, YmReportValidationError
from common.url_safety import validate_outbound_url

LOGGER = structlog.get_logger(__name__)


def _items(payload: Any, *keys: str) -> list[dict[str, Any]]:
    current = payload
    for key in keys:
        if not isinstance(current, dict):
            return []
        current = current.get(key)
    return [row for row in current if isinstance(row, dict)] if isinstance(current, list) else []


def read_xlsx_sheets(content: bytes) -> dict[str, list[dict[str, Any]]]:
    """Parse an XLSX workbook into {sheet_name: [row_dict, ...]}, skipping YM metadata headers."""
    ns = {
        "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    main_t = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"
    rel_id_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    out: dict[str, list[dict[str, Any]]] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        sst: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                sst.append("".join(t.text or "" for t in si.iter(main_t)))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rmap = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
        for sh in wb.findall(".//m:sheet", ns):
            name = sh.attrib["name"]
            rid = sh.attrib[rel_id_attr]
            target = rmap[rid].lstrip("/")
            sheet_path = target if target.startswith("xl/") else f"xl/{target}"
            root = ET.fromstring(z.read(sheet_path))
            raw_rows: list[dict[str, str]] = []
            for row in root.findall(".//m:sheetData/m:row", ns):
                vals: dict[str, str] = {}
                for c in row.findall("m:c", ns):
                    col = "".join(ch for ch in c.attrib["r"] if ch.isalpha())
                    t = c.attrib.get("t")
                    v = c.find("m:v", ns)
                    if v is not None and v.text is not None:
                        vals[col] = sst[int(v.text)] if t == "s" else v.text
                    else:
                        is_el = c.find("m:is", ns)
                        if is_el is not None:
                            vals[col] = "".join(x.text or "" for x in is_el.iter(main_t))
                if vals:
                    raw_rows.append(vals)
            # Find the table header row (first row with >= 5 columns & 'ID' or 'Тип' or 'Номер')
            h_idx = next(
                (
                    i
                    for i, r in enumerate(raw_rows)
                    if len(r) >= 5
                    and any(
                        tok in str(v)
                        for v in r.values()
                        for tok in ("ID бизнес-аккаунта", "Тип транзакции", "Номер заказа", "SKU")
                    )
                ),
                None,
            )
            if h_idx is None:
                out[name] = []
                continue
            headers = {k: " ".join(str(v).split()) for k, v in raw_rows[h_idx].items()}
            start = h_idx + 1
            if start < len(raw_rows) and "A" not in raw_rows[start]:
                for col_k, col_v in raw_rows[start].items():
                    headers.setdefault(col_k, " ".join(str(col_v).split()))
                start += 1
            out[name] = [
                {headers[k]: v for k, v in r.items() if k in headers} for r in raw_rows[start:]
            ]
    return out


class YmClient:
    def __init__(self, api_key: str, *, report_poll_seconds: float = 5.0) -> None:
        self.api_key = api_key
        self.report_no_data = False
        self.report_poll_seconds = max(0.1, report_poll_seconds)
        self.http = JsonHttpClient(endpoints.BASE_URL, marketplace="ym")

    def __enter__(self) -> YmClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()

    def close(self) -> None:
        self.http.close()

    def _headers(self) -> dict[str, str]:
        return {"Api-Key": self.api_key, "Content-Type": "application/json"}

    def _post(
        self, path: str, body: dict[str, Any], *, params: dict[str, Any] | None = None
    ) -> Any:
        try:
            payload = self.http.post(path, headers=self._headers(), json=body, params=params)
            if isinstance(payload, dict) and payload.get("status") == "ERROR":
                raise YmApiError(f"Yandex Market {path} returned an API error")
            return payload
        except Exception as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            if status == 420:
                parsed_retry = parse_retry_after_seconds(response) if response is not None else None
                if "shows-sales" in path:
                    default_wait = 600
                elif "/reports/" in path:
                    default_wait = 75
                else:
                    default_wait = 60
                retry_sec = (
                    max(1, round(parsed_retry)) if parsed_retry is not None else default_wait
                )
                raise YmRateLimitError(
                    f"Яндекс Маркет {path}: превышен лимит запросов (HTTP 420), "
                    f"повтор через {retry_sec} с",
                    retry_after_seconds=retry_sec,
                    endpoint=path,
                    status_code=420,
                ) from exc
            if status in {401, 403}:
                if "united-netting" in path or "reports/" in path:
                    raise YmAuthError(
                        f"Yandex Market API credentials rejected for {path} (HTTP {status}). "
                        "Ensure the API key has the 'finance-and-accounting' permission scope."
                    ) from exc
                raise YmAuthError("Yandex Market API credentials rejected") from exc
            raise

    def campaigns(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        token = ""
        seen: set[str] = set()
        while True:
            params: dict[str, Any] = {"limit": 100}
            if token:
                params["pageToken"] = token
            try:
                payload = self.http.get(
                    endpoints.CAMPAIGNS_PATH, headers=self._headers(), params=params
                )
            except Exception as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                if status in {401, 403}:
                    raise YmAuthError("Yandex Market API credentials rejected") from exc
                if status == 420:
                    parsed_retry = (
                        parse_retry_after_seconds(response) if response is not None else None
                    )
                    retry_sec = max(1, round(parsed_retry)) if parsed_retry is not None else 60
                    raise YmRateLimitError(
                        f"Яндекс Маркет {endpoints.CAMPAIGNS_PATH}: "
                        "превышен лимит запросов (HTTP 420)",
                        retry_after_seconds=retry_sec,
                        endpoint=endpoints.CAMPAIGNS_PATH,
                        status_code=420,
                    ) from exc
                raise
            result = payload.get("result", payload) if isinstance(payload, dict) else {}
            rows.extend(_items(result, "campaigns"))
            paging = result.get("paging", {}) if isinstance(result, dict) else {}
            token = str(paging.get("nextPageToken") or "") if isinstance(paging, dict) else ""
            if not token:
                return rows
            if token in seen:
                raise RuntimeError("Yandex Market campaigns returned the same page token twice")
            seen.add(token)

    def offer_mappings(self, business_id: str, *, page_size: int = 200) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.OFFER_MAPPINGS_PATH.format(business_id=business_id), {}, min(page_size, 100)
        )

    def campaign_offers(self, campaign_id: str, *, page_size: int = 200) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.CAMPAIGN_OFFERS_PATH.format(campaign_id=campaign_id), {}, page_size
        )

    def orders(
        self,
        business_id: str,
        date_from: date,
        date_to: date,
        *,
        page_size: int = 200,
        updated: bool = False,
        campaign_id: str = "",
    ) -> list[dict[str, Any]]:
        if date_to < date_from:
            raise ValueError("date_to must not precede date_from")
        rows: list[dict[str, Any]] = []
        window_start = date_from
        while window_start <= date_to:
            window_end = min(window_start + timedelta(days=29), date_to)
            rows.extend(
                self._paged(
                    endpoints.ORDERS_PATH.format(business_id=business_id),
                    {
                        **({"campaignIds": [int(campaign_id)]} if campaign_id else {}),
                        "dates": {
                            ("updateDateFrom" if updated else "creationDateFrom"): (
                                window_start.isoformat() + "T00:00:00Z"
                            )
                            if updated
                            else window_start.isoformat(),
                            ("updateDateTo" if updated else "creationDateTo"): (
                                window_end + timedelta(days=1)
                            ).isoformat()
                            + ("T00:00:00Z" if updated else ""),
                        },
                    },
                    min(page_size, 50),
                )
            )
            window_start = window_end + timedelta(days=1)
        return rows

    def stats_orders(
        self, campaign_id: str, date_from: datetime, date_to: datetime, *, page_size: int = 200
    ) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.STATS_ORDERS_PATH.format(campaign_id=campaign_id),
            {"updateFrom": date_from.date().isoformat(), "updateTo": date_to.date().isoformat()},
            page_size,
        )

    def stocks(self, campaign_id: str, *, page_size: int = 200) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.STOCKS_PATH.format(campaign_id=campaign_id), {}, min(page_size, 100)
        )

    def partner_stocks(self, business_id: str, campaign_id: str) -> list[dict[str, Any]]:
        warehouses = self._paged(f"/v3/businesses/{business_id}/warehouses", {}, 30)
        result: list[dict[str, Any]] = []
        for warehouse in warehouses:
            models = warehouse.get("models") or []
            if any(isinstance(model, dict) and not model.get("campaignId") for model in models):
                raise ValueError("Yandex warehouse has no unambiguous campaignId")
            if not any(
                str(model.get("campaignId") or "") == campaign_id
                for model in models
                if isinstance(model, dict)
            ):
                continue
            warehouse_id = warehouse.get("id")
            if not warehouse_id:
                continue
            offers = self._paged(
                f"/v3/businesses/{business_id}/offers/stocks",
                {"partnerWarehouseId": warehouse_id},
                100,
            )
            result.append(
                {
                    "warehouseId": warehouse_id,
                    "warehouseName": warehouse.get("name", ""),
                    "offers": offers,
                }
            )
        return result

    def offer_prices(self, campaign_id: str, *, page_size: int = 200) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.OFFER_PRICES_PATH.format(campaign_id=campaign_id), {}, page_size
        )

    def calculate_tariffs(
        self, campaign_id: str, offers: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not offers:
            return []
        if len(offers) > 200:
            raise ValueError("Yandex tariff request supports at most 200 offers")
        payload = self._post(
            endpoints.TARIFFS_CALCULATE_PATH,
            {"parameters": {"campaignId": int(campaign_id)}, "offers": offers},
        )
        result = payload.get("result", {}) if isinstance(payload, dict) else {}
        rows = _items(result, "offers")
        if len(rows) != len(offers):
            raise ValueError("Yandex tariff result does not match requested offers")
        return rows

    def feedbacks(
        self, business_id: str, body: dict[str, Any], *, page_size: int = 200
    ) -> list[dict[str, Any]]:
        return self._paged(
            endpoints.FEEDBACKS_PATH.format(business_id=business_id), body, min(page_size, 50)
        )

    def _paged(self, path: str, body: dict[str, Any], page_size: int) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        token = ""
        seen_tokens: set[str] = set()
        limit = min(max(1, page_size), endpoints.MAX_PAGE_SIZE)
        while True:
            params: dict[str, Any] = {"limit": limit}
            if token:
                params["pageToken"] = token
            payload = self._post(path, body, params=params)
            if not isinstance(payload, dict) or payload.get("status") == "ERROR":
                raise ValueError(f"Yandex Market {path} returned malformed page response")
            result = payload.get("result", payload)
            if not isinstance(result, dict):
                raise ValueError(f"Yandex Market {path} returned malformed result")
            rows = next(
                (
                    _items(result, key)
                    for key in (
                        "orders",
                        "bids",
                        "offerMappings",
                        "offers",
                        "stocks",
                        "warehouses",
                        "goodsFeedbacks",
                        "prices",
                        "feedbacks",
                        "items",
                    )
                    if isinstance(result, dict) and isinstance(result.get(key), list)
                ),
                [],
            )
            collected.extend(rows)
            paging = result.get("paging", {}) if isinstance(result, dict) else {}
            next_token = str(
                (paging.get("nextPageToken") if isinstance(paging, dict) else "")
                or (result.get("nextPageToken") if isinstance(result, dict) else "")
                or ""
            )
            if not next_token:
                return collected
            if next_token in seen_tokens:
                raise RuntimeError(f"Yandex Market {path} returned the same page token twice")
            seen_tokens.add(next_token)
            token = next_token

    def start_report(
        self,
        report_type: str,
        body: dict[str, Any],
        *,
        output_format: str = "CSV",
    ) -> str:
        """Start an asynchronous YM report generation without internal 420 retries."""
        self.report_no_data = False
        orig_max_attempts = getattr(self.http, "max_attempts", 5)
        if hasattr(self.http, "max_attempts"):
            self.http.max_attempts = 1
        try:
            payload = self._post(
                endpoints.REPORT_GENERATE_PATH.format(report_type=report_type),
                body,
                params={"format": output_format.upper()},
            )
        finally:
            if hasattr(self.http, "max_attempts"):
                self.http.max_attempts = orig_max_attempts
        if not isinstance(payload, dict) or payload.get("status") == "ERROR":
            raise ValueError(f"Yandex Market {report_type} report creation response is malformed")
        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise ValueError(f"Yandex Market {report_type} report creation result is malformed")
        report_id = str(result.get("reportId") or result.get("id") or "")
        if not report_id:
            raise RuntimeError(f"Yandex Market {report_type} report response has no report id")
        return report_id

    def poll_and_fetch_report(
        self,
        report_id: str,
        *,
        report_type: str = "",
        timeout_seconds: float = 900,
        output_format: str = "CSV",
        sheet_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Poll GET /v2/reports/info/{report_id} until DONE and download parsed rows."""
        self.report_no_data = False
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            info = self.http.get(
                endpoints.REPORT_INFO_PATH.format(report_id=report_id), headers=self._headers()
            )
            if not isinstance(info, dict) or info.get("status") == "ERROR":
                raise ValueError(f"Yandex Market report {report_id} status response is malformed")
            report = info.get("result", info)
            if not isinstance(report, dict):
                raise ValueError(f"Yandex Market report {report_id} status is malformed")
            status = str(report.get("status") or "").upper()
            if status in {"FAILED", "ERROR"}:
                raise RuntimeError(f"Yandex Market report {report_id} failed: {report}")
            if status == "DONE":
                if report.get("subStatus") == "NO_DATA":
                    self.report_no_data = True
                    return []
                url = str(report.get("file") or report.get("url") or "")
                if not url:
                    rows = report.get("rows")
                    if (
                        not rows
                        or not isinstance(rows, list)
                        or any(not isinstance(row, dict) for row in rows)
                    ):
                        raise ValueError(
                            f"Yandex Market report {report_id} DONE response has no valid rows"
                            " or file"
                        )
                    return rows
                return self._download_report(
                    url, output_format, report_type=report_type, sheet_name=sheet_name
                )
            time.sleep(self.report_poll_seconds)
        raise TimeoutError(f"Yandex Market report {report_id} did not finish before timeout")

    def generate_and_fetch_report(
        self,
        report_type: str,
        body: dict[str, Any],
        *,
        timeout_seconds: float = 900,
        output_format: str = "CSV",
        sheet_name: str | None = None,
    ) -> list[dict[str, Any]]:
        report_id = self.start_report(report_type, body, output_format=output_format)
        return self.poll_and_fetch_report(
            report_id,
            report_type=report_type,
            timeout_seconds=timeout_seconds,
            output_format=output_format,
            sheet_name=sheet_name,
        )

    def generate_and_fetch_multisheet_report(
        self,
        report_type: str,
        body: dict[str, Any],
        *,
        timeout_seconds: float = 900,
    ) -> dict[str, list[dict[str, Any]]]:
        """Request a multi-sheet FILE (XLSX) report such as united-marketplace-services."""
        report_id = self.start_report(report_type, body, output_format="FILE")
        return self.poll_multisheet_report(report_id, timeout_seconds=timeout_seconds)

    def poll_multisheet_report(
        self,
        report_id: str,
        *,
        timeout_seconds: float = 900,
    ) -> dict[str, list[dict[str, Any]]]:
        self.report_no_data = False
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            info = self.http.get(
                endpoints.REPORT_INFO_PATH.format(report_id=report_id), headers=self._headers()
            )
            if not isinstance(info, dict) or info.get("status") == "ERROR":
                raise ValueError(f"Yandex Market report {report_id} status response is malformed")
            report = info.get("result", info)
            if not isinstance(report, dict):
                raise ValueError(f"Yandex Market report {report_id} status is malformed")
            status = str(report.get("status") or "").upper()
            if status in {"FAILED", "ERROR"}:
                raise RuntimeError(f"Yandex Market report {report_id} failed: {report}")
            if status == "DONE":
                if report.get("subStatus") == "NO_DATA":
                    self.report_no_data = True
                    return {}
                url = str(report.get("file") or report.get("url") or "")
                if not url:
                    raise ValueError(f"Yandex Market report {report_id} DONE response has no file")
                validate_outbound_url(url, resolve=False)
                resp: httpx.Response | None = None
                last_exc: Exception | None = None
                for attempt in range(3):
                    try:
                        resp = httpx.get(url, timeout=120)
                        if getattr(resp, "status_code", 200) >= 500 and attempt < 2:
                            sleep_seconds(float(2**attempt))
                            continue
                        resp.raise_for_status()
                        break
                    except httpx.TransportError as exc:
                        last_exc = exc
                        if attempt < 2:
                            sleep_seconds(float(2**attempt))
                            continue
                        raise
                if resp is None:
                    assert last_exc is not None
                    raise last_exc
                raw_bytes = resp.content
                if zipfile.is_zipfile(io.BytesIO(raw_bytes)):
                    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
                        if "xl/workbook.xml" in z.namelist():
                            return read_xlsx_sheets(raw_bytes)
                        xlsx_names = [n for n in z.namelist() if n.lower().endswith(".xlsx")]
                        merged: dict[str, list[dict[str, Any]]] = {}
                        for xn in xlsx_names:
                            for sname, srows in read_xlsx_sheets(z.read(xn)).items():
                                merged.setdefault(sname, []).extend(srows)
                        return merged
                return {}
            time.sleep(self.report_poll_seconds)
        raise TimeoutError(f"Yandex Market report {report_id} did not finish before timeout")

    def generate_and_fetch_shows_boost_report(
        self,
        body: dict[str, Any],
        *,
        timeout_seconds: float = 900,
    ) -> dict[str, Any]:
        """Generate and fetch a shows-boost report returning BOTH campaigns and offers datasets."""
        self.report_no_data = False
        sanitized_body: dict[str, Any] = {
            k: body[k] for k in ("businessId", "dateFrom", "dateTo", "attributionType") if k in body
        }
        if "attributionType" not in sanitized_body:
            sanitized_body["attributionType"] = "CLICKS"
        orig_max_attempts = getattr(self.http, "max_attempts", 5)
        if hasattr(self.http, "max_attempts"):
            self.http.max_attempts = 1
        try:
            payload = self._post(
                endpoints.REPORT_GENERATE_PATH.format(report_type="shows-boost"),
                sanitized_body,
                params={"format": "JSON"},
            )
        finally:
            if hasattr(self.http, "max_attempts"):
                self.http.max_attempts = orig_max_attempts
        if not isinstance(payload, dict) or payload.get("status") == "ERROR":
            raise ValueError("Yandex Market shows-boost report creation response is malformed")
        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise ValueError("Yandex Market shows-boost report creation result is malformed")
        report_id = str(result.get("reportId") or result.get("id") or "")
        if not report_id:
            raise RuntimeError("Yandex Market shows-boost report response has no report id")
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            info = self.http.get(
                endpoints.REPORT_INFO_PATH.format(report_id=report_id), headers=self._headers()
            )
            if not isinstance(info, dict) or info.get("status") == "ERROR":
                raise ValueError(f"Yandex Market report {report_id} status response is malformed")
            report = info.get("result", info)
            if not isinstance(report, dict):
                raise ValueError(f"Yandex Market report {report_id} status is malformed")
            status = str(report.get("status") or "").upper()
            if status in {"FAILED", "ERROR"}:
                raise RuntimeError(f"Yandex Market report {report_id} failed: {report}")
            if status == "DONE":
                if report.get("subStatus") == "NO_DATA":
                    self.report_no_data = True
                    return {
                        "report_id": report_id,
                        "status": status,
                        "sheets": [],
                        "campaigns": [],
                        "offers": [],
                    }
                url = str(report.get("file") or report.get("url") or "")
                if not url:
                    rows = report.get("rows")
                    if rows and isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
                        return {
                            "report_id": report_id,
                            "status": status,
                            "sheets": ["business_shows_boost_consolidated_campaigns"],
                            "campaigns": list(rows),
                            "offers": [],
                        }
                    raise ValueError(
                        f"Yandex Market report {report_id} DONE response has no valid rows or file"
                    )
                campaigns, offers, sheet_names = self._download_shows_boost_archive(url)
                return {
                    "report_id": report_id,
                    "status": status,
                    "sheets": sheet_names,
                    "campaigns": campaigns,
                    "offers": offers,
                }
            time.sleep(self.report_poll_seconds)
        raise TimeoutError(f"Yandex Market report {report_id} did not finish before timeout")

    def _download_shows_boost_archive(
        self, url: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        validate_outbound_url(url, resolve=False)
        response: httpx.Response | None = None
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = httpx.get(url, timeout=120)
                if getattr(response, "status_code", 200) >= 500 and attempt < 2:
                    sleep_seconds(float(2**attempt))
                    continue
                response.raise_for_status()
                break
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < 2:
                    sleep_seconds(float(2**attempt))
                    continue
                raise
        if response is None:
            assert last_exc is not None
            raise last_exc
        content = response.content
        campaigns: list[dict[str, Any]] = []
        offers: list[dict[str, Any]] = []
        sheet_names: list[str] = []

        def _parse_json_or_csv_bytes(raw_bytes: bytes, file_name: str) -> list[dict[str, Any]]:
            text = raw_bytes.decode("utf-8-sig")
            if not text.strip():
                return []
            if file_name.lower().endswith(".json") or text.lstrip().startswith(("[", "{")):
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [r for r in parsed if isinstance(r, dict)]
                return _items(parsed, "rows")
            try:
                dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(
                    text[:8192], delimiters=",;\t"
                )
            except csv.Error:
                header_line = text.splitlines()[0] if text.splitlines() else ""
                if ";" in header_line and "," not in header_line:

                    class _SemicolonExcel(csv.excel):
                        delimiter = ";"

                    dialect = _SemicolonExcel
                elif "\t" in header_line and "," not in header_line:
                    dialect = csv.excel_tab
                else:
                    dialect = csv.excel
            reader = csv.DictReader(
                io.StringIO(text), dialect=dialect, quotechar='"', doublequote=True
            )
            return [
                {k: v for k, v in row.items() if isinstance(k, str) and k.strip()}
                for row in reader
                if any(v is not None and str(v).strip() != "" for v in row.values())
            ]

        if zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = archive.namelist()
                if "xl/workbook.xml" in names:
                    sheets = read_xlsx_sheets(content)
                    sheet_names = list(sheets.keys())
                    for sname, srows in sheets.items():
                        low = sname.lower()
                        if "offer" in low or "товар" in low:
                            offers.extend(srows)
                        elif "campaign" in low or "кампан" in low:
                            campaigns.extend(srows)
                    return campaigns, offers, sheet_names
                for name in names:
                    low = name.lower()
                    if low.endswith(".xlsx"):
                        sub_sheets = read_xlsx_sheets(archive.read(name))
                        for sname, srows in sub_sheets.items():
                            sheet_names.append(f"{name}:{sname}")
                            if "offer" in sname.lower() or "товар" in sname.lower():
                                offers.extend(srows)
                            elif "campaign" in sname.lower() or "кампан" in sname.lower():
                                campaigns.extend(srows)
                    elif low.endswith((".json", ".csv")):
                        sheet_names.append(name)
                        parsed_rows = _parse_json_or_csv_bytes(archive.read(name), name)
                        if "business_shows_boost_consolidated_offers" in low or "offers" in low:
                            offers.extend(parsed_rows)
                        elif (
                            "business_shows_boost_consolidated_campaigns" in low
                            or "campaigns" in low
                        ):
                            campaigns.extend(parsed_rows)
                return campaigns, offers, sheet_names

        sheet_names.append("inline")
        parsed_inline = _parse_json_or_csv_bytes(content, "inline.json")
        campaigns.extend(parsed_inline)
        return campaigns, offers, sheet_names

    @staticmethod
    def _select_xlsx_sheet_rows(
        sheets: dict[str, list[dict[str, Any]]],
        *,
        report_type: str,
        sheet_name: str | None,
    ) -> list[dict[str, Any]]:
        """Pick the target worksheet rows for XLSX-formatted Yandex Market reports."""
        if not sheets:
            return []
        if sheet_name:
            if sheet_name == "netting_bonuses":
                for cand in ("Отчёт по баллам", "netting_bonuses", "Отчёт о платежах", "Сводка"):
                    if cand in sheets:
                        return list(sheets[cand])
                return []
            if sheet_name in sheets:
                return list(sheets[sheet_name])
            return []
        if report_type == "united-netting":
            for cand in ("Отчёт о платежах", "Отчёт о платежном поручении", "Отчёт по баллам"):
                if cand in sheets:
                    return list(sheets[cand])
            for sname, srows in sheets.items():
                if sname != "Сводка":
                    return list(srows)
            return []
        if report_type == "united-netting-bonuses":
            for cand in ("netting_bonuses", "Сводка"):
                if cand in sheets:
                    return list(sheets[cand])
            return []
        return [r for srows in sheets.values() for r in srows]

    def _download_report(
        self, url: str, output_format: str, *, report_type: str = "", sheet_name: str | None = None
    ) -> list[dict[str, Any]]:
        validate_outbound_url(url, resolve=False)
        response: httpx.Response | None = None
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = httpx.get(url, timeout=120)
                if getattr(response, "status_code", 200) >= 500 and attempt < 2:
                    sleep_seconds(float(2**attempt))
                    continue
                response.raise_for_status()
                break
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < 2:
                    sleep_seconds(float(2**attempt))
                    continue
                raise
        if response is None:
            assert last_exc is not None
            raise last_exc
        content = response.content
        files: list[bytes] = [content]
        if zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = archive.namelist()
                if "xl/workbook.xml" in names:
                    sheets = read_xlsx_sheets(content)
                    return self._select_xlsx_sheet_rows(
                        sheets, report_type=report_type, sheet_name=sheet_name
                    )
                xlsx_names = [n for n in names if n.lower().endswith(".xlsx")]
                if xlsx_names and not any(n.lower().endswith((".csv", ".json")) for n in names):
                    merged_sheets: dict[str, list[dict[str, Any]]] = {}
                    for xn in xlsx_names:
                        for sname, srows in read_xlsx_sheets(archive.read(xn)).items():
                            merged_sheets.setdefault(sname, []).extend(srows)
                    return self._select_xlsx_sheet_rows(
                        merged_sheets, report_type=report_type, sheet_name=sheet_name
                    )
                sheet = sheet_name or {
                    "united-netting": "transaction_date",
                    "united-netting-bonuses": "netting_bonuses",
                    "shows-sales": "sales_funnel_report",
                    "shows-boost": "business_shows_boost_consolidated_campaigns",
                }.get(report_type)
                files = [
                    archive.read(name)
                    for name in names
                    if name.lower().endswith((".csv", ".json")) and (not sheet or sheet in name)
                ]
                if not files:
                    raise ValueError("Yandex report archive contains no CSV/JSON files")
        rows: list[dict[str, Any]] = []
        endpoint_label = endpoints.REPORT_GENERATE_PATH.format(report_type=report_type or "unknown")
        for data in files:
            text = data.decode("utf-8-sig")
            if output_format.upper() == "JSON":
                parsed = json.loads(text)
                raw_list = parsed if isinstance(parsed, list) else _items(parsed, "rows")
                for idx, item in enumerate(raw_list):
                    if not isinstance(item, dict):
                        LOGGER.warning(
                            "ym_report_invalid_row_type",
                            endpoint=endpoint_label,
                            report_type=report_type or "unknown",
                            parameter=f"rows[{idx}]",
                            expected_type="dict",
                            actual_type=type(item).__name__,
                        )
                        raise YmReportValidationError(
                            f"Yandex Market {report_type or 'report'} row {idx} has invalid type",
                            endpoint=endpoint_label,
                            report_type=report_type or "unknown",
                            parameter=f"rows[{idx}]",
                            expected_type="dict",
                            actual_type=type(item).__name__,
                        )
                    rows.append(item)
            else:
                if not text.strip():
                    continue
                try:
                    dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(
                        text[:8192], delimiters=",;\t"
                    )
                except csv.Error:
                    header_line = text.splitlines()[0] if text.splitlines() else ""
                    if ";" in header_line and "," not in header_line:

                        class _SemicolonExcel(csv.excel):
                            delimiter = ";"

                        dialect = _SemicolonExcel
                    elif "\t" in header_line and "," not in header_line:
                        dialect = csv.excel_tab
                    else:
                        dialect = csv.excel
                # Sniffer guesses doublequote=False if the sample contains no escaped
                # quotes. Quoted product names later in the file then shift amounts.
                options: dict[str, Any] = {"quotechar": '"', "doublequote": True}
                reader = csv.DictReader(
                    io.StringIO(text), dialect=dialect, restkey="__ym_extra_cols__", **options
                )
                extra_warned = False
                null_warned = False
                for row in reader:
                    if report_type == "united-netting" and (
                        "__ym_extra_cols__" in row or any(v is None for v in row.values())
                    ):
                        raise YmReportValidationError(
                            "Unexpected netting column count", report_type=report_type
                        )
                    if None in row:
                        if not null_warned:
                            LOGGER.warning(
                                "ym_report_null_column_header",
                                endpoint=endpoint_label,
                                report_type=report_type or "unknown",
                                parameter="csv_header",
                                expected_type="str",
                                actual_type="NoneType",
                            )
                            null_warned = True
                        row.pop(None, None)
                    if "__ym_extra_cols__" in row:
                        if not extra_warned:
                            LOGGER.warning(
                                "ym_report_extra_csv_columns",
                                endpoint=endpoint_label,
                                report_type=report_type or "unknown",
                                parameter="csv_columns",
                                expected_type="dict[str, str]",
                                actual_type="extra_columns",
                            )
                            extra_warned = True
                        row.pop("__ym_extra_cols__", None)
                    clean_row: dict[str, Any] = {
                        k: v for k, v in row.items() if isinstance(k, str) and k.strip()
                    }
                    if clean_row and any(
                        v is not None and str(v).strip() != "" for v in clean_row.values()
                    ):
                        rows.append(clean_row)
        return rows
