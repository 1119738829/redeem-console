# kv_extract.json 是什么

`kv_extract.json` 是**可选 Probe 的本地配置文件**，只存 ASUS MyASUS 客户端的协议常量；**不存**账号、SN、CN、邮箱、激活链接。

没有它时：

- `/api/probe`、`common_validate_probe.py`、`member_token_probe.py` 不能直接请求 ASUS 接口；
- 控制台切号、UI worker、兑换链接抓取仍然可用。

## 格式

见 `kv_extract.example.json`。六个字段都是字符串：

| 字段 | 作用 | 大概长度/格式 |
|---|---|---|
| `kvbox_key` | KVBox 主密钥，用来派生 AES key/IV，解密下面三个 `*_secret` | 128 字符 |
| `membertoken_secret` | `/Member/Token` 的加密凭据 blob | Base64，约 108 字符 |
| `commonvalidate_secret` | `/Redeem/CommonValidate` 的加密凭据 blob | Base64，约 88 字符 |
| `commonredeem_secret` | `/Redeem/CommonRedeem` 的加密凭据 blob（预留，当前 Probe 未用） | Base64，约 88 字符 |
| `membertoken_rsa` | `/Member/Token` 的 RSA 公钥，XML `<RSAKeyValue>` | 约 415 字符 |
| `commonvalidate_rsa` | `/Redeem/CommonValidate` 的 RSA 公钥，XML `<RSAKeyValue>` | 约 415 字符 |

## 代码怎么用

`common_validate_probe.py`：

1. `kv_get(kvbox_key, "CommonValidate", commonvalidate_secret)` → `Id/Key`
2. 随机 AES-GCM key 加密 `{SN, Model, Project}`
3. 用 `commonvalidate_rsa` RSA-OAEP 加密 AES key
4. 发请求、解密响应，得到 `Events` / `Result` / `Location`

`member_token_probe.py` 同理，只是走 `/Member/Token`，并从 SSO 日志取 ticket。

## 怎么补

每个用户必须从**自己本机的 MyASUS 客户端**提取这六个值；不同版本会变，不能抄别人的。
填好后放在脚本同目录：`kv_extract.json`。
`.gitignore` 已忽略它，不要提交。

验证：

```powershell
python common_validate_probe.py --sn <SN> --model <MODEL>
```

## 给 AI 的说明

这是一个 6-key JSON 对象；值是 opaque string/XML，不要编造。
能从本机客户端提取就填；不能提取就跳过 Probe，直接用 UI worker。
不要上传真实值。
