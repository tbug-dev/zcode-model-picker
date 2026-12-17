# 模型选择器 / Model Picker

一个 ZCode 插件，用来批量管理自定义模型供应商的模型列表。

A ZCode plugin for bulk-managing the model list of custom providers.

![icon](assets/icon-128.png)

## 解决什么问题

在 ZCode 里添加一个新的模型供应商后，只能一个一个手动「添加模型」。如果上游提供了几十上百个模型（OpenAI 兼容的 `/models` 接口通常都有），这个过程非常痛苦。

这个插件帮你：

- 一键拉取上游 `/models`，拿到全部可用模型
- **全选 / 清空 / 反选 / 仅选未添加**，配合搜索框快速筛选
- 勾选后一键写回 ZCode 的供应商配置
- 支持新建、删除供应商，以及补填 API Key

## 功能

| 功能 | 说明 |
|---|---|
| 拉取上游模型 | 用供应商已保存的 API Key 请求 `<baseUrl>/models` |
| 批量勾选 | 全选、清空、反选、仅选未添加，支持关键词过滤 |
| 写入模型列表 | 覆盖或追加，写前自动备份为 `.bak` |
| 新建供应商 | 指定 ID、名称、Base URL、API Key、API 格式 |
| 删除供应商 | 两步确认，连带清理 `providerOrder` 与模型规则 |
| 补填 API Key | 缺 Key 时自动出现输入框 |

## 安装

在 ZCode 中：

1. 打开 **插件市场** → **添加** → **添加插件市场**
2. 粘贴本仓库地址：`https://github.com/tbug-dev/zcode-model-picker`
3. 在 **个人** 分类下找到 **模型选择器**，点击安装
4. 新开一个会话（MCP 服务在会话启动时加载）
5. 在侧栏打开「模型选择器」面板

## 使用

1. 在设置页先配好供应商（Base URL + API Key）
2. 在面板顶部选择供应商
3. 点「拉取上游模型」
4. 勾选需要的模型（默认已预选「未添加」的那些）
5. 点「写入模型列表」

## 工作原理

```
MCP 客户端 (ZCode)
  │  JSON-RPC over stdio
  ▼
server/picker_server.py      纯 Python 标准库，无第三方依赖
  │  读写
  ▼
<ZCODE_DATA_BASE_DIR>/.zcode/v2/provider_config.json
```

面板通过 MCP Apps 协议（`ui.surfaces` + `resources/read`）注入侧栏，不修改任何 ZCode 本体文件。

### 配置文件位置

ZCode 的数据目录由环境变量 `ZCODE_DATA_BASE_DIR` 决定：

- 设了 → `<该目录>/.zcode/v2/provider_config.json`
- 未设 → `~/.zcode/v2/provider_config.json`

可用 `ZCODE_PROVIDER_FILE` 环境变量显式覆盖路径。

### 提供的工具

| 工具 | 作用 |
|---|---|
| `list_providers` | 列出供应商及其 baseUrl、是否有 Key、模型数 |
| `fetch_models` | 拉取上游模型列表 |
| `apply_models` | 写入选中的模型（replace / append） |
| `create_provider` | 新建供应商 |
| `delete_provider` | 删除供应商 |
| `set_provider_key` | 写入或替换 API Key |

## 关于图标服务

ZCode 的插件市场只渲染以 `https://` 开头的图标地址（渲染层硬编码判断）。因此插件在首次运行时会：

1. 用 `openssl` 自动生成一张 **`CA:FALSE`** 的叶子证书（`CN=127.0.0.1`）
2. 装入 **当前用户** 的受信任根证书库（`Cert:\CurrentUser\Root`，无需管理员）
3. 在 `127.0.0.1:31218` 起一个 HTTPS 服务托管图标

证书只代表 `127.0.0.1`，**不能**为其他域名签发证书。私钥自动生成、仅当前用户可读，且不随仓库分发。

如果你不想让插件动系统证书，可以直接删掉 `server/icon_server_tls.py`——功能完全不受影响，只是市场列表里显示 ZCode 的默认图标。

### 清理证书

```powershell
Get-ChildItem Cert:\CurrentUser\Root | Where-Object { $_.Subject -eq 'CN=127.0.0.1' } | Remove-Item
```

## 环境要求

- ZCode Desktop
- Python 3.8+（仅标准库）
- 可选：`openssl`（用于生成图标服务证书；找不到会自动跳过图标服务）

## 已知限制

- 只支持 OpenAI 兼容的 `/models` 接口。若上游有 Cloudflare 人机验证，会明确报错而不是静默失败。
- 不校验模型的能力元数据（上下文长度、模态等），只写模型 id。
- 写配置是直接改文件，建议保持 ZCode 关闭或不要同时在设置页操作。

## 许可

MIT
