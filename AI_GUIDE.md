# AI Operator Guide

你在操作一个**本地** Redeem Console：`http://127.0.0.1:8765`。

目标：给定 `SN / 型号 / CN`，判断是 Plus 还是 Pro，驱动 ASUS 兑换 worker，拿到 Google 激活链接并返回给用户。

**绝对不要**打开、点击、激活、订阅或分享这个链接；只做捕获和返回。

## 前置条件

- MyASUS 正在运行并已登录。
- 注入守护器和控制台正在运行。
- 如果要用 Probe，`kv_extract.json` 必须存在（ASUS App 密钥，不包含在本仓库，勿公开）；格式见 `kv_extract.example.json`，说明见 `KV_EXTRACT.md`。

## 标准流程

### 1) 查询券类型（只读）

```http
POST /api/probe
Content-Type: application/json

{"sn":"<SN>","model":"<MODEL>"}
```

返回：

```json
{"ok":true,"event_keys":["Gemini_AI_Pro"],"result":"1","location":"US","redeem_state":1}
```

- `Gemini_AI_Pro` = Pro
- `Google_AI_Plus` = Plus
- `redeem_state`: `1` = 可兑换；`2` = 已兑换/已领取；`4` = 异常/中断（可重试）；其他值按锁定/异常处理。

### 2) 切换注入目标

```http
POST /api/switch
Content-Type: application/json

{"sn":"<SN>","model":"<MODEL>","cn":"<CN>"}
```

等待 `/api/status` 的 `config` 变成目标值，并观察 `GET /api/logs?name=daemon` 出现新的 `engine started`。

### 3) 确认券页

在 MyASUS 里确认 Member exclusive coupons 显示目标券。

如果显示 “There are no events or coupons available”：

- App 可能新建了 `UserCenterPluginModel`，其 SN 是空串；
- 运行 `watch_all_models.py --pid <PID> --sn <SN> --model <MODEL>` 或重启引擎后重新扫描；
- 确认券页显示目标券再继续。

### 4) 启动兑换 worker

```http
POST /api/redeem/start
Content-Type: application/json

{"interval":0.3,"attempts":0,"submitDelay":1.0}
```

### 5) 轮询进度

```http
GET /api/status
GET /api/logs?name=redeem&tail=50
```

成功标志（任一）：

- `redeem_loop.log` 出现 `SUCCESS detected`；
- `redeem_loop.log` 出现 `ACTIVATION_LINK=https://...`；
- `GET /api/status` 返回非空 `last_link`。

成功后把 `ACTIVATION_LINK` 原样返回给用户。不要打开、不要复制到浏览器、不要点击 Subscribe。

### 6) 失败处理

如果连续出现：

- `Redemption failed`
- `We're experiencing an issue on the backend`
- HTTP 429 / `Rate limit exceeded`

则：

```http
POST /api/redeem/stop
```

稍后重试；不要无间隔硬刷。

## 安全

- 控制台只绑定 `127.0.0.1`，无鉴权；不要暴露到局域网。
- 不要记录/外传 SN、CN、ASUS 账号、激活链接、`kv_extract.json`、日志。
- 任何 Google 登录、绑卡、Subscribe 都必须由用户本人确认。
