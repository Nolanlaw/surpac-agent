# 人类采矿专家 / 合资格人（CP）双盲 PQ 试验执行与签字验收指南

> **ALCOA++ 诚实红线**
> 自动化影子演练（见 [LIVE_VERIFICATION_REPORT.md](LIVE_VERIFICATION_REPORT.md)）仅验证工程算子与实机通道，**绝对不能替代**真实人类采矿/地质专家的双盲性能确认（PQ）与合资格人（Competent Person, CP）签字。任何缺失、空白或单人自签的 PQ 回执都会被 `tools/verify_pq_submission.py` 强制拒绝。

---

## 1. 生成防篡改未签名 PQ 协议封存包

在验收宿主机上先确认 IQ/OQ/SQLite WAL 通过，再生成全新的未签名 PQ 协议包（目标目录必须尚不存在，防止覆盖历史记录）：

```powershell
.\runtime\python.exe -X utf8 tools/surpac_doctor.py --iq --strict-wal --oq --json
.\runtime\python.exe -X utf8 tools/surpac_doctor.py --pq-bundle runs/pq-trial-formal --json
```

生成目录 `runs/pq-trial-formal/` 包含三个防篡改文件：
- `protocol.json`：绑定精确 `product_build`、`release_manifest_sha256`、`surpac_baseline` 及 `PQ-01`..`PQ-05` 考核项（初始 `status = "AWAITING_HUMAN_EXPERT_TRIAL"`）。
- `protocol.md`：供现场评审专家阅读与留档的 Markdown 协议正文。
- `SHA256SUMS`：上述两文件的逐字节 SHA-256 校验清单。

---

## 2. 双盲人机对照试验矩阵（`PQ-01`..`PQ-05`）

采用独立真实矿山数据，由受试工程师（传统人工组 vs Surpac Agent 协同组）各自完成以下 5 项标准任务，并由独立复核人盲评准确性、返工率与合规边界：

| 编号 | 考核域 | 核心工程核验点 | 通过门槛 |
| :---: | :--- | :--- | :--- |
| **`PQ-01`** | 钻孔 QA/QC 与组合样 | 孔号/测斜/区间重叠/缺测识别、最小曲率测斜计算、等长组合样长度加权品位 | 保留原始行零静默篡改；组合样加权品位与独立人工核对一致 |
| **`PQ-02`** | 资源估算与分类 | 真实块模型去丛聚、QKNA、多域估值、四曲线条带校验与**缺密度守卫** | 缺密度块必须保留 `tonnes = null` 并列出缺测清单，禁止默认密度补造 |
| **`PQ-03`** | 三维封闭实体拓扑与体积 | 剖面放样/网格修复 → 实盘 Surpac 保存重开 → 封闭性、流形、欧拉数/亏格与体积 | `closed = true`、`manifold = true`、实盘 Surpac 重开体积与独立计算零超差 |
| **`PQ-04`** | 三维加权最小二乘测量平差 | 固定控制点、观测残差、自由度与双侧卡方统计检验（几何与统计分离判据） | 明确区分 `geometric_writeback_ready` 与 `statistical_pass`，残差可追溯 |
| **`PQ-05`** | `geo-icd/v1` 跨专业交接 | 导出坐标系、单位与成对 `DTM+STR` 清单及下游消费端回执校验 | `receipt_status = "accepted"`，任何单文件改动或单位漂移均被拒斥 |

---

## 3. 双人独立 Ed25519 签字规范

PQ 正式结项须由**两名独立持证专业人员**共同签署同一份规范化 `attestation.json`：
1. **`competent_person`（合资格人 / CP）**：拥有独立执业编号（`license_id`）、签发机构（`licensing_authority`）与独立 Ed25519 密钥对（`key_id`）。
2. **`independent_reviewer`（独立复核人）**：与 CP 不同的执业编号与不同的 Ed25519 公钥（禁止同人/同钥自签）。

`attestation.json` 载荷结构示例（由 `tools/verify_pq_submission.py` 中的 `canonical_attestation_payload` 生成规范化待签字节：仅移除两位签署者的 `signature_b64` 字段后，按 `sort_keys=True, separators=(",", ":"), ensure_ascii=False` 编码为 UTF-8）：

```json
{
  "schema": "surpac-pq-attestation/v1",
  "protocol_sha256": "<protocol.json 的 64 位 SHA-256>",
  "sha256sums_sha256": "<SHA256SUMS 的 64 位 SHA-256>",
  "trial_id": "MINE-PQ-2026-001",
  "mine_site": "Example Gold Mine",
  "surpac_version": "GEOVIA Surpac 2020 v7.2.22022.0",
  "task_results": {
    "PQ-01": {"pass": true, "notes": "Verified against independent composite sheet"},
    "PQ-02": {"pass": true, "notes": "Null density guard confirmed on unmeasured blocks"},
    "PQ-03": {"pass": true, "notes": "Closed solid volume verified after Surpac reopen"},
    "PQ-04": {"pass": true, "notes": "3D WLS residuals and chi-square verified"},
    "PQ-05": {"pass": true, "notes": "geo-icd/v1 receipt accepted"}
  },
  "competent_person": {
    "name": "Zhang San",
    "license_id": "CP-AUSIMM-123456",
    "licensing_authority": "AusIMM",
    "key_id": "cp-zhang",
    "signed_at": "2026-11-30T10:00:00+08:00",
    "signature_b64": "<Base64 Ed25519 签名>"
  },
  "independent_reviewer": {
    "name": "Li Si",
    "license_id": "QP-SME-654321",
    "licensing_authority": "SME",
    "key_id": "rev-li",
    "signed_at": "2026-11-30T11:30:00+08:00",
    "signature_b64": "<Base64 Ed25519 签名>"
  }
}
```

---

## 4. 离线密码学验收命令

收集两位专家签发后的 `attestation.json` 与受信任公钥映射表 `trusted_keys.json`（`{"cp-zhang": "<base64 raw 32B pubkey>", "rev-li": "<base64 raw 32B pubkey>"}`），运行：

```powershell
.\runtime\python.exe -X utf8 tools/verify_pq_submission.py `
  --bundle runs/pq-trial-formal `
  --attestation runs/pq-trial-formal/attestation.json `
  --trusted-keys runs/pq-trial-formal/trusted_keys.json `
  --json
```

- **通过**：Exit Code `0`，输出 `status: "PQ_CERTIFIED_BY_HUMAN_CP"` 及完整 SHA-256 与双签摘要。
- **失败**：Exit Code `1`，列出所有 `defects`（封存包篡改、哈希不匹配、任一 `PQ-01..PQ-05` 未通过、同人/同钥双签、时间戳缺失时区或 Ed25519 验签失败）。
