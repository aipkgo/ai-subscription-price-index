# 统计口径与数据字段说明 | Methodology & Schema

本文件说明 **AI Subscription Price Index** 每日聚合快照的数据来源、折算口径与字段定义。实时全量多店比价由 [AI比购 · AIPKGO](https://aipkgo.com/) 维护更新。

## 1. 价格核算口径

- **计价货币**：统一以人民币（`CNY`）展示。
- **真实到手价（Landed Price）**：多数第三方渠道在支付结算阶段会额外收取 `2.5%～3.5%` 支付通道手续费。聚合统计统一按以下公式折算：
  `到手价 = 源站标价 × (1 + 预估支付通道费率)`
- **非标与引流过滤**：在聚合入库前自动排除教程文档、免费镜像链接、咨询拍拍单等非标引流条目，确保最低价与中位价反映真实在售订阅报价。
- **核心统计指标**：
  - `minPrice`：当前全部有效在售报价中的最低到手价。
  - `minWarrantyPrice`：在明确标注质保条款（全程质保或部分质保）的有效在售报价中的最低到手价。
  - `medianPrice`：当前全部有效在售报价的中位数价格，用于作为正常市场价格锚点。
  - `discountVsOfficialPct`：`minPrice` 相对官方参考价 `officialRefPrice` 的参考折扣比例（仅展示 `1%～95%` 合理区间）。

## 2. CSV / JSON 字段定义

| 字段名 (CSV) | JSON 键名 | 说明 |
| :--- | :--- | :--- |
| `snapshot_date` | `snapshotDate` | 快照日期（北京时间 `YYYY-MM-DD`） |
| `group` | `group` | 所属品牌或品类分组 |
| `slug` | `slug` | 标准规格唯一标识（对应 `aipkgo.com/sku/<slug>`） |
| `name` | `name` | 中文标准规格名称 |
| `en_name` | `enName` | 英文对照规格名称 |
| `official_ref_price_cny` | `officialRefPrice` | 官方美元/外币标价折合人民币参考价 |
| `min_price_cny` | `minPrice` | 当前有货最低真实到手价（元） |
| `min_warranty_price_cny` | `minWarrantyPrice` | 当前有货含质保最低真实到手价（元） |
| `median_price_cny` | `medianPrice` | 当前有货行情中位价（元） |
| `discount_vs_official_pct` | `discountVsOfficialPct` | 最低到手价相对官价的参考省幅（%） |
| `in_stock_shops` | `inStockShops` | 当前有货的独立渠道数 |
| `in_stock_offers` | `inStockOffers` | 当前有货的有效报价条数 |
| `url` | `url` | 对应 [AIPKGO](https://aipkgo.com/) 实时多店比价页地址 |

## 3. 更新机制与异常熔断

- GitHub Actions 每天北京时间 `09:30` 自动拉取 `https://aipkgo.com/api/public/market-index` 聚合 JSON。
- 更新脚本内置熔断校验：当源接口不可达或有效在售规格数量低于阈值时，中止更新并保留上一期有效快照，避免空数据覆盖。
- 历史数据按月追加至 `data/history/YYYY-MM.csv`，同一天重复运行按 `(snapshot_date, slug)` 幂等覆盖。
