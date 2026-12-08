# 语音实验台 · 返工派单

在现有音节语料（`data/corpus`）之上增加一条返工派单流程：校音师在波形上圈出要重录的音节，演员在自己的片单里试听、签收或退回。

## 运行

```bash
python3 -m app.server --port 8000 --seed
```

打开 `http://127.0.0.1:8000/`。`--seed` 会生成 96 份委托（4 名演员、每人 24 份），并按 4 个错序批次回传，同时预置 96 张待签收单供并发试听演练。

只跑验收：

```bash
./tests/run_acceptance.sh
```

## 关键规则

- **身份按 `actor_id` 区隔，不按姓名。** 两名演员都叫「林悦」（`a1`/`a2`），各自只拥有 `holdout_01..04` / `holdout_05..08`。片单、片单条目、片段 URL 都绑定 `actor_id`，跨演员访问一律 403。
- **订单坐标是 `(actor_id, recording, syllable_index)` 的原始样本区间。** 查找不做姓名、标签或音频相似度匹配，所以目标音节前有长静音也不会串到别人那次录音。
- **片段从原始 PCM 按样本切出**，不裁剪、不重采样、不归一化。裁剪起止与标注边界误差实测 < 1 ms（要求 20 ms）。WAV 的 `X-Segment-Start-Sample` / `X-Segment-End-Sample` 头直接给出原声起止点。
- **撤回即失效。** 撤单会递增订单 `revision`，此前签发的片段 token 全部过期，再次取片返回 410；撤单后也不能再签收或退回。
- **批次回传原子且无序。** `POST /api/batches/{batch_id}/return` 一次校验全部条目后整体提交，条目顺序无任何语义。

## 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/actors` | 演员名册（含同名演员） |
| GET | `/api/recordings?actor=…` | 名下录音 |
| GET | `/api/recordings/{name}/waveform` | 波形峰值 |
| GET | `/api/recordings/{name}` | 标注音节（ms + 样本） |
| POST | `/api/commissions` | 派单 `{actor_id, recording, syllable_index}` |
| GET | `/api/actors/{id}/playlist?status=open` | 待签收片单 |
| GET | `/api/actors/{id}/rework` | 返工片单（含标记音节） |
| POST | `/api/orders/{id}/sign` | 签收 |
| POST | `/api/orders/{id}/return` | 退回，可带 `mark` |
| POST | `/api/orders/{id}/cancel` | 撤单 |
| GET | `/api/orders/{id}/clip.wav` | 签名片段 |
| POST | `/api/batches/{batch}/return` | 批量回传 |
| POST | `/api/drill/sign` | 并发签收压测 |

## 验收结果（本机实测）

- 96 份委托 / 4 批错序回传：批次集合与 96 张单一一对应。
- 返工片单与逐单标记一致；每张单可从原始录音直接听出该演员的原声起止点。
- 标注定位误差 < 1 ms。
- 四人并发签收：服务端签到 P95 < 0.1 ms，HTTP 取片 P95 约 5 ms，页面点选→可听实测约 6–15 ms，均远低于 120 ms。

> 说明：仓库内无真实浏览器，页面逻辑通过 `tests/browser_harness.js` 与 `tests/ui_flow_harness.js` 在 DOM/音频桩中驱动真实 `web/app.js` 验证。如需真机播放，请在浏览器中打开页面。
