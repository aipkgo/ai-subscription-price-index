#!/usr/bin/env python3
"""Fetch aggregated AI subscription market index from aipkgo.com and update dataset + README.

Zero third-party dependencies (Python 3.10+ standard library only).
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_SOURCE_URL = "https://aipkgo.com/api/public/market-index"
CST = timezone(timedelta(hours=8))

CSV_COLUMNS = [
    "snapshot_date",
    "group",
    "slug",
    "name",
    "en_name",
    "official_ref_price_cny",
    "min_price_cny",
    "min_warranty_price_cny",
    "median_price_cny",
    "discount_vs_official_pct",
    "in_stock_shops",
    "in_stock_offers",
    "url",
]


def fmt_cny(val: Any) -> str:
    if val is None or val == "":
        return "—"
    num = float(val)
    if num.is_integer():
        return f"¥{int(num)}"
    return f"¥{num:.2f}".rstrip("0").rstrip(".")


def fmt_csv_num(val: Any) -> str:
    if val is None or val == "":
        return ""
    num = float(val)
    return f"{num:.2f}".rstrip("0").rstrip(".") if not num.is_integer() else str(int(num))


def fmt_discount(val: Any) -> str:
    if val is None or val == "":
        return "—"
    num = float(val)
    if num <= 0:
        return "—"
    return f"约省 {num:.1f}%".replace(".0%", "%")


def fetch_json(url: str, timeout: int) -> dict[str, Any]:
    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "ai-subscription-price-index-bot/1.0 (+https://aipkgo.com)",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise RuntimeError(f"Unexpected HTTP status {status} from {url}")
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
    except URLError as exc:
        raise RuntimeError(f"Network error fetching {url}: {exc.reason}") from exc


def validate_payload(payload: dict[str, Any], min_in_stock_skus: int) -> None:
    if not isinstance(payload, dict):
        raise ValueError("Payload root must be a JSON object")
    items = payload.get("items")
    if not isinstance(items, list) or len(items) == 0:
        raise ValueError("Payload contains no items")

    in_stock_count = sum(
        1
        for item in items
        if isinstance(item, dict)
        and (item.get("inStockShops") or 0) > 0
        and item.get("minPrice") is not None
    )
    if in_stock_count < min_in_stock_skus:
        raise ValueError(
            f"Circuit breaker triggered: only {in_stock_count} in-stock SKUs "
            f"(minimum required: {min_in_stock_skus}). Refusing to overwrite snapshot."
        )


def resolve_snapshot_date(payload: dict[str, Any], override_date: str | None) -> str:
    if override_date:
        return override_date.strip()
    ts_str = payload.get("generatedAt") or ""
    if ts_str:
        try:
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            return dt.astimezone(CST).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now(CST).strftime("%Y-%m-%d")


def format_cst_time(ts_str: str | None) -> str:
    if not ts_str:
        return datetime.now(CST).strftime("%Y-%m-%d %H:%M (UTC+8)")
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M (UTC+8)")
    except ValueError:
        return ts_str


def build_semantic_fingerprint(snapshot_date: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "snapshotDate": snapshot_date,
        "items": [
            {
                "slug": item.get("slug"),
                "officialRefPrice": item.get("officialRefPrice"),
                "minPrice": item.get("minPrice"),
                "minWarrantyPrice": item.get("minWarrantyPrice"),
                "medianPrice": item.get("medianPrice"),
                "inStockShops": item.get("inStockShops"),
                "inStockOffers": item.get("inStockOffers"),
            }
            for item in payload.get("items", [])
        ],
    }


def build_csv_rows(snapshot_date: str, payload: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in payload.get("items", []):
        rows.append(
            {
                "snapshot_date": snapshot_date,
                "group": str(item.get("group") or ""),
                "slug": str(item.get("slug") or ""),
                "name": str(item.get("name") or ""),
                "en_name": str(item.get("enName") or ""),
                "official_ref_price_cny": fmt_csv_num(item.get("officialRefPrice")),
                "min_price_cny": fmt_csv_num(item.get("minPrice")),
                "min_warranty_price_cny": fmt_csv_num(item.get("minWarrantyPrice")),
                "median_price_cny": fmt_csv_num(item.get("medianPrice")),
                "discount_vs_official_pct": fmt_csv_num(item.get("discountVsOfficialPct")),
                "in_stock_shops": str(item.get("inStockShops") or 0),
                "in_stock_offers": str(item.get("inStockOffers") or 0),
                "url": str(item.get("url") or ""),
            }
        )
    return rows


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def upsert_monthly_history(
    history_dir: Path,
    snapshot_date: str,
    new_rows: list[dict[str, str]],
    slug_order: list[str],
) -> Path:
    month_key = snapshot_date[:7]
    target = history_dir / f"{month_key}.csv"
    order_map = {slug: idx for idx, slug in enumerate(slug_order)}

    existing_by_key: dict[tuple[str, str], dict[str, str]] = {}
    if target.exists():
        with target.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                key = (row.get("snapshot_date", ""), row.get("slug", ""))
                if key[0] and key[1]:
                    existing_by_key[key] = {col: row.get(col, "") for col in CSV_COLUMNS}

    for row in new_rows:
        key = (row["snapshot_date"], row["slug"])
        existing_by_key[key] = row

    merged = sorted(
        existing_by_key.values(),
        key=lambda r: (r["snapshot_date"], order_map.get(r["slug"], 9999), r["slug"]),
    )
    write_csv(target, merged)
    return target


def render_readme(snapshot_date: str, payload: dict[str, Any]) -> str:
    site_url = str(payload.get("siteUrl") or "https://aipkgo.com").rstrip("/")
    source_name = str(payload.get("source") or "AI比购 (AIPKGO)")
    summary = payload.get("summary") or {}
    items: list[dict[str, Any]] = payload.get("items") or []
    brand_hubs: list[dict[str, Any]] = payload.get("brandHubs") or []
    guides: list[dict[str, Any]] = payload.get("guides") or []
    updated_label = format_cst_time(summary.get("lastDataUpdatedAt") or payload.get("generatedAt"))
    month_key = snapshot_date[:7]

    active_shops = summary.get("activeShops", 0)
    in_stock_offers = summary.get("inStockOffers", 0)
    total_active_skus = summary.get("totalActiveSkus", len(items))

    lines: list[str] = [
        "# AI 订阅实时价格指数与比价快照（2026）| AI Subscription Price Index",
        "",
        (
            "> 每日自动追踪 **ChatGPT Plus / Pro / Team**、**Claude Pro / Max 5X / 20X**、"
            "**Cursor Pro / Ultra**、**Google Gemini Pro / Ultra**、**xAI SuperGrok**、"
            "**Perplexity Pro**、**GitHub Copilot** 与 **Suno** 等主流 AI 订阅的**官方参考价 vs 市场真实到手价**（人民币 CNY）。"
        ),
        "",
        (
            f"🔗 **实时全网比价与各店库存查询**："
            f"[**AI比购 · AIPKGO 官网 ({site_url.replace('https://', '')})**]({site_url}/) · "
            f"[今日降价与补货异动]({site_url}/changes) · "
            f"[店铺健康档案]({site_url}/shops) · "
            f"[AI 订阅避坑指南]({site_url}/guides/ai-card-shop-anti-scam)"
        ),
        "",
        (
            f"**最新快照日期**：`{snapshot_date}` ｜ "
            f"**行情更新时间**：`{updated_label}` ｜ "
            f"**监测活跃渠道**：`{active_shops}` 家 ｜ "
            f"**全站实时在售报价**：`{in_stock_offers}` 条（覆盖 `{total_active_skus}` 个标准规格）"
        ),
        "",
        "---",
        "",
        f"## 一、主流 AI 订阅每日行情总表（{snapshot_date}）",
        "",
        (
            "下表所有市场价格均为**含预估支付通道手续费（约 2.5%～3.5%）的真实到手价**，"
            "已自动过滤 1 元教程单与引流非标单，按 SKU 维度聚合统计。"
        ),
        "",
        "| 品类 | 订阅规格 (Plan) | 官方参考价 | 市场最低到手价 | 含质保最低价 | 行情中位价 | 较官价参考 | 在售渠道 | 实时多店比价 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]

    for item in items:
        group = str(item.get("group") or "")
        name = str(item.get("name") or item.get("slug") or "")
        en_name = str(item.get("enName") or "")
        plan_cell = f"**{name}**<br><sub>{en_name}</sub>" if en_name else f"**{name}**"

        ref_price = fmt_cny(item.get("officialRefPrice"))
        ref_note = str(item.get("officialRefNote") or "").strip()
        ref_cell = f"{ref_price}<br><sub>{ref_note}</sub>" if (ref_price != "—" and ref_note) else ref_price

        shops_cnt = int(item.get("inStockShops") or 0)
        offers_cnt = int(item.get("inStockOffers") or 0)
        if shops_cnt > 0 and item.get("minPrice") is not None:
            min_cell = f"**{fmt_cny(item.get('minPrice'))}**"
            warranty_cell = fmt_cny(item.get("minWarrantyPrice"))
            median_cell = fmt_cny(item.get("medianPrice"))
            discount_cell = fmt_discount(item.get("discountVsOfficialPct"))
            shops_cell = f"{shops_cnt} 家 / {offers_cnt} 条"
        else:
            min_cell = "暂无库存"
            warranty_cell = "—"
            median_cell = "—"
            discount_cell = "—"
            shops_cell = "0 家"

        url = str(item.get("url") or f"{site_url}/sku/{item.get('slug')}")
        link_cell = f"[{name}比价 →]({url})"
        lines.append(
            f"| {group} | {plan_cell} | {ref_cell} | {min_cell} | {warranty_cell} | {median_cell} | {discount_cell} | {shops_cell} | {link_cell} |"
        )

    lines.extend(
        [
            "",
            (
                f"> 💡 **为什么只看总表还不够？** 本仓库仅沉淀每日宏观聚合行情，不展示具体渠道名称与实时库存变化。"
                f"需要查看**此刻哪家渠道有货、店铺 7 天抓通稳定率、质保条款筛选以及 3 家并排对比**，"
                f"请点击上方任意规格链接或直接访问 [**AIPKGO 实时比价页**]({site_url}/)。"
            ),
            "",
            "---",
            "",
            "## 二、按品牌查看全规格实时比价",
            "",
            "除上表精选主流官档规格外，如需对比**年卡、季卡、拼车车位、短效体验或全系列细分档位**，可按品牌专题直达：",
            "",
        ]
    )

    for hub in brand_hubs:
        lines.append(f"- [**{hub['name']}** — {hub['title']}]({hub['url']})")

    lines.extend(
        [
            f"- [**今日行情异动雷达**]({site_url}/changes) — 实时追踪各渠道最新降价、补货与新上架动态",
            f"- [**收录店铺健康档案**]({site_url}/shops) — 查看渠道收录时长、7 天抓通稳定率与库存披露率",
            "",
            "---",
            "",
            "## 三、统计口径与选购防坑核心要点",
            "",
            "1. **真实到手价口径**：多数第三方订阅与发卡渠道在结算页会叠加 `2.5%～3.5%` 支付通道手续费，本指数统一将通道费折算进到手价，避免列表标价失真。",
            "2. **过滤引流与教程单**：采集清洗阶段自动识别并剔除 1 元教程文档、免费镜像与咨询引流单，不污染最低价与中位价统计。",
            "3. **锚定「含质保最低价」与「中位价」**：若某渠道价格远低于全网中位价，建议重点核实是否仅为短效体验或无质保条款。",
            "",
            "详细统计公式见 [docs/methodology.md](docs/methodology.md)。完整选购与避坑专题文章见主站：",
            "",
        ]
    )

    for guide in guides:
        lines.append(f"- [{guide['title']}]({guide['url']})")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 四、常见问题（FAQ）",
            "",
            "**Q1：为什么 ChatGPT Plus / Claude Pro 的市场价和官网美元标价有差距？**  ",
            "受官方区域定价、活动折扣、支付通道成本以及交付方式（自有号直充、独立套餐、团队席位等）影响，不同渠道真实到手成本存在明显差异。对比时建议同时参考「官方参考价」与「行情中位价」。",
            "",
            "**Q2：「市场最低到手价」和「含质保最低价」有什么区别？**  ",
            "「市场最低到手价」是当前全部有效在售报价的最低值；「含质保最低价」则进一步筛选出明确标注质保条款（全程质保或部分质保）的最低报价，更适合对稳定性有要求的长期用户参考。",
            "",
            "**Q3：数据多久更新一次？如何获取分钟级实时库存与报价？**  ",
            f"本 GitHub 仓库每天定时归档 1 期宏观行情快照；分钟级实时报价、库存状态与多店并排对比请直接查看 [{site_url.replace('https://', '')}]({site_url}/) 或读取公开接口 [`/api/public/market-index`]({site_url}/api/public/market-index)。",
            "",
            "---",
            "",
            "## 五、开放数据文件与引用方式（Open Dataset & Citation）",
            "",
            "本仓库公开结构化价格快照，方便数据分析师、开发者与研究工具直接读取：",
            "",
            "- 最新 JSON 快照：[`data/latest.json`](data/latest.json)",
            "- 最新 CSV 表格：[`data/latest.csv`](data/latest.csv)",
            f"- 按月历史趋势归档：[`data/history/{month_key}.csv`](data/history/{month_key}.csv)",
            "",
            "如需在文章、研究报告或开源项目中引用本价格数据，请注明来源：",
            "",
            "```markdown",
            f"Data source: {source_name} — AI Subscription Price Index ({site_url})",
            "```",
            "",
            "---",
            "",
            "## 六、免责声明",
            "",
            (
                f"本仓库仅公开发布主流 AI 订阅服务的聚合市场统计价格与历史趋势数据，不从事任何账号销售、不经手资金、"
                f"亦不对第三方渠道履约提供担保。完整免责与中立立场说明请见 [{site_url}/disclaimer]({site_url}/disclaimer)。"
            ),
            "",
        ]
    )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Update AI subscription price index snapshot.")
    parser.add_argument(
        "--source-url",
        default=os.environ.get("AIPKGO_INDEX_URL", DEFAULT_SOURCE_URL),
        help="Public JSON endpoint URL.",
    )
    parser.add_argument(
        "--input-file",
        default="",
        help="Optional local JSON file path (for offline testing instead of HTTP fetch).",
    )
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory to write README.md and data/ files.",
    )
    parser.add_argument(
        "--date",
        default="",
        help="Optional YYYY-MM-DD override for snapshot_date.",
    )
    parser.add_argument(
        "--min-in-stock-skus",
        type=int,
        default=3,
        help="Minimum number of in-stock SKUs required to accept a snapshot.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=25,
        help="HTTP fetch timeout in seconds.",
    )
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    data_dir = repo_root / "data"
    history_dir = data_dir / "history"
    latest_json_path = data_dir / "latest.json"
    latest_csv_path = data_dir / "latest.csv"
    readme_path = repo_root / "README.md"

    if args.input_file:
        payload = json.loads(Path(args.input_file).read_text(encoding="utf-8"))
    else:
        payload = fetch_json(args.source_url, timeout=args.timeout)

    validate_payload(payload, min_in_stock_skus=args.min_in_stock_skus)
    snapshot_date = resolve_snapshot_date(payload, args.date or None)

    new_fp = build_semantic_fingerprint(snapshot_date, payload)
    if latest_json_path.exists():
        try:
            old_data = json.loads(latest_json_path.read_text(encoding="utf-8"))
            old_date = str(old_data.get("snapshotDate") or "")
            old_fp = build_semantic_fingerprint(old_date, old_data)
            if old_fp == new_fp and readme_path.exists() and latest_csv_path.exists():
                print(f"[skip] Snapshot for {snapshot_date} has identical metrics; no files modified.")
                return 0
        except (ValueError, OSError):
            pass

    enriched_payload = {
        "snapshotDate": snapshot_date,
        **payload,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    latest_json_path.write_text(
        json.dumps(enriched_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    csv_rows = build_csv_rows(snapshot_date, payload)
    write_csv(latest_csv_path, csv_rows)

    slug_order = [str(item.get("slug") or "") for item in payload.get("items", [])]
    history_path = upsert_monthly_history(history_dir, snapshot_date, csv_rows, slug_order)

    readme_content = render_readme(snapshot_date, payload)
    readme_path.write_text(readme_content, encoding="utf-8")

    print(
        f"[ok] Updated snapshot {snapshot_date}: {len(csv_rows)} SKUs -> "
        f"{latest_json_path.name}, {latest_csv_path.name}, {history_path.relative_to(repo_root)}, README.md"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        raise SystemExit(1)
